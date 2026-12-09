# 6주차 전략: 2주차 코스닥150 볼린저 + 위험관리 (실전 규칙 = 시나리오 5)
# 원본: week06/risk.py (규칙), week06/backtest06.py signals·run·summary (백테스트), week06/data06.py load (분봉 이어 붙이기),
#       week06/trade06.py LIVE = Rules(stop_touch=True, limit="worst", lots=2, split=True) (11/22 세진 결정)
# 진입과 중심선 청산은 2주차 그대로(당일 봉 20개 대기). 위험관리 규칙과 상수는 원본 그대로 옮겼고, 백테스트는 pandas 없이 다시 짰다.
# week06/results/bt_summary.json 의 시나리오 5 두 구간과 대조한다
import math
from datetime import date

from . import DATA, compare, mean, occurs
from . import kq150_bollinger as B

NAME = "kq150_risk"
WEEK = 6
TITLE = "코스닥150 볼린저(2주차) + 위험관리: 손절가 닿으면 즉시, 다음 손절까지 포함한 일일 한도, 2계약 중 1계약 중심선 분할 청산"
SOURCE = ["week06/risk.py", "week06/backtest06.py", "week06/data06.py", "week06/trade06.py"]
SUMMARY = "week06/results/bt_summary.json"
HEADLINE = "결정 구간(9/11~10/30) 62회 +36.0만원, 확인 구간(11/02~11/20) 22회 -104.4만원. 확인 구간은 모든 규칙 조합에서 손실"

# ---- 원본 그대로 (week06/risk.py) ----
TICK, MULT = 0.1, 10_000
FEE_PER_LOT = 2_400               # 1계약 왕복 수수료 (2주차 10/26 실측)
STOP_TICKS = 77
LOSS_LIMIT_PER_LOT = 154_000
EXIT_AT = "15:25"
LOTS = 2                          # 실전 규칙: 2계약, 분할 청산, 손절 즉시 판정, 한도 사전 확인
SLIP = 1 * TICK
WARMUP = 20


def stop_price(side, entry, stage):
    """stage 0: 진입가에서 77틱 불리 / stage 1(분할 청산 뒤): 진입가 (본전)"""
    return round(entry - side * STOP_TICKS * TICK, 1) if stage == 0 else entry


def worst_loss(lots):
    """다음 거래가 손절될 때의 손실 추정: 손절 폭 + 진입, 청산 슬리피지 각 1틱 + 수수료"""
    return lots * ((STOP_TICKS + 2) * TICK * MULT + FEE_PER_LOT)


def entry_allowed(pnl_today, lots=LOTS):
    """limit='worst': 다음 거래가 손절돼도 한도 안일 때만 진입"""
    return pnl_today - worst_loss(lots) >= -LOSS_LIMIT_PER_LOT * lots
# ---- 원본 끝 ----


RULE = {"base": "kq150_bollinger (당일 봉 20개 대기)", "lots": LOTS, "stop": f"{STOP_TICKS}틱, 1분봉 고가/저가가 닿으면 즉시",
        "daily_limit": f"{LOSS_LIMIT_PER_LOT:,}원 × 계약 수, 다음 손절 포함 사전 확인", "split": "중심선에서 절반, 나머지는 본전 손절, 반대 밴드 또는 15:25",
        "fee_per_lot": FEE_PER_LOT}
DIR = "kq150"  # 2주차 저장본 + 6주차 저장본 (원본 data06.load 와 같은 파일, 같은 순서. gzip 압축)
FILES = {m: sorted(p.name for p in (DATA / DIR).glob(f"week02_bars_A066C000_{m}m_*.json.gz"))
         + sorted(p.name for p in (DATA / DIR).glob(f"week06_bars_A066C000_{m}m_*.json.gz")) for m in (1, 5)}
PERIODS = {"결정 9/11~10/30": ("2026-09-11", "2026-10-30"), "확인 11/02~11/20": ("2026-11-02", "2026-11-20")}
REFERENCE = {  # bt_summary.json 시나리오 '5 2계약 분할 청산'
    "결정 9/11~10/30": {"거래": 62, "승률": 0.597, "손익": 360400, "평균이익": 107875, "평균손실": -145240,
                     "최대낙폭": -1060800, "최악의 날": -278400, "한도 초과일": 0,
                     "청산": {"15:25": 14, "반대 밴드": 11, "본전": 20, "손절": 44, "중심선": 35}},
    "확인 11/02~11/20": {"거래": 22, "승률": 0.409, "손익": -1043600, "평균이익": 99533, "평균손실": -149184,
                      "최대낙폭": -1411200, "최악의 날": -160800, "한도 초과일": 0,
                      "청산": {"15:25": 4, "반대 밴드": 2, "본전": 6, "손절": 24, "중심선": 8}},
}
KEYS = list(REFERENCE["결정 9/11~10/30"])


def load(minutes):
    """원본 data06.load: 파일 순서대로 이어 붙이고 같은 시각은 나중 파일 값. 15:45 이후 봉 제외"""
    rows = [o for f in FILES[minutes] for o in occurs(DATA / DIR / f)]
    return [b for b in B.bars(rows, minutes) if b["t"].strftime("%H:%M") <= "15:45"]


def signals(b5):
    """2주차 신호 + 반대편 밴드 도달 (분할 청산 뒤 나머지 청산용)"""
    sig = B.signals(b5, warmup=WARMUP)
    out = {}
    for b in b5:
        entry, xl, xs, band = sig[b["close_t"]]
        far_l = band is not None and b["close"] >= band[1]
        far_s = band is not None and b["close"] <= band[2]
        out[b["close_t"]] = {"entry": entry, "near": {1: xl, -1: xs}, "far": {1: far_l, -1: far_s}}
    return out


def run(b1, sig):
    """원본 backtest06.run (실전 규칙 경로만)"""
    legs, by_day = [], {}
    for b in b1:
        if not b["auction"]:
            by_day.setdefault(b["day"], []).append(b)
    for day, g in by_day.items():
        side, lots, stage, pnl = 0, 0, 0, 0.0
        e_t = e_px = tid = None
        for b in g:
            t, o, h, lo, c = b["close_t"], b["open"], b["high"], b["low"], b["close"]
            hm = t.strftime("%H:%M")
            s = sig.get(t)
            if side:
                exits = []
                sp = stop_price(side, e_px, stage)
                if hm >= EXIT_AT:
                    exits.append((lots, c, "15:25"))
                elif side * ((lo if side > 0 else h) - sp) <= 1e-9:
                    exits.append((lots, min(o, sp) if side > 0 else max(o, sp), "손절" if stage == 0 else "본전"))
                elif stage == 0 and s and s["near"][side]:
                    exits.append((lots // 2, c, "중심선"))
                elif stage == 1 and s and s["far"][side]:
                    exits.append((lots, c, "반대 밴드"))
                for n, px, why in exits:
                    x_px = round(px - side * SLIP, 1)
                    krw = round(side * (x_px - e_px) * MULT * n - FEE_PER_LOT * n)
                    legs.append({"day": day, "trade": tid, "side": side, "lots": n, "entry_t": e_t, "entry_px": e_px,
                                 "exit_t": t, "exit_px": x_px, "reason": why, "krw": krw})
                    pnl += krw
                    lots -= n
                    if why == "중심선" and lots:
                        stage = 1
                if not lots:
                    side = 0
                continue
            sd = s["entry"] if s else 0
            if sd and B.ENTRY_FROM <= hm < B.ENTRY_UNTIL and entry_allowed(pnl):
                side, lots, stage = sd, LOTS, 0
                e_t, e_px, tid = t, round(c + sd * SLIP, 1), f"{t:%m%d %H:%M}"
    return legs


def summary(legs, days):
    if not legs:
        return {"거래": 0, "손익": 0}
    tr = {}
    for x in legs:
        d = tr.setdefault(x["trade"], {"krw": 0, "day": x["day"]})
        d["krw"] += x["krw"]
    k = [v["krw"] for v in tr.values()]
    daily = {d: 0 for d in days}
    for v in tr.values():
        daily[v["day"]] = daily.get(v["day"], 0) + v["krw"]
    win, loss = [v for v in k if v > 0], [v for v in k if v <= 0]
    eq, peak, mdd = 0, 0, 0
    for v in k:
        eq += v
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    by_leg_day, reasons = {}, {}
    for x in legs:
        by_leg_day[x["day"]] = by_leg_day.get(x["day"], 0) + x["krw"]
        reasons[x["reason"]] = reasons.get(x["reason"], 0) + x["lots"]
    return {"거래": len(tr), "승률": round(len(win) / len(tr), 3), "손익": int(sum(k)),
            "평균이익": int(mean(win)) if win else 0, "평균손실": int(mean(loss)) if loss else 0, "최대낙폭": int(mdd),
            "최악의 날": int(min(daily.values())),
            "한도 초과일": sum(v < -LOSS_LIMIT_PER_LOT * LOTS for v in by_leg_day.values()),
            "청산": dict(sorted(reasons.items()))}


def backtest(fresh=False):
    if fresh:
        return {"error": "--fresh 미지원: 코스닥150 12월물 최종거래일 12/10 로 월물이 바뀐다", "hint": "원본 데이터 재현은 --fresh 없이"}
    b1, b5 = load(1), load(5)
    legs = run(b1, signals(b5))
    by, ref = {}, {}
    for per, (s, e) in PERIODS.items():
        days = sorted({b["day"] for b in b1 if s <= b["day"] <= e})
        by[per] = summary([x for x in legs if s <= x["day"] <= e], days)
        ref[per] = compare(by[per], REFERENCE[per], KEYS)
    return {"data": [f"strategies/data/{DIR}/{f}" for m in (1, 5) for f in FILES[m]], "rule": RULE, "periods": PERIODS,
            "by_period": by, "reference": {"file": SUMMARY, **ref}}


def signal():
    """진입 신호는 2주차와 같다(당일 봉 20개 대기). 위험관리 값을 덧붙인다"""
    out = B.signal()
    out.pop("preview_example", None)
    out.update({"lots": LOTS, "stop_ticks": STOP_TICKS, "daily_limit_krw": LOSS_LIMIT_PER_LOT * LOTS,
                "worst_loss_next_trade_krw": worst_loss(LOTS),
                "risk_rule": "오늘 실현 손익 - 다음 손절 손실 추정이 한도 안일 때만 진입. 중심선에서 1계약, 나머지는 본전 손절"})
    if out.get("side"):
        out["preview_example"] = f'preview {out["side"]} KQ150 {LOTS} --reason "{NAME} {out["bar_close"]}"'
    return out


def selfcheck():
    s = STOP_TICKS * TICK
    assert stop_price(1, 1000, 0) == round(1000 - s, 1) and stop_price(-1, 1000, 1) == 1000
    assert worst_loss(1) == 81_400 and entry_allowed(0, 1) and not entry_allowed(-81_400, 1)
    r = backtest()["reference"]
    assert all(r[p]["same"] for p in PERIODS), r
