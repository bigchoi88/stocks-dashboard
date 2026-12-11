# -*- coding: utf-8 -*-
"""
데이터 상태 패널과 '오늘의 요약' 이벤트 생성 (data.json 조립이 끝난 뒤 호출)
"""

from datetime import date, datetime

import numpy as np


def _age(d):
    if not d:
        return None
    try:
        return (date.today() - datetime.strptime(d[:10], "%Y-%m-%d").date()).days
    except ValueError:
        return None


def _fresh(d, days):
    a = _age(d)
    return a is not None and a <= days


def _st(name, level, detail, last=None):
    return {"name": name, "level": level, "detail": detail, "last": last}


def build_status(D, cfg):
    out = []
    last_px = D["daily"][-1]["date"] if D["daily"] else (D["outlook"]["history"]["dates"][-1] if D.get("outlook") else None)
    a = _age(last_px)
    out.append(_st("시세 (Yahoo)", "ok" if a is not None and a <= 4 else "warn", f"{D['underlying']['ticker']} 종가", last_px))

    want = [t if isinstance(t, str) else t[0] for t in cfg.get("leveraged", [])]
    if want:
        got = [e["ticker"] for e in D["etfs"]]
        miss = [t.split(":")[0] for t in want if t.split(":")[0] not in got]
        out.append(_st("레버리지 ETF", "ok" if not miss else "warn",
                       f"{len(got)}/{len(want)}개" + (f" · 누락 {', '.join(miss)}" if miss else "")))

    mac = {m["key"]: m for m in D.get("macro", [])}
    groups = {}
    for it in cfg.get("macro", []):
        groups.setdefault(it["source"], []).append(it["key"])
    label = {"yahoo": "경제지표 (Yahoo)", "fred": "경제지표 (FRED)", "cboe_pcr": "주식 풋콜비율 (CBOE)",
             "breadth": "S&P500 시장폭 (자체계산)", "derived": "파생지표"}
    for src, keys in groups.items():
        have = [k for k in keys if k in mac]
        stale = [k for k in have if (_age(mac[k]["last_date"]) or 0) > (7 if src in ("fred", "cboe_pcr") else 5)]
        miss = [k for k in keys if k not in mac]
        notes = D.get("macro_notes") or {}
        subst = [k for k in have if k in notes]
        lvl = "fail" if not have else ("warn" if miss or stale or subst else "ok")
        det = f"{len(have)}/{len(keys)}개"
        if miss:
            det += f" · 누락 {', '.join(miss)}"
            why = [notes[k] for k in miss if k in notes]
            if why:
                det += f" ({why[0]})"
        if subst:
            det += " · " + "; ".join(f"{k}: {notes[k].split(' (원인')[0]}" for k in subst)
        if stale:
            det += f" · 지연 {', '.join(stale)}"
        last = max((mac[k]["last_date"] for k in have), default=None)
        out.append(_st(label.get(src, src), lvl, det, last))

    O = D.get("options")
    out.append(_st("옵션 (Yahoo)", "ok" if O else "warn",
                   f"만기 {len(O['expiries']) - 1}개" if O else "데이터 없음 (미국 상장 종목만 제공)"))

    S = (D.get("short") or {}).get("tickers") or []
    if S:
        u = S[0]
        vd = u["volume"]["dates"][-1] if u["volume"]["dates"] else None
        si = u["interest"][-1]["date"] if u["interest"] else None
        out.append(_st("공매도 일별 (FINRA)", "ok" if _fresh(vd, 5) else "warn",
                       "일별 공매도 거래 비율", vd))
        src = u.get("interest_source")
        out.append(_st(f"공매도 잔고 ({src or 'FINRA/Yahoo'})", "ok" if _fresh(si, 40) else "warn",
                       "월 2회 공시" + (" · Yahoo 대체(최근 2회분만). FINRA 자격증명 등록 시 이력 확장" if src == "Yahoo" else
                                       "" if si else " · 데이터 없음"), si))

    F = D.get("forecast")
    if F:
        names = [r["name"] for r in F["ranges"]]
        real = [x for x in F.get("notes", []) if "이력" not in x]  # 상장 이력 부족으로 인한 생략은 정상
        lvl = "ok" if not real else "warn"
        det = "범위: " + ", ".join(names) + ("" if not F.get("direction") else " · 방향 확률")
        if F.get("notes"):
            det += " · " + " / ".join(F["notes"])
        out.append(_st("예측 모델", lvl, det, F["base_date"]))
    else:
        out.append(_st("예측 모델", "fail", "실행 실패 (Actions 로그 확인)"))

    N = D.get("news") or []
    if N:
        cnt = sum(len(x["items"]) for x in N)
        out.append(_st("뉴스 (Google News)", "ok" if cnt else "warn", f"기본 키워드 {len(N)}개 · {cnt}건"))
    return out


def build_events(D):
    ev = []

    def add(tone, text, cat):
        ev.append({"tone": tone, "text": text, "cat": cat})

    U = D["underlying"]["ticker"]
    O = D.get("outlook") or {}
    F = D.get("forecast") or {}

    # 실적 발표
    if O.get("earnings_date"):
        dd = _age(O["earnings_date"])
        if dd is not None and -14 <= dd <= 0:
            add("flat", f"실적 발표 예정 {O['earnings_date']} (D-{-dd})", "일정")

    # 가격 변동 vs 예측 구간 (가장 최근 채점된 예측)
    for r in F.get("log", []):
        if r.get("actual") is not None:
            for key, nm in (("garch", "GARCH"), ("chronos", "Chronos-2"), ("atr", "ATR")):
                x = r.get(key)
                if x and x[0] is not None:
                    if x[2] is False:
                        side = "상단 돌파" if r["actual"] > x[1] else "하단 이탈"
                        add("up" if r["actual"] > x[1] else "down",
                            f"{r['target_date']} 종가 {r['actual']}: 예측 80% 구간({nm} {x[0]}~{x[1]}) {side}", "가격")
                    break
            break

    # Supertrend 전환
    if F.get("st_since") is not None and F["st_since"] <= 2:
        add("up" if F["st_dir"] > 0 else "down",
            f"Supertrend {'상승' if F['st_dir'] > 0 else '하락'} 전환 ({F['st_since']}일째)", "추세")

    # RSI
    rsi = O.get("rsi14")
    if rsi is not None and (rsi >= 70 or rsi <= 30):
        add("down" if rsi >= 70 else "up", f"RSI {rsi:.0f}: {'과매수' if rsi >= 70 else '과매도'} 구간", "추세")

    # 52주 신고가/신저가 근접
    p52 = O.get("pos52_pct")
    if p52 is not None and (p52 >= 98 or p52 <= 2):
        add("up" if p52 >= 98 else "down", f"52주 {'신고가' if p52 >= 98 else '신저가'} 부근 (52주 범위 {p52:.0f}% 위치)", "가격")

    # 레버리지 괴리 이상
    for e in D.get("etfs", []):
        last = D["daily"][-1]["etfs"].get(e["ticker"]) if D["daily"] else None
        if last and last.get("diff") is not None and e.get("te_pp"):
            if abs(last["diff"]) > max(3 * e["te_pp"], 0.5):
                add("down", f"{e['ticker']} 일간 괴리 {last['diff']:+.2f}%p (평소 추적오차 {e['te_pp']:.2f}%p의 3배 초과)", "괴리")
        prem = (e.get("profile") or {}).get("premium_pct")
        if prem is not None and abs(prem) >= 1:
            add("down", f"{e['ticker']} 시장가가 NAV 대비 {prem:+.2f}%", "괴리")

    # 공매도
    S = (D.get("short") or {}).get("tickers") or []
    if S:
        u = S[0]
        I = u.get("interest") or []
        if I and I[-1].get("prev"):
            chg = (I[-1]["short"] / I[-1]["prev"] - 1) * 100
            if abs(chg) >= 15 and _fresh(I[-1]["date"], 20):
                add("down" if chg > 0 else "up", f"{U} 공매도 잔고 {chg:+.0f}% ({I[-1]['date']} 공시)", "공매도")
        r = [x for x in u["volume"]["ratio"] if x is not None]
        if len(r) >= 21:
            avg = float(np.mean(r[-21:-1]))
            if r[-1] - avg >= 10:
                add("down", f"{U} 일별 공매도 비율 {r[-1]:.0f}% (20일 평균 {avg:.0f}%)", "공매도")

    # 옵션
    Op = D.get("options")
    if Op and len(Op["expiries"]) > 1:
        near = Op["expiries"][1]
        if near.get("pcr_oi") is not None and (near["pcr_oi"] >= 1.2 or near["pcr_oi"] <= 0.5):
            add("down" if near["pcr_oi"] >= 1.2 else "up",
                f"근월물({near['expiry']}) 풋콜비율 {near['pcr_oi']:.2f}", "옵션")

    # 거시: VIX 기간구조, 큰 변동
    mac = {m["key"]: m for m in D.get("macro", [])}
    v = mac.get("VIXTS")
    if v and v["last"] is not None and v["last"] >= 1:
        add("down", f"VIX/VIX3M {v['last']:.2f}: 변동성 기간구조 역전", "거시")
    moves = []
    for m in D.get("macro", []):
        vals = [x for x in m["values"] if x is not None]
        if len(vals) < 40:
            continue
        arr = np.array(vals, dtype=float)
        ch = np.diff(arr) if m["kind"] == "level" else np.diff(arr) / arr[:-1]
        sd = ch[:-1].std()
        if sd > 0:
            z = ch[-1] / sd
            if abs(z) >= 2.5:
                moves.append((abs(z), m, z))
    for _, m, z in sorted(moves, key=lambda x: -x[0])[:3]:
        txt = f"{m['chg_1d']:+.2f}" if m["kind"] == "level" else f"{m['chg_1d_pct']:+.2f}%"
        add("flat", f"{m['name']} 급변 {txt} (평소의 {abs(z):.1f}배)", "거시")
    return ev
