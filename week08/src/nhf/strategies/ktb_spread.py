# 4주차 전략: 국채선물 3년·10년 커브 스프레드 평균회귀 (DV01 중립 3:1)
# 원본: week04/strategy.py (규칙), week04/backtest.py run (1분봉 백테스트), week04/explore.py bars·implied_yield (내재 금리)
# 규칙 상수와 entry_side, exit_reason 은 원본을 그대로 옮겼다. 백테스트와 내재 금리 계산은 pandas, scipy 없이 다시 짰다
# (scipy brentq → 이분법). 원래 수치와 같은지 backtest() 가 week04/results/backtest_summary.json 과 대조한다
import math
from datetime import date, timedelta

from .. import core
from . import DATA, compare, mean, occurs, save_raw, stdev

NAME = "ktb_spread"
WEEK = 4
TITLE = "국채선물 3년·10년 스프레드 평균회귀 (15:30 스프레드의 10일 z, |z|≥1.5 진입, 3년 3 : 10년 1)"
SOURCE = ["week04/strategy.py", "week04/backtest.py", "week04/explore.py"]
SUMMARY = "week04/results/backtest_summary.json"
HEADLINE = "백테스트 9/11~11/09 4회, 2승 2패, 비용 포함 -520,720원. 거래가 적어 성과 판단 안 함"

# ---- 원본 그대로 (week04/strategy.py) ----
N = 10            # 평균·표준편차를 구하는 지난 거래일 수
K = 1.5           # 진입 |z|
STOP_BP = 4.0     # 진입 후 스프레드가 불리하게 4bp 더 가면 손절
MAX_DAYS = 10     # 진입 후 10거래일이 지나면 시간 청산
SIGNAL_TM = "15:30"  # 15:35 부터 종가 단일가 → 연속매매 안에서 끝낸다
RATIO = (3, 1)    # 3년 3계약 : 10년 1계약 (DV01 28,792 : 86,602원)
COST_KRW = 67_680  # 왕복 비용 실측: 호가 넘기 40,000 + 수수료 27,680


def entry_side(z):
    """+1 = 스티프닝(3년 매수 3·10년 매도 1), -1 = 플래트닝, 0 = 없음"""
    if z is None or math.isnan(z):
        return 0
    return 1 if z <= -K else -1 if z >= K else 0


def exit_reason(side, z, spread, entry_spread, days_held):
    """보유 중 청산 사유. side +1 은 스프레드가 오르면(스티프닝) 이익"""
    if side * (spread - entry_spread) <= -STOP_BP:
        return "손절"
    if z is not None and not math.isnan(z) and side * z >= 0:
        return "평균 복귀"
    if days_held >= MAX_DAYS:
        return "시간 청산"
    return None
# ---- 원본 끝 ----


MULT = 1_000_000
YEARS = {"KTB3": 3, "KTB10": 10}
RULE = {"N": N, "K": K, "STOP_BP": STOP_BP, "MAX_DAYS": MAX_DAYS, "SIGNAL_TM": SIGNAL_TM, "RATIO": list(RATIO),
        "COST_KRW": COST_KRW}
RAW = {"KTB3": "bars_A656C000_1m_20260911_20261109.json.gz",   # 4주차가 11/09 에 받은 1분봉 원본 (gzip 압축)
       "KTB10": "bars_A676C000_1m_20260911_20261109.json.gz"}
REFERENCE = {"z_days": 28, "trades": 4, "net_krw": -520720, "gross_krw": -250000, "wins": 2, "open_position": None,
             "z_last": -1.35}  # week04/results/backtest_summary.json
KEYS = list(REFERENCE)


def price(y, n):
    """국채선물 가격 = 표면금리 5%·6개월 이표·만기 n년 가상 국채의 가격 (week04/explore.py)"""
    d = 1 + y / 2
    return sum(2.5 / d ** i for i in range(1, 2 * n + 1)) + 100 / d ** (2 * n)


_YC = {}


def implied_yield(px, n):
    """가격 → 금리. 원본은 brentq(1e-4~0.3). 가격은 y 에 대해 감소하므로 이분법으로 같은 근을 찾는다"""
    k = (px, n)
    if k not in _YC:
        lo, hi = 1e-4, 0.3
        for _ in range(100):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if price(mid, n) > px else (lo, mid)
        _YC[k] = (lo + hi) / 2
    return _YC[k]


def minute_closes(rows):
    """1분봉 행 → {'YYYYmmddHHMMSS': 종가}"""
    out = {}
    for o in rows:
        out[o["occurs1_ref_dt"] + o["occurs1_exch_tm"]] = float(o["occurs1_close_pric"])
    return out


def spread_table(c3, c10):
    """두 종목이 같은 분에 있는 봉만 (원본 inner join), 종료 단일가(15:45) 제외. 시각순 [(t, day, hhmm, close3, close10, spread_bp)]"""
    out = []
    for t in sorted(set(c3) & set(c10)):
        hhmm = f"{t[8:10]}:{t[10:12]}"
        if hhmm == "15:45":
            continue
        s = (implied_yield(c10[t], 10) - implied_yield(c3[t], 3)) * 1e4
        out.append({"t": t, "day": t[:8], "hhmm": hhmm, "close3": c3[t], "close10": c10[t], "spread_bp": s})
    return out


def zscores(x):
    """원본 zscore: 오늘 값은 평균에 넣지 않는다 (rolling(N) 후 shift(1), 표준편차 ddof=1)"""
    z = []
    for i, v in enumerate(x):
        w = x[i - N:i] if i >= N else None
        z.append((v - mean(w)) / stdev(w) if w else math.nan)
    return z


def run_bt(b):
    """원본 backtest.run. 신호, 진입, 평균 복귀, 시간 청산은 매일 SIGNAL_TM 이전 마지막 봉에서, 손절은 그 전 매 분"""
    days = sorted({r["day"] for r in b})
    sig = {}
    for r in b:
        if r["hhmm"] <= SIGNAL_TM:
            sig[r["day"]] = r  # 날마다 마지막 것
    days = [d for d in days if d in sig]
    z = dict(zip(days, zscores([sig[d]["spread_bp"] for d in days])))
    by_day = {}
    for r in b:
        by_day.setdefault(r["day"], []).append(r)
    trades, pos = [], None
    for i, day in enumerate(days):
        s = sig[day]
        if pos:
            for r in by_day[day]:
                if r["t"] >= s["t"]:
                    break
                if exit_reason(pos["side"], math.nan, r["spread_bp"], pos["entry_spread"], 0) == "손절":
                    pos.update(exit_t=r["t"], exit_spread=r["spread_bp"], exit3=r["close3"], exit10=r["close10"], reason="손절")
                    break
        if pos and "reason" not in pos:
            why = exit_reason(pos["side"], z[day], s["spread_bp"], pos["entry_spread"], i - pos["i"])
            if why:
                pos.update(exit_t=s["t"], exit_spread=s["spread_bp"], exit3=s["close3"], exit10=s["close10"], reason=why)
        stopped_today = False
        if pos and "reason" in pos:
            trades.append(pos)
            stopped_today, pos = True, None
        if not pos and not stopped_today:  # 청산한 날은 다시 진입하지 않는다
            sd = entry_side(z[day])
            if sd:
                pos = {"side": sd, "i": i, "entry_t": s["t"], "z": round(z[day], 2), "entry_spread": s["spread_bp"],
                       "entry3": s["close3"], "entry10": s["close10"]}
    n3, n10 = RATIO
    for t in trades:
        t["pnl_krw"] = round(t["side"] * (n3 * (t["exit3"] - t["entry3"]) - n10 * (t["exit10"] - t["entry10"])) * MULT)
        t["net_krw"] = t["pnl_krw"] - COST_KRW
        t["spread_chg_bp"] = round(t["side"] * (t["exit_spread"] - t["entry_spread"]), 2)
    return trades, pos, z, days


def fetch(product, start, end):
    """1분봉을 하루씩 (week04/fetch_bars.py fetch 와 같은 호출). 하루 약 411봉 < req_qty 2000"""
    code = core.spec(product)[0]
    c = core.client("domestic")
    rows, d = [], start
    while d <= end:
        if d.weekday() < 5:
            ds = f"{d:%Y%m%d}"
            r = c.call(core.D + "chart-minute", {"nght_tp": "1", "sym": code, "dcnt": "1", "req_qty": "2000",
                                                 "inq_strt_dt": ds, "inq_ed_dt": ds})
            rows += r.get("Occurs1") or []
        d += timedelta(days=1)
    return code, rows


def summarize(trades, pos, z, days):
    zl = [z[d] for d in days]
    return {"z_days": sum(not math.isnan(v) for v in zl), "trades": len(trades),
            "net_krw": int(sum(t["net_krw"] for t in trades)), "gross_krw": int(sum(t["pnl_krw"] for t in trades)),
            "wins": sum(t["net_krw"] > 0 for t in trades),
            "open_position": {k: pos[k] for k in ("side", "entry_t", "z", "entry_spread")} if pos else None,
            "z_last": round(zl[-1], 2) if zl else None}


def backtest(fresh=False):
    if fresh:
        start, end = date(2026, 9, 11), date.today()
        (k3, r3), (k10, r10) = fetch("KTB3", start, end), fetch("KTB10", start, end)
        src = [str(save_raw(f"bars_{k3}_1m", r3)), str(save_raw(f"bars_{k10}_1m", r10))]
    else:
        r3, r10 = occurs(DATA / RAW["KTB3"]), occurs(DATA / RAW["KTB10"])
        src = [f"strategies/data/{RAW['KTB3']}", f"strategies/data/{RAW['KTB10']}"]
    b = spread_table(minute_closes(r3), minute_closes(r10))
    trades, pos, z, days = run_bt(b)
    out = {"data": src, "period": f"{days[0]} ~ {days[-1]} ({len(days)}거래일)", "rule": RULE,
           "summary": summarize(trades, pos, z, days),
           "trades": [{"side": "스티프닝" if t["side"] > 0 else "플래트닝", "z": t["z"], "entry_t": t["entry_t"],
                       "entry_spread": round(t["entry_spread"], 2), "exit_t": t["exit_t"],
                       "exit_spread": round(t["exit_spread"], 2), "reason": t["reason"],
                       "spread_chg_bp": t["spread_chg_bp"], "pnl_krw": t["pnl_krw"], "net_krw": t["net_krw"]}
                      for t in trades]}
    if not fresh:
        out["reference"] = {"file": SUMMARY, **compare(out["summary"], REFERENCE, KEYS)}
    else:
        out["note"] = "원래 백테스트 끝(11/09) 이후 거래가 추가 검증 구간이다. 12월물 최종거래일 12/15 이후는 새 월물"
    return out


def signal():
    """오늘(또는 마지막 거래일) 15:30 스프레드의 z 와 진입 방향. 보유 여부는 모른다: 보유 중이면 청산 조건을 직접 본다"""
    end = date.today()
    start = end - timedelta(days=N * 2 + 6)  # 거래일 N+1 개 이상
    (k3, r3), (k10, r10) = fetch("KTB3", start, end), fetch("KTB10", start, end)
    b = spread_table(minute_closes(r3), minute_closes(r10))
    sig = {}
    for r in b:
        if r["hhmm"] <= SIGNAL_TM:
            sig[r["day"]] = r
    days = sorted(sig)
    if len(days) < N + 1:
        return {"side": None, "reason": f"15:30 스프레드가 {len(days)}일뿐 (필요 {N + 1}일)"}
    z = zscores([sig[d]["spread_bp"] for d in days])[-1]
    last = sig[days[-1]]
    sd = entry_side(z)
    hist = [round(sig[d]["spread_bp"], 2) for d in days[-N - 1:-1]]
    out = {"symbols": {"KTB3": k3, "KTB10": k10}, "as_of": last["t"], "spread_bp": round(last["spread_bp"], 2),
           "mean_10d": round(mean(hist), 2), "std_10d": round(stdev(hist), 2), "z": round(z, 2), "threshold": K,
           "side": {1: "steepener", -1: "flattener", 0: None}[sd],
           "legs": ({1: [("buy", "KTB3", 3), ("sell", "KTB10", 1)], -1: [("sell", "KTB3", 3), ("buy", "KTB10", 1)]}
                    .get(sd)),
           "exit_if_holding": {"stop": f"진입 스프레드에서 불리하게 {STOP_BP}bp", "mean_revert": "z 부호가 진입 방향과 같아지면",
                               "time": f"{MAX_DAYS}거래일"},
           "reason": (f"z {z:+.2f} {'≤ -' if sd > 0 else '≥ '}{K} → 진입" if sd else f"|z| {abs(z):.2f} < {K} → 진입 없음")}
    if last["hhmm"] < SIGNAL_TM:
        out["warn"] = f"마지막 봉 {last['hhmm']}: {SIGNAL_TM} 전이라 신호가 확정되지 않았다"
    if sd:
        legs = [{"symbol": s, "side": d, "qty": q, "type": "market"} for d, s, q in out["legs"]]
        import json
        out["preview_example"] = f"preview --legs '{json.dumps(legs)}' --reason \"{NAME} z {z:+.2f}\""
    return out


def selfcheck():
    assert entry_side(-1.6) == 1 and entry_side(1.5) == -1 and entry_side(0.3) == 0 and entry_side(math.nan) == 0
    assert exit_reason(1, -1.0, 20.0, 24.0, 1) == "손절" and exit_reason(-1, 1.0, 28.0, 24.0, 1) == "손절"
    assert exit_reason(1, 0.1, 25.0, 24.0, 1) == "평균 복귀" and exit_reason(1, -1.0, 23.0, 24.0, 10) == "시간 청산"
    assert exit_reason(1, -1.0, 23.0, 24.0, 3) is None
    assert abs(price(implied_yield(103.45, 3), 3) - 103.45) < 1e-9
    r = backtest()["reference"]
    assert r["same"], r
