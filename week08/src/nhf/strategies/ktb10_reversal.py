# 5주차 전략: 10년 국채선물(KTB10) 전일 장중 반전
# 원본: week05/strategy.py (규칙), week05/backtest.py daily_trades·stats (일봉 백테스트), week05/analysis.py build (구간 나누기)
# 규칙 상수와 side, stop_price 는 원본을 그대로 옮겼다. 백테스트는 pandas 를 쓰지 않게 다시 짰고, 원래 수치와 같은지
# backtest() 가 week05/results/backtest_summary.json 의 by_split 과 대조한다
import math
from datetime import date, datetime, timedelta

from .. import core
from . import DATA, compare, daily_bars, mean, occurs, save_raw, stdev

NAME = "ktb10_reversal"
WEEK = 5
TITLE = "10년 국채선물 전일 장중 반전 (어제 시가→종가 반대 방향으로 09:00 진입, 15:30 청산)"
SOURCE = ["week05/strategy.py", "week05/backtest.py", "week05/analysis.py"]
SUMMARY = "week05/results/backtest_summary.json"
HEADLINE = "시험 구간(2025-01~2026-11-13) 327회 +253.8만원, 샤프 0.33. 유의하지 않음(t 0.45)"

# ---- 원본 그대로 (week05/strategy.py) ----
BETA = -0.155       # analysis_summary.json final_beta
SLIP_PT = 0.01      # 호가 넘기: 시장가 왕복 1틱 (4주차 11/09 수동 왕복 실측)
FEE_PT = 0.0071     # 수수료 왕복: 거래대금의 0.00329% × 2 × 가격 108 (5주차 원본. 수수료표는 정액 3,460원 × 2 = 0.00692, 엔진은 이 값을 쓴다)
COST_PT = SLIP_PT + FEE_PT  # 0.0171 = 1계약 왕복 17,100원
MIN_PREV = 0.11     # |BETA × 어제 장중| ≥ 왕복 비용 → |어제 장중| ≥ 0.110
STOP_PT = 0.50      # 진입가 대비 손절 폭(포인트) = 1계약 50만원
ENTRY_TM = "09:00"
EXIT_TM = "15:30"
QTY = 1
RULE = {"BETA": BETA, "MIN_PREV": MIN_PREV, "STOP_PT": STOP_PT, "COST_PT": COST_PT, "entry": ENTRY_TM, "exit": EXIT_TM}


def side(prev_intra):
    """+1 매수 / -1 매도 / 0 없음. prev_intra = 어제 시가→종가 (가격 포인트)"""
    if prev_intra is None or math.isnan(prev_intra):
        return 0
    if abs(prev_intra) < MIN_PREV - 1e-9:
        return 0
    return -1 if prev_intra > 0 else 1


def stop_price(side_, entry_px):
    if STOP_PT is None or not side_:
        return None
    return round(entry_px - side_ * STOP_PT, 2)
# ---- 원본 끝 ----


# 구간 (week05/analysis.py). 시험 구간 끝 이후는 --fresh 에서만 생기는 추가 검증 구간
FIT_END, VAL_END, TEST_END = "2024-01-01", "2025-01-01", "2026-11-14"
KRW = 1_000_000
TICK = 0.01
RAW = "daily_A676C000_cont_20261116_1025.json.gz"  # 5주차가 11/16 에 받은 연결 일봉 원본 (week05/results/ 의 파일을 gzip 으로 압축)
REFERENCE = {  # week05/results/backtest_summary.json by_split
    "fit": {"days": 492, "trades": 396, "long": 187, "short": 209, "hit": 0.571, "total_krw": 26718400,
            "per_trade_krw": 67470, "stopped": 75, "sharpe_annual": 2.19, "max_drawdown_krw": -4018900},
    "val": {"days": 244, "trades": 159, "long": 67, "short": 92, "hit": 0.547, "total_krw": 1171100,
            "per_trade_krw": 7365, "stopped": 7, "sharpe_annual": 0.38, "max_drawdown_krw": -3160300},
    "test": {"days": 454, "trades": 327, "long": 170, "short": 157, "hit": 0.517, "total_krw": 2538300,
             "per_trade_krw": 7762, "stopped": 35, "sharpe_annual": 0.33, "max_drawdown_krw": -5352100},
}
KEYS = list(REFERENCE["fit"])


def split_of(d):
    return "fit" if d < FIT_END else "val" if d < VAL_END else "test" if d < TEST_END else "after"


def table(bars):
    """원본 build() 의 KTB 부분: 날짜별 장중 변동과 전일 장중. 첫날은 전일이 없어 뺀다"""
    rows, prev = [], None
    for b in bars:
        intra = b["close"] - b["open"]
        if prev is not None:
            rows.append({**b, "prev_intra": prev, "split": split_of(b["date"])})
        prev = intra
    return rows


def trades(rows, stop=STOP_PT):
    """원본 daily_trades: 시가 진입, 종가 청산. 고가·저가가 손절가에 닿은 날은 손절가에서 1틱 불리하게 청산(보수적)"""
    out = []
    for r in rows:
        sd = side(r["prev_intra"])
        if not sd:
            continue
        entry, exit_, hit = r["open"], r["close"], False
        if stop is not None and ((sd > 0 and r["low"] <= entry - stop) or (sd < 0 and r["high"] >= entry + stop)):
            exit_, hit = entry - sd * (stop + TICK), True
        pnl_pt = sd * (exit_ - entry) - COST_PT
        out.append({"date": r["date"], "split": r["split"], "side": sd, "prev_intra": round(r["prev_intra"], 4),
                    "entry": entry, "exit": round(exit_, 4), "stopped": hit, "pnl_pt": pnl_pt,
                    "pnl_krw": round(pnl_pt * KRW)})
    return out


def stats(t, days):
    """원본 stats: 거래 안 한 날은 0원으로 넣어 일별 손익의 샤프와 최대 낙폭을 구한다"""
    if not t:
        return {"days": len(days), "trades": 0}
    by = {x["date"]: x["pnl_krw"] for x in t}
    daily = [by.get(d, 0.0) for d in days]
    eq, peak, mdd = 0.0, -math.inf, 0.0
    for v in daily:
        eq += v
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    sd = stdev(daily) if len(daily) > 1 else 0
    return {"days": len(days), "trades": len(t), "long": sum(x["side"] > 0 for x in t),
            "short": sum(x["side"] < 0 for x in t), "hit": round(mean([x["pnl_pt"] > 0 for x in t]), 3),
            "total_krw": int(sum(x["pnl_krw"] for x in t)), "per_trade_krw": int(mean([x["pnl_krw"] for x in t])),
            "stopped": sum(x["stopped"] for x in t),
            "sharpe_annual": round(mean(daily) / sd * math.sqrt(250), 2) if sd else None,
            "max_drawdown_krw": int(mdd)}


def fetch():
    """연결 일봉 전체 (week05/fetch_data.py ktb_daily 와 같은 호출). nxt_key 를 따라가다 새 날짜가 없으면 멈춘다"""
    code = core.spec("KTB10")[0]
    c = core.client("domestic")
    out, seen, key = [], set(), "99999999"
    for _ in range(20):
        r = c.call(core.D + "chart-daily", {"nght_tp": "1", "sym": code, "inq_strt_dt": "00000000",
                                            "inq_ed_dt": "99999999", "req_qty": "9999", "cidx_yn": "1",
                                            "nxt_key": key, "fut_cidx_exp_mod": "0"})
        new = [o for o in (r.get("Occurs1") or []) if o["occurs1_ref_dt"] not in seen]
        if not new:
            break
        out += new
        seen |= {o["occurs1_ref_dt"] for o in new}
        key = (r.get("nxt_key") or "").strip()
        if not key or set(key) <= {"9"}:
            break
    return out


def backtest(fresh=False):
    if fresh:
        raw = fetch()
        src = str(save_raw("ktb10_daily_cont", raw))
        today = date.today().isoformat()
        bars = [b for b in daily_bars(raw) if b["date"] < today]  # 오늘 봉은 장중이면 미완성
    else:
        src = f"strategies/data/{RAW}"
        bars = [b for b in daily_bars(occurs(DATA / RAW)) if b["date"] < TEST_END]
    rows = table(bars)
    t = trades(rows)
    splits = ("fit", "val", "test", "after") if fresh else ("fit", "val", "test")
    by = {sp: stats([x for x in t if x["split"] == sp], [r["date"] for r in rows if r["split"] == sp]) for sp in splits}
    out = {"data": src, "period": f"{rows[0]['date']} ~ {rows[-1]['date']}", "rule": RULE,
           "splits": {"fit": f"~{FIT_END} 학습", "val": f"~{VAL_END} 검증", "test": f"~{TEST_END} 시험",
                      **({"after": f"{TEST_END}~ 원래 주차 이후 (추가 검증)"} if fresh else {})},
           "by_split": by}
    if not fresh:
        out["reference"] = {"file": SUMMARY, **{sp: compare(by[sp], REFERENCE[sp], KEYS) for sp in REFERENCE}}
    out["last_trades"] = [{k: x[k] for k in ("date", "side", "prev_intra", "entry", "exit", "stopped", "pnl_krw")}
                          for x in t[-5:]]
    return out


def signal():
    """오늘 신호: 어제(오늘 이전 마지막 일봉) 장중 변동으로 방향을 정한다. 진입은 09:00, 청산은 15:30"""
    code, v = core.spec("KTB10")
    today = f"{date.today():%Y%m%d}"
    bars = [b for b in core.bars("KTB10", "1d", 5) if b["ref_dt"] < today]
    if not bars:
        return {"symbol": code, "side": None, "reason": "전일 일봉 없음"}
    y = bars[0]  # 최신순
    o, c = float(y["open_pric"]), float(y["close_pric"])
    prev = round(c - o, 4)
    sd = side(prev)
    out = {"symbol": code, "product": "KTB10", "name": v["name"], "prev_day": y["ref_dt"], "prev_open": o,
           "prev_close": c, "prev_intra": prev, "threshold": MIN_PREV,
           "side": {1: "buy", -1: "sell", 0: None}[sd], "qty": QTY if sd else 0,
           "entry_time": ENTRY_TM, "exit_time": EXIT_TM, "stop_pt": STOP_PT,
           "reason": (f"어제 장중 {prev:+.2f} (|변동| {abs(prev):.2f} ≥ {MIN_PREV}) → 반대 방향" if sd
                      else f"어제 장중 {prev:+.2f}, |변동| {abs(prev):.2f} < {MIN_PREV} → 거래 없음")}
    now = datetime.now()
    d = now.date() if now.strftime("%H:%M") < EXIT_TM else now.date() + timedelta(days=1)
    while d.weekday() >= 5:  # 주말이면 다음 월요일 (공휴일은 보지 않는다)
        d += timedelta(days=1)
    out["for_session"] = d.isoformat()
    if d == now.date() and now.strftime("%H:%M") > ENTRY_TM:
        out["warn"] = f"오늘 진입 시각 {ENTRY_TM} 이 지났다"
    if sd:
        out["preview_example"] = f'preview {out["side"]} KTB10 {QTY} --reason "{NAME} 신호 {y["ref_dt"]} 장중 {prev:+.2f}"'
    return out


def selfcheck():
    assert side(0.20) == -1 and side(-0.15) == 1
    assert side(0.10) == 0 and side(-0.109) == 0 and side(0.11) == -1 and side(float("nan")) == 0
    assert stop_price(1, 108.0) == 107.5 and stop_price(-1, 108.0) == 108.5
    rows = table([{"date": "2025-01-02", "open": 100, "high": 100.5, "low": 99.8, "close": 100.2},
                  {"date": "2025-01-03", "open": 100.2, "high": 100.3, "low": 99.6, "close": 99.9}])
    t = trades(rows)  # 어제 +0.2 → 매도, 고가 100.3 < 손절 100.7 → 종가 청산, 0.3 - 0.0171
    assert len(t) == 1 and t[0]["side"] == -1 and not t[0]["stopped"] and t[0]["pnl_krw"] == 282900
    r = backtest()["reference"]
    assert all(r[sp]["same"] for sp in REFERENCE), r
