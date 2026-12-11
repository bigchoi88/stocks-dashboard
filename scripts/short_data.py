# -*- coding: utf-8 -*-
"""
공매도 데이터 (FINRA 공식, 무료·키 불필요, 비상업적 이용)

1) 일별 공매도 거래 비율 (Daily Short Sale Volume)
   - https://cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt
   - 장외(TRF/ADF) 보고분 기준. 거래소 체결분은 빠져 있어 '전체 거래량 대비'가 아님
   - 잔고(포지션)가 아니라 그날 거래 중 공매도로 체결된 비중
   - data/short_volume.csv 에 대상 종목만 누적

2) 공매도 잔고 (Equity Short Interest, 월 2회: 15일·월말 결제일 기준)
   - FINRA Query API: api.finra.org/data/group/otcMarket/name/EquityShortInterest
"""

import io
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "short_volume.csv"
UA = {"User-Agent": "Mozilla/5.0 (compatible; lev-gap-dashboard/1.0)"}
SV_URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d}.txt"
SI_URL = "https://api.finra.org/data/group/otcMarket/name/EquityShortInterest"


# ---------------------------------------------------------------- 일별 공매도 거래량
def parse_short_volume(text, symbols):
    df = pd.read_csv(io.StringIO(text), sep="|", dtype=str)
    df = df[df["Symbol"].isin(symbols)]
    if df.empty:
        return df
    out = pd.DataFrame({
        "date": pd.to_datetime(df["Date"], format="%Y%m%d"),
        "symbol": df["Symbol"],
        "short": pd.to_numeric(df["ShortVolume"], errors="coerce"),
        "exempt": pd.to_numeric(df.get("ShortExemptVolume", 0), errors="coerce"),
        "total": pd.to_numeric(df["TotalVolume"], errors="coerce"),
    })
    return out.dropna(subset=["short", "total"])


def short_volume(symbols, days=60, sleep=0.2):
    cache = pd.DataFrame(columns=["date", "symbol", "short", "exempt", "total"])
    if CACHE.exists():
        cache = pd.read_csv(CACHE, parse_dates=["date"])

    today = pd.Timestamp.now(tz="America/New_York").normalize().tz_localize(None)
    want = pd.bdate_range(end=today, periods=days)
    have = cache.groupby("date")["symbol"].apply(set).to_dict() if len(cache) else {}
    missing = [d for d in want if not set(symbols) <= have.get(d, set())]
    if len(cache) > 50:  # 첫 실행 이후에는 최근 10영업일만 재확인 (휴일 404 반복 방지), 단 신규 종목은 전체
        new_syms = set(symbols) - set(cache["symbol"])
        if not new_syms:
            missing = [d for d in missing if d >= want[-10]]

    rows, fails = [], 0
    for d in missing:
        try:
            r = requests.get(SV_URL.format(d=d.strftime("%Y%m%d")), headers=UA, timeout=30)
            if r.status_code == 200 and "Symbol" in r.text[:200]:
                rows.append(parse_short_volume(r.text, symbols))
            else:
                fails += 1
        except requests.RequestException:
            fails += 1
        if fails >= 8 and not rows:
            print("[경고] FINRA 일별 공매도 파일을 받지 못했습니다.")
            break
        time.sleep(sleep)

    allv = pd.concat([cache] + rows, ignore_index=True) if rows else cache
    if len(allv):
        allv["date"] = pd.to_datetime(allv["date"])
        allv = allv.drop_duplicates(["date", "symbol"], keep="last").sort_values(["date", "symbol"])
        allv = allv[allv["date"] >= want[0] - pd.Timedelta(days=120)]  # 캐시 크기 제한
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        allv.to_csv(CACHE, index=False)
    return allv


# ---------------------------------------------------------------- 공매도 잔고
# FINRA Query API 는 2022년부터 인증(무료 Public 자격증명)이 필요합니다.
# 환경변수 FINRA_CLIENT_ID / FINRA_CLIENT_SECRET 이 있으면 FINRA, 없으면 Yahoo 값(최근 2회)으로 대체.
_TOKEN = None
SI_DATASETS = ["consolidatedShortInterest", "EquityShortInterest"]


def finra_token():
    global _TOKEN
    if _TOKEN:
        return _TOKEN
    cid, sec = os.environ.get("FINRA_CLIENT_ID", "").strip(), os.environ.get("FINRA_CLIENT_SECRET", "").strip()
    if not cid or not sec:
        return None
    r = requests.post("https://ews.fip.finra.org/fip/rest/ews/oauth2/access_token?grant_type=client_credentials",
                      auth=(cid, sec), timeout=30)
    r.raise_for_status()
    _TOKEN = r.json()["access_token"]
    return _TOKEN


def finra_short_interest(symbol, n=24):
    tok = finra_token()
    if not tok:
        raise RuntimeError("FINRA 자격증명 없음")
    last_err = None
    for ds in SI_DATASETS:
        for field in ("symbolCode", "issueSymbolIdentifier"):
            payload = {"compareFilters": [{"compareType": "EQUAL", "fieldName": field, "fieldValue": symbol}],
                       "sortFields": ["-settlementDate"], "limit": n}
            r = requests.post(f"https://api.finra.org/data/group/otcMarket/name/{ds}", json=payload, timeout=30,
                              headers={**UA, "Accept": "application/json", "Content-Type": "application/json",
                                       "Authorization": f"Bearer {tok}"})
            if r.status_code == 200 and r.text.strip().startswith("["):
                rows = parse_short_interest(r.json())
                if rows:
                    return rows
            last_err = f"{ds}/{field}: {r.status_code}"
    raise RuntimeError(f"FINRA 응답 없음 ({last_err})")


def _pick(x, *cands):
    for c in cands:
        if c in x and x[c] not in (None, ""):
            return x[c]
    for k, v in x.items():  # 필드명이 바뀐 경우 대비 (부분 일치)
        if any(c.lower() in k.lower() for c in cands) and v not in (None, ""):
            return v
    return None


def parse_short_interest(records):
    out = []
    for x in records or []:
        d = _pick(x, "settlementDate")
        cur = _pick(x, "currentShortPositionQuantity", "currentShortShareNumber", "currentShort")
        if not d or cur is None:
            continue
        out.append({
            "date": str(d)[:10],
            "short": float(cur),
            "prev": _f(_pick(x, "previousShortPositionQuantity", "previousShortShareNumber", "previousShort")),
            "adv": _f(_pick(x, "averageDailyVolumeQuantity", "averageDailyVolume")),
            "dtc": _f(_pick(x, "daysToCoverQuantity", "daysToCover")),
        })
    return sorted(out, key=lambda r: r["date"])


def yahoo_short_interest(info):
    """Yahoo 기본정보의 최근 2회 공매도 잔고 (FINRA 대체)"""
    def d(ts):
        try:
            return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            return None
    cur, prev = info.get("sharesShort"), info.get("sharesShortPriorMonth")
    out = []
    if prev and d(info.get("sharesShortPreviousMonthDate")):
        out.append({"date": d(info["sharesShortPreviousMonthDate"]), "short": float(prev), "prev": None,
                    "adv": None, "dtc": None})
    if cur and d(info.get("dateShortInterest")):
        out.append({"date": d(info["dateShortInterest"]), "short": float(cur), "prev": _f(prev),
                    "adv": None, "dtc": _f(info.get("shortRatio"))})
    return out


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 통합
def collect_short(symbols, infos, days=60, demo=False, sv=None):
    if demo:
        return demo_short(symbols, days)

    if sv is None:
        try:
            sv = short_volume(symbols, days)
        except Exception as e:  # noqa: BLE001
            print(f"[경고] 일별 공매도 거래량 수집 실패: {e}")
            sv = pd.DataFrame(columns=["date", "symbol", "short", "exempt", "total"])

    out = {"tickers": []}
    for s in symbols:
        info = infos.get(s, {}) or {}
        v = sv[sv["symbol"] == s].sort_values("date").tail(days)
        src = "FINRA"
        try:
            si = finra_short_interest(s)
        except Exception as e:  # noqa: BLE001
            si = yahoo_short_interest(info)
            src = "Yahoo" if si else None
            print(f"[안내] {s} 공매도 잔고: FINRA 사용 불가({e}) → {'Yahoo 대체' if si else '데이터 없음'}")
        pk = pack(s, v, si, info)
        pk["interest_source"] = src
        out["tickers"].append(pk)
    return out


def pack(sym, v, si, info):
    float_sh = info.get("floatShares") or info.get("sharesOutstanding")
    for row in si:
        row["pct_float"] = round(row["short"] / float_sh * 100, 2) if float_sh else None
    ratio = (v["short"] / v["total"] * 100).round(2) if len(v) else pd.Series(dtype=float)
    return {
        "ticker": sym,
        "volume": {
            "dates": [d.strftime("%Y-%m-%d") for d in v["date"]],
            "ratio": [None if np.isnan(x) else float(x) for x in ratio],
            "short": [int(x) for x in v["short"]],
            "total": [int(x) for x in v["total"]],
        },
        "interest": si,
        "float_shares": float_sh,
        "yahoo": {  # 교차 확인용 (Yahoo 최신 1개 값)
            "short_pct_float": round(info["shortPercentOfFloat"] * 100, 2) if info.get("shortPercentOfFloat") else None,
            "short_ratio": info.get("shortRatio"),
        },
    }


def demo_short(symbols, days):
    rng = np.random.default_rng(11)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=days)
    out = {"tickers": []}
    for i, s in enumerate(symbols):
        total = rng.integers(5e6, 9e7, len(idx)) / (i + 1)
        ratio = np.clip(0.45 + 0.08 * np.sin(np.arange(days) / 6 + i) + rng.normal(0, 0.04, days), 0.2, 0.8)
        v = pd.DataFrame({"date": idx, "short": (total * ratio).astype(int), "total": total.astype(int)})
        si_dates = pd.date_range(end=pd.Timestamp.today(), periods=12, freq="SMS")
        base = 2.4e8 / (i * 20 + 1)
        si, prev = [], None
        for d in si_dates:
            cur = base * (1 + rng.normal(0, 0.06))
            si.append({"date": d.strftime("%Y-%m-%d"), "short": cur, "prev": prev, "adv": base / 1.3, "dtc": round(1.3 + rng.normal(0, 0.2), 2)})
            prev = cur
        out["tickers"].append(pack(s, v, si, {"floatShares": 2.3e10 / (i * 20 + 1), "shortPercentOfFloat": 0.011}))
    return out
