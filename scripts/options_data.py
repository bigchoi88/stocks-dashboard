# -*- coding: utf-8 -*-
"""
옵션 체인: 행사가별 콜·풋 미결제약정(OI), 거래량, 내재변동성(IV)

- 출처: Yahoo Finance (yfinance). 미국 상장 종목만 제공됩니다.
- OI는 OCC가 매일 아침 갱신하는 '전 거래일 기준' 값입니다.
"""

import math

import numpy as np
import pandas as pd


def _clean(v, n=4):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, n)


def max_pain(calls, puts):
    """만기 시 옵션 매수자 전체의 내재가치 합이 최소가 되는 행사가"""
    strikes = np.union1d(calls["strike"].values, puts["strike"].values)
    if len(strikes) == 0:
        return None
    c_k, c_oi = calls["strike"].values, calls["openInterest"].fillna(0).values
    p_k, p_oi = puts["strike"].values, puts["openInterest"].fillna(0).values
    pain = [(np.maximum(s - c_k, 0) * c_oi).sum() + (np.maximum(p_k - s, 0) * p_oi).sum() for s in strikes]
    return float(strikes[int(np.argmin(pain))])


def summarize(expiry, calls, puts, spot, band):
    calls = calls.copy()
    puts = puts.copy()
    for df in (calls, puts):
        df["volume"] = df["volume"].fillna(0)
        df["openInterest"] = df["openInterest"].fillna(0)
        df.loc[df["impliedVolatility"] < 0.01, "impliedVolatility"] = np.nan  # 장 마감 후 깨진 IV 제거

    lo, hi = spot * (1 - band), spot * (1 + band)
    c = calls[(calls.strike >= lo) & (calls.strike <= hi)].set_index("strike")
    p = puts[(puts.strike >= lo) & (puts.strike <= hi)].set_index("strike")
    k = sorted(set(c.index) | set(p.index))
    c, p = c.reindex(k), p.reindex(k)

    atm = min(k, key=lambda x: abs(x - spot)) if k else None
    atm_iv = None
    if atm is not None:
        ivs = [v for v in (c.loc[atm, "impliedVolatility"], p.loc[atm, "impliedVolatility"]) if pd.notna(v)]
        atm_iv = float(np.mean(ivs)) if ivs else None

    c_oi, p_oi = calls["openInterest"].sum(), puts["openInterest"].sum()
    c_v, p_v = calls["volume"].sum(), puts["volume"].sum()
    return {
        "expiry": expiry,
        "strikes": [_clean(x, 2) for x in k],
        "call_oi": [_clean(x, 0) for x in c["openInterest"]],
        "put_oi": [_clean(x, 0) for x in p["openInterest"]],
        "call_vol": [_clean(x, 0) for x in c["volume"]],
        "put_vol": [_clean(x, 0) for x in p["volume"]],
        "call_iv": [_clean(x * 100, 1) if pd.notna(x) else None for x in c["impliedVolatility"]],
        "put_iv": [_clean(x * 100, 1) if pd.notna(x) else None for x in p["impliedVolatility"]],
        "total_call_oi": int(c_oi), "total_put_oi": int(p_oi),
        "total_call_vol": int(c_v), "total_put_vol": int(p_v),
        "pcr_oi": _clean(p_oi / c_oi, 2) if c_oi else None,
        "pcr_vol": _clean(p_v / c_v, 2) if c_v else None,
        "max_pain": _clean(max_pain(calls, puts), 2),
        "atm_strike": _clean(atm, 2),
        "atm_iv": _clean(atm_iv * 100, 1) if atm_iv else None,
    }


def aggregate(chains, spot, band):
    """여러 만기 합산 (IV는 합산 의미가 없어 제외)"""
    calls = pd.concat([c for _, c, _ in chains])
    puts = pd.concat([p for _, _, p in chains])
    cols = ["volume", "openInterest"]
    ca = calls.groupby("strike")[cols].sum().reset_index()
    pa = puts.groupby("strike")[cols].sum().reset_index()
    ca["impliedVolatility"] = np.nan
    pa["impliedVolatility"] = np.nan
    s = summarize("전체", ca, pa, spot, band)
    s["label"] = f"근월 {len(chains)}개 만기 합산"
    return s


def fetch_options(ticker, spot, n_expiry=6, band=0.3):
    import yfinance as yf
    t = yf.Ticker(ticker)
    exps = list(t.options or [])[:n_expiry]
    if not exps:
        return None
    chains = []
    for e in exps:
        try:
            oc = t.option_chain(e)
            chains.append((e, oc.calls, oc.puts))
        except Exception as ex:  # noqa: BLE001
            print(f"[경고] {ticker} {e} 옵션 조회 실패: {ex}")
    return build(ticker, spot, chains, band)


def build(ticker, spot, chains, band):
    if not chains:
        return None
    per = [summarize(e, c, p, spot, band) for e, c, p in chains]
    for s in per:
        s["label"] = s["expiry"]
    return {"ticker": ticker, "spot": _clean(spot, 2), "band_pct": int(band * 100),
            "expiries": [aggregate(chains, spot, band)] + per}


def demo_chains(spot, n=6):
    rng = np.random.default_rng(3)
    today = pd.Timestamp.today().normalize()
    step = 5 if spot > 100 else 1 if spot > 20 else 0.5
    strikes = np.arange(round(spot * 0.6 / step) * step, spot * 1.4, step)
    out = []
    for i in range(n):
        e = (today + pd.Timedelta(days=7 * (i + 1))).strftime("%Y-%m-%d")
        m = np.log(strikes / spot)
        base = 20000 / (1 + i * 0.6)
        c_oi = base * np.exp(-((m - 0.05) / 0.12) ** 2) * rng.uniform(0.5, 1.5, len(strikes))
        p_oi = base * 0.8 * np.exp(-((m + 0.07) / 0.12) ** 2) * rng.uniform(0.5, 1.5, len(strikes))
        iv = 0.45 + 0.6 * m ** 2 - 0.15 * m + 0.02 * i
        mk = lambda oi, iv_: pd.DataFrame({"strike": strikes, "openInterest": oi.round(),
                                           "volume": (oi * rng.uniform(0.05, 0.4, len(strikes))).round(),
                                           "impliedVolatility": iv_})
        out.append((e, mk(c_oi, iv), mk(p_oi, iv + 0.03)))
    return out
