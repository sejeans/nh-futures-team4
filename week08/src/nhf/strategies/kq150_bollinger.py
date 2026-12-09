# 2주차 전략: 코스닥150 선물 5분봉 볼린저 밴드 평균회귀 (후보 B)
# 원본: week02/strategy.py bollinger (신호), week02/backtest.py run·summary (1분봉 따라가며 손절 확인),
#       week02/results/params_bollinger.json (파라미터, 10/24 고정)
# 파라미터와 신호 조건은 원본 그대로다. 백테스트는 pandas 없이 다시 짰고 week02/results/backtest_summary.json 의
# 'B 볼린저 5분' 두 구간과 대조한다. 원래 백테스트(10/25)는 당일 봉 대기 1개였다. 대기 20개는 10/29 실전부터
import math
from datetime import date, datetime, timedelta

from .. import core
from . import DATA, compare, mean, occurs

NAME = "kq150_bollinger"
WEEK = 2
TITLE = "코스닥150 선물 5분봉 볼린저 밴드(20, 2σ) 밖→안 복귀 진입, 중심선 청산, 손절 77틱"
SOURCE = ["week02/strategy.py", "week02/backtest.py", "week02/results/params_bollinger.json"]
SUMMARY = "week02/results/backtest_summary.json"
HEADLINE = "선택 구간(9/11~10/08) 50회 -47.2만원, 검증 구간(10/12~10/23) 29회 -59.5만원. 두 구간 모두 손실. 주문 기록을 많이 남기려고 하루 약 3회 거래하는 이 후보를 골랐다"

# ---- 원본 그대로 (params_bollinger.json, strategy.py, backtest.py) ----
N, K, DDOF = 20, 2.0, 0          # 밴드: 5분 종가 20개 평균 ± 2 × 모표준편차, 전일 봉 이어 쓰기
TICK, MULT = 0.1, 10_000
ENTRY_FROM, ENTRY_UNTIL = "09:00", "15:25"   # 진입 가능 (봉 마감 시각)
EXIT_AT = "15:25"                # 강제 청산
STOP_TICKS = 77
LOSS_LIMIT = 154_000             # 일일 손실 한도: 넘으면 그날 진입 안 함
SLIP_TICKS = 1                   # 진입·청산마다 1틱 불리
FEE_KRW = 0
WARMUP_LIVE = 20                 # 10/29 실전부터: 그날 봉이 20개 쌓인 뒤 진입 (원래 백테스트는 1)
PERIODS = {"선택": ("2026-09-11", "2026-10-08"), "검증": ("2026-10-12", "2026-10-23")}
# ---- 원본 끝 ----

RULE = {"bar": "5m", "N": N, "K": K, "std_ddof": DDOF, "entry_window": [ENTRY_FROM, ENTRY_UNTIL], "exit": "중심선",
        "force_exit": EXIT_AT, "stop_ticks": STOP_TICKS, "daily_loss_limit_krw": LOSS_LIMIT, "slip_ticks": SLIP_TICKS}
RAW = {"1m": "kq150/week02_bars_A066C000_1m_20260911_20261023.json.gz",  # 2주차 응답 원본 (gzip 압축)
       "5m": ["kq150/week02_bars_A066C000_5m_20260911_20261009.json.gz", "kq150/week02_bars_A066C000_5m_20261012_20261023.json.gz"]}
REFERENCE = {  # backtest_summary.json rows 의 'B 볼린저 5분'
    "선택": {"거래": 50, "하루거래": 2.94, "승률": 0.56, "순손익": -472000, "평균이익": 41428, "평균손실": -74181,
           "손익비": 0.71, "최대낙폭": -619000, "청산": {"신호": 28, "손절": 19, "15:25": 3}},
    "검증": {"거래": 29, "하루거래": 2.9, "승률": 0.31, "순손익": -595000, "평균이익": 133555, "평균손실": -89850,
           "손익비": 0.67, "최대낙폭": -612000, "청산": {"손절": 19, "신호": 9, "15:25": 1}},
}
KEYS = list(REFERENCE["선택"])


def bars(rows, minutes):
    """chart-minute 행 → 시각순 봉. 표기 시각 = 봉 시작, close_t = 시작 + minutes (원본 parse)"""
    out = {}
    for o in rows:
        t = datetime.strptime(o["occurs1_ref_dt"] + o["occurs1_exch_tm"], "%Y%m%d%H%M%S")
        out[t] = {"t": t, "close_t": t + timedelta(minutes=minutes), "day": t.date().isoformat(),
                  **{k: float(o[f"occurs1_{k}_pric"]) for k in ("open", "high", "low", "close")},
                  "auction": t.strftime("%H:%M") == "15:45"}
    return [out[k] for k in sorted(out)]


def signals(b5, warmup=1):
    """원본 bollinger: 직전 종가가 직전 밴드 밖 → 이번 종가가 밴드 안이면 진입. 중심선 도달이 청산 신호.
    반환 {close_t: (entry, exit_long, exit_short, mid, up, lo)}"""
    out, c = {}, [b["close"] for b in b5]
    count, prev_day = 0, None
    band = [None] * len(b5)
    for i in range(len(b5)):
        if i >= N - 1:
            w = c[i - N + 1:i + 1]
            m = mean(w)
            sd = math.sqrt(sum((x - m) ** 2 for x in w) / (N - DDOF))
            band[i] = (m, m + K * sd, m - K * sd)
    for i, b in enumerate(b5):
        count = count + 1 if b["day"] == prev_day else 0  # 그날 몇 번째 봉 (0부터, 원본 cumcount)
        prev_day = b["day"]
        entry = 0
        if band[i] and i > 0 and band[i - 1] and count >= warmup and not b["auction"]:
            mid, up, lo = band[i]
            _, up1, lo1 = band[i - 1]
            pc = c[i - 1]
            entry = 1 if (pc < lo1 and c[i] >= lo) else -1 if (pc > up1 and c[i] <= up) else 0
        mid = band[i][0] if band[i] else None
        out[b["close_t"]] = (entry, mid is not None and c[i] >= mid, mid is not None and c[i] <= mid, band[i])
    return out


def run_bt(b1, sig, max_per_day=None):
    """원본 run: 1분봉을 따라가며 15:25 청산, 손절, 신호 청산을 보고, 보유하지 않은 봉에서 진입. 체결은 1분 종가 ± 1틱"""
    trades, by_day = [], {}
    for b in b1:
        if not b["auction"]:
            by_day.setdefault(b["day"], []).append(b)
    for day, g in by_day.items():
        pos, n, pnl_day = 0, 0, 0.0
        e_t = e_px = None

        def close_out(t, px, reason):
            krw = round((px - pos * SLIP_TICKS * TICK - e_px) * pos * MULT - FEE_KRW)
            trades.append({"day": day, "side": pos, "entry_t": e_t, "entry_px": e_px, "exit_t": t,
                           "exit_px": round(px - pos * SLIP_TICKS * TICK, 1), "reason": reason, "krw": krw})
            return krw

        t = px = None
        for b in g:
            t, px = b["close_t"], b["close"]
            hm = t.strftime("%H:%M")
            s = sig.get(t)
            if pos:
                reason = ("15:25" if hm >= EXIT_AT else
                          "손절" if round((px - e_px) * pos / TICK) <= -STOP_TICKS else
                          "신호" if s and s[1 if pos > 0 else 2] else None)
                if reason:
                    pnl_day += close_out(t, px, reason)
                    pos = 0
                continue
            side = s[0] if s else 0
            if (side and ENTRY_FROM <= hm < ENTRY_UNTIL and pnl_day > -LOSS_LIMIT
                    and (max_per_day is None or n < max_per_day)):
                pos, n, e_t, e_px = side, n + 1, t, round(px + side * SLIP_TICKS * TICK, 1)
        if pos:
            close_out(t, px, "데이터끝")
    return trades


def summary(tr, days):
    if not tr:
        return {"거래": 0, "하루거래": 0.0}
    k = [x["krw"] for x in tr]
    win, loss = [v for v in k if v > 0], [v for v in k if v <= 0]
    eq, peak, mdd = 0, 0, 0
    for v in k:
        eq += v
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    reasons = {}
    for x in tr:
        reasons[x["reason"]] = reasons.get(x["reason"], 0) + 1
    return {"거래": len(tr), "하루거래": round(len(tr) / days, 2), "승률": round(len(win) / len(tr), 3),
            "순손익": int(sum(k)), "평균이익": int(mean(win)) if win else 0, "평균손실": int(mean(loss)) if loss else 0,
            "손익비": round(sum(win) / -sum(loss), 2) if sum(loss) < 0 else None, "최대낙폭": int(mdd),
            "청산": dict(sorted(reasons.items(), key=lambda x: -x[1]))}


def backtest(fresh=False):
    if fresh:
        return {"error": "--fresh 미지원: 코스닥150 12월물 최종거래일 12/10 로 월물이 바뀌고, 5분봉 과거 조회 범위를 확인하지 않았다",
                "hint": "원본 데이터 재현은 --fresh 없이"}
    b1 = bars(occurs(DATA / RAW["1m"]), 1)
    b5 = bars([o for f in RAW["5m"] for o in occurs(DATA / f)], 5)
    tr = run_bt(b1, signals(b5, warmup=1))
    by, ref = {}, {}
    for per, (s, e) in PERIODS.items():
        days = len({b["day"] for b in b1 if s <= b["day"] <= e})
        by[per] = summary([x for x in tr if s <= x["day"] <= e], days)
        ref[per] = compare(by[per], REFERENCE[per], KEYS)
    return {"data": [f"strategies/data/{RAW['1m']}"] + [f"strategies/data/{f}" for f in RAW["5m"]], "rule": RULE,
            "periods": PERIODS, "by_period": by, "reference": {"file": SUMMARY, **ref}}


def signal():
    """지금 신호: 최근 5분봉으로 밴드를 계산해 마지막 완성 봉에서 진입 조건을 본다 (실전 규칙: 그날 봉 20개 대기)"""
    code, v = core.spec("KQ150")
    rows = core.bars("KQ150", "5m", 120)
    b5 = bars([{f"occurs1_{k}": val for k, val in r.items()} for r in rows], 5)
    now = datetime.now()
    b5 = [b for b in b5 if b["close_t"] <= now]  # 진행 중인 봉 제외
    if len(b5) < N + 1:
        return {"symbol": code, "side": None, "reason": f"5분봉 {len(b5)}개뿐"}
    sig = signals(b5, warmup=WARMUP_LIVE)
    last = b5[-1]
    entry, xl, xs, band = sig[last["close_t"]]
    mid, up, lo = band
    hm = last["close_t"].strftime("%H:%M")
    out = {"symbol": code, "product": "KQ150", "name": v["name"], "bar_close": f"{last['close_t']:%Y-%m-%d %H:%M}",
           "close": last["close"], "band": {"mid": round(mid, 2), "up": round(up, 2), "lo": round(lo, 2)},
           "side": {1: "buy", -1: "sell", 0: None}[entry], "exit_if_long": xl, "exit_if_short": xs,
           "stop_ticks": STOP_TICKS, "force_exit": EXIT_AT}
    if entry and not (ENTRY_FROM <= hm < ENTRY_UNTIL):
        out["side"], out["reason"] = None, f"신호는 있으나 진입 시간({ENTRY_FROM}~{ENTRY_UNTIL}) 밖"
    else:
        out["reason"] = ("직전 종가가 밴드 밖, 이번 종가가 밴드 안 → 진입" if entry else "진입 조건 없음")
    if last["day"] != date.today().isoformat():
        out["warn"] = f"마지막 봉이 {last['day']} 이다 (오늘 장중이 아님)"
    if out["side"]:
        out["preview_example"] = f'preview {out["side"]} KQ150 1 --reason "{NAME} {out["bar_close"]}"'
    return out


def selfcheck():
    t0 = datetime(2026, 1, 5, 9, 0)
    b1 = [{"t": t0 + timedelta(minutes=i), "close_t": t0 + timedelta(minutes=i + 1), "day": "2026-01-05",
           "close": c, "auction": False} for i, c in enumerate([100, 100, 100 - 7.5, 100 - 7.7, 90.0])]
    sig = {b1[0]["close_t"]: (1, False, False, None), b1[4]["close_t"]: (1, False, False, None)}
    tr = run_bt(b1, sig, max_per_day=1)  # 100.1 매수 → 92.5 는 76틱 → 92.3 는 78틱 손절
    assert len(tr) == 1 and tr[0]["reason"] == "손절" and tr[0]["krw"] == round((92.2 - 100.1) * MULT), tr
    r = backtest()["reference"]
    assert r["선택"]["same"] and r["검증"]["same"], r
