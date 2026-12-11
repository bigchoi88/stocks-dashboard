# -*- coding: utf-8 -*-
"""
다음 거래일(1일) 예측

1) 기술적 분석 (실무 기법): Supertrend(10,3), MACD(12,26,9), ADX(14), 볼린저밴드(20,2), 일목균형표, RSI
2) 다음 날 가격 범위 (80% 구간 = 10%~90% 분위)
   - ATR 밴드       : 종가 ± 1×ATR(14)               (실무)
   - 피벗 포인트    : Classic P, R1/R2, S1/S2          (실무, 지지·저항 참고선)
   - GJR-GARCH(1,1)-t : 조건부 변동성 → t분포 분위     (계량)
   - Chronos-2      : 사전학습 시계열 모델 분위 예측   (파운데이션 모델, 거시 공변량 포함)
3) 방향 확률: LightGBM (기술지표 + 거시지표 특징)
4) 성적표: 최근 60거래일 워크포워드(미래 정보 미사용) 결과 + 매일 예측 로그(data/forecast_log.csv)
5) 레버리지 ETF 환산: 기초자산 범위 × 배율, 1일 변동성 손실
"""

import math
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "data" / "forecast_log.csv"
QL = [0.1, 0.5, 0.9]
BT = 60  # 성적표 기간 (거래일)
_PIPE = None


def _r(x, n=4):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, n)


# ================================================================ 기술지표
def atr(h, l, c, n=14):
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def supertrend(h, l, c, n=10, mult=3.0):
    a = atr(h, l, c, n)
    hl2 = (h + l) / 2
    ub, lb = (hl2 + mult * a).values, (hl2 - mult * a).values
    cl = c.values
    fu, fl = ub.copy(), lb.copy()
    st = np.full(len(c), np.nan)
    d = np.ones(len(c))
    for i in range(1, len(c)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or cl[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or cl[i - 1] < fl[i - 1]) else fl[i - 1]
        if d[i - 1] == 1:
            d[i] = -1 if cl[i] < fl[i] else 1
        else:
            d[i] = 1 if cl[i] > fu[i] else -1
        st[i] = fl[i] if d[i] == 1 else fu[i]
    st[:n] = np.nan
    return pd.Series(st, c.index), pd.Series(d, c.index)


def macd(c, f=12, s=26, sig=9):
    m = c.ewm(span=f, adjust=False).mean() - c.ewm(span=s, adjust=False).mean()
    sg = m.ewm(span=sig, adjust=False).mean()
    return m, sg, m - sg


def adx(h, l, c, n=14):
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), h.index)
    ndm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), h.index)
    a = atr(h, l, c, n)
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / a
    ndi = 100 * ndm.ewm(alpha=1 / n, adjust=False).mean() / a
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean(), pdi, ndi


def rsi(c, n=14):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def bollinger(c, n=20, k=2):
    m, s = c.rolling(n).mean(), c.rolling(n).std()
    return (c - (m - k * s)) / (2 * k * s), (4 * k * s) / m * 100 / 2  # %b, 밴드폭(%)


def ichimoku(h, l, c):
    tenkan = (h.rolling(9).max() + l.rolling(9).min()) / 2
    kijun = (h.rolling(26).max() + l.rolling(26).min()) / 2
    span_a = ((tenkan + kijun) / 2).shift(26)
    span_b = ((h.rolling(52).max() + l.rolling(52).min()) / 2).shift(26)
    top, bot = np.maximum(span_a, span_b), np.minimum(span_a, span_b)
    pos = pd.Series(np.where(c > top, 1, np.where(c < bot, -1, 0)), c.index).where(top.notna())
    return tenkan, kijun, span_a, span_b, pos


def technicals(o):
    h, l, c = o["High"], o["Low"], o["Close"]
    st, sd = supertrend(h, l, c)
    m, sg, hist = macd(c)
    ax, pdi, ndi = adx(h, l, c)
    pb, bw = bollinger(c)
    tk, kj, sa, sb, ich = ichimoku(h, l, c)
    r = rsi(c)
    flips = sd.ne(sd.shift()).cumsum()
    since = int((flips == flips.iloc[-1]).sum())

    def tone(x):
        return "up" if x > 0 else "down" if x < 0 else "flat"

    rows = [
        {"name": "Supertrend (10, 3)", "value": f"{st.iloc[-1]:,.2f}",
         "signal": f"{'상승' if sd.iloc[-1] > 0 else '하락'} 추세 · {since}일째",
         "tone": tone(sd.iloc[-1]), "desc": "ATR 기반 추세선. 종가가 선 위면 상승, 아래면 하락 추세"},
        {"name": "MACD (12, 26, 9)", "value": f"{hist.iloc[-1]:+.3f}",
         "signal": ("시그널 상향 돌파" if hist.iloc[-1] > 0 >= hist.iloc[-2] else
                    "시그널 하향 돌파" if hist.iloc[-1] < 0 <= hist.iloc[-2] else
                    "시그널 위 (강세)" if hist.iloc[-1] > 0 else "시그널 아래 (약세)"),
         "tone": tone(hist.iloc[-1]), "desc": "MACD − 시그널 (히스토그램)"},
        {"name": "ADX (14)", "value": f"{ax.iloc[-1]:.1f}",
         "signal": f"{'추세 강함' if ax.iloc[-1] >= 25 else '추세 약함'} · {'+DI 우위' if pdi.iloc[-1] > ndi.iloc[-1] else '−DI 우위'}",
         "tone": tone(pdi.iloc[-1] - ndi.iloc[-1]) if ax.iloc[-1] >= 25 else "flat",
         "desc": "25 이상이면 추세장, 방향은 +DI/−DI로 판단"},
        {"name": "볼린저밴드 (20, 2)", "value": f"%b {pb.iloc[-1]:.2f}",
         "signal": ("상단 돌파" if pb.iloc[-1] > 1 else "하단 이탈" if pb.iloc[-1] < 0 else
                    "상단 근접" if pb.iloc[-1] > 0.8 else "하단 근접" if pb.iloc[-1] < 0.2 else "밴드 중간"),
         "tone": "flat", "desc": f"%b: 0=하단, 1=상단 · 밴드폭 {bw.iloc[-1]:.1f}%"},
        {"name": "일목균형표", "value": f"전환 {tk.iloc[-1]:,.2f} / 기준 {kj.iloc[-1]:,.2f}",
         "signal": {1: "구름대 위", -1: "구름대 아래", 0: "구름대 안"}.get(int(ich.iloc[-1]) if pd.notna(ich.iloc[-1]) else 9, "-")
                   + (" · 전환선>기준선" if tk.iloc[-1] > kj.iloc[-1] else " · 전환선<기준선"),
         "tone": tone(ich.iloc[-1]) if pd.notna(ich.iloc[-1]) else "flat", "desc": "구름대(선행스팬 A·B) 대비 종가 위치"},
        {"name": "RSI (14)", "value": f"{r.iloc[-1]:.1f}",
         "signal": "과매수" if r.iloc[-1] >= 70 else "과매도" if r.iloc[-1] <= 30 else "중립",
         "tone": "down" if r.iloc[-1] >= 70 else "up" if r.iloc[-1] <= 30 else "flat", "desc": "70 이상 과매수, 30 이하 과매도"},
    ]
    feats = pd.DataFrame({
        "st_dir": sd, "st_dist": c / st - 1, "macd_h": hist / c * 100, "adx": ax, "di_diff": pdi - ndi,
        "bb_pb": pb, "bb_bw": bw, "ich_pos": ich, "tk_kj": tk / kj - 1, "rsi": r,
        "atr_pct": atr(h, l, c) / c * 100,
    })
    return rows, feats, st, sd, since


def pivots(o):
    h, l, c = o["High"].iloc[-1], o["Low"].iloc[-1], o["Close"].iloc[-1]
    p = (h + l + c) / 3
    return {"P": _r(p, 2), "R1": _r(2 * p - l, 2), "R2": _r(p + (h - l), 2),
            "S1": _r(2 * p - h, 2), "S2": _r(p - (h - l), 2)}


# ================================================================ 범위 예측
def garch_quantiles(ret_pct, n_bt):
    """ret_pct: 100×로그수익률. 반환: (오늘 기준 내일 분위[%], 백테스트 DataFrame[lo, mid, hi, sigma] index=예측 기준일)"""
    from arch import arch_model
    y = ret_pct.dropna().tail(1500)
    split = y.index[-n_bt - 1]
    am = arch_model(y, mean="Constant", vol="GARCH", p=1, o=1, q=1, dist="t")
    res_bt = am.fit(last_obs=split, disp="off")
    fc = res_bt.forecast(horizon=1, start=split, reindex=False)
    sig = np.sqrt(fc.variance["h.1"])
    z = am.distribution.ppf(QL, res_bt.params[["nu"]].values)
    mu = res_bt.params["mu"]
    bt = pd.DataFrame({"lo": mu + sig * z[0], "mid": mu + sig * z[1], "hi": mu + sig * z[2], "sigma": sig})

    res = am.fit(disp="off")
    f1 = res.forecast(horizon=1, reindex=False)
    s1 = float(np.sqrt(f1.variance.values[-1, 0]))
    z1 = am.distribution.ppf(QL, res.params[["nu"]].values)
    now = [float(res.params["mu"] + s1 * zz) for zz in z1]
    return now, s1, bt


def chronos_quantiles(ret_pct, covs, n_bt, model_id="amazon/chronos-2", ctx=512):
    """반환: (내일 분위[%], 백테스트 DataFrame[lo, mid, hi] index=예측 기준일)"""
    global _PIPE
    if _PIPE is None:  # 여러 종목에서 한 번만 로드
        from chronos import Chronos2Pipeline
        _PIPE = Chronos2Pipeline.from_pretrained(model_id)
    pipe = _PIPE
    df = pd.concat([ret_pct.rename("y"), covs], axis=1).dropna(subset=["y"]).ffill().fillna(0)
    ends = list(range(len(df) - n_bt - 1, len(df)))  # 마지막 = 오늘
    inputs = []
    for e in ends:
        w = df.iloc[max(0, e - ctx + 1): e + 1]
        inputs.append({"target": w["y"].values.astype("float32"),
                       "past_covariates": {k: w[k].values.astype("float32") for k in covs.columns}})
    qs, _ = pipe.predict_quantiles(inputs, prediction_length=1, quantile_levels=QL)
    arr = np.sort(np.array([q[0, 0, :].float().numpy() for q in qs]), axis=1)
    idx = df.index[ends]
    bt = pd.DataFrame(arr[:-1], index=idx[:-1], columns=["lo", "mid", "hi"])
    return arr[-1].tolist(), bt


# ================================================================ 방향 확률
def direction_model(feat, y_up, n_bt, retrain=20):
    import lightgbm as lgb
    params = dict(n_estimators=300, learning_rate=0.02, num_leaves=7, min_child_samples=30,
                  subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, random_state=42, verbose=-1)
    X = feat.copy()
    lab = y_up.reindex(X.index)
    known = lab.notna()
    Xk, yk = X[known], lab[known].astype(int)
    start = len(Xk) - n_bt
    probs = pd.Series(np.nan, index=Xk.index[start:])
    model = None
    for i in range(start, len(Xk)):
        if model is None or (i - start) % retrain == 0:
            model = lgb.LGBMClassifier(**params).fit(Xk.iloc[:i], yk.iloc[:i])
        probs.iloc[i - start] = model.predict_proba(Xk.iloc[[i]])[0, 1]
    final = lgb.LGBMClassifier(**params).fit(Xk, yk)
    p_now = float(final.predict_proba(X.iloc[[-1]])[0, 1])
    imp = pd.Series(final.booster_.feature_importance("gain"), index=X.columns).sort_values(ascending=False)
    imp = (imp / imp.sum() * 100).head(8)
    actual = yk.iloc[start:]
    hit = float(((probs > 0.5).astype(int) == actual).mean())
    base = float(actual.mean())
    brier = float(((probs - actual) ** 2).mean())
    brier_base = float(((yk.iloc[:start].mean() - actual) ** 2).mean())
    return p_now, probs, {
        "hit": _r(hit * 100, 1), "base_up": _r(base * 100, 1),
        "naive_hit": _r(max(base, 1 - base) * 100, 1),
        "brier": _r(brier, 4), "brier_base": _r(brier_base, 4), "n": int(len(actual)),
    }, [{"f": FEAT_KO.get(k, k), "v": _r(v, 1)} for k, v in imp.items()]


FEAT_KO = {
    "ret_1": "1일 수익률", "ret_5": "5일 수익률", "ret_20": "20일 수익률", "rv_20": "20일 변동성",
    "st_dir": "Supertrend 방향", "st_dist": "Supertrend 거리", "macd_h": "MACD 히스토그램", "adx": "ADX",
    "di_diff": "+DI−−DI", "bb_pb": "볼린저 %b", "bb_bw": "볼린저 밴드폭", "ich_pos": "일목 구름대 위치",
    "tk_kj": "전환/기준선", "rsi": "RSI", "atr_pct": "ATR(%)", "ma20": "20일선 괴리", "ma50": "50일선 괴리",
    "ma200": "200일선 괴리", "vix": "VIX", "vix_chg": "VIX 변화", "vixts": "VIX/VIX3M", "sox_1": "SOX 1일",
    "sox_5": "SOX 5일", "tnx_chg": "10년물 변화", "dxy_1": "달러인덱스 1일", "hy_chg5": "하이일드 5일 변화",
    "s5fi": "S&P 50일선 상회비율", "dow": "요일",
}


def build_features(o, tech_feats, macro):
    c = o["Close"]
    lr = np.log(c).diff()
    f = pd.DataFrame(index=c.index)
    f["ret_1"], f["ret_5"], f["ret_20"] = lr * 100, lr.rolling(5).sum() * 100, lr.rolling(20).sum() * 100
    f["rv_20"] = lr.rolling(20).std() * np.sqrt(252) * 100
    for n in (20, 50, 200):
        f[f"ma{n}"] = (c / c.rolling(n).mean() - 1) * 100
    f = f.join(tech_feats)

    def m(key):
        s = macro.get(key)
        return s.reindex(c.index).ffill() if s is not None else pd.Series(np.nan, c.index)

    f["vix"], f["vix_chg"] = m("VIX"), m("VIX").diff()
    f["vixts"] = m("VIXTS")
    sox = m("SOX")
    f["sox_1"], f["sox_5"] = sox.pct_change() * 100, sox.pct_change(5) * 100
    f["tnx_chg"] = m("US10Y").diff()
    f["dxy_1"] = m("DXY").pct_change() * 100
    f["hy_chg5"] = m("HYOAS").diff(5)
    f["s5fi"] = m("S5FI")
    f["dow"] = c.index.dayofweek
    return f.replace([np.inf, -np.inf], np.nan)


# ================================================================ 성적표
def score_ranges(bt, real_ret):
    """bt: lo/mid/hi(%) index=기준일, real_ret: 다음날 실제 로그수익률(%) index=기준일"""
    j = bt.join(real_ret.rename("y"), how="inner").dropna()
    if j.empty:
        return None
    cover = ((j.y >= j.lo) & (j.y <= j.hi)).mean() * 100
    return {"coverage": _r(cover, 1), "width": _r((j.hi - j.lo).mean(), 2),
            "mae": _r((j.y - j.mid).abs().mean(), 3), "mae_rw": _r(j.y.abs().mean(), 3),
            "dir_hit": None if (j.mid == 0).all() else _r(((np.sign(j.mid) == np.sign(j.y)) & (j.mid != 0)).mean() * 100, 1),
            "n": int(len(j))}


def update_log(row, closes, path=LOG):
    cols = ["base_date", "base_close", "atr_lo", "atr_hi", "garch_lo", "garch_mid", "garch_hi",
            "chronos_lo", "chronos_mid", "chronos_hi", "p_up"]
    log = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=cols)
    log = log[log["base_date"] != row["base_date"]]
    log = pd.concat([log, pd.DataFrame([row])], ignore_index=True).sort_values("base_date").tail(400)
    path.parent.mkdir(parents=True, exist_ok=True)
    log.to_csv(path, index=False)

    out = []
    c = closes.copy()
    c.index = c.index.strftime("%Y-%m-%d")
    dates = list(c.index)
    for _, r in log.tail(15).iloc[::-1].iterrows():
        nxt = None
        if r["base_date"] in dates:
            k = dates.index(r["base_date"])
            if k + 1 < len(dates):
                nxt = (dates[k + 1], float(c.iloc[k + 1]))

        def inside(lo, hi):
            return None if nxt is None or pd.isna(lo) or pd.isna(hi) else bool(lo <= nxt[1] <= hi)
        out.append({
            "base_date": r["base_date"], "base_close": _r(r["base_close"], 2),
            "target_date": nxt[0] if nxt else None, "actual": _r(nxt[1], 2) if nxt else None,
            "atr": [_r(r["atr_lo"], 2), _r(r["atr_hi"], 2), inside(r["atr_lo"], r["atr_hi"])],
            "garch": [_r(r["garch_lo"], 2), _r(r["garch_hi"], 2), inside(r["garch_lo"], r["garch_hi"])],
            "chronos": [_r(r.get("chronos_lo"), 2), _r(r.get("chronos_hi"), 2), inside(r.get("chronos_lo"), r.get("chronos_hi"))],
            "p_up": _r(r["p_up"] * 100, 1) if pd.notna(r["p_up"]) else None,
            "dir_hit": None if nxt is None or pd.isna(r["p_up"]) else bool((r["p_up"] > 0.5) == (nxt[1] > r["base_close"])),
        })
    return out


# ================================================================ 통합
def run_forecast(o, macro, etfs, etf_closes, demo=False, use_chronos=True, log_path=None):
    o = o.dropna()
    c = o["Close"]
    n = len(c)
    bt_n = int(max(20, min(BT, n - 80)))
    notes = []
    base_date = c.index[-1]
    lr = np.log(c).diff() * 100            # %
    nxt = lr.shift(-1)                       # 기준일 → 다음날 실제 수익률
    rows, tfeat, st, sd, st_since = technicals(o)
    piv = pivots(o)
    a = atr(o["High"], o["Low"], c)
    out = {"base_date": base_date.strftime("%Y-%m-%d"), "base_close": _r(c.iloc[-1], 2),
           "technicals": rows, "pivots": piv, "atr": _r(a.iloc[-1], 2), "ranges": [], "scores": [],
           "st_dir": int(sd.iloc[-1]), "st_since": st_since, "history_days": n, "bt_days": bt_n, "notes": notes}

    def to_px(q):
        return [_r(c.iloc[-1] * math.exp(x / 100), 2) for x in q]

    bands = {}
    # --- ATR 밴드 (±1 ATR)
    atr_pct = (a / c * 100)
    atr_bt = pd.DataFrame({"lo": -atr_pct, "mid": 0.0, "hi": atr_pct}).iloc[-bt_n - 1:-1]
    q_atr = [-atr_pct.iloc[-1], 0.0, atr_pct.iloc[-1]]
    bands["atr"] = atr_bt
    out["ranges"].append({"key": "atr", "name": "ATR 밴드 (±1 ATR)", "kind": "실무",
                          "q": to_px(q_atr), "q_ret": [_r(x, 2) for x in q_atr]})

    # --- GJR-GARCH
    sigma1 = None
    try:
        if n < 200:
            raise RuntimeError(f"상장 이력 {n}거래일 < 200일")
        q_g, sigma1, g_bt = garch_quantiles(lr, bt_n)
        bands["garch"] = g_bt[["lo", "mid", "hi"]]
        out["ranges"].append({"key": "garch", "name": "GJR-GARCH(1,1)-t", "kind": "계량",
                              "q": to_px(q_g), "q_ret": [_r(x, 2) for x in q_g], "sigma": _r(sigma1, 3)})
    except Exception as e:  # noqa: BLE001
        print(f"[경고] GARCH 생략: {e}")
        notes.append(f"GJR-GARCH 생략: {e}")

    # --- Chronos-2
    if use_chronos:
        try:
            covs = pd.DataFrame(index=c.index)
            for key, how in (("VIX", "level"), ("SOX", "ret"), ("US10Y", "diff"), ("DXY", "ret")):
                s = macro.get(key)
                if s is None:
                    continue
                s = s.reindex(c.index).ffill()
                covs[key] = s if how == "level" else (s.diff() if how == "diff" else np.log(s).diff() * 100)
            if n < 60:
                raise RuntimeError(f"상장 이력 {n}거래일 < 60일")
            if demo:
                q_c, c_bt = demo_chronos(lr, bt_n)
            else:
                q_c, c_bt = chronos_quantiles(lr, covs, bt_n)
            bands["chronos"] = c_bt
            out["ranges"].append({"key": "chronos", "name": "Chronos-2" + (" (데모: 모의값)" if demo else ""),
                                  "kind": "파운데이션 모델", "q": to_px(q_c), "q_ret": [_r(x, 2) for x in q_c]})
        except Exception as e:  # noqa: BLE001
            print(f"[경고] Chronos-2 생략: {e}")
            notes.append(f"Chronos-2 생략: {e}")

    # --- 앙상블 (계량+모델 평균, 없으면 ATR)
    model_r = [r for r in out["ranges"] if r["key"] in ("garch", "chronos")] or out["ranges"]
    ens = np.mean([r["q_ret"] for r in model_r], axis=0)
    out["ensemble"] = {"q_ret": [_r(x, 2) for x in ens], "q": to_px(ens),
                       "from": [r["name"] for r in model_r]}

    # --- 방향 확률
    feat = build_features(o, tfeat, macro)
    p_up = None
    try:
        warm = 220 if n >= 520 else 60
        if n - warm < bt_n + 150:
            raise RuntimeError(f"학습 표본 부족 (상장 이력 {n}거래일)")
        p_up, probs, dmet, imp = direction_model(feat.iloc[warm:], (nxt > 0).where(nxt.notna()), bt_n)
        out["direction"] = {"p_up": _r(p_up * 100, 1), "metrics": dmet, "importance": imp,
                            "model": "LightGBM (기술지표 + 거시지표 %d개 특징)" % feat.shape[1]}
    except Exception as e:  # noqa: BLE001
        print(f"[경고] 방향 모델 생략: {e}")
        notes.append(f"방향 확률(LightGBM) 생략: {e}")

    # --- 성적표
    names = {"atr": "ATR 밴드", "garch": "GJR-GARCH", "chronos": "Chronos-2"}
    for k, bt in bands.items():
        s = score_ranges(bt, nxt)
        if s:
            out["scores"].append({"key": k, "name": names[k], **s})

    # 백테스트 차트용: 실제 종가와 각 방법의 80% 구간(가격)
    idx = c.index[-bt_n - 1:]
    bt_chart = {"dates": [d.strftime("%Y-%m-%d") for d in idx[1:]],
                "actual": [_r(v, 2) for v in c.loc[idx[1:]]], "bands": {}}
    for k, bt in bands.items():
        b = bt.reindex(idx[:-1])
        base = c.loc[idx[:-1]].values
        bt_chart["bands"][k] = {"lo": [_r(x, 2) for x in base * np.exp(b["lo"].values / 100)],
                                "hi": [_r(x, 2) for x in base * np.exp(b["hi"].values / 100)]}
    out["backtest"] = bt_chart

    # --- 레버리지 ETF 환산
    lev = []
    sig_d = (sigma1 or lr.tail(20).std()) / 100
    for e in etfs:
        L, t = e["leverage"], e["ticker"]
        ec = etf_closes.get(t)
        if ec is None or ec.dropna().empty:
            continue
        p0 = float(ec.dropna().iloc[-1])
        r_lo, r_mid, r_hi = [math.exp(x / 100) - 1 for x in ens]
        e_lo, e_hi = sorted([p0 * (1 + L * r_lo), p0 * (1 + L * r_hi)])
        lev.append({"ticker": t, "leverage": L, "close": _r(p0, 2), "lo": _r(e_lo, 2), "mid": _r(p0 * (1 + L * r_mid), 2),
                    "hi": _r(e_hi, 2), "lo_pct": _r((e_lo / p0 - 1) * 100, 2), "hi_pct": _r((e_hi / p0 - 1) * 100, 2),
                    "drag_bp": _r(-(L * L - L) / 2 * sig_d ** 2 * 1e4, 2)})
    out["leverage"] = lev

    # --- Supertrend 차트 시리즈 (최근 130일)
    tail = c.index[-130:]
    out["supertrend"] = {"dates": [d.strftime("%Y-%m-%d") for d in tail],
                         "up": [_r(v, 2) if d > 0 else None for v, d in zip(st.loc[tail], sd.loc[tail])],
                         "down": [_r(v, 2) if d < 0 else None for v, d in zip(st.loc[tail], sd.loc[tail])]}

    # --- 예측 로그
    def rq(key):
        r = next((x for x in out["ranges"] if x["key"] == key), None)
        return r["q"] if r else [None, None, None]
    row = {"base_date": out["base_date"], "base_close": c.iloc[-1],
           "atr_lo": rq("atr")[0], "atr_hi": rq("atr")[2],
           "garch_lo": rq("garch")[0], "garch_mid": rq("garch")[1], "garch_hi": rq("garch")[2],
           "chronos_lo": rq("chronos")[0], "chronos_mid": rq("chronos")[1], "chronos_hi": rq("chronos")[2],
           "p_up": p_up}
    out["log"] = update_log(row, c, log_path or LOG)
    return out


def demo_chronos(lr, n_bt):
    """데모 전용: 실제 Chronos 대신 EWMA 변동성으로 만든 모의 분위"""
    s = lr.ewm(span=20).std()
    z = 1.2816
    bt = pd.DataFrame({"lo": -z * s, "mid": lr.ewm(span=5).mean() * 0.1, "hi": z * s}).iloc[-n_bt - 1:-1]
    return [float(-z * s.iloc[-1]), 0.0, float(z * s.iloc[-1])], bt


def demo_ohlc(close):
    rng = np.random.default_rng(5)
    c = close.dropna()
    o = c.shift().fillna(c.iloc[0]) * (1 + rng.normal(0, 0.004, len(c)))
    span = np.abs(rng.normal(0.015, 0.006, len(c)))
    h = np.maximum(o, c) * (1 + span / 2)
    l = np.minimum(o, c) * (1 - span / 2)
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c})
