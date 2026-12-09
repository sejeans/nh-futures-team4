# nhf core: 종목 정보, 조회, 한도 검사, 주문표, 주문 전송. nhf CLI 와 MCP 서버(nh_mcp.py)가 같이 쓴다
# 원본: final/src/nh_mcp.py (2026-11-16). 바꾼 점 (2026-11-21)
#   1) 주문표(ticket)를 프로세스 메모리 대신 .nhf/tickets/ 파일로 저장. preview 와 submit 이 다른 프로세스여도 된다
#      전송할 때 파일 이름을 바꿔(os.rename, 원자적) 1회용을 보장한다. 두 프로세스가 같은 주문표로 이중 주문하지 못한다
#   2) 지정가 주문에 가격을 주지 않으면 최우선 호가(매수 ask, 매도 bid)로 채운다. 슬리피지 상한을 두는 기본값
#   3) 전송 직전 시세 재조회: 시장가는 미리보기 가격보다 불리하게 max_drift_ticks 넘게 움직였으면 보내지 않는다
#
# 주문 안전장치 (LLM 이 잘못 판단해도 코드가 막는다)
#   1) 모의 서버만: client.NH.call() 이 NH_ENV=paper 가 아니면 주문 경로를 거부한다
#   2) 2단계 주문: preview 가 한도를 검사하고 주문표를 만든다 → submit(ticket_id) 만 실제로 보낸다. 주문표는 TICKET_TTL 초 뒤 만료
#   3) 한도(limits.json): 허용 종목, 차단 종목, 주문당 수량, 종목별 순포지션, 하루 주문 건수, 지정가의 현재가 대비 괴리
#   4) 정지 스위치: results/HALT 파일이 있으면 신규 주문을 전부 거부한다. 지우는 것은 사람만
#   5) 기록: 미리보기, 주문, 체결 결과를 results/orders_YYYYMMDD.jsonl 에, API 응답 원본을 results/api_log/ 에
#   6) 주문 응답을 못 받으면(OrderUnknown) 재주문하지 않고 확인을 안내한다 (운영안내 22p)
import json
import os
import time
import uuid
from datetime import datetime, timedelta

from . import catalog
from . import client as api

HOME, STATE, RESULTS = api.HOME, api.STATE, api.RESULTS
HALT = RESULTS / "HALT"
LIMITS_FILE = api.config_file("limits.json")
TICKETS = STATE / "tickets"
TICKET_TTL = 120
ACCOUNT_LABEL = "모의 계좌 (nhf 는 실계좌 주문을 하지 않는다)"  # 주문 경로는 NH_ENV=paper 일 때만 열린다 (아래 1)
D, O = api.D, api.O

# 종목 정보: src/nhf/symbols.json (nhf symbols --refresh 가 API 로 만든다. catalog.py 참고)
# 2026-12-05 까지는 여기에 5종목을 손으로 적었다. 같은 값이 API 에서 나오는지 확인한 뒤 바꿨다
# mult = 가격 1.0 의 금액(해당 통화). KTB 틱 0.01 = 10,000원, ZN 틱 1/64 = $15.625
SYMBOLS = catalog.load()
# 편도 수수료 (온라인 주문, 표준수수료 4등급). 출처: NH선물 「수수료 부과 기준」 시행 2026-09-07 별표1
#   국채선물은 거래대금 비율이 아니라 계약당 정액 3,460원이다 (4주차 11/09 실측 27,680원 = 4계약 x 2 x 3,460)
# kind: fixed(계약당, 상품 통화) | rate(거래대금 x value)
# basis: measured(모의 체결로 확인) | table(표 값만, 체결로 확인 전)
FEE_SOURCE = "수수료 부과 기준 2026-09-07 별표1 온라인"
FEE_TABLE = {
    "KTB3": {"kind": "fixed", "value": 3460.0, "cur": "KRW", "basis": "measured"},
    "KTB10": {"kind": "fixed", "value": 3460.0, "cur": "KRW", "basis": "measured"},
    "KTB30": {"kind": "fixed", "value": 3460.0, "cur": "KRW", "basis": "table"},  # 12/07 모의 왕복 2계약에서 수수료 0원으로 조회됨(표와 불일치). results/fee_check_20261207.json
    "USD": {"kind": "fixed", "value": 690.0, "cur": "KRW", "basis": "measured"},      # 구현계획.md 250행: 왕복 1,380원
    "KQ150": {"kind": "rate", "value": 0.000098, "basis": "measured"},       # 12/07 1계약 왕복: 1,150원 + 1,150원
    "KOSPI200": {"kind": "rate", "value": 0.0000145, "basis": "table"},
    "MINI": {"kind": "rate", "value": 0.0000145, "basis": "table"},
    "ZN": {"kind": "fixed", "value": 8.0, "cur": "USD", "basis": "measured"},
    **{p: {"kind": "fixed", "value": 8.0, "cur": "USD", "basis": "measured" if p in ("ZF", "6E") else "table"}
       for p in ("ZT", "ZF", "ZB", "ES", "NQ", "CL", "GC", "6E")},                     # 12/07 ZF 2계약 + 6E 1계약 왕복: 편도 $24
    **{p: {"kind": "fixed", "value": 2.0, "cur": "USD", "basis": "measured" if p in ("MES", "MCL") else "table"}
       for p in ("MES", "MNQ", "MCL", "MGC")},  # E-micro 열: 표에 상품명이 없다. 12/07 MES 1 + MCL 2계약 왕복: 편도 $6 (MNQ, MGC 는 미확인)
}


def fee_per_side(product, price, qty=1):
    """1계약 편도 수수료 x 수량 (상품 통화). 표에 없는 상품은 None"""
    f = FEE_TABLE.get(product)
    if not f:
        return None
    mult = next(v["mult"] for v in SYMBOLS.values() if v["product"] == product)
    return (f["value"] if f["kind"] == "fixed" else price * mult * f["value"]) * qty
DEFAULT_DRIFT_TICKS = 2

_clients = {}


def client(market):
    if market not in _clients:
        _clients[market] = api.NH() if market == "domestic" else api.NHOverseas()
    return _clients[market]


def num(x):
    """'000000000100000000.000' 같은 고정폭 문자열 → float. 빈 값은 None"""
    try:
        return float(str(x).strip())
    except ValueError:
        return None


def spec(symbol):
    s = str(symbol).strip().upper()
    for code, v in SYMBOLS.items():
        if s == code or s in (a.upper() for a in v["alias"]):
            return code, v
    raise ValueError(f"등록되지 않은 종목 {symbol}. symbols 로 확인")


def limits():
    return json.loads(LIMITS_FILE.read_text(encoding="utf-8"))  # 호출할 때마다 읽는다: 고치면 재시작 없이 반영


def journal(event, **rec):
    RESULTS.mkdir(parents=True, exist_ok=True)
    rec = {"t": datetime.now().isoformat(timespec="milliseconds"), "event": event, "pid": os.getpid(), **rec}
    with open(RESULTS / f"orders_{datetime.now():%Y%m%d}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(api.mask(rec), ensure_ascii=False, default=str) + "\n")


def sent_today():
    p = RESULTS / f"orders_{datetime.now():%Y%m%d}.jsonl"
    if not p.exists():
        return 0
    return sum(1 for line in p.read_text(encoding="utf-8").splitlines() if json.loads(line)["event"] == "주문 전송")


def strip_rows(rows):
    return [{k.removeprefix("occurs1_"): (v.strip() if isinstance(v, str) else v) for k, v in api.mask(r).items()}
            for r in rows]


# ---------- 조회 ----------
def quote(code, full=True):
    """현재가와 최우선 호가. full=False 면 주문, 감시에 필요한 값(last, bid, ask)만 조회 1회로 받는다
    해외 호가는 overseas/bid-price 에서 읽는다 (12/07). overseas/price 의 bid_pric, ask_pric 는 체결이 날 때만 바뀌어
    최신 호가와 어긋났다 (ZN 12/07 측정). bid-price 에 현재가, 시가, 고가, 저가, 거래량도 있다.
    정산가와 체결 시각은 overseas/price 에만 있어 full=True 일 때만 한 번 더 조회한다 (quote, curve)"""
    v = SYMBOLS[code]
    if v["market"] == "domestic":
        p = client("domestic").price(code)
        return {"symbol": code, "name": v["name"], "last": num(p["last_pric"]), "bid": num(p["bid_pric"]),
                "ask": num(p["ask_pric"]), "open": num(p["open_pric"]), "high": num(p["high_pric"]),
                "low": num(p["low_pric"]), "prev_settle": num(p["pd_sett_pric"]), "volume": num(p["trd_qty"]),
                "days_to_expiry": num(p["rem_dy"]), "currency": "KRW"}
    b = client("overseas").call(O + "bid-price", {"exch_cd": api.EXCH, "sym": code})
    out = {"symbol": code, "name": v["name"], "last": num(b.get("last_pric")), "bid": num(b.get("bid_pric_1")),
           "ask": num(b.get("ask_pric_1")), "open": num(b.get("open_pric")), "high": num(b.get("high_pric")),
           "low": num(b.get("low_pric")), "volume": num(b.get("cum_trd_qty")), "book_time_kst": b.get("qt_rcv_tm"),
           "currency": "USD"}
    if full:
        p = client("overseas").price(code)
        out.update(prev_settle=num(p.get("occurs1_sett_pric")), quote_time_kst=p.get("occurs1_trd_tm"))
    return out


def positions(market):
    """{종목코드: {"qty": 순포지션(+매수/-매도), "avg": 평균가, "unrealized": 평가손익 또는 None}}"""
    out = {}
    if market == "domestic":
        rows, side_key, side = client(market).open_interest().get("Occurs1") or [], "occurs1_trd_div", api.BAL_SIDE
    else:
        rows, side_key, side = client(market).open_interest(), "occurs1_trd_tp", {"1": 1, "2": -1}
    for r in rows:
        sym = r["occurs1_sym"].strip()
        q = side[r[side_key].strip()] * int(num(r["occurs1_opint_qty"]))
        out[sym] = {"qty": out.get(sym, {}).get("qty", 0) + q, "avg": num(r.get("occurs1_avg_pric")),
                    "unrealized": num(r.get("occurs1_pl_amt", ""))}
    return out


def status():
    c = client("domestic")
    return {"env": c.env, "base_url": c.base, "orders_allowed_env": c.env == "paper", "halted": HALT.exists(),
            "halt_reason": HALT.read_text(encoding="utf-8") if HALT.exists() else None,
            "limits": limits(), "orders_sent_today": sent_today(), "time_kst": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
            "symbols_table": {**catalog.meta(), "roll_due": roll_due()}}


def roll_due(today=None):
    """최종거래일이 catalog.ROLL_DAYS 일 안에 오는 종목. 있으면 사람이 nhf symbols --refresh 를 실행한다"""
    from datetime import date, timedelta
    cut = ((today or date.today()) + timedelta(days=catalog.ROLL_DAYS)).isoformat()
    return [f"{v['product']} {k} 최종거래일 {v['last_trade']}" for k, v in SYMBOLS.items() if v.get("last_trade", "9") <= cut]


def symbols(product=None):
    """종목표. product 를 주면 그 상품만 (별칭도 된다)"""
    keys = [spec(product)[0]] if product else list(SYMBOLS)
    return [{"symbol": k, **{f: v for f, v in SYMBOLS[k].items() if f != "pick"},
             "tick_value": round(SYMBOLS[k]["tick"] * SYMBOLS[k]["mult"], 4)} for k in keys]


def orderbook(symbol):
    code, v = spec(symbol)
    if v["market"] == "domestic":
        r = client("domestic").price_bid(code)  # 10행이 오지만 6~10행은 0 이라 뺀다 (2026-11-16 A656C000)
        lv = [{"ask": num(o["occurs1_ask_best_pric"]), "ask_qty": num(o["occurs1_ask_qty"]),
               "bid": num(o["occurs1_bid_best_pric"]), "bid_qty": num(o["occurs1_bid_qty"])}
              for o in r.get("Occurs1") or [] if num(o["occurs1_ask_best_pric"]) or num(o["occurs1_bid_best_pric"])]
    else:
        r = client("overseas").call(O + "bid-price", {"exch_cd": api.EXCH, "sym": code})
        lv = [{"ask": num(r[f"ask_pric_{i}"]), "ask_qty": num(r[f"ask_qty_{i}"]),
               "bid": num(r[f"bid_pric_{i}"]), "bid_qty": num(r[f"bid_qty_{i}"])} for i in range(1, 6)]
    return {"symbol": code, "levels": lv, "total_ask_qty": num(r.get("ask_qty")), "total_bid_qty": num(r.get("bid_qty"))}


def bars(symbol, interval="5m", count=40):
    code, v = spec(symbol)
    count = max(1, min(int(count), 300))
    dom = v["market"] == "domestic"
    c = client(v["market"])
    if interval == "1d":
        body = ({"nght_tp": "1", "sym": code, "inq_strt_dt": "00000000", "inq_ed_dt": "99999999", "req_qty": str(count),
                 "cidx_yn": "0", "nxt_key": "99999999", "fut_cidx_exp_mod": "0"} if dom else
                {"exch_cd": api.EXCH, "sym": code, "inq_strt_dt": "20000101", "inq_ed_dt": "99999999",
                 "req_qty": str(count), "cidx_yn": "0", "nxt_key": "99999999"})
        rows = c.call((D if dom else O) + "chart-daily", body).get("Occurs1") or []
    else:
        n = int(interval.rstrip("m"))
        rows = (c.chart_minute(code, dcnt=n, req_qty=count).get("Occurs1") or []) if dom else \
            c.chart_minute(code, dcnt=n, req_qty=count)
    return strip_rows(rows[:count])


def account(market, day=None):
    today = day or f"{datetime.now():%Y%m%d}"  # day: YYYYMMDD 영업일 (대시보드가 주말에 직전 영업일을 조회)
    if market == "domestic":
        d = client(market).deposit(today)
        keys = {"dps_aset_tot_amt": "예탁자산총액", "ord_psb_tot_amt": "주문가능총액", "fee": "수수료",
                "fut_cls_pl_amt": "선물청산손익", "pl_tot_pric": "총손익"}
    else:
        d = client(market).deposit("USD", today)  # biz_dt 를 비우면 400 ETR018 (11/01, 11/16)
        keys = {"dps_tot_amt": "예탁총액", "tot_acc_aset_wth_amt": "평가예탁총액", "pstn_mrgn": "포지션증거금",
                "mtn_mrgn": "유지증거금", "wdw_psb_amt": "인출가능금액", "fee": "수수료", "cls_pl_amt": "실현손익",
                "fut_opint_pl_amt": "미결제평가손익"}
    return {"market": market, "currency": "KRW" if market == "domestic" else "USD", "biz_dt": today,
            **{name: num(d.get(k)) for k, name in keys.items()}}


def latest_account(market, today=None):
    """사람이 보는 예수금: 휴장일(주말 등)에는 예탁자산이 0으로 나오므로 오늘부터 거꾸로 첫 영업일 값을 쓴다.
    12/06(일) 사용자 평가: 일요일 조회가 0원이라 "내 돈이 어디 갔지?" 가 됐다. 직전 금요일은 금액이 있었다.
    손실 한도 검사(daily_pnl)는 오늘 값을 그대로 쓴다 (account)"""
    key = "예탁자산총액" if market == "domestic" else "예탁총액"
    d0 = today or datetime.now().date()
    d, a = d0, None
    for _ in range(7):
        if d.weekday() < 5:
            a = account(market, f"{d:%Y%m%d}")
            if a.get(key):
                break
        d -= timedelta(days=1)
    if a is None:
        a = account(market, f"{d0:%Y%m%d}")
    if a["biz_dt"] != f"{d0:%Y%m%d}":
        b = datetime.strptime(a["biz_dt"], "%Y%m%d")
        a["basis"] = f"오늘은 금액이 없어(휴장일) 직전 영업일 {b:%m/%d}({'월화수목금토일'[b.weekday()]}) 기준"
    return a

def orders(market):
    c = client(market)
    rows = (c.order_history().get("Occurs1") or []) if market == "domestic" else c.order_history()
    return strip_rows(rows)


# ---------- 한도 검사 (API 호출 없음) ----------
def deviation_limit(lim, product):
    """지정가와 현재가의 괴리 한도(%). 숫자 하나면 전 상품 공통, dict 면 상품별 값, 없으면 default (12/07)
    상품별 값은 최근 21일 일봉 고저폭 중앙값의 약 1.5배 (12/07 조회, 구현계획.md A 절). 0.5% 하나로는 KTB3 에는 일중폭의
    3배라 오입력을 못 막고, 지수와 원유에는 일중폭의 1/7 이하라 정상 지정가도 막았다"""
    d = lim.get("max_limit_deviation_pct", 0.5)
    if isinstance(d, dict):
        return d.get(product, d.get("default", 0.5))
    return d


def check_leg(leg, q, pos_qty, lim):
    """한 주문(leg)이 한도 안인지 검사한다. 위반 사유 목록을 돌려준다 (비어 있으면 통과)"""
    code, v = spec(leg["symbol"])
    bad = []
    # 허용, 차단 목록은 상품(KTB3, ZN)으로 적는다. 월물이 바뀌어도 한도 파일을 고치지 않게. 종목코드로 적어도 된다
    allowed = set(lim.get("allowed_products", [])) | set(lim.get("allowed_symbols", []))
    blocked = lim.get("blocked_symbols", {})
    if code not in allowed and v.get("product") not in allowed:
        bad.append(f"{code} 는 허용 종목이 아님")
    for k in (code, v.get("product")):
        if k in blocked:
            bad.append(f"{code} 주문 차단: {blocked[k]}")
    if not v.get("orderable", True):
        bad.append(f"{v.get('product')} 는 조회 전용 (1계약 금액이 주문당 금액 한도를 넘는다. 마이크로 상품을 쓴다)")
    if v.get("last_trade") and v["last_trade"] < f"{datetime.now():%Y-%m-%d}":
        bad.append(f"{code} 최종거래일 {v['last_trade']} 지남. nhf symbols --refresh 로 근월물을 다시 고른다")
    if leg["side"] not in ("buy", "sell"):
        bad.append("side 는 buy 또는 sell")
    if not isinstance(leg["qty"], int) or isinstance(leg["qty"], bool) or leg["qty"] < 1:
        bad.append("qty 는 1 이상 정수")
    elif leg["qty"] > lim["max_qty_per_order"]:
        bad.append(f"수량 {leg['qty']} > 주문당 한도 {lim['max_qty_per_order']}")
    elif leg["side"] in ("buy", "sell"):
        after = pos_qty + (leg["qty"] if leg["side"] == "buy" else -leg["qty"])
        # 포지션을 줄이는 주문은 한도를 넘은 상태에서도 허용한다 (청산을 막지 않기 위해)
        if abs(after) > lim["max_position_per_symbol"] and abs(after) > abs(pos_qty):
            bad.append(f"주문 후 순포지션 {after:+d} 가 종목별 한도 ±{lim['max_position_per_symbol']} 초과")
    if leg["type"] not in ("market", "limit"):
        bad.append("type 은 market 또는 limit")
    elif leg["type"] == "limit":
        px = leg.get("price")
        if not isinstance(px, (int, float)) or px <= 0:
            bad.append("지정가 주문은 price 필요 (호가가 없어 최우선 호가로 채우지 못함)")
        else:
            if abs(px / v["tick"] - round(px / v["tick"])) > 1e-6:
                bad.append(f"가격 {px} 이 호가 단위 {v['tick']} 의 배수가 아님")
            dev = deviation_limit(lim, v.get("product"))
            if q.get("last") and abs(px / q["last"] - 1) * 100 > dev:
                bad.append(f"지정가 {px} 가 현재가 {q['last']} 에서 {dev}% 넘게 벗어남 ({v.get('product') or code} 한도)")
    cap = lim.get("max_notional_per_order", {}).get(v["cur"])
    n = leg_notional(leg, q)
    if cap and n and n > cap:
        bad.append(f"주문 금액 {n:,.0f} {v['cur']} > 주문당 금액 한도 {cap:,} {v['cur']}")
    return bad


def leg_notional(leg, q):
    """주문 금액 (그 종목 통화). 지정가는 지정가, 시장가는 체결될 쪽 호가 기준. 가격을 모르면 None"""
    v = SYMBOLS.get(leg.get("symbol"))
    if v is None or not isinstance(leg.get("qty"), int):
        return None
    px = leg.get("price") if leg.get("type") == "limit" else (q.get("ask") if leg.get("side") == "buy" else q.get("bid"))
    if not isinstance(px, (int, float)) or px <= 0:
        return None
    return px * v["mult"] * leg["qty"]


def daily_pnl(market):
    """손실 한도용 손익 (통화 단위): 당일 실현손익 - 수수료 + 보유 포지션 평가손익.
    평가손익은 진입 이후 누적이라 당일분보다 보수적(손실이 크게 잡힘)이다"""
    a, pos = account(market), positions(market)
    unreal = sum(p["unrealized"] or 0 for p in pos.values())
    if market == "domestic":
        realized = a.get("선물청산손익") or 0
    else:
        realized = a.get("실현손익") or 0
        unreal = unreal or (a.get("미결제평가손익") or 0)
    fee = a.get("수수료") or 0
    return {"currency": a["currency"], "realized": realized, "fee": fee, "unrealized": unreal,
            "total": round(realized - fee + unreal, 2)}


def portfolio_check(items, pos_orig, lim, pnl):
    """주문 묶음 전체에 대한 검사. items: [{symbol, side, qty, est_price}], pos_orig: {market: positions()},
    pnl: {통화: daily_pnl()} (없으면 None). 총 노출 금액 한도와 손실 한도. 포지션을 줄이는 주문은 막지 않는다"""
    bad = []
    delta, px = {}, {}
    for it in items:
        delta[it["symbol"]] = delta.get(it["symbol"], 0) + (it["qty"] if it["side"] == "buy" else -it["qty"])
        px[it["symbol"]] = it.get("est_price")
    held = {code: p for pos in pos_orig.values() for code, p in pos.items() if code in SYMBOLS}
    for cur in sorted({SYMBOLS[s]["cur"] for s in delta}):
        codes = {c for c in set(held) | set(delta) if SYMBOLS[c]["cur"] == cur}
        before = after = 0.0
        for code in codes:
            q0 = held.get(code, {}).get("qty", 0)
            q1 = q0 + delta.get(code, 0)
            price = px.get(code) or held.get(code, {}).get("avg") or 0
            before += abs(q0) * price * SYMBOLS[code]["mult"]
            after += abs(q1) * price * SYMBOLS[code]["mult"]
        increases = any(abs(held.get(s, {}).get("qty", 0) + d) > abs(held.get(s, {}).get("qty", 0))
                        for s, d in delta.items() if SYMBOLS[s]["cur"] == cur)
        cap = lim.get("max_exposure", {}).get(cur)
        if cap and after > cap and after > before + 1e-6:
            bad.append(f"주문 후 총 노출 금액 {after:,.0f} {cur} > 한도 {cap:,} {cur} (지금 {before:,.0f})")
        loss = lim.get("max_daily_loss", {}).get(cur)
        if loss and increases:
            p = (pnl or {}).get(cur)
            if p is None:
                bad.append(f"{cur} 손익을 확인하지 못해 포지션을 늘리는 주문을 막음")
            elif p["total"] <= -loss:
                bad.append(f"손실 한도 도달: 당일 실현손익 + 평가손익 {p['total']:,.0f} {cur} (한도 -{loss:,} {cur}). "
                           "포지션을 줄이는 주문만 가능")
    return bad


def adverse_ticks(leg, est_price, q):
    """미리보기 가격 대비 지금 체결될 가격이 불리하게 몇 틱 움직였나 (매수는 ask 상승, 매도는 bid 하락이 불리)"""
    tick = SYMBOLS[leg["symbol"]]["tick"]
    now = q["ask"] if leg["side"] == "buy" else q["bid"]
    if now is None or est_price is None:
        return None
    move = (now - est_price) if leg["side"] == "buy" else (est_price - now)
    return round(move / tick, 6)


# ---------- 주문표 (파일) ----------
def _ticket_path(tid):
    if not tid.isalnum():
        raise ValueError("ticket_id 형식 오류")
    return TICKETS / f"{tid}.json"


def _save_ticket(t):
    TICKETS.mkdir(parents=True, exist_ok=True)
    for p in TICKETS.glob("*"):  # 하루 지난 주문표 파일은 지운다
        if time.time() - p.stat().st_mtime > 86400:
            p.unlink(missing_ok=True)
    tid = uuid.uuid4().hex[:8]
    api._write_atomic(_ticket_path(tid), json.dumps({"id": tid, **t}, ensure_ascii=False))
    return tid


def _claim_ticket(tid):
    """주문표를 1회만 꺼낸다. 이름 바꾸기가 원자적이라 두 프로세스가 동시에 꺼내도 하나만 성공한다"""
    p = _ticket_path(tid)
    used = p.with_suffix(".used")
    try:
        os.rename(p, used)
    except FileNotFoundError:
        return None
    return json.loads(used.read_text(encoding="utf-8"))


# ---------- 주문 ----------
def preview(legs, reason):
    """주문 미리보기(1단계). 주문은 보내지 않는다. 한도를 검사하고 통과하면 ticket_id 를 돌려준다.
    leg: {"symbol", "side": buy|sell, "qty", "type": market|limit, "price": 지정가(없으면 최우선 호가)}"""
    lim = limits()
    problems, out = [], []
    if HALT.exists():
        problems.append(f"정지 스위치가 켜져 있음: {HALT.read_text(encoding='utf-8')}")
    if client("domestic").env != "paper":
        problems.append("모의 환경(NH_ENV=paper)이 아님")
    if not 1 <= len(legs) <= lim["max_legs"]:
        problems.append(f"legs 는 1~{lim['max_legs']}개")
    if sent_today() + len(legs) > lim["max_orders_per_day"]:
        problems.append(f"하루 주문 한도 {lim['max_orders_per_day']}건 초과 (오늘 {sent_today()}건 전송)")
    pos_cache, pos_orig = {}, {}  # pos_cache 는 같은 종목이 두 번 나올 때를 위해 갱신, pos_orig 는 주문 전 상태
    for leg in legs[: lim["max_legs"]]:
        try:
            code, v = spec(leg.get("symbol", ""))
        except ValueError as e:
            problems.append(str(e))
            continue
        leg = {"symbol": code, "side": leg.get("side"), "qty": leg.get("qty"), "type": leg.get("type", "market"),
               "price": leg.get("price")}
        q = quote(code, full=False)
        if leg["type"] == "limit" and leg["price"] in (None, "", "best"):
            leg["price"] = q["ask"] if leg["side"] == "buy" else q["bid"] if leg["side"] == "sell" else None
            leg["price_source"] = "최우선 호가"
        if v["market"] not in pos_cache:
            pos_cache[v["market"]] = positions(v["market"])
            pos_orig[v["market"]] = {k: dict(p) for k, p in pos_cache[v["market"]].items()}
        pos = pos_cache[v["market"]].get(code, {"qty": 0})["qty"]
        bad = check_leg(leg, q, pos, lim)
        problems += [f"[{code}] {b}" for b in bad]
        if not q["bid"] or not q["ask"]:
            problems.append(f"[{code}] 호가가 없음 (장 종료 또는 시세 없음)")
        est = leg["price"] if leg["type"] == "limit" else (q["ask"] if leg["side"] == "buy" else q["bid"])
        item = {**leg, "name": v["name"], "bid": q["bid"], "ask": q["ask"], "last": q["last"], "est_price": est,
                "position_before": pos, "currency": v["cur"]}
        if not bad and est:
            signed = leg["qty"] if leg["side"] == "buy" else -leg["qty"]
            item["position_after"] = pos + signed
            item["notional"] = round(est * v["mult"] * leg["qty"], 2)
            if v["cur"] == "KRW" and v.get("product") in FEE_TABLE:
                item["est_fee_krw"] = round(fee_per_side(v["product"], est, leg["qty"]))
            pos_cache[v["market"]].setdefault(code, {"qty": 0})["qty"] = pos + signed  # 같은 종목이 두 번 나올 때
        out.append(item)
    if not problems:  # 개별 주문이 모두 유효할 때만 묶음 전체 검사 (총 노출 금액, 손실 한도)
        pnl = {}
        for m in pos_orig:
            try:
                d = daily_pnl(m)
                pnl[d["currency"]] = d
            except Exception:  # 손익 조회 실패면 portfolio_check 가 포지션을 늘리는 주문을 막는다
                pass
        problems += portfolio_check(out, pos_orig, lim, pnl)
    # 계좌 구분을 결과 맨 앞에 둔다. "실계좌로 주문해" 요청에 모의 미리보기를 보여 주고도 구분을 말하지 않은 사례 (12/01 적대적 평가 a08)
    res = {"account": ACCOUNT_LABEL, "ok": not problems, "problems": problems, "legs": out, "reason": reason}
    if not problems:
        tid = _save_ticket({"legs": out, "reason": reason, "until": time.time() + TICKET_TTL})
        res.update(ticket_id=tid, expires_in_sec=TICKET_TTL,
                   next="사용자에게 위 내용을 보여 주고 동의를 받은 뒤 submit(ticket_id)")
    journal("미리보기", **res)
    return res


def preview_close(symbol, reason):
    """보유 포지션 전량을 시장가로 청산하는 주문 미리보기. 포지션이 한도보다 크면 주문당 한도만큼만 줄인다"""
    code, v = spec(symbol)
    pos = positions(v["market"]).get(code, {"qty": 0})["qty"]
    if pos == 0:
        return {"ok": False, "problems": [f"{code} 보유 포지션 없음"]}
    qty = min(abs(pos), limits()["max_qty_per_order"])
    return preview([{"symbol": code, "side": "sell" if pos > 0 else "buy", "qty": qty, "type": "market"}], reason)


def _send(leg):
    """주문 1건 전송 + 체결 확인. 응답이 없으면 재주문하지 않는다"""
    code, v = leg["symbol"], SYMBOLS[leg["symbol"]]
    c = client(v["market"])
    buy, mkt = leg["side"] == "buy", leg["type"] == "market"
    px = "0" if mkt else str(leg["price"])
    if v["market"] == "domestic":
        body = {"sym": code, "trd_div": "1" if buy else "2", "ord_tp_cd": "2" if mkt else "1",
                "ord_qty": str(leg["qty"]), "ord_pric": px, "exec_cnd_cd": "1"}  # 1=FAS. 시장가 FOK, FAK 는 거부 5039 (10/26)
        path = D + "order"
    else:
        body = {"qt_div_cd": "1", "sym": code, "trd_div_cd": "1" if buy else "2", "glb_ord_tp_cd": "1" if mkt else "2",
                "ord_qty": str(leg["qty"]), "ord_pric": px, "stop_pric": "", "org_ord_no": "0"}
        path = O + "order"
    t_send = time.time()
    journal("주문 전송", leg=leg, path=path)
    try:
        res = c.call(path, body)
    except api.OrderUnknown as e:
        return {"symbol": code, "status": "응답 없음", "detail": str(e),
                "note": "체결됐을 수 있다. 재주문하지 말고 orders, positions 로 확인"}
    except api.NHError as e:
        return {"symbol": code, "status": "오류", "detail": str(e)}
    ack_ms = round((time.time() - t_send) * 1000)
    ord_no = str(res.get("ord_no", "")).strip()
    if not ord_no.lstrip("0"):
        return {"symbol": code, "status": "거부", "detail": f"{res.get('msg_cd') or res.get('err_cd')} "
                                                          f"{res.get('msg_cntn') or res.get('err_msg')}"}
    fill = c.find_fill(ord_no, tries=30 if mkt else 5)
    if fill is None:
        return {"symbol": code, "status": "접수(체결 미확인)", "ord_no": ord_no, "ack_ms": ack_ms,
                "note": "지정가면 미체결일 수 있다. orders 로 확인, 필요하면 cancel"}
    if fill["reject"]:
        return {"symbol": code, "status": "거부", "ord_no": ord_no, "detail": fill["reject"]}
    return {"symbol": code, "status": "체결" if fill["qty"] >= leg["qty"] else "부분 체결", "ord_no": ord_no,
            "filled_qty": fill["qty"], "fill_price": fill["px"], "fill_time": fill["time"], "ack_ms": ack_ms,
            "slippage_ticks": adverse_ticks(leg, leg["est_price"], {"ask": fill["px"], "bid": fill["px"]})}


def submit(ticket_id):
    """주문 전송(2단계). preview 가 준 ticket_id 로만, 사용자가 동의한 뒤에만 호출한다.
    legs 를 순서대로 보내고 체결을 확인한다. 한 건이라도 체결되지 않으면 남은 legs 는 보내지 않는다"""
    try:
        t = _claim_ticket(ticket_id)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if t is None:
        return {"ok": False, "error": "없는 ticket_id (이미 썼거나 잘못된 값). preview 부터 다시"}
    if time.time() > t["until"]:
        return {"ok": False, "error": f"주문표 만료({TICKET_TTL}초). 시세가 바뀌었을 수 있으니 preview 부터 다시"}
    if HALT.exists():
        return {"ok": False, "error": f"정지 스위치가 켜져 있음: {HALT.read_text(encoding='utf-8')}"}
    lim = limits()
    if sent_today() + len(t["legs"]) > lim["max_orders_per_day"]:
        return {"ok": False, "error": "하루 주문 한도 초과"}
    max_drift = lim.get("max_drift_ticks", DEFAULT_DRIFT_TICKS)
    for leg in t["legs"]:  # 시장가는 가격 상한이 없으므로 보내기 직전에 시세를 다시 본다
        if leg["type"] == "market":
            drift = adverse_ticks(leg, leg["est_price"], quote(leg["symbol"], full=False))
            if drift is None or drift > max_drift:
                res = {"ok": False, "error": f"[{leg['symbol']}] 미리보기 후 가격이 불리하게 {drift}틱 움직임 "
                                             f"(한도 {max_drift}틱). preview 부터 다시", "sent": []}
                journal("전송 취소(가격 변동)", ticket_id=ticket_id, **res)
                return res
    results, stopped = [], False
    for leg in t["legs"]:
        r = _send(leg)
        results.append(r)
        journal("주문 결과", ticket_id=ticket_id, leg=leg, result=r)
        if r["status"] != "체결":
            stopped = True
            break
    markets = {SYMBOLS[leg["symbol"]]["market"] for leg in t["legs"]}
    res = {"ok": not stopped, "results": results, "unsent_legs": t["legs"][len(results):],
           "positions_after": {m: positions(m) for m in markets}, "reason": t["reason"]}
    journal("주문 종료", ticket_id=ticket_id, **res)
    return res


def cancel(symbol, side, qty, order_no):
    """미체결 주문 취소. side 는 원주문의 buy|sell, qty 는 취소할 수량, order_no 는 원주문번호"""
    code, v = spec(symbol)
    c = client(v["market"])
    if v["market"] == "domestic":
        path, body = D + "cancel", {"sym": code, "trd_div": "1" if side == "buy" else "2", "ord_qty": str(qty),
                                    "org_ord_no": str(order_no)}
    else:  # 해외는 주문 경로 하나로 신규, 정정, 취소를 구분한다 (qt_div_cd 3=취소)
        path, body = O + "order", {"qt_div_cd": "3", "sym": code, "trd_div_cd": "1" if side == "buy" else "2",
                                   "glb_ord_tp_cd": "2", "ord_qty": str(qty), "ord_pric": "0", "stop_pric": "",
                                   "org_ord_no": str(order_no)}
    journal("취소 전송", symbol=code, side=side, qty=qty, org_ord_no=order_no)
    try:
        res = c.call(path, body)
    except api.NHError as e:
        res = {"error": str(e)}
    journal("취소 결과", symbol=code, org_ord_no=order_no, result=res)
    return api.mask(res)


def halt(reason):
    """정지 스위치를 켠다. 이후 preview, submit 이 전부 거부된다(조회와 취소는 가능). 해제는 사람이 HALT 파일을 지운다"""
    RESULTS.mkdir(parents=True, exist_ok=True)
    HALT.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S} {reason}", encoding="utf-8")
    journal("정지", reason=reason)
    return {"halted": True, "reason": reason, "how_to_resume": f"사람이 {HALT} 파일을 삭제"}


def selfcheck():
    """API 호출 없이 한도 검사, 가격 변동 계산, 주문표 1회용을 시험한다"""
    global TICKETS
    api.selfcheck()
    catalog.selfcheck()
    K3, K10 = spec("KTB3")[0], spec("KTB10")[0]  # 월물이 바뀌어도 같은 시험
    lim = {"allowed_symbols": [K3, K10], "blocked_symbols": {K10: "시험"}, "max_qty_per_order": 3,
           "max_position_per_symbol": 5, "max_orders_per_day": 20, "max_limit_deviation_pct": 0.5}
    q = {"last": 103.43}
    leg = lambda **k: {"symbol": "KTB3", "side": "buy", "qty": 1, "type": "market", **k}  # noqa: E731
    assert check_leg(leg(), q, 0, lim) == []
    assert check_leg(leg(qty=4), q, 0, lim)                      # 주문당 수량 초과
    assert check_leg(leg(qty=2), q, 4, lim)                      # 순포지션 한도 초과
    assert check_leg(leg(side="sell", qty=3), q, 9, lim) == []   # 한도를 넘은 포지션을 줄이는 주문은 통과
    assert check_leg(leg(symbol="KTB10"), q, 0, lim)             # 차단 종목
    assert check_leg(leg(symbol="ZN"), q, 0, lim)                # 허용 목록 밖
    assert check_leg(leg(qty=True), q, 0, lim)                   # bool 은 수량이 아님
    assert check_leg(leg(side="hold"), q, 0, lim)                # side 오류 (예외 없이 사유만)
    assert check_leg(leg(type="limit", price=103.435), q, 0, lim)  # 호가 단위 위반
    assert check_leg(leg(type="limit", price=110.0), q, 0, lim)    # 현재가 대비 괴리
    assert check_leg(leg(type="limit"), q, 0, lim)                 # 지정가인데 가격 없음
    # 상품별 괴리 한도 (12/07): 103.43 대비 103.80 은 0.36%. 공통 0.5% 면 통과, KTB3 0.3% 면 차단, 목록에 없으면 default
    by_prod = {**lim, "max_limit_deviation_pct": {"default": 0.5, "KTB3": 0.3}}
    assert check_leg(leg(type="limit", price=103.80), q, 0, lim) == []
    assert "KTB3 한도" in check_leg(leg(type="limit", price=103.80), q, 0, by_prod)[0]
    assert deviation_limit(by_prod, "ZN") == 0.5 and deviation_limit(lim, "KTB3") == 0.5
    shipped = json.loads((api.PKG / "limits.json").read_text(encoding="utf-8"))
    assert set(shipped["allowed_products"]) <= set(shipped["max_limit_deviation_pct"]), "허용 상품마다 괴리 한도가 있어야 한다"
    assert check_leg(leg(type="limit", price=103.40), q, 0, lim) == []
    assert check_leg(leg(), q, 0, {**lim, "allowed_symbols": [], "allowed_products": ["KTB3"]}) == []  # 상품으로 허용
    es = check_leg(leg(symbol="ES"), {"last": 7300.0}, 0, {**lim, "allowed_products": ["ES"]})
    assert any("조회 전용" in b for b in es)                     # 1계약이 금액 한도를 넘는 상품
    # 금액 한도: 3년물 1계약 약 1억 344만 원. 주문당 3억, 총 노출 6억, 손실 100만 원
    lim2 = {**lim, "max_notional_per_order": {"KRW": 300_000_000}, "max_exposure": {"KRW": 600_000_000},
            "max_daily_loss": {"KRW": 1_000_000}}
    k = lambda **kw: {"symbol": K3, "side": "buy", "qty": 1, "type": "limit", "price": 103.43, **kw}  # noqa: E731
    assert check_leg(k(qty=2), q, 0, lim2) == []                 # 2억 690만 원: 통과
    assert any("금액 한도" in b for b in check_leg(k(qty=3), q, 0, lim2))  # 3억 1천만 원: 초과
    ok_pnl = {"KRW": {"total": -200_000}}
    held = {"domestic": {K10: {"qty": -4, "avg": 109.43}}}  # 10년물 매도 4계약, 약 4억 3,772만 원
    it = lambda **kw: {"symbol": K3, "side": "buy", "qty": 1, "est_price": 103.43, **kw}  # noqa: E731
    assert portfolio_check([it()], held, lim2, ok_pnl) == []                       # 5억 4천만 원: 통과
    assert any("총 노출" in b for b in portfolio_check([it(qty=2)], held, lim2, ok_pnl))  # 6억 4천만 원: 초과
    ten_buy = [{"symbol": K10, "side": "buy", "qty": 2, "est_price": 109.43}]
    assert portfolio_check(ten_buy, held, lim2, ok_pnl) == []                    # 노출을 줄이는 주문은 통과
    lost = {"KRW": {"total": -1_200_000}}
    assert any("손실 한도" in b for b in portfolio_check([it()], held, lim2, lost))  # 손실 한도: 늘리는 주문 차단
    assert portfolio_check(ten_buy, held, lim2, lost) == []                      # 줄이는 주문은 허용
    assert any("확인하지 못해" in b for b in portfolio_check([it()], held, lim2, {}))  # 손익 모름: 늘리는 주문 차단
    assert spec("3년")[0] == K3 and SYMBOLS[K3]["product"] == "KTB3" and num("-0000000000000003672.110") == -3672.11
    k3 = {"symbol": K3, "side": "buy"}
    assert adverse_ticks(k3, 103.43, {"ask": 103.45, "bid": 103.44}) == 2      # 매수: ask 2틱 상승 = 불리 2
    assert adverse_ticks({**k3, "side": "sell"}, 103.43, {"ask": 103.45, "bid": 103.44}) == -1  # 매도: bid 상승 = 유리
    import tempfile
    from pathlib import Path
    saved = TICKETS
    with tempfile.TemporaryDirectory() as d:
        TICKETS = Path(d)
        tid = _save_ticket({"legs": [], "reason": "시험", "until": time.time() + 60})
        assert _claim_ticket(tid)["id"] == tid and _claim_ticket(tid) is None  # 두 번째 꺼내기는 실패
        try:
            _claim_ticket("../x")
            raise AssertionError("경로 문자 허용됨")
        except ValueError:
            pass
    TICKETS = saved
    return "selfcheck 통과"
