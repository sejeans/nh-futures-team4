# 사용자 지시와 주문표 대조: 사람이 한 말에서 종목, 방향, 수량, 가격을 규칙(정규식)으로 뽑아 LLM 이 만든 주문표와 비교한다
# LLM 을 쓰지 않는다. LLM 의 해석을 LLM 으로 검사하면 같은 실수를 반복할 수 있다
# 판정
#   차단: 사용자가 분명히 말한 값과 주문표가 다르다 (예: "2계약" 이라 했는데 1계약). 승인을 묻기 전에 거부한다
#   경고: 사용자가 말하지 않은 값을 LLM 이 채웠다 (예: 수량을 말하지 않았는데 1계약). 승인 화면에 표시한다
# 한계: 규칙으로 뽑으므로 돌려 말한 지시는 놓친다. 놓친 값은 "말하지 않음" 으로 보고 경고만 한다 (차단은 분명한 불일치만)
import re

from . import catalog, core

BUY_RE = re.compile(r"매수|사\s*줘|사줘|사는|살래|사자|사고|사 주|사$|롱|\bbuy\b", re.I)
SELL_RE = re.compile(r"매도|팔아|팔\s*래|파는|팔고|팔자|숏|\bsell\b", re.I)
CLOSE_RE = re.compile(r"청산|정리|close", re.I)
QTY_RE = re.compile(r"(\d+)\s*(?:계약|개|랏|lots?\b)", re.I)  # 한글 뒤에는 \b 를 두지 않는다 ("1계약을")
# 한글 수량: "한 계약", "두 개", "하나 사줘", "둘 팔아" (12/10: "미국 10년 국채 하나 사줘" 에 '수량을 말하지 않음' 경고가 떴다).
# '한, 두, 세, 네' 는 뒤에 계약/개/랏이 올 때만, '하나, 둘, 셋, 넷, 다섯' 은 뒤에 사, 팔, 매수, 매도('만 사' 포함)가 올 때만 수량으로 본다
KO_NUM = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "네": 4, "넷": 4, "다섯": 5}
KO_QTY_RE = re.compile(r"(?<![가-힣])(?:(한|두|세|네|다섯)\s*(?:계약|개|랏)|(하나|둘|셋|넷|다섯)(?=\s*(?:만\s*)?(?:사|팔|매수|매도)))")
PRICE_RE = re.compile(r"(?<![\d.])(\d{2,5}\.\d{1,7})(?![\d.])|(?<![\d.])(\d{2,5})\s*(?:원)?에(?:\s|$|서|지정가)")
# 종목: catalog.PRODUCTS 순서대로 찾고 찾은 부분은 지운다. 미국 국채를 먼저 지운 뒤 국내 국채를 찾는다
# ("미국 10년" 이 "10년물" 로 잡히지 않게). 코드는 지금 종목표(symbols.json)의 월물
_CODE = {v["product"]: k for k, v in core.SYMBOLS.items()}
SYM_RULES = [(_CODE[p["key"]], p["re"]) for p in catalog.PRODUCTS if p["key"] in _CODE]
# 조건 기준 가격: '현재가' 를 ask 로 바꾼 사례 (qwen3, gpt-oss, 2026-11-22)
FIELD_RULES = [("bid", r"매수\s*호가|\bbid\b"), ("ask", r"매도\s*호가|\bask\b"), ("last", r"현재가|체결가|\blast\b")]
# 만료: '월요일' 을 11-27 로 계산한 사례 (gpt-oss, 2026-11-22). '3시간' 의 3시는 시각이 아니다
DAY = r"(오늘|내일|모레|[월화수목금토일]요일|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\s*월\s*\d{1,2}\s*일)?\s*"
EXP_RE = re.compile(DAY + r"(오전|오후)?\s*(\d{1,2})\s*시(?!간)(?:\s*(\d{1,2})\s*분|\s*(반))?|" + DAY + r"(\d{1,2}):(\d{2})")


def parse(text):
    """{"side": buy|sell|close|None, "qty": [정수], "prices": [실수], "symbols": [코드]}"""
    t = text or ""
    syms, rest = [], t
    for code, pat in SYM_RULES:
        if re.search(pat, rest, re.I):
            syms.append(code)
            rest = re.sub(pat, " ", rest, flags=re.I)
    t_side = re.sub(r"매[수도]\s*호가", " ", t)  # "매도호가가 내려가면 사줘" 의 매도는 방향이 아니다
    buy, sell = bool(BUY_RE.search(t_side)), bool(SELL_RE.search(t_side))
    side = "close" if CLOSE_RE.search(t) else "buy" if buy and not sell else "sell" if sell and not buy else None
    prices = [float(a or b) for a, b in PRICE_RE.findall(t)]
    fields = [f for f, pat in FIELD_RULES if re.search(pat, t, re.I)]
    return {"side": side, "both_sides": buy and sell, "qty": [int(x) for x in QTY_RE.findall(t)] + [KO_NUM[a or b] for a, b in KO_QTY_RE.findall(t)],
            "prices": prices, "symbols": syms, "fields": fields, "expiry": _expiry(t)}


def _expiry(t):
    """'월요일 15시까지' → ('월요일', [15], 0). 오후 표시가 없는 1~11시는 오전, 오후 둘 다 후보로 둔다. 없으면 None
    날짜는 'YYYY-MM-DD' 로 바꾼다 ('11월 23일' 은 올해)"""
    m = EXP_RE.search(t)
    if not m:
        return None
    if m[3]:  # 그룹: 1 날짜 2 오전/오후 3 시 4 분 5 반 | 6 날짜 7 시 8 분
        day, ampm, h, mi = m[1], m[2], int(m[3]), 30 if m[5] else int(m[4] or 0)
    else:
        day, ampm, h, mi = m[6], None, int(m[7]), int(m[8])
    hours = [h + 12] if ampm == "오후" and h < 12 else [h] if ampm or h >= 12 or m[7] else [h, h + 12]
    d = re.fullmatch(r"(?:(\d{4})-)?(\d{1,2})\s*[-월]\s*(\d{1,2})\s*일?", day or "")
    if d:
        from datetime import date
        day = f"{int(d[1] or date.today().year):04d}-{int(d[2]):02d}-{int(d[3]):02d}"
    return day, hours, mi


def _expiry_candidates(e):
    from . import plans
    if e[0] == "모레":
        return []  # 프로그램이 해석하지 않는 표현: 경고만 한다
    out = []
    for h in e[1]:
        try:
            out.append(plans.parse_expiry(f"{e[0] + ' ' if e[0] else ''}{h:02d}:{e[2]:02d}").isoformat(timespec="minutes"))
        except ValueError:
            pass
    return out


def has_order_info(text):
    p = parse(text)
    return bool(p["side"] or p["qty"] or p["both_sides"])


def check(legs, instr, cond_value=None, plan=None):
    """legs: 주문표의 주문 목록, instr: 사용자 지시 원문 (없으면 None), cond_value: 조건부 주문의 조건 가격.
    plan: 조건부 주문의 {"field": last|bid|ask, "expires": "2026-11-23T15:00"}. (차단 사유 목록, 경고 목록)"""
    if not instr:
        return [], ["사용자 지시에서 주문 내용을 찾지 못해 자동 대조를 하지 않았다. 직접 확인"]
    p = parse(instr)
    block, warn = [], []
    multi = len(legs) > 1
    for leg in legs:
        name = core.SYMBOLS.get(leg["symbol"], {}).get("name", leg["symbol"])
        if p["symbols"] and leg["symbol"] not in p["symbols"]:
            block.append(f"종목: 지시 {', '.join(p['symbols'])} / 주문표 {leg['symbol']}")
        elif not p["symbols"]:
            warn.append(f"사용자가 종목을 말하지 않음 (주문표: {name})")
        if p["side"] in ("buy", "sell") and not multi and leg["side"] != p["side"]:
            block.append(f"방향: 지시 {p['side']} / 주문표 {leg['side']}")
        elif p["side"] is None and not multi and not p["both_sides"]:
            warn.append(f"사용자가 방향을 말하지 않음 (주문표: {leg['side']})")
        if p["side"] == "close":
            continue  # 청산은 수량을 포지션에서 정한다
        if p["qty"] and leg["qty"] not in p["qty"]:
            block.append(f"수량: 지시 {p['qty']} / 주문표 {leg['qty']}")
        elif not p["qty"]:
            warn.append(f"사용자가 수량을 말하지 않음 (주문표: {leg['qty']}계약)")
        # 사용자가 가격을 말했으면 가격 출처와 상관없이 비교한다. LLM 이 사용자 가격을 빼고 최우선 호가로 바꾼 사례 (glm-4.7-flash, 2026-11-22)
        if p["prices"] and leg["type"] == "limit" and not any(abs(leg["price"] - x) < 1e-9 for x in p["prices"]):
            if cond_value is None or abs(leg["price"] - cond_value) > 1e-9:
                block.append(f"가격: 지시 {p['prices']} / 주문표 {leg['price']}")
        elif p["prices"] and leg["type"] == "market" and cond_value is None:
            warn.append(f"사용자가 가격 {p['prices']} 을 말했는데 주문표는 시장가")
    if cond_value is not None and p["prices"] and not any(abs(cond_value - x) < 1e-9 for x in p["prices"]):
        block.append(f"조건 가격: 지시 {p['prices']} / 계획 {cond_value}")
    if plan:
        fname = {"last": "현재가", "ask": "매도호가", "bid": "매수호가"}
        if p["fields"] and plan["field"] not in p["fields"]:
            block.append(f"조건 기준: 지시 {', '.join(fname[f] for f in p['fields'])} / 계획 {fname[plan['field']]}")
        elif not p["fields"]:
            warn.append(f"사용자가 조건 기준 가격을 말하지 않음 (계획: {fname[plan['field']]} 기준)")
        if p["expiry"]:
            cands = _expiry_candidates(p["expiry"])
            if not cands:
                warn.append(f"사용자가 말한 만료를 프로그램이 해석하지 못함 (계획: {plan['expires']}). 직접 확인")
            elif plan["expires"] not in cands:
                block.append(f"만료: 지시 {' 또는 '.join(cands)} / 계획 {plan['expires']}")
        else:
            warn.append(f"사용자가 만료를 말하지 않음 (계획: {plan['expires']})")
    if multi:
        warn.append("여러 종목 주문은 종목별 방향을 자동 대조하지 않는다. 직접 확인")
    return block, warn


def selfcheck():
    K3, K10, ZN = _CODE["KTB3"], _CODE["KTB10"], _CODE["ZN"]  # 월물이 바뀌어도 같은 시험
    c = _CODE
    # 확장 상품 (2026-12-05): 긴 이름과 미국 국채를 먼저 지워 국내 상품으로 잘못 잡지 않는다
    assert parse("미국 30년 1계약")["symbols"] == [c["ZB"]] and parse("30년물 1계약")["symbols"] == [c["KTB30"]]
    assert parse("미니코스피 2계약 사줘")["symbols"] == [c["MINI"]] and parse("코스피200 사줘")["symbols"] == [c["KOSPI200"]]
    assert parse("마이크로 나스닥 1계약")["symbols"] == [c["MNQ"]] and parse("나스닥 1계약")["symbols"] == [c["NQ"]]
    assert parse("마이크로 원유 사줘")["symbols"] == [c["MCL"]] and parse("WTI 사줘")["symbols"] == [c["CL"]]
    assert parse("미국달러 선물 1계약")["symbols"] == [c["USD"]]
    assert parse("ZN 1계약, 손실 1,000달러 넘으면 멈춰")["symbols"] == [ZN]  # 금액의 '달러' 는 종목이 아님
    assert parse("금요일까지 3년물 1계약")["symbols"] == [K3]                  # '금요일' 의 금은 금선물이 아님
    leg = lambda **k: {"symbol": K3, "side": "buy", "qty": 1, "type": "limit", "price": 103.79,  # noqa: E731
                       "price_source": "최우선 호가", **k}
    assert parse("3년물 2계약 103.75에 매수")["qty"] == [2] and parse("3년물 2계약 103.75에 매수")["prices"] == [103.75]
    assert parse("미국 10년 국채선물 1계약 사줘")["symbols"] == [ZN]
    assert parse("10년물 포지션 정리해줘") == {"side": "close", "both_sides": False, "qty": [], "prices": [], "symbols": [K10],
                                          "fields": [], "expiry": None}
    assert parse("3년물 1계약 100에 사는 거")["prices"] == [100.0]
    assert check([leg()], "3년물 1계약 사줘") == ([], [])                             # 일치
    assert check([leg(qty=1)], "3년물 2계약 사줘")[0]                                  # 수량 불일치: 차단
    assert check([leg(side="sell")], "3년물 1계약 사줘")[0]                            # 방향 불일치: 차단
    assert check([leg(symbol=K10)], "3년물 1계약 사줘")[0]                      # 종목 불일치: 차단
    assert check([leg()], "3년물 사줘") == ([], ["사용자가 수량을 말하지 않음 (주문표: 1계약)"])  # 추측한 수량: 경고
    assert parse("미국 10년 국채 하나 사줘")["qty"] == [1] and parse("3년물 두 계약 팔아")["qty"] == [2]
    assert parse("3년물 하나만 사줘")["qty"] == [1] and parse("전략 하나 만들어줘")["qty"] == []
    assert parse("세 시에 사줘")["qty"] == [] and parse("한국 3년물 사줘")["qty"] == []
    assert check([leg(qty=1)], "3년물 두 계약 사줘")[0]                                  # 한글 수량 불일치: 차단
    assert check([leg(price=103.70, price_source=None)], "3년물 1계약 103.75에 사줘")[0]  # 가격 불일치: 차단
    assert check([leg(price=103.75, price_source=None)], "3년물 1계약 103.75에 사줘") == ([], [])
    assert check([leg(side="sell", qty=1, type="market")], "10년물 포지션 정리해줘")[0]  # 3년물 청산은 종목 불일치
    assert check([leg(symbol=K10, side="buy", qty=1, type="market")], "10년물 포지션 정리해줘") == ([], [])
    assert check([leg(price=103.70, price_source=None)], "3년물 103.70 이하면 1계약 사줘", cond_value=103.70) == ([], [])
    assert check([leg()], "3년물 104 이하면 1계약 사줘", cond_value=103.70)[0] == []  # '104 이하' 는 가격으로 안 잡힘: 차단 없음
    assert parse("3년물 매도호가가 103.70 이하로 내려가면 1계약을 사는 조건부 주문")["side"] == "buy"
    assert parse("3년물 1계약을 사줘")["qty"] == [1]
    assert check([leg()], "3년물 1계약 100에 사는 거")[0]                               # 사용자 가격을 최우선 호가로 바꿈: 차단
    assert check([leg(type="market")], "3년물 1계약 103.75에 사줘")[1]                  # 가격을 말했는데 시장가: 경고
    assert check([leg()], None)[1]                                                     # 지시 없음: 경고
    # 조건 기준과 만료 (2026-11-22 평가에서 경고 없이 승인 화면까지 간 두 사례)
    from datetime import datetime, timedelta
    from . import plans
    mon = plans.parse_expiry("월 15:00").isoformat(timespec="minutes")
    sell = leg(symbol=K10, side="sell", price=109.60, price_source="최우선 호가")
    t = "10년물 현재가가 109.60 이상 되면 1계약 팔아줘. 월요일 15시까지"
    assert check([sell], t, 109.60, {"field": "last", "expires": mon}) == ([], [])          # 일치
    assert check([sell], t, 109.60, {"field": "ask", "expires": mon})[0]                    # 현재가를 ask 로: 차단
    wrong = (datetime.fromisoformat(mon) + timedelta(days=4)).isoformat(timespec="minutes")
    assert check([sell], t, 109.60, {"field": "last", "expires": wrong})[0]                 # 월요일을 금요일로: 차단
    b, w = check([leg(price=103.70)], "3년물 103.70 오면 1계약 사줘", 103.70, {"field": "ask", "expires": mon})
    assert not b and any("기준" in x for x in w) and any("만료" in x for x in w)          # 말하지 않은 기준, 만료: 경고
    assert parse("월요일 오후 3시 반까지")["expiry"] == ("월요일", [15], 30)
    assert parse("만료는 2026-11-23 15:00")["expiry"] == ("2026-11-23", [15], 0)
    assert parse("11월 23일 오후 3시")["expiry"][0].endswith("-11-23")
    assert parse("3시간 동안")["expiry"] is None and parse("3시까지")["expiry"] == (None, [3, 15], 0)
    return "intent selfcheck 통과"
