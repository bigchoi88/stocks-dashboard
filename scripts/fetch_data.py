# -*- coding: utf-8 -*-
"""
종목 대시보드 (다종목 탭) - 데이터 수집·계산

사용:
  python scripts/fetch_data.py                 # config.json 의 stocks 전체
  python scripts/fetch_data.py --only IREN     # 일부 종목만
  python scripts/fetch_data.py --demo          # 네트워크 없이 합성 데이터로 화면 확인

결과: public/stocks.json (탭 목록) + public/data/{티커}.json (종목별)
공통 데이터(경제지표·S&P500 시장폭·FINRA 일별 파일·Chronos 모델)는 한 번만 받아 모든 종목에 사용

괴리율 정의 (1일 종가 기준)
  일간 괴리(%p)  = ETF 일간수익률 - 배율 × 기초자산 일간수익률
  기간 누적 괴리 = ETF 누적수익률 - 배율 × 기초자산 누적수익률
                 = [복리효과]  (일간리밸런싱 이론치 - 배율×기초 누적)
                 + [추적비용]  (ETF 실제 - 일간리밸런싱 이론치)
"""

import argparse
import json
import math
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from forecast import demo_ohlc, run_forecast
from news import collect_news
from options_data import build as build_options, demo_chains, fetch_options
from short_data import collect_short, short_volume
from summary import build_events, build_status
from sources import MACRO_NOTES, collect_macro, fallback_symbols

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config.json"
OUT_DIR = ROOT / "public" / "data"
INDEX = ROOT / "public" / "stocks.json"
KST = timezone(timedelta(hours=9))



# ---------------------------------------------------------------- 입력
def parse_lev(items):
    lev = []
    for item in items or []:
        if ":" in str(item):
            t, m = str(item).split(":", 1)
            lev.append((t.strip().upper(), float(m)))
        else:
            lev.append((str(item).strip().upper(), None))
    return lev


def load_config():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
    if "stocks" not in cfg and cfg.get("underlying"):  # 단일 종목 형식 호환
        cfg["stocks"] = [{"underlying": cfg["underlying"], "leveraged": cfg.get("leveraged", []),
                          "news_keywords": cfg.get("news_keywords", []), "peers": []}]
    if not cfg.get("stocks"):
        sys.exit("config.json 의 stocks 에 종목을 1개 이상 입력하세요.")
    cfg.setdefault("window", 30)
    cfg.setdefault("macro", [])
    cfg.setdefault("forecast", {"enabled": True, "chronos": True})
    cfg.setdefault("options", {"enabled": True, "expiries": 6, "strike_band": 0.3})
    for st in cfg["stocks"]:
        st["underlying"] = st["underlying"].strip().upper()
        st["leveraged"] = parse_lev(st.get("leveraged"))
        st.setdefault("news_keywords", [])
        st.setdefault("peers", [])
        st.setdefault("label", st["underlying"])
    return cfg


# ---------------------------------------------------------------- 데이터
def download_closes(tickers):
    import yfinance as yf
    data = yf.download(list(tickers), period="5y", auto_adjust=True,
                       progress=False, threads=True)
    close = data["Close"]
    if isinstance(close, pd.Series):
        close = close.to_frame(name=tickers[0])
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()
    return close


def download_ohlc(ticker):
    import yfinance as yf
    d = yf.download([ticker], period="5y", auto_adjust=True, progress=False)
    if isinstance(d.columns, pd.MultiIndex):
        d = d.xs(ticker, axis=1, level=-1)
    d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
    return d[["Open", "High", "Low", "Close"]].dropna()


def fetch_info(ticker):
    try:
        import yfinance as yf
        return yf.Ticker(ticker).info or {}
    except Exception as e:  # noqa: BLE001
        print(f"[경고] {ticker} 정보 조회 실패: {e}")
        return {}


def demo_closes(cfg, macro_items):
    """네트워크 없이 화면을 확인하기 위한 합성 데이터 (종목별 demo_days 로 짧은 상장 이력 흉내)"""
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=1300)
    out = {}
    fake_lev = [2, 2, -2, 3, 1.5]
    for k, st in enumerate(cfg["stocks"]):
        rng = np.random.default_rng(7 + k)
        r_u = rng.normal(0.0012, 0.03 + 0.01 * k, len(idx))
        u = (120 / (k + 1)) * np.cumprod(1 + r_u)
        days = int(st.get("demo_days", 1300))
        mask = np.arange(len(idx)) < len(idx) - days
        out[st["underlying"]] = np.where(mask, np.nan, u)
        for i, (t, m) in enumerate(st["leveraged"]):
            L = m if m is not None else fake_lev[i % len(fake_lev)]
            r_e = L * r_u + rng.normal(-0.00004 * abs(L), 0.0015 * (i + 1), len(idx))
            out[t] = np.where(mask, np.nan, 30 * np.cumprod(1 + r_e))
    rng = np.random.default_rng(99)
    for it in macro_items:
        if it["source"] != "yahoo" or it["symbol"] in out:
            continue
        t = it["symbol"]
        base = {"^VIX": 16, "^VIX3M": 19, "^TNX": 4.2, "^TYX": 4.6, "^MOVE": 85, "JPY=X": 152,
                "CL=F": 70, "GC=F": 2600, "BTC-USD": 95000, "ETH-USD": 3500, "^GSPC": 6000,
                "^NDX": 21000, "NQ=F": 21050, "^SOX": 5200, "069500.KS": 38000, "DX-Y.NYB": 104}.get(t, 100)
        out[t] = base * np.exp(np.cumsum(rng.normal(0, 0.008, len(idx))))
    return pd.DataFrame(out, index=idx)


# ---------------------------------------------------------------- 계산
def nice_multiple(beta):
    cands = [-3, -2, -1.5, -1, 1.5, 2, 3]
    return min(cands, key=lambda c: abs(c - beta))


def r(x, n=4):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)


def pct(x, n=3):
    return r(None if x is None else x * 100, n)


def analyze_pair(u, e, L_input, window):
    pair = pd.concat([u.rename("u"), e.rename("e")], axis=1).dropna()
    rets = pair.pct_change().dropna()
    if len(rets) < window + 5:
        return None

    est = rets.tail(60)
    beta = np.polyfit(est["u"], est["e"], 1)[0]
    corr = est["u"].corr(est["e"])
    L = L_input if L_input is not None else nice_multiple(beta)

    w = rets.tail(window).copy()
    w["target"] = L * w["u"]
    w["diff"] = w["e"] - w["target"]

    cum_u = (1 + w["u"]).prod() - 1
    cum_e = (1 + w["e"]).prod() - 1
    cum_ideal = (1 + L * w["u"]).prod() - 1
    cum_lu = L * cum_u
    sigma_ann = rets["u"].tail(60).std() * math.sqrt(252)

    summary = {
        "leverage": L,
        "leverage_source": "입력" if L_input is not None else "추정",
        "beta": r(beta, 3),
        "r2": r(corr ** 2, 3),
        "mean_diff_pp": pct(w["diff"].mean()),
        "te_pp": pct(w["diff"].std()),
        "max_abs_diff_pp": pct(w["diff"].abs().max()),
        "cum_etf_pct": pct(cum_e, 2),
        "cum_lu_pct": pct(cum_lu, 2),
        "cum_ideal_pct": pct(cum_ideal, 2),
        "gap_total_pp": pct(cum_e - cum_lu, 2),
        "gap_compounding_pp": pct(cum_ideal - cum_lu, 2),
        "gap_tracking_pp": pct(cum_e - cum_ideal, 2),
        "vol_drag_annual_pct": pct(-(L * L - L) / 2 * sigma_ann ** 2, 2),
        "warning": (None if corr ** 2 >= 0.6 else
                    "기초자산과의 설명력(R²)이 낮습니다. 상장 시장의 종가 시각이 달라(예: 해외 상장 상품) "
                    "일간 비교가 왜곡될 수 있습니다."),
    }
    daily = {d.strftime("%Y-%m-%d"): {
        "close": r(pair.loc[d, "e"], 4),
        "ret": pct(row["e"]), "target": pct(row["target"]), "diff": pct(row["diff"]),
    } for d, row in w.iterrows()}
    cum_path = {
        "dates": [d.strftime("%Y-%m-%d") for d in w.index],
        "etf": [pct(v, 2) for v in ((1 + w["e"]).cumprod() - 1)],
        "ideal": [pct(v, 2) for v in ((1 + L * w["u"]).cumprod() - 1)],
    }
    return summary, daily, cum_path


def rsi(series, n=14):
    d = series.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def outlook(u, info, lev_list):
    u = u.dropna()
    last = u.iloc[-1]
    ma = {k: u.rolling(k).mean() for k in (20, 50, 200)}
    rsi14 = rsi(u).iloc[-1]
    vol20 = u.pct_change().tail(20).std() * math.sqrt(252)
    hi52, lo52 = u.tail(252).max(), u.tail(252).min()
    pos52 = (last - lo52) / (hi52 - lo52) if hi52 > lo52 else None

    signals = []
    m20, m50, m200 = (ma[k].iloc[-1] for k in (20, 50, 200))
    if last > m20 > m50:
        signals.append(("up", "단기 추세 상승: 종가 > 20일선 > 50일선"))
    elif last < m20 < m50:
        signals.append(("down", "단기 추세 하락: 종가 < 20일선 < 50일선"))
    else:
        signals.append(("flat", "단기 추세 혼조: 이동평균선 배열이 엇갈림"))
    if not math.isnan(m200):
        signals.append(("up" if last > m200 else "down",
                        f"장기 추세: 종가가 200일선 {'위' if last > m200 else '아래'}"
                        f" ({(last / m200 - 1) * 100:+.1f}%)"))
    if rsi14 >= 70:
        signals.append(("down", f"RSI {rsi14:.0f}: 과매수 구간"))
    elif rsi14 <= 30:
        signals.append(("up", f"RSI {rsi14:.0f}: 과매도 구간"))
    else:
        signals.append(("flat", f"RSI {rsi14:.0f}: 중립 구간"))

    tgt = info.get("targetMeanPrice")
    analyst = {
        "target_mean": r(tgt, 2), "target_high": r(info.get("targetHighPrice"), 2),
        "target_low": r(info.get("targetLowPrice"), 2),
        "n": info.get("numberOfAnalystOpinions"),
        "recommendation": info.get("recommendationKey"),
        "upside_pct": pct(tgt / last - 1, 1) if tgt else None,
    }
    if tgt:
        signals.append(("up" if tgt > last else "down",
                        f"애널리스트 평균 목표가 {tgt:,.2f} (현재가 대비 {analyst['upside_pct']:+.1f}%, "
                        f"{analyst['n'] or '-'}명, 의견: {analyst['recommendation'] or '-'})"))

    hist = u.tail(130)
    earn = None
    for k in ("earningsTimestampStart", "earningsTimestamp"):
        ts = info.get(k)
        if ts:
            try:
                d = datetime.fromtimestamp(int(ts), tz=KST).date()
                if d >= datetime.now(KST).date() - timedelta(days=1):
                    earn = d.isoformat()
                    break
            except (TypeError, ValueError, OSError):
                pass
    return {
        "earnings_date": earn,
        "listed_days": int(len(u)),
        "price": r(last, 2), "ma20": r(m20, 2), "ma50": r(m50, 2), "ma200": r(m200, 2),
        "rsi14": r(rsi14, 1), "vol20_ann_pct": pct(vol20, 1),
        "high52": r(hi52, 2), "low52": r(lo52, 2), "pos52_pct": pct(pos52, 0) if pos52 is not None else None,
        "ret_1m_pct": pct(u.iloc[-1] / u.iloc[-22] - 1, 1) if len(u) > 22 else None,
        "ret_3m_pct": pct(u.iloc[-1] / u.iloc[-64] - 1, 1) if len(u) > 64 else None,
        "analyst": analyst,
        "signals": [{"tone": t, "text": s} for t, s in signals],
        "history": {
            "dates": [d.strftime("%Y-%m-%d") for d in hist.index],
            "close": [r(v, 2) for v in hist],
            "ma20": [r(v, 2) for v in ma[20].reindex(hist.index)],
            "ma50": [r(v, 2) for v in ma[50].reindex(hist.index)],
        },
    }


def macro_block(series, u, items):
    out = []
    ur = u.pct_change()
    for it in items:
        s = series.get(it["key"])
        if s is None or len(s.dropna()) < 10:
            continue
        s = s.dropna()
        level = it.get("kind") == "level"
        chg = s.diff() if level else s.pct_change()
        tail = s.tail(90)
        both = pd.concat([ur, chg], axis=1, join="inner").dropna().tail(60)
        out.append({
            "key": it["key"], "name": it["name"], "group": it.get("group", "기타"),
            "source": it["source"], "symbol": it.get("symbol", ""), "kind": it.get("kind", "price"),
            "dates": [d.strftime("%Y-%m-%d") for d in tail.index],
            "values": [r(v, 4) for v in tail],
            "last": r(s.iloc[-1], 4), "last_date": s.index[-1].strftime("%Y-%m-%d"),
            "chg_1d": r(s.iloc[-1] - s.iloc[-2], 4) if len(s) > 1 else None,
            "chg_1d_pct": pct(s.iloc[-1] / s.iloc[-2] - 1, 2) if len(s) > 1 and s.iloc[-2] else None,
            "corr60": r(both.iloc[:, 0].corr(both.iloc[:, 1]), 2) if len(both) > 20 else None,
        })
    return out


def etf_profile(info, close, demo=False):
    """레버리지 ETF 비교용: 보수, 순자산, 평균 거래량, NAV 대비 괴리, 상장일"""
    if demo:
        rng = np.random.default_rng(int(float(close.iloc[-1]) * 1000) % 2**32)
        return {"expense_pct": round(float(rng.choice([0.75, 0.95, 1.05, 1.29])), 2),
                "aum": float(rng.uniform(1e7, 5e8)), "avg_volume": float(rng.uniform(2e5, 5e6)),
                "nav": None, "premium_pct": r(float(rng.normal(0, 0.3)), 2),
                "inception": "2025-0" + str(int(rng.integers(1, 9))) + "-15"}
    exp = info.get("netExpenseRatio") or info.get("annualReportExpenseRatio")
    if exp is not None and exp < 0.05:  # 소수(0.0095) → % 단위
        exp = exp * 100
    nav = info.get("navPrice")
    px = float(close.iloc[-1]) if len(close) else None
    inc = info.get("fundInceptionDate")
    return {
        "expense_pct": r(exp, 2),
        "aum": info.get("totalAssets") or info.get("netAssets"),
        "avg_volume": info.get("averageVolume") or info.get("averageDailyVolume10Day"),
        "nav": r(nav, 4),
        "premium_pct": r((px / nav - 1) * 100, 2) if nav and px else None,
        "inception": datetime.fromtimestamp(int(inc), tz=KST).date().isoformat() if inc else None,
    }


def forecast_block(cfg, U, closes, macro_series, etfs, demo):
    log_path = ROOT / "data" / f"forecast_log_{U}.csv"
    fc = cfg["forecast"]
    if not fc.get("enabled", True):
        return None
    try:
        o = demo_ohlc(closes[U]) if demo else download_ohlc(U)
        etf_closes = {e["ticker"]: closes[e["ticker"]] for e in etfs if e["ticker"] in closes}
        return run_forecast(o, macro_series, etfs, etf_closes, demo=demo,
                            use_chronos=fc.get("chronos", True), log_path=log_path)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"[경고] 예측 실패: {e}")
        return None


def options_block(cfg, ticker, spot, demo):
    oc = cfg["options"]
    if not oc.get("enabled", True):
        return None
    band = float(oc.get("strike_band", 0.3))
    n = int(oc.get("expiries", 6))
    try:
        if demo:
            return build_options(ticker, spot, demo_chains(spot, n), band)
        res = fetch_options(ticker, spot, n, band)
        if res is None:
            print(f"[안내] {ticker} 옵션 데이터 없음 (미국 상장 종목만 제공)")
        return res
    except Exception as e:  # noqa: BLE001
        print(f"[경고] 옵션 조회 실패: {e}")
        return None


# ---------------------------------------------------------------- 실행
def process_stock(st, cfg, closes, macro_all, infos, sv_all, demo):
    U, lev, window = st["underlying"], st["leveraged"], int(cfg["window"])
    if U not in closes or closes[U].dropna().empty:
        print(f"[경고] {U} 시세를 가져오지 못해 건너뜁니다.")
        return None
    u = closes[U].dropna()

    etfs, daily_by, cum_by, used_lev = [], {}, {}, []
    for t, L in lev:
        if t not in closes or closes[t].dropna().empty:
            print(f"[경고] {U}: {t} 데이터 없음 - 제외")
            continue
        res = analyze_pair(u, closes[t].dropna(), L, window)
        if res is None:
            print(f"[경고] {U}: {t} 거래 기간이 짧아 제외")
            continue
        summary, daily, cum = res
        info = infos.get(t, {})
        etfs.append({"ticker": t, "name": info.get("shortName") or t, **summary,
                     "profile": etf_profile(info, closes[t].dropna(), demo)})
        daily_by[t], cum_by[t] = daily, cum
        used_lev.append((t, summary["leverage"]))

    ur = u.pct_change()
    dates = sorted({d for dd in daily_by.values() for d in dd})[-window:]
    rows = [{"date": d, "u_close": r(u.get(pd.Timestamp(d)), 4), "u_ret": pct(ur.get(pd.Timestamp(d))),
             "etfs": {t: daily_by[t].get(d) for t in daily_by}} for d in dates]
    u_cum = (1 + ur.loc[pd.to_datetime(dates)]).cumprod() - 1 if dates else pd.Series(dtype=float)

    macro_items = cfg["macro"] + st["peers"]
    uinfo = infos.get(U, {})
    data = {
        "generated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "demo": bool(demo),
        "window": window,
        "underlying": {"ticker": U, "name": uinfo.get("shortName") or st.get("label") or U,
                       "currency": uinfo.get("currency") or ""},
        "etfs": etfs,
        "daily": rows,
        "cumulative": {"dates": dates, "underlying": [pct(v, 2) for v in u_cum], "etfs": cum_by},
        "outlook": outlook(u, uinfo, used_lev),
        "macro": macro_block(macro_all, u, macro_items),
        "forecast": forecast_block(cfg, U, closes, macro_all, etfs, demo),
        "options": options_block(cfg, U, float(u.iloc[-1]), demo),
        "news": collect_news(st["news_keywords"], demo=demo),
        "short": collect_short([U] + [e["ticker"] for e in etfs], infos, demo=demo, sv=sv_all),
        "mode": "leverage" if etfs else "single",
        "macro_notes": {k: v for k, v in MACRO_NOTES.items() if k in {it["key"] for it in macro_items}},
    }
    view = {"leveraged": lev, "macro": macro_items}
    data["status"] = build_status(data, view)
    data["events"] = build_events(data)
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="일부 종목만 실행 (예: --only IREN QNT)")
    ap.add_argument("--demo", action="store_true", help="합성 데이터로 실행")
    args = ap.parse_args()

    cfg = load_config()
    stocks = cfg["stocks"]
    if args.only:
        want = {x.upper() for x in args.only}
        stocks = [s for s in stocks if s["underlying"] in want]

    # 공통 지표 목록 (기본 + 모든 종목의 동종 종목, key 중복 제거)
    macro_all_items, seen = [], set()
    for it in cfg["macro"] + [p for s in cfg["stocks"] for p in s["peers"]]:
        if it["key"] not in seen:
            macro_all_items.append(it)
            seen.add(it["key"])

    tickers = []
    for s in cfg["stocks"]:
        tickers += [s["underlying"]] + [t for t, _ in s["leveraged"]]
    tickers += [it["symbol"] for it in macro_all_items if it["source"] == "yahoo"]
    tickers += fallback_symbols(macro_all_items)
    tickers = list(dict.fromkeys(tickers))

    closes = demo_closes(cfg, macro_all_items) if args.demo else download_closes(tickers)
    macro_all = collect_macro(macro_all_items, closes, demo=args.demo)

    sec = [x for s in stocks for x in [s["underlying"]] + [t for t, _ in s["leveraged"]]]
    infos = {} if args.demo else {t: fetch_info(t) for t in sec}
    sv_all = None
    if not args.demo:
        try:
            sv_all = short_volume(sec)
        except Exception as e:  # noqa: BLE001
            print(f"[경고] FINRA 일별 공매도 수집 실패: {e}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    index = json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else {"stocks": []}
    prev = {x["ticker"]: x for x in index.get("stocks", [])}
    for st in stocks:
        print(f"===== {st['underlying']} =====")
        data = process_stock(st, cfg, closes, macro_all, infos, sv_all, args.demo)
        if data is None:
            continue
        U = st["underlying"]
        (OUT_DIR / f"{U}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        h = data["outlook"]["history"]["close"]
        prev[U] = {"ticker": U, "label": st["label"], "name": data["underlying"]["name"], "mode": data["mode"],
                   "close": h[-1], "chg_pct": r((h[-1] / h[-2] - 1) * 100, 2) if len(h) > 1 and h[-2] else None,
                   "events": len(data["events"]), "date": data["outlook"]["history"]["dates"][-1],
                   "warn": sum(1 for x in data["status"] if x["level"] != "ok")}
        print(f"저장: public/data/{U}.json (모드 {data['mode']}, 이벤트 {len(data['events'])}건)")

    order = [s["underlying"] for s in cfg["stocks"]]
    INDEX.write_text(json.dumps({
        "generated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"), "demo": bool(args.demo),
        "stocks": [prev[t] for t in order if t in prev],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"저장: public/stocks.json ({len(order)}종목)")


if __name__ == "__main__":
    main()
