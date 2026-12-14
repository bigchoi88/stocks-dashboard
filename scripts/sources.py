# -*- coding: utf-8 -*-
"""
경제지표 출처별 수집

source 종류
  yahoo    : yfinance 티커 (symbol)
  fred     : FRED 시리즈 ID (symbol) - API 키 없이 CSV 다운로드
  cboe_pcr : CBOE Daily Market Statistics 의 Equity Put/Call Ratio (PCCE)
             날짜별 웹페이지에서 읽어 data/pcce.csv 에 누적
  breadth  : S&P500 구성종목 중 N일 이동평균선 위 종목 비율(%)  (ma: 200 → S5TH, 50 → S5FI)
  derived  : 다른 지표 두 개의 비율/차이  (op: ratio|diff, a, b = key)
"""

import io
import os
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
ROOT = Path(__file__).resolve().parents[1]
PCCE_CACHE = ROOT / "data" / "pcce.csv"


# ---------------------------------------------------------------- FRED
def fred_series(series_id, start="2023-01-01"):
    """FRED 공식 API(무료 키, 환경변수 FRED_API_KEY) 우선, 키가 없으면 CSV 다운로드 시도"""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        r = None
        for i in range(3):
            try:
                r = requests.get("https://api.stlouisfed.org/fred/series/observations", timeout=60, params={
                    "series_id": series_id, "api_key": key, "file_type": "json", "observation_start": start})
                break
            except requests.RequestException as e:
                if i == 2:
                    raise RuntimeError(f"FRED API 접속 실패: {e}") from e
                time.sleep(5)
        if r.status_code != 200:
            raise RuntimeError(f"FRED API {r.status_code}: {r.text[:150]}")
        obs = r.json().get("observations", [])
        s = pd.Series({pd.Timestamp(o["date"]): o["value"] for o in obs})
        s = pd.to_numeric(s, errors="coerce").dropna()
        if s.empty:
            raise RuntimeError("FRED API 응답에 값이 없습니다")
        return s
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start}"
    try:
        r = requests.get(url, headers=UA, timeout=30)
    except requests.RequestException as e:
        raise RuntimeError("FRED_API_KEY가 전달되지 않아 키 없는 CSV 경로를 시도했으나 응답 없음. "
                           "워크플로 env 설정과 Secret 이름을 확인하세요") from e
    if r.status_code != 200 or "<html" in r.text[:500].lower():
        raise RuntimeError(f"FRED CSV 접근 실패({r.status_code}). GitHub Secrets에 FRED_API_KEY를 등록하세요")
    s = parse_fred_csv(r.text)
    if s.empty:
        raise RuntimeError("FRED CSV에 값이 없습니다. FRED_API_KEY 등록을 권장합니다")
    return s


def parse_fred_csv(text):
    df = pd.read_csv(io.StringIO(text))
    s = pd.to_numeric(df.iloc[:, -1], errors="coerce")  # 결측은 '.'
    s.index = pd.to_datetime(df.iloc[:, 0])
    return s.dropna()


# ---------------------------------------------------------------- CBOE PCCE
_PCR_PAT = re.compile(r"EQUITY\s+PUT\s*/\s*CALL\s+RATIO.{0,120}?(\d+\.\d+)", re.I | re.S)


def parse_cboe_equity_pcr(html):
    m = _PCR_PAT.search(html)
    if not m:
        text = re.sub(r"<[^>]+>", " ", html)
        m = _PCR_PAT.search(text)
    return float(m.group(1)) if m else None


def cboe_equity_pcr_history(days=120, sleep=0.4):
    """누적 캐시(data/pcce.csv)를 읽고, 빠진 최근 영업일만 새로 가져온다."""
    cache = pd.Series(dtype=float)
    if PCCE_CACHE.exists():
        c = pd.read_csv(PCCE_CACHE, parse_dates=["date"])
        cache = c.set_index("date")["pcce"]

    today = pd.Timestamp.now(tz="America/New_York").normalize().tz_localize(None)
    want = pd.bdate_range(end=today, periods=days)
    missing = [d for d in want if d not in cache.index]
    # 첫 실행이 아니면 최근 10영업일만 재확인 (휴일 등으로 비어 있는 날 무한 재시도 방지)
    if len(cache) > 20:
        missing = [d for d in missing if d >= want[-10]]

    new, fails = {}, 0
    for d in missing:
        try:
            url = f"https://www.cboe.com/us/options/market_statistics/daily/?dt={d:%Y-%m-%d}"
            r = requests.get(url, headers=UA, timeout=20)
            if r.status_code == 200:
                v = parse_cboe_equity_pcr(r.text)
                if v is not None:
                    new[d] = v
                else:
                    fails += 1
            else:
                fails += 1
        except requests.RequestException:
            fails += 1
        if fails >= 5 and not new:
            print("[경고] CBOE 페이지에서 Put/Call 값을 읽지 못했습니다. 페이지 구조 변경 또는 접속 차단 가능성")
            break
        time.sleep(sleep)

    s = pd.concat([cache, pd.Series(new, dtype=float)]).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    # 휴일 페이지가 직전 영업일 값을 그대로 보여주는 경우 대비: 연속 동일값 제거
    s = s[s.ne(s.shift())]
    if len(s):
        PCCE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        s.rename("pcce").rename_axis("date").to_csv(PCCE_CACHE)
    return s


# ---------------------------------------------------------------- S&P500 breadth
def sp500_symbols():
    r = requests.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                     headers=UA, timeout=30)
    r.raise_for_status()
    t = pd.read_html(io.StringIO(r.text))[0]
    return t["Symbol"].astype(str).str.replace(".", "-", regex=False).tolist()


def breadth_from_closes(closes, ma):
    m = closes.rolling(ma).mean()
    valid = m.notna() & closes.notna()
    above = (closes > m) & valid
    n = valid.sum(axis=1)
    return (above.sum(axis=1) / n.replace(0, np.nan) * 100).dropna()


def sp500_closes():
    import yfinance as yf
    syms = sp500_symbols()
    data = yf.download(syms, period="2y", auto_adjust=True, progress=False, threads=True)
    c = data["Close"]
    c.index = pd.to_datetime(c.index).tz_localize(None).normalize()
    return c.dropna(axis=1, how="all")


# ---------------------------------------------------------------- 통합
MACRO_NOTES = {}  # key → 실패 이유 또는 대체 사용 안내 (데이터 상태 패널에 표시)


def _fallback(it, yahoo_closes):
    """FRED 실패 시 Yahoo 대체: fallback = {"symbol": "2YY=F"} 또는 {"op": "diff", "a": "^TNX", "b": "2YY=F"}"""
    fb = it.get("fallback")
    if not fb:
        return None, "대체 없음"
    if "symbol" in fb:
        sym = fb["symbol"]
        s = yahoo_closes[sym].dropna() if sym in yahoo_closes else pd.Series(dtype=float)
        label = f"Yahoo {sym}"
    elif fb.get("op") in ("diff", "ratio"):
        a = yahoo_closes[fb["a"]] if fb.get("a") in yahoo_closes else pd.Series(dtype=float)
        b = yahoo_closes[fb["b"]] if fb.get("b") in yahoo_closes else pd.Series(dtype=float)
        j = pd.concat([a, b], axis=1, join="inner").dropna()
        s = (j.iloc[:, 0] - j.iloc[:, 1] if fb["op"] == "diff" else j.iloc[:, 0] / j.iloc[:, 1]) if len(j) else pd.Series(dtype=float)
        label = f"Yahoo {fb['a']}{'−' if fb['op'] == 'diff' else '/'}{fb['b']}"
    else:
        return None, "대체 설정 오류"
    if len(s) < 30:
        return None, f"{label} 대체도 실패(시세 {len(s)}개)"
    return s, label


def fallback_symbols(items):
    out = []
    for it in items:
        fb = it.get("fallback") or {}
        out += [fb[k] for k in ("symbol", "a", "b") if k in fb]
    return out


def collect_macro(items, yahoo_closes, demo=False):
    """items: config['macro'] 리스트 → {key: pd.Series}"""
    series = {}
    MACRO_NOTES.clear()
    if not demo and any(it["source"] == "fred" for it in items):
        print(f"[안내] FRED_API_KEY: {'등록됨' if os.environ.get('FRED_API_KEY', '').strip() else '없음 (GitHub Secrets 확인)'}")
    sp_closes = None
    for it in items:
        key, src = it["key"], it["source"]
        try:
            if src == "yahoo":
                sym = it["symbol"]
                if sym in yahoo_closes:
                    series[key] = yahoo_closes[sym].dropna()
            elif src == "fred":
                series[key] = demo_series(key, it) if demo else fred_series(it["symbol"])
            elif src == "cboe_pcr":
                series[key] = demo_series(key, it) if demo else cboe_equity_pcr_history()
            elif src == "breadth":
                if demo:
                    series[key] = demo_series(key, it)
                else:
                    if sp_closes is None:
                        sp_closes = sp500_closes()
                    series[key] = breadth_from_closes(sp_closes, int(it.get("ma", 200)))
        except Exception as e:  # noqa: BLE001
            msg = str(e)[:160]
            print(f"[경고] {key}({src}) 수집 실패: {msg}")
            fb, label = _fallback(it, yahoo_closes)
            if fb is not None:
                series[key] = fb
                MACRO_NOTES[key] = f"{label}로 대체 (원인: {msg})"
                print(f"[안내] {key}: {label}로 대체 ({len(fb)}개)")
            else:
                MACRO_NOTES[key] = f"{msg} · {label}"
                print(f"[경고] {key}: {label}")
        if src == "yahoo" and key not in series:
            MACRO_NOTES[key] = f"Yahoo {it['symbol']} 시세 없음"

    for it in items:  # 파생지표는 마지막에
        if it["source"] != "derived":
            continue
        a, b = series.get(it["a"]), series.get(it["b"])
        if a is None or b is None:
            print(f"[경고] {it['key']} 계산 불가 (재료 지표 없음)")
            MACRO_NOTES[it["key"]] = f"재료 지표({it['a']}, {it['b']}) 없음"
            continue
        j = pd.concat([a, b], axis=1, join="inner").dropna()
        series[it["key"]] = j.iloc[:, 0] / j.iloc[:, 1] if it.get("op") == "ratio" else j.iloc[:, 0] - j.iloc[:, 1]
    return series


def demo_series(key, it):
    rng = np.random.default_rng(abs(hash(key)) % 2**32)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=1300)
    base = {"DGS2": 3.9, "T10Y2Y": 0.4, "BAMLH0A0HYM2": 3.3, "DCOILWTICO": 68}.get(it.get("symbol"), None)
    if it["source"] == "cboe_pcr":
        v = 0.6 + np.cumsum(rng.normal(0, 0.02, len(idx))) * 0.3
        return pd.Series(np.clip(v, 0.35, 1.1), idx)
    if it["source"] == "breadth":
        v = 55 + np.cumsum(rng.normal(0, 1.5, len(idx)))
        return pd.Series(np.clip(v, 5, 95), idx)
    base = base or 100
    return pd.Series(base + np.cumsum(rng.normal(0, base * 0.006, len(idx))), idx)
