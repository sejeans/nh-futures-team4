# nhf curve: 한국, 미국 국채선물 커브를 한 번에 읽는다. 주문하지 않는다
#   한국 KTB3, KTB10, KTB30: 선물 가격에서 내재 금리를 구한다 (기준물 = 표면금리 5%, 6개월 이표, 만기 n년 가상 국채.
#     3, 10년은 4주차 week04/explore.py, 30년은 KRX 30년 국채선물 명세 global.krx.co.kr GLB0201040506)
#   미국 ZT, ZF, ZN, ZB: 가격 변화만 준다. 금리로 바꾸려면 최저가 인도 국채(CTD)와 전환계수가 필요한데 API 에 없다
#   --signals: 4주차 3년:10년 스프레드 z(1분봉을 하루씩 받아 약 30초), 5주차 10년 반전 신호
from .strategies import ktb_spread
from . import core

KR = {"KTB3": 3, "KTB10": 10, "KTB30": 30}
US = ["ZT", "ZF", "ZN", "ZB"]


def kr_leg(product, years):
    code, _ = core.spec(product)
    q = core.quote(code)
    out = {"product": product, "symbol": code, "last": q["last"], "prev_settle": q["prev_settle"]}
    if q["last"] and q["prev_settle"]:
        y, y0 = ktb_spread.implied_yield(q["last"], years), ktb_spread.implied_yield(q["prev_settle"], years)
        out |= {"yield_pct": round(y * 100, 3), "yield_chg_bp": round((y - y0) * 1e4, 2)}
    return out


def us_leg(product):
    code, v = core.spec(product)
    q = core.quote(code)
    out = {"product": product, "symbol": code, "last": q["last"], "prev_settle": q["prev_settle"], "quote_time_kst": q.get("quote_time_kst")}
    if q["last"] and q["prev_settle"]:
        d = q["last"] - q["prev_settle"]
        out |= {"chg_ticks": round(d / v["tick"], 1), "chg_pct": round(d / q["prev_settle"] * 100, 3)}
    return out


def spread(a, b):
    """b - a 의 금리 차(bp) 와 전일 정산 대비 변화. 양수 변화 = 기울기 가팔라짐(steepening)"""
    if "yield_pct" not in a or "yield_pct" not in b:
        return None
    return {"bp": round((b["yield_pct"] - a["yield_pct"]) * 100, 2),
            "chg_bp": round(b["yield_chg_bp"] - a["yield_chg_bp"], 2)}


def curve(signals=False):
    kr = {p: kr_leg(p, n) for p, n in KR.items()}
    out = {"kr": list(kr.values()),
           "kr_spread": {"3y10y": spread(kr["KTB3"], kr["KTB10"]), "10y30y": spread(kr["KTB10"], kr["KTB30"])},
           "us": [us_leg(p) for p in US],
           "note": "한국 금리는 선물 가격의 내재 금리(5% 반기 이표 기준물). 미국은 CTD 정보가 없어 가격 변화만. 가격 상승 = 금리 하락"}
    if signals:
        from .strategies import ktb10_reversal
        out["signals"] = {"ktb_spread": ktb_spread.signal(), "ktb10_reversal": ktb10_reversal.signal()}
    return out


def selfcheck():
    a = {"yield_pct": 3.0, "yield_chg_bp": 1.0}
    b = {"yield_pct": 3.25, "yield_chg_bp": 3.0}
    assert spread(a, b) == {"bp": 25.0, "chg_bp": 2.0} and spread(a, {}) is None
    for n in KR.values():  # 가격 100 근처에서 내재 금리가 5% 근처, 가격 → 금리 → 가격이 원래대로
        y = ktb_spread.implied_yield(100.0, n)
        assert abs(y - 0.05) < 1e-6 and abs(ktb_spread.price(y, n) - 100.0) < 1e-9
    return "curve selfcheck 통과"
