# 3주차 전략: 미국 10년 국채선물(ZN) 12개월 시계열 모멘텀 (TSMOM, 일별 판단)
# 원본: week03/strategies.py (daily, roll_days, adjust, pnl, trades, stats, tsmom, LIVE)
# 규칙은 Moskowitz, Ooi, Pedersen(2012)의 기본 정의: 종가가 252거래일 전보다 높으면 매수, 낮으면 매도. 다음 날 시가 체결
# 원본은 pandas 이고 여기서는 표준 라이브러리로 다시 짰다. week03/results/strategies_summary.json 의 '추세_TSMOM_12개월' 과 대조
#
# 원본 버그 (2026-12-05 발견): week03/strategies.py 81행의 교체 비용 식 뒷부분이 주석 안에 들어가
#   `* p2.abs() * 2  # ... * abs(n) * (SLIP * tick_usd + FEE_SIDE)` → 교체 1회 비용이 의도한 $47.25(왕복) 대신 $2 로 계산됐다
#   재현은 원본 그대로(ROLL_COST_ORIGINAL), 고친 식의 수치는 corrected 로 따로 낸다
import math
import statistics
from datetime import date

from .. import core
from . import DATA, compare, mean, occurs, save_raw, stdev

NAME = "zn_tsmom"
WEEK = 3
TITLE = "미국 10년 국채선물(ZN) 12개월 시계열 모멘텀: 252거래일 전보다 높으면 매수, 낮으면 매도 (다음 날 시가 체결)"
SOURCE = ["week03/strategies.py", "week03/trend_live.py"]
SUMMARY = "week03/results/strategies_summary.json"
HEADLINE = "2024-01~2026-11-04 45회 -$11,732, 샤프 -0.72. 추세 전략 4개 중 가장 나빴지만 사전에 정한 규칙이라 바꾸지 않음"

# ---- 원본 그대로 (week03/strategies.py, backtest.py, nh_os.py) ----
FEE_SIDE = 8.0
SLIP = 1
POINT_USD = 1000.0
TICK, TICK_USD = 0.015625, 15.625
LOOKBACK = 252
START = "2023-01-12"     # 데이터 품질 기준 시작일
MAX_COST_SHARE = 0.2
# ---- 원본 끝 ----

SIDE_COST = SLIP * TICK_USD + FEE_SIDE  # 편도 $23.625
ROLL_COST_ORIGINAL = 2.0                # 원본 버그 그대로 (위 설명)
ROLL_COST_FIXED = 2 * SIDE_COST         # 의도한 값: 교체 = 왕복 1회
RULE = {"lookback_days": LOOKBACK, "fill": "다음 거래일 시가", "fee_side_usd": FEE_SIDE, "slip_ticks": SLIP,
        "roll": "2·5·8·11월 말 교체일 갭을 빼서 백어저스트"}
RAW = "bars_ZN_cont_1d_20261105.json.gz"  # 3주차가 11/05 17:09 에 받은 연결 일봉 원본 (gzip 압축)
UNTIL = "2026-11-05"
REFERENCE = {"기간": "2024-01-03 ~ 2026-11-04", "거래": 45, "연간거래": 15.6, "평균보유일": 16.1, "승률": 0.289,
             "손익_usd": -11732.0, "연평균_usd": -4061.0, "최대낙폭_usd": -22435.0, "샤프(연환산)": -0.72,
             "왕복비용_usd": 47.25, "거래당움직임중앙_usd": 328.12, "비용비중": 0.144, "사전기준통과": True,
             "연도별손익_usd": {"2024": -1191, "2025": -10421, "2026": -120}}
KEYS = list(REFERENCE)


def daily(rows, until):
    """원본 daily: 날짜 중복은 앞 행, START 이상 until 미만"""
    by = {}
    for o in rows:
        o = {k.removeprefix("occurs1_"): v for k, v in o.items()}
        d = f"{o['ref_dt'][:4]}-{o['ref_dt'][4:6]}-{o['ref_dt'][6:]}"
        by.setdefault(d, {"date": d, **{k: float(o[f"{k}_pric"]) for k in ("open", "high", "low", "close")}})
    return [by[k] for k in sorted(by) if START <= k < until]


def roll_days(d):
    """원본 roll_days: 2·5·8·11월 마지막 8영업일 ~ 다음 달 첫 3영업일 중 밤사이 갭 절댓값이 가장 큰 날"""
    gap = {d[i]["date"]: (d[i]["open"] - d[i - 1]["close"]) / TICK for i in range(1, len(d))}
    months = {}
    for i, b in enumerate(d):
        months.setdefault(b["date"][:7], []).append(i)
    out = []
    for ym, idx in months.items():
        if int(ym[5:]) not in (2, 5, 8, 11):
            continue
        win = [d[i]["date"] for i in idx[-8:]] + [b["date"] for b in d[idx[-1] + 1:idx[-1] + 4]]
        win = [x for x in win if x in gap]
        if win and len(idx) > 5:
            out.append(max(win, key=lambda x: abs(gap[x])))  # 같은 값이면 앞의 날 (idxmax)
    return set(out)


def adjust(d, rolls):
    """원본 adjust: 교체일 이전 봉 전부에 그 교체 갭을 더한다"""
    off, out = 0.0, [None] * len(d)
    for i in range(len(d) - 1, -1, -1):
        out[i] = {**d[i], **{k: d[i][k] + off for k in ("open", "high", "low", "close")}}
        if d[i]["date"] in rolls and i > 0:
            off += d[i]["open"] - d[i - 1]["close"]
    return out


def tsmom(c):
    return [0.0 if i < LOOKBACK else float((c[i] > c[i - LOOKBACK]) - (c[i] < c[i - LOOKBACK])) for i in range(len(c))]


def pnl(px, pos, rolls, cost=True, roll_cost=ROLL_COST_ORIGINAL):
    """원본 pnl: 종가 신호 → 다음 날 시가 체결. 일 손익 = 밤사이(p2) + 장중(p1) − 체결 비용 − 교체 비용"""
    usd, held = [], []
    for i, b in enumerate(px):
        p1 = pos[i - 1] if i >= 1 else 0.0
        p2 = pos[i - 2] if i >= 2 else 0.0
        night = (b["open"] - px[i - 1]["close"]) if i >= 1 else 0.0
        u = POINT_USD * (p2 * night + p1 * (b["close"] - b["open"]))
        if cost:
            if b["date"] in rolls and p1 == p2:
                u -= abs(p2) * roll_cost
            u -= abs(p1 - p2) * SIDE_COST
        usd.append(u)
        held.append(p1)
    return usd, held


def trades(gross, held):
    """같은 포지션이 이어진 구간 = 거래 1건"""
    out, cur = [], None
    for i, (g, h) in enumerate(zip(gross, held)):
        if i == 0 or h != held[i - 1]:
            cur = {"side": h, "gross": 0.0, "days": 0, "start": i}
            if h != 0:
                out.append(cur)
        if h != 0:
            cur["gross"] += g
            cur["days"] += 1
    return out


def stats(dates, usd, held, gross):
    tr = trades(gross, held)
    rt = 2 * SIDE_COST
    yrs = len(usd) / 252
    med = statistics.median([abs(t["gross"]) for t in tr]) if tr else math.nan
    eq, peak, mdd = 0.0, -math.inf, 0.0
    for u in usd:
        eq += u
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    years = {}
    for d, u in zip(dates, usd):
        years[d[:4]] = years.get(d[:4], 0.0) + u
    sd = stdev(usd)
    return {"기간": f"{dates[0]} ~ {dates[-1]}", "거래": len(tr), "연간거래": round(len(tr) / yrs, 1),
            "평균보유일": round(mean([t["days"] for t in tr]), 1) if tr else 0,
            "승률": round(mean([t["gross"] - rt > 0 for t in tr]), 3) if tr else None,
            "손익_usd": round(sum(usd), 0), "연평균_usd": round(sum(usd) / yrs, 0), "최대낙폭_usd": round(mdd, 0),
            "샤프(연환산)": round(mean(usd) / sd * math.sqrt(252), 2) if sd else None,
            "왕복비용_usd": round(rt, 2), "거래당움직임중앙_usd": round(med, 2), "비용비중": round(rt / med, 3) if med else None,
            "사전기준통과": bool(med and rt / med <= MAX_COST_SHARE),
            "연도별손익_usd": {y: round(v) for y, v in years.items()}}


def evaluate(raw, until):
    d = daily(raw, until)
    rolls = roll_days(d)
    px = adjust(d, rolls)
    pos = tsmom([b["close"] for b in px])
    start = next(i for i, p in enumerate(pos) if p != 0)
    dates = [b["date"] for b in px][start:]
    out = {}
    for key, rc in (("original", ROLL_COST_ORIGINAL), ("corrected", ROLL_COST_FIXED)):
        usd, held = pnl(px, pos, rolls, roll_cost=rc)
        gross, _ = pnl(px, pos, rolls, cost=False)
        out[key] = stats(dates, usd[start:], held[start:], gross[start:])
    out["rolls_recent"] = sorted(rolls)[-4:]
    out["position_last_close"] = int(pos[-1])
    return out


def fetch():
    code = core.spec("ZN")[0]
    c = core.client("overseas")
    return code, c.pages("chart-daily", {"exch_cd": "FCME", "sym": code, "inq_strt_dt": "20000101",
                                         "inq_ed_dt": "99999999", "req_qty": "9999", "cidx_yn": "1"}, start="99999999")


def backtest(fresh=False):
    if fresh:
        code, raw = fetch()
        src, until = str(save_raw("zn_daily_cont", raw)), date.today().isoformat()
    else:
        raw, src, until = occurs(DATA / RAW), f"strategies/data/{RAW}", UNTIL
    r = evaluate(raw, until)
    out = {"data": src, "rule": RULE, "result": r["original"],
           "roll_cost_fix": {"note": "원본 교체 비용 버그(week03/strategies.py 81행)를 고친 경우",
                             "손익_usd": r["corrected"]["손익_usd"], "샤프(연환산)": r["corrected"]["샤프(연환산)"],
                             "최대낙폭_usd": r["corrected"]["최대낙폭_usd"]},
           "rolls_recent": r["rolls_recent"], "position_last_close": r["position_last_close"]}
    if not fresh:
        out["reference"] = {"file": SUMMARY, **compare(r["original"], REFERENCE, KEYS)}
    else:
        out["note"] = "원래 주차 끝(11/04) 이후가 추가 검증 구간이다"
    return out


def signal():
    """마지막 완성 일봉 종가와 252거래일 전 종가 비교. 연결 일봉을 받아 원본과 같은 교체 조정을 한다"""
    code, raw = fetch()
    today = date.today().isoformat()
    d = daily(raw, today)  # 오늘 봉은 진행 중일 수 있어 뺀다 (한국 시간 기준 날짜)
    px = adjust(d, roll_days(d))
    c = [b["close"] for b in px]
    if len(c) <= LOOKBACK:
        return {"symbol": code, "side": None, "reason": "일봉 부족"}
    now, ago = c[-1], c[-1 - LOOKBACK]
    sd = (now > ago) - (now < ago)
    return {"symbol": code, "product": "ZN", "as_of": px[-1]["date"], "close_adj": round(now, 4),
            "close_adj_252d_ago": round(ago, 4), "date_252d_ago": px[-1 - LOOKBACK]["date"],
            "target_position": {1: "long 1", -1: "short 1", 0: "flat"}[sd],
            "reason": f"교체 조정 종가 {now:.4f} {'>' if sd > 0 else '<' if sd < 0 else '='} 252거래일 전 {ago:.4f}",
            "action": "보유 포지션이 목표와 다르면 다음 거래일 장중에 맞춘다 (원본은 시가 체결 가정)",
            "preview_example": f'preview {"buy" if sd > 0 else "sell"} ZN 1 --reason "{NAME} {px[-1]["date"]}"' if sd else None}


def selfcheck():
    d = [{"date": f"2026-01-0{i + 5}", "open": o, "high": max(o, c), "low": min(o, c), "close": c}
         for i, (o, c) in enumerate([(100, 101), (101, 102), (103, 103), (103, 103), (103, 103)])]
    a = adjust(d, {d[2]["date"]})  # 갭 1 → 앞의 봉에 +1
    assert a[2]["open"] - a[1]["close"] == 0 and a[0]["close"] == 102
    usd, _ = pnl(a, [1, 0, 0, 0, 0], {d[2]["date"]})
    assert round(sum(usd), 4) == round(POINT_USD - 2 * SIDE_COST, 4), usd
    r = backtest()["reference"]
    assert r["same"], r
