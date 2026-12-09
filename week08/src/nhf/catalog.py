# 종목표: 상품 목록(사람이 정함)과 월물별 명세(API 가 정함)
# 사람이 정하는 것: 어떤 상품을 다룰지, 별칭, 사용자 문장에서 상품을 찾는 정규식
# API 가 정하는 것: 근월물 코드, 승수, 호가 단위, 1틱 금액, 통화, 최종거래일, 거래 시간
#   국내: price(승수 mltplr, 최종거래일 lst_trd_dt, 거래량), product-detail(호가 단위, 거래 시간)
#         product-detail 의 거래승수와 틱가치는 0 으로 와서 쓰지 않는다 (2주차 오류 제보 2, 2026-12-05 재확인)
#   해외: product-detail(틱 크기, 틱값, 통화, 거래소), product-expiry(만기, 최초통지일), market-operations(거래 시간), price
# nhf symbols --refresh 가 API 를 조회해 symbols.json 을 다시 쓴다 (저장소: src/nhf/, 설치본: ~/.nhf/). 응답 원본은 results/products/refresh_*.json
# 평소에는 symbols.json 만 읽는다 (API 호출 없음, 저장소만 받아도 같은 종목표)
#
# 근월물 고르기: 최종거래일(해외는 최초통지일과 만기 중 이른 날)이 ROLL_DAYS 일 넘게 남았고 매수, 매도 호가가 있는 월물 중
#   거래량이 가장 많은 것. 거래량이 같으면(장 시작 전 0) 만기가 가까운 것
#   2026-12-01 ZNZ26(최초통지일 11/30 지남) 모의 시세가 빈 값으로 온 사례 때문에 호가 유무도 본다
import json
import re
from datetime import date, datetime, timedelta

from . import client as api

FILE = api.config_file("symbols.json")
ROLL_DAYS = 2
MONTH_CODE_D = "123456789ABC"        # 국내 월 코드 (A016C000 = 코스피200 2026년 12월)
MONTH_CODE_O = "FGHJKMNQUVXZ"        # 해외 월 코드 (ZNH27 = 2027년 3월)
QUARTER = (3, 6, 9, 12)

# 순서가 intent 의 종목 찾기 순서다: 긴 이름, 마이크로, 미국 국채를 먼저 (찾은 부분은 지우고 다음 상품을 찾는다)
# label: 표시 이름(없으면 API 품목명). 국채는 한국, 미국을 이름에 넣는다: API 이름 "10년국채선물"과 "미국 10년 국채"가 비슷해 모델이 "미국 10년 국채선물" 을 KTB10 으로 조회 (2026-12-05 회귀 평가 q06 3/3)
# pd: 국내 product-detail 의 품목명. months: 상장 월. orderable: False 면 조회만 (1계약 금액이 주문당 금액 한도를 넘음)
PRODUCTS = [
    # 해외 (CME)
    {"key": "ZT", "market": "overseas", "root": "ZT", "months": QUARTER, "label": "미국 2년 국채선물", "alias": ["ZT", "미국2년"],
     "re": r"\bZT\b|미국\s*2\s*년"},
    {"key": "ZF", "market": "overseas", "root": "ZF", "months": QUARTER, "label": "미국 5년 국채선물", "alias": ["ZF", "미국5년"],
     "re": r"\bZF\b|미국\s*5\s*년"},
    {"key": "ZN", "market": "overseas", "root": "ZN", "months": QUARTER, "label": "미국 10년 국채선물", "alias": ["ZN", "미국10년"],
     "re": r"\bZN\b|미국\s*10\s*년"},
    {"key": "ZB", "market": "overseas", "root": "ZB", "months": QUARTER, "label": "미국 30년 국채선물", "alias": ["ZB", "미국30년"],
     "re": r"\bZB\b|미국\s*30\s*년"},
    {"key": "MES", "market": "overseas", "root": "MES", "months": QUARTER, "alias": ["MES", "마이크로S&P"],
     "re": r"\bMES\b|마이크로\s*(?:미니\s*)?S&P"},
    {"key": "MNQ", "market": "overseas", "root": "MNQ", "months": QUARTER, "alias": ["MNQ", "마이크로나스닥"],
     "re": r"\bMNQ\b|마이크로\s*(?:미니\s*)?나스닥"},
    {"key": "MCL", "market": "overseas", "root": "MCL", "months": tuple(range(1, 13)), "alias": ["MCL", "마이크로원유"],
     "re": r"\bMCL\b|마이크로\s*(?:WTI|원유|크루드)"},
    {"key": "MGC", "market": "overseas", "root": "MGC", "months": (2, 4, 6, 8, 10, 12), "alias": ["MGC", "마이크로금"],
     "re": r"\bMGC\b|마이크로\s*금"},
    {"key": "ES", "market": "overseas", "root": "ES", "months": QUARTER, "alias": ["ES", "S&P500"],
     "re": r"\bES\b|S&P\s*500|에스앤피", "orderable": False},
    {"key": "NQ", "market": "overseas", "root": "NQ", "months": QUARTER, "alias": ["NQ", "나스닥"],
     "re": r"\bNQ\b|나스닥", "orderable": False},
    {"key": "CL", "market": "overseas", "root": "CL", "months": tuple(range(1, 13)), "alias": ["CL", "WTI", "원유"],
     "re": r"\bCL\b|WTI|원유"},
    {"key": "GC", "market": "overseas", "root": "GC", "months": (2, 4, 6, 8, 10, 12), "alias": ["GC", "금선물"],
     "re": r"\bGC\b|금\s*선물", "orderable": False},
    {"key": "6E", "market": "overseas", "root": "6E", "months": QUARTER, "alias": ["6E", "유로", "유로화"],
     "re": r"\b6E\b|유로"},
    # 국내 (KRX). 5년 국채선물(66)은 모의 호가가 0 이라 넣지 않았다 (2026-12-05 A666C000 매수, 매도 호가 0, 거래량 1)
    {"key": "USD", "market": "domestic", "root": "75", "months": tuple(range(1, 13)), "pd": "미국달러선물(USD)",
     "alias": ["USD", "달러선물", "미국달러"], "re": r"\bUSD\b|달러\s*선물|미국\s*달러"},  # '1,000달러' 는 종목이 아니다
    {"key": "MINI", "market": "domestic", "root": "05", "months": tuple(range(1, 13)), "pd": "미니 코스피200선물",
     "alias": ["MINI", "미니코스피"], "re": r"\bMINI\b|미니\s*코스피"},
    {"key": "KOSPI200", "market": "domestic", "root": "01", "months": QUARTER, "pd": "코스피200선물",
     "alias": ["KOSPI200", "K200", "코스피200", "코스피"], "re": r"KOSPI\s*200|\bK200\b|코스피(?:\s*200)?"},
    {"key": "KQ150", "market": "domestic", "root": "06", "months": QUARTER, "pd": "코스닥150선물",
     "alias": ["KQ150", "코스닥150", "코스닥"], "re": r"KQ150|코스닥(?:\s*150)?"},
    {"key": "KTB30", "market": "domestic", "label": "한국 30년 국채선물", "root": "70", "months": QUARTER, "pd": "30년국채선물(30KTB)",
     "alias": ["KTB30", "30년", "30년물"], "re": r"KTB30|30\s*년"},
    {"key": "KTB10", "market": "domestic", "label": "한국 10년 국채선물", "root": "67", "months": QUARTER, "pd": "10년국채선물(10KTB)",
     "alias": ["KTB10", "10년", "10년물"], "re": r"KTB10|10\s*년"},
    {"key": "KTB3", "market": "domestic", "label": "한국 3년 국채선물", "root": "65", "months": QUARTER, "pd": "3년국채선물(KTB)",
     "alias": ["KTB3", "3년", "3년물"], "re": r"KTB3(?!0)|(?<!\d)3\s*년"},
]


def load():
    """symbols.json → {종목코드: 명세}. 순서는 PRODUCTS 순서"""
    if not FILE.exists():
        raise SystemExit(f"{FILE} 이 없다. nhf symbols --refresh 로 만든다")
    data = json.loads(FILE.read_text(encoding="utf-8"))
    return {s["symbol"]: {k: v for k, v in s.items() if k != "symbol"} for s in data["symbols"]}


def meta():
    return {k: v for k, v in json.loads(FILE.read_text(encoding="utf-8")).items() if k != "symbols"}


# ---------- 갱신 (API 호출) ----------
def _months_ahead(months, today, n):
    """오늘 이후 상장 월 n 개: [(연, 월)]"""
    out, y, m = [], today.year, today.month
    while len(out) < n:
        if m in months:
            out.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def domestic_code(root, y, m):
    return f"A{root}{y % 10}{MONTH_CODE_D[m - 1]}000"


def overseas_code(root, y, m):
    return f"{root}{MONTH_CODE_O[m - 1]}{y % 100:02d}"


def _num(x):
    try:
        return float(str(x).strip())
    except ValueError:
        return None


def _d(s):
    s = str(s or "").strip()
    return date(int(s[:4]), int(s[4:6]), int(s[6:8])) if re.fullmatch(r"\d{8}", s) else None


def pick(cands, today, roll_days=ROLL_DAYS):
    """cands: [{"symbol", "last_trade", "bid", "ask", "volume"}] → 고른 것 또는 None. 고른 이유를 "pick" 에 적는다"""
    cut = today + timedelta(days=roll_days)
    ok = [c for c in cands if c["last_trade"] and c["last_trade"] > cut and c["bid"] and c["ask"]]
    if not ok:
        return None
    best = max(ok, key=lambda c: (c["volume"] or 0, -c["last_trade"].toordinal()))
    skipped = [c["symbol"] for c in cands if c not in ok]
    best["pick"] = (f"최종거래일 {roll_days}일 넘게 남고 호가가 있는 월물 중 거래량 최대"
                    + (f" (제외: {', '.join(skipped)})" if skipped else ""))
    return best


def refresh(today=None):
    """API 로 근월물과 명세를 받아 symbols.json 을 다시 쓴다. 바뀐 종목을 돌려준다"""
    today = today or date.today()
    d, o = api.NH(), api.NHOverseas()
    raw = {"domestic_product_detail": d.call(api.D + "product-detail", {})}
    body = {"fut_opt_div_cd": "F", "prd_grp_cd": "", "exch_cd": "", "cur_cd": "", "prd_cd": "", "prd_nm": ""}
    raw["overseas_product_detail"] = o.pages("product-detail", {**body, "sett_cd": ""})
    raw["overseas_market_operations"] = o.pages("market-operations", body)
    pd_d = {r["occurs1_dtl_cd_ko_nm"].strip(): r for r in raw["domestic_product_detail"].get("Occurs1") or []}
    pd_o = {r["occurs1_prd_cd"].strip(): r for r in raw["overseas_product_detail"]}
    mo_o = {r["occurs1_prd_cd"].strip(): r for r in raw["overseas_market_operations"]}
    raw["price"], raw["expiry"] = {}, {}
    out, problems = [], []
    for p in PRODUCTS:
        cands = []
        n = 3 if len(p["months"]) == 4 else 4
        for y, m in _months_ahead(p["months"], today, n):
            if p["market"] == "domestic":
                code = domestic_code(p["root"], y, m)
                r = raw["price"][code] = _safe(d.price, code)
                cands.append({"symbol": code, "last_trade": _d(r.get("lst_trd_dt")), "bid": _num(r.get("bid_pric")),
                              "ask": _num(r.get("ask_pric")), "volume": _num(r.get("trd_qty")),
                              "mult": _num(r.get("mltplr")), "name_api": str(r.get("sym_nm", "")).strip()})
            else:
                code = overseas_code(p["root"], y, m)
                r = raw["price"][code] = _safe(o.price, code)
                e = raw["expiry"][code] = _safe(o.call, api.O + "product-expiry",
                                                {"rem_dy": "400", "sym": code, "fut_opt_div_cd": "F", "nxt_key": ""})
                er = (e.get("Occurs1") or [{}])[0]
                days = [x for x in (_d(er.get("occurs1_fst_ntf_dt")), _d(er.get("occurs1_exp_dt"))) if x]
                cands.append({"symbol": code, "last_trade": min(days) if days else None,
                              "bid": _num(r.get("occurs1_bid_pric")), "ask": _num(r.get("occurs1_ask_pric")),
                              "volume": _num(r.get("occurs1_cum_trd_qty")),
                              "name_api": str(er.get("occurs1_sym_nm", "")).strip()})
        best = pick(cands, today)
        if best is None:
            problems.append(f"{p['key']}: 고를 월물이 없음 ({[c['symbol'] for c in cands]})")
            continue
        out.append(_spec(p, best, pd_d, pd_o, mo_o, problems))
    out = [s for s in out if s]
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    (api.RESULTS / "products").mkdir(parents=True, exist_ok=True)
    src = api.RESULTS / "products" / f"refresh_{stamp}.json"
    src.write_text(json.dumps(api.mask(raw), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    old = {s["product"]: s for s in (json.loads(FILE.read_text(encoding="utf-8"))["symbols"] if FILE.exists() else [])}
    data = {"fetched_at": f"{datetime.now():%Y-%m-%d %H:%M}", "source": str(src.relative_to(api.HOME)).replace("\\", "/"),
            "env": d.env, "rule": f"최종거래일(해외는 최초통지일, 만기 중 이른 날)이 {ROLL_DAYS}일 넘게 남고 호가가 있는 월물 중 거래량 최대",
            "problems": problems, "symbols": out}
    out_file = api.config_target("symbols.json")  # 설치본은 ~/.nhf/symbols.json 에 쓰고 다음 실행부터 그것을 읽는다
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    changed = [{"product": s["product"], "from": old.get(s["product"], {}).get("symbol"), "to": s["symbol"]}
               for s in out if old.get(s["product"], {}).get("symbol") != s["symbol"]]
    return {"file": str(out_file), "source": data["source"], "count": len(out), "changed": changed, "problems": problems}


def _safe(f, *a):
    try:
        return f(*a)
    except api.NHError as e:
        return {"_error": str(e)}


def _spec(p, best, pd_d, pd_o, mo_o, problems):
    base = {"symbol": best["symbol"], "product": p["key"], "alias": p["alias"], "market": p["market"],
            "orderable": p.get("orderable", True), "last_trade": best["last_trade"].isoformat(), "pick": best["pick"]}
    if p["market"] == "domestic":
        r = pd_d.get(p["pd"])
        tick = _num(r and r.get("occurs1_cd_val_inf_1"))
        if not r or not tick or not best["mult"]:
            problems.append(f"{p['key']}: 호가 단위 또는 승수 없음")
            return None
        ym = best["name_api"].split()[-1] if best["name_api"] else ""  # '코스피200 F 202612' → 202612
        ym = f"{ym[:4]}년 {int(ym[4:])}월물" if re.fullmatch(r"\d{6}", ym) else ""
        return {**base, "name": f"{p.get('label', p['pd'])} {ym}".strip(), "tick": tick, "mult": best["mult"], "cur": "KRW",
                "hours": r["occurs1_cd_val_inf_4"].strip(), "settle": r["occurs1_sett_nm"].strip()}
    r, m = pd_o.get(p["root"]), mo_o.get(p["root"], {})
    tick, tv = _num(r and r.get("occurs1_tick_unt")), _num(r and r.get("occurs1_tick_val"))
    if not r or not tick or not tv:
        problems.append(f"{p['key']}: 틱 정보 없음")
        return None
    if r["occurs1_exch_cd"].strip() != "CME":  # client.EXCH 가 FCME 고정이다
        problems.append(f"{p['key']}: CME 가 아님 ({r['occurs1_exch_cd'].strip()})")
        return None
    sym = best["symbol"]
    ym = f"20{sym[-2:]}년 {MONTH_CODE_O.index(sym[-3]) + 1}월물"
    return {**base, "name": f"{p.get('label', r['occurs1_ko_prd_nm'].strip())}(CME) {ym}", "tick": tick,
            "mult": round(tv / tick, 6), "cur": r["occurs1_cur_cd"].strip(),
            "hours": m.get("occurs1_trd_tm_inf", "").strip(), "settle": "현금결제" if r["occurs1_dlv_div"] == "1" else "인수도"}


def selfcheck():
    t = date(2026, 12, 5)
    assert domestic_code("01", 2026, 12) == "A016C000" and domestic_code("65", 2027, 3) == "A6573000"
    assert overseas_code("ZN", 2027, 3) == "ZNH27" and overseas_code("CL", 2027, 1) == "CLF27"
    assert _months_ahead(QUARTER, t, 3) == [(2026, 12), (2027, 3), (2027, 6)]
    c = lambda s, lt, v, b=1.0: {"symbol": s, "last_trade": lt, "bid": b, "ask": b, "volume": v}  # noqa: E731
    # 거래량이 많아도 최종거래일이 2일 안이면 넘긴다 (12/10 만기 코스피200 을 12/09 에 고르지 않음)
    assert pick([c("D", date(2026, 12, 10), 9), c("M", date(2027, 3, 11), 1)], date(2026, 12, 9))["symbol"] == "M"
    assert pick([c("D", date(2026, 12, 10), 9), c("M", date(2027, 3, 11), 1)], t)["symbol"] == "D"
    assert pick([c("D", date(2026, 12, 15), 0, b=None), c("M", date(2027, 3, 16), 0)], t)["symbol"] == "M"  # 호가 없음
    assert pick([c("D", date(2026, 12, 15), 0), c("M", date(2027, 3, 16), 0)], t)["symbol"] == "D"  # 동률은 가까운 월물
    keys = [p["key"] for p in PRODUCTS]
    assert len(keys) == len(set(keys))
    for p in PRODUCTS:  # 별칭은 자기 정규식에 걸려야 한다 (intent 와 spec 이 같은 상품을 가리키게)
        for a in p["alias"]:
            assert re.search(p["re"], a, re.I), (p["key"], a)
    return "catalog ok"
