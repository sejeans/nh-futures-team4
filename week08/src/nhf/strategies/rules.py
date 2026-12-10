# 사용자 전략 규칙: 조건식 JSON 검사, 지표 계산, 일봉 백테스트 엔진
# LLM 은 이 JSON(데이터)만 작성한다. 계산은 이 파일이 한다. 규칙 안의 어떤 값도 코드로 실행하지 않는다
#
# 구조 참고: 업비트 스트래티지 툴킷(github.com/upbit-official/upbit-strategy-toolkit, 2026-07-13 커밋)의
#   "지표 선언 + 조건 트리" 구조, 목록 밖 지표 거부, 다음 봉 시가 체결, 같은 봉 청산 순서(손절 → 익절 → 청산 신호).
#   이 툴킷은 비상업 라이선스(Upbit Developer Tools License v1.0)라 코드와 문서 문장은 가져오지 않았다.
#   JSON 표기(피연산자, 그룹 키), 지표 계산, 엔진은 여기서 새로 작성했다.
# 업비트와 다른 점: 매수/매도 양방향, 틱 단위 손절/익절, 비용 강제, 학습/시험 구간 분리, 보유 봉 수 제한
#
# 규칙 형식 (예: strategies/examples/ktb10-reversal.json)
# {
#   "name": "ktb10-reversal",                  영문 소문자, 숫자, 하이픈
#   "symbol": "KTB10",                         nhf symbols 의 상품 이름
#   "timeframe": "1d",                         지금은 일봉만
#   "test_start": "2025-01-01",                이 날짜부터 시험 구간. backtest --test 로만 연다
#   "start": "2022-01-01",                     (선택) 학습 구간 시작
#   "indicators": [{"type": "intraday", "ref": "chg"}],
#   "long":  {"entry": 조건, "exit": 조건 또는 null},
#   "short": {"entry": 조건, "exit": 조건 또는 null},   한쪽 방향만 쓰면 다른 쪽은 null
#   "stop_loss":   {"ticks": 50} 또는 {"pct": 0.5} 또는 null,
#   "take_profit": {"ticks": 30} 또는 {"pct": 1.0} 또는 null,
#   "hold_bars": 1,                            (선택) n번째 보유 봉 종가에 청산. 1 = 진입한 날 종가 청산
#   "qty": 1,
#   "costs": {"slip_ticks": 1}                 (선택) 슬리피지. 1 미만 불가. 수수료는 core.FEE_TABLE (수수료표에 없는 상품만 fee_per_side)
# }
# 조건: {"left": 피연산자, "op": ">", "right": 피연산자} 또는 {"all": [조건...]} / {"any": [조건...]}
# 피연산자: {"ref": "rsi.value", "offset": 1} | {"field": "close", "offset": 0} | {"value": 30}
#   offset = n봉 전 값 (0 이상). op: > < >= <= == cross_above cross_below (교차는 상수 금지)
import math
import re

from .. import core

OPS = (">", "<", ">=", "<=", "==", "cross_above", "cross_below")
FIELDS = ("open", "high", "low", "close")
EPS = 1e-9  # 가격 차이(예: 109.48 - 109.37 = 0.10999...)가 경계값과 같을 때 같다고 본다
MAX_LOOK = 400

# 지표: type → (params 기본값, 출력 키). 목록 밖은 거부한다
INDICATORS = {
    "sma": ({"period": 20, "source": "close"}, ("value",)),
    "ema": ({"period": 20, "source": "close"}, ("value",)),
    "rsi": ({"period": 14}, ("value",)),
    "bollinger": ({"period": 20, "k": 2.0}, ("upper", "middle", "lower", "pctb")),
    "atr": ({"period": 14}, ("value",)),
    "zscore": ({"period": 20, "source": "close"}, ("value",)),
    "ret": ({"period": 1}, ("pt", "pct")),          # n봉 전 종가 대비 변화 (포인트, %)
    "intraday": ({}, ("value",)),                   # 그 봉의 종가 - 시가 (포인트)
}

# 비용 기준 (편도). core.FEE_TABLE (수수료 부과 기준 별표1)에 있는 상품은 그 값을 쓰고, 없는 상품만 규칙의 costs.fee_per_side 가 필수
SLIP_TICKS_MIN = 1  # 왕복 슬리피지 틱. 4, 5주차 백테스트의 가정. 11/09 수동 왕복(3년 3계약, 10년 1계약 시장가) 실측은 호가 대비 0틱
TOP = {"name", "symbol", "timeframe", "test_start", "start", "indicators", "long", "short", "stop_loss",
       "take_profit", "hold_bars", "qty", "costs"}


class RuleError(ValueError):
    def __init__(self, errors):
        self.errors = errors
        super().__init__("; ".join(errors))


# ---------------- 검사 ----------------

def _date(s):
    return isinstance(s, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s)


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _check_operand(o, path, outs, err):
    if not isinstance(o, dict):
        return err.append(f"{path}: 피연산자는 객체")
    kinds = [k for k in ("ref", "field", "value") if k in o]
    if len(kinds) != 1:
        return err.append(f"{path}: ref, field, value 중 하나만")
    extra = set(o) - {kinds[0], "offset"}
    if extra:
        err.append(f"{path}: 모르는 키 {sorted(extra)}")
    if "offset" in o and (kinds[0] == "value" or not isinstance(o["offset"], int) or isinstance(o["offset"], bool)
                          or not 0 <= o["offset"] <= MAX_LOOK):
        err.append(f"{path}.offset: 0~{MAX_LOOK} 정수 (상수에는 못 씀)")
    if kinds[0] == "ref" and o["ref"] not in outs:
        err.append(f"{path}.ref: {o['ref']!r} 없음. 쓸 수 있는 것: {', '.join(sorted(outs)) or '(지표 없음)'}")
    if kinds[0] == "field" and o["field"] not in FIELDS:
        err.append(f"{path}.field: {', '.join(FIELDS)} 중 하나")
    if kinds[0] == "value" and not _num(o["value"]):
        err.append(f"{path}.value: 숫자")


def _check_cond(c, path, outs, err, depth=0):
    if depth > 6:
        return err.append(f"{path}: 중첩이 너무 깊다 (6단계까지)")
    if not isinstance(c, dict):
        return err.append(f"{path}: 조건은 객체")
    group = [k for k in ("all", "any") if k in c]
    if group:
        if len(c) != 1:
            return err.append(f"{path}: all/any 그룹에는 다른 키를 못 쓴다")
        items = c[group[0]]
        if not isinstance(items, list) or not items:
            return err.append(f"{path}.{group[0]}: 빈 조건 목록")
        for i, x in enumerate(items):
            _check_cond(x, f"{path}.{group[0]}[{i}]", outs, err, depth + 1)
        return
    if set(c) != {"left", "op", "right"}:
        return err.append(f"{path}: 조건은 left, op, right 또는 all/any. 받은 키 {sorted(c)}")
    if c["op"] not in OPS:
        err.append(f"{path}.op: {c['op']!r} 대신 {' '.join(OPS)} 중 하나")
    for side in ("left", "right"):
        _check_operand(c[side], f"{path}.{side}", outs, err)
    if c["op"] in ("cross_above", "cross_below") and any(isinstance(c[s], dict) and "value" in c[s] for s in ("left", "right")):
        err.append(f"{path}: 교차(cross)는 양쪽 모두 시계열이어야 한다 (상수 금지)")


def _check_exit(x, path, err):
    if x is None:
        return None
    if not isinstance(x, dict) or len(x) != 1 or next(iter(x)) not in ("ticks", "pct"):
        return err.append(f"{path}: {{\"ticks\": n}} 또는 {{\"pct\": n}} 또는 null")
    v = next(iter(x.values()))
    if not _num(v) or v <= 0:
        err.append(f"{path}: 0 보다 큰 숫자")


def validate(r):
    """규칙 검사. 통과하면 상품 정보(code, v)를 붙인 사본, 아니면 RuleError(모든 오류 목록)"""
    err = []
    if not isinstance(r, dict):
        raise RuleError(["규칙은 JSON 객체"])
    extra = set(r) - TOP
    if extra:
        err.append(f"모르는 최상위 키 {sorted(extra)}. 설명, 가설은 규칙 밖(대화 기록)에 둔다")
    for k in ("name", "symbol", "test_start", "indicators", "long", "short"):
        if k not in r:
            err.append(f"{k} 필수")
    if "name" in r and not (isinstance(r["name"], str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,47}", r["name"])):
        err.append("name: 영문 소문자, 숫자, 하이픈 2~48자 (예: ktb10-rsi-reversal)")
    v = None
    if "symbol" in r:
        try:
            code, v = core.spec(r["symbol"])
        except ValueError as e:
            err.append(f"symbol: {e}")
    if r.get("timeframe", "1d") != "1d":
        err.append("timeframe: 지금은 일봉(1d)만")
    for k in ("test_start", "start"):
        if k in r and not _date(r[k]):
            err.append(f"{k}: YYYY-MM-DD")
    if _date(r.get("start")) and _date(r.get("test_start")) and r["start"] >= r["test_start"]:
        err.append("start 는 test_start 보다 앞")
    outs = set()
    refs = set()
    for i, ind in enumerate(r.get("indicators") or []):
        p = f"indicators[{i}]"
        if not isinstance(ind, dict) or set(ind) - {"type", "ref", "params"} or not {"type", "ref"} <= set(ind):
            err.append(f"{p}: {{type, ref, params}} 만")
            continue
        if ind["type"] not in INDICATORS:
            err.append(f"{p}.type: {ind['type']!r} 는 지원하지 않는다. 지원: {', '.join(INDICATORS)}")
            continue
        if not (isinstance(ind["ref"], str) and re.fullmatch(r"[a-z][a-z0-9_]{0,23}", ind["ref"])):
            err.append(f"{p}.ref: 영문 소문자로 시작, 소문자, 숫자, _ (24자까지)")
            continue
        if ind["ref"] in refs:
            err.append(f"{p}.ref: {ind['ref']!r} 중복")
        refs.add(ind["ref"])
        dflt, keys = INDICATORS[ind["type"]]
        params = ind.get("params") or {}
        if not isinstance(params, dict) or set(params) - set(dflt):
            err.append(f"{p}.params: 쓸 수 있는 키 {sorted(dflt) or '(없음)'}")
            continue
        for k, val in params.items():
            if k == "source":
                if val not in FIELDS:
                    err.append(f"{p}.params.source: {', '.join(FIELDS)}")
            elif k == "k":
                if not _num(val) or val <= 0:
                    err.append(f"{p}.params.k: 0 보다 큰 숫자")
            elif not isinstance(val, int) or isinstance(val, bool) or not 1 <= val <= MAX_LOOK:
                err.append(f"{p}.params.{k}: 1~{MAX_LOOK} 정수")
        if ind["type"] in ("zscore", "bollinger") and params.get("period", 2) < 2:
            err.append(f"{p}.params.period: 2 이상 (표준편차)")
        outs |= {f"{ind['ref']}.{k}" for k in keys}
    if "indicators" in r and not isinstance(r["indicators"], list):
        err.append("indicators: 목록 (지표가 없으면 [])")
    used = 0
    for d in ("long", "short"):
        if d not in r or r[d] is None:
            continue
        x = r[d]
        if not isinstance(x, dict) or set(x) - {"entry", "exit"} or "entry" not in x:
            err.append(f"{d}: {{\"entry\": 조건, \"exit\": 조건 또는 null}}")
            continue
        used += 1
        _check_cond(x["entry"], f"{d}.entry", outs, err)
        if x.get("exit") is not None:
            _check_cond(x["exit"], f"{d}.exit", outs, err)
    if "long" in r and "short" in r and not used:
        err.append("long, short 중 하나는 있어야 한다")
    _check_exit(r.get("stop_loss"), "stop_loss", err)
    _check_exit(r.get("take_profit"), "take_profit", err)
    hb = r.get("hold_bars")
    if hb is not None and (not isinstance(hb, int) or isinstance(hb, bool) or not 1 <= hb <= MAX_LOOK):
        err.append(f"hold_bars: 1~{MAX_LOOK} 정수 또는 생략")
    q = r.get("qty", 1)
    if not isinstance(q, int) or isinstance(q, bool) or not 1 <= q <= 10:
        err.append("qty: 1~10 정수 (주문 한도는 별도)")
    costs = r.get("costs") or {}
    if not isinstance(costs, dict) or set(costs) - {"slip_ticks", "fee_per_side"}:
        err.append("costs: slip_ticks, fee_per_side 만")
    elif v is not None:
        st = costs.get("slip_ticks", SLIP_TICKS_MIN)
        if not _num(st) or st < SLIP_TICKS_MIN:
            err.append(f"costs.slip_ticks: 왕복 {SLIP_TICKS_MIN}틱 이상 (4, 5주차 백테스트와 같은 보수적 가정. 이보다 낮게 못 정한다)")
        fee = costs.get("fee_per_side")
        tab = core.FEE_TABLE.get(v["product"])
        if fee is not None and (not _num(fee) or fee <= 0):
            err.append("costs.fee_per_side: 0보다 큰 숫자 (1계약 편도, 상품 통화). 수수료 없는 백테스트는 허용하지 않는다")
        elif fee is not None and tab:
            err.append(f"costs.fee_per_side: {v['product']} 는 수수료표 값({_fee_text(tab)})을 쓴다. 지정하지 않는다")
        elif fee is None and not tab:
            err.append(f"costs.fee_per_side: {v['product']} 는 수수료표에 없다. 1계약 편도 수수료를 정해 넣는다")
    if err:
        raise RuleError(err)
    return {**r, "_code": code, "_spec": v}


# ---------------- 지표 ----------------

def _sma(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def _ema(x, n):
    """첫 값은 n개 단순평균, 이후 a = 2/(n+1)"""
    out, a = [None] * len(x), 2 / (n + 1)
    if len(x) < n:
        return out
    e = sum(x[:n]) / n
    out[n - 1] = e
    for i in range(n, len(x)):
        e = a * x[i] + (1 - a) * e
        out[i] = e
    return out


def _wilder(x, n, start):
    """Wilder 평활: x[start:start+n] 평균으로 시작, 이후 (이전×(n-1) + 값)/n"""
    out = [None] * len(x)
    if len(x) < start + n:
        return out
    a = sum(x[start:start + n]) / n
    out[start + n - 1] = a
    for i in range(start + n, len(x)):
        a = (a * (n - 1) + x[i]) / n
        out[i] = a
    return out


def _std(x, n, mean):
    out = [None] * len(x)
    for i in range(n - 1, len(x)):
        m = mean[i]
        out[i] = math.sqrt(sum((v - m) ** 2 for v in x[i - n + 1:i + 1]) / (n - 1))
    return out


def compute(bars, indicators):
    """지표 출력 시계열 {"ref.key": [값 또는 None]}. 기간이 모자란 앞부분은 None"""
    col = {f: [b[f] for b in bars] for f in FIELDS}
    out = {}
    for ind in indicators:
        dflt, _ = INDICATORS[ind["type"]]
        p = {**dflt, **(ind.get("params") or {})}
        r, t = ind["ref"], ind["type"]
        x = col.get(p.get("source", "close"))
        if t == "sma":
            out[f"{r}.value"] = _sma(x, p["period"])
        elif t == "ema":
            out[f"{r}.value"] = _ema(x, p["period"])
        elif t == "rsi":
            n = p["period"]
            d = [0.0] + [col["close"][i] - col["close"][i - 1] for i in range(1, len(bars))]
            up = _wilder([max(v, 0) for v in d], n, 1)
            dn = _wilder([max(-v, 0) for v in d], n, 1)
            out[f"{r}.value"] = [None if u is None else 100.0 if w == 0 else 100 - 100 / (1 + u / w)
                                 for u, w in zip(up, dn)]
        elif t in ("bollinger", "zscore"):
            n = p["period"]
            m = _sma(x, n)
            s = _std(x, n, m)
            if t == "zscore":
                out[f"{r}.value"] = [None if mm is None or not ss else (v - mm) / ss for v, mm, ss in zip(x, m, s)]
            else:
                k = p["k"]
                up = [None if mm is None else mm + k * ss for mm, ss in zip(m, s)]
                lo = [None if mm is None else mm - k * ss for mm, ss in zip(m, s)]
                out[f"{r}.upper"], out[f"{r}.middle"], out[f"{r}.lower"] = up, m, lo
                out[f"{r}.pctb"] = [None if u is None or u == l else (v - l) / (u - l) for v, u, l in zip(x, up, lo)]
        elif t == "atr":
            c, h, lo = col["close"], col["high"], col["low"]
            tr = [h[0] - lo[0]] + [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))]
            out[f"{r}.value"] = _wilder(tr, p["period"], 0)
        elif t == "ret":
            n, c = p["period"], col["close"]
            out[f"{r}.pt"] = [None if i < n else c[i] - c[i - n] for i in range(len(c))]
            out[f"{r}.pct"] = [None if i < n or not c[i - n] else (c[i] / c[i - n] - 1) * 100 for i in range(len(c))]
        elif t == "intraday":
            out[f"{r}.value"] = [b["close"] - b["open"] for b in bars]
    return out


# ---------------- 조건 평가 ----------------

def _val(o, i, bars, ser):
    if "value" in o:
        return o["value"]
    j = i - o.get("offset", 0)
    if j < 0:
        return None
    return bars[j][o["field"]] if "field" in o else ser[o["ref"]][j]


def _cmp(a, op, b):
    return {">": a > b + EPS, "<": a < b - EPS, ">=": a >= b - EPS, "<=": a <= b + EPS,
            "==": abs(a - b) <= EPS}[op]


def holds(c, i, bars, ser):
    """i번째 봉 종가 시점에 조건이 성립하는가. 값이 없으면(지표 앞부분) False"""
    if "all" in c:
        return all(holds(x, i, bars, ser) for x in c["all"])
    if "any" in c:
        return any(holds(x, i, bars, ser) for x in c["any"])
    a, b = _val(c["left"], i, bars, ser), _val(c["right"], i, bars, ser)
    if a is None or b is None:
        return False
    if c["op"] in ("cross_above", "cross_below"):
        a0, b0 = _val(c["left"], i - 1, bars, ser), _val(c["right"], i - 1, bars, ser)
        if a0 is None or b0 is None:
            return False
        return (a0 <= b0 + EPS and a > b + EPS) if c["op"] == "cross_above" else (a0 >= b0 - EPS and a < b - EPS)
    return _cmp(a, c["op"], b)


def explain(c, i, bars, ser):
    """조건 트리의 각 비교와 그날 값 (signal 근거용)"""
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return {k: [explain(x, i, bars, ser) for x in c[k]], "ok": holds(c, i, bars, ser)}
    name = lambda o: o.get("ref") or o.get("field") or "value"
    a, b = _val(c["left"], i, bars, ser), _val(c["right"], i, bars, ser)
    return {"left": name(c["left"]), "left_value": None if a is None else round(a, 6), "op": c["op"],
            "right": name(c["right"]), "right_value": None if b is None else round(b, 6), "ok": holds(c, i, bars, ser)}


def signal_at(r, i, bars, ser):
    """i번째 봉 종가 기준 진입 신호: +1 매수, -1 매도, 0 없음. 둘 다 성립하면 0 (규칙 모순)"""
    lg = bool(r.get("long")) and holds(r["long"]["entry"], i, bars, ser)
    sh = bool(r.get("short")) and holds(r["short"]["entry"], i, bars, ser)
    return 0 if lg == sh else 1 if lg else -1


# ---------------- 규칙을 문장으로 ----------------
# strategy check 결과와 저장 승인 화면에 붙인다. LLM 이 아니라 이 코드가 JSON 을 그대로 읽어 만든다 (12/10, 고도화 G)
# 12/06 만들기 창이 "어제 장중에 0.2 이상 오르면"을 장중 변동(intraday)이 아니라 전일 대비 수익률(ret.pct)로 작성했는데
# strategy check 는 형식만 보고 통과시켰다. 사람이 저장 전에 이 문장을 보고 요청과 다른지 확인한다

FIELD_KO = {"open": "시가", "high": "고가", "low": "저가", "close": "종가"}
OP_KO = {">": "보다 크면", "<": "보다 작으면", ">=": " 이상이면", "<=": " 이하이면", "==": "와 같으면",
         "cross_above": "을 아래에서 위로 돌파하면", "cross_below": "을 위에서 아래로 돌파하면"}


def _josa(word, pair):
    """받침에 따라 이/가, 을/를. 한글이 아니면 앞의 것"""
    ch = word.rstrip()[-1:] if word.strip() else ""
    if "가" <= ch <= "힣":
        return pair[0] if (ord(ch) - 0xAC00) % 28 else pair[1]
    return pair[0]


def _day(offset):
    """날짜는 주문이 체결되는 날(오늘) 기준으로 쓴다. 엔진은 i번째 봉 종가 신호로 i+1번째 봉 시가에 체결하므로
    offset 0 은 전일, 1 은 2일 전 값이다. 사람은 "어제 오르면 오늘 판다"처럼 체결일 기준으로 말하기 때문이다
    (12/10 시험: "어제 장중 0.2 이상 오르면 오늘 시가에 매도"를 모델이 offset 1 로 작성해 하루 늦게 진입하는 규칙이 됐다)"""
    return "전일" if offset == 0 else f"{offset + 1}일 전"


def _ind_name(ind, key):
    t, pr = ind["type"], {**INDICATORS[ind["type"]][0], **(ind.get("params") or {})}
    src = FIELD_KO.get(pr.get("source", "close"), pr.get("source"))
    if t == "sma":
        return f"{pr['period']}일 단순이동평균({src})"
    if t == "ema":
        return f"{pr['period']}일 지수이동평균({src})"
    if t == "rsi":
        return f"RSI({pr['period']}) 값"
    if t == "bollinger":
        return {"upper": "볼린저밴드 상단", "middle": "볼린저밴드 중심선", "lower": "볼린저밴드 하단",
                "pctb": "볼린저밴드 %B 값"}[key] + f"({pr['period']}일, {pr['k']}σ)"
    if t == "atr":
        return f"ATR({pr['period']}) 값"
    if t == "zscore":
        return f"{pr['period']}일 z점수({src})"
    if t == "ret":
        base = "그 전날 종가" if pr["period"] == 1 else f"그 {pr['period']}일 전 종가"
        return ("등락폭" if key == "pt" else "등락률") + f"({base} 대비, " + ("포인트)" if key == "pt" else "%)")
    if t == "intraday":
        return "장중 변동폭(종가 - 시가, 포인트)"
    return f"{t}.{key}"


def _operand_ko(o, inds, same_day=None):
    """same_day: 왼쪽 피연산자와 같은 날이면 날짜를 반복하지 않는다"""
    if "value" in o:
        return f"{o['value']:g}" if isinstance(o["value"], (int, float)) else str(o["value"])
    off = o.get("offset", 0)
    day = "" if same_day == off else _day(off) + " "
    if "field" in o:
        return day + FIELD_KO.get(o["field"], o["field"])
    ref, _, key = o["ref"].partition(".")
    ind = next((x for x in inds if x.get("ref") == ref), None)
    return day + (_ind_name(ind, key) if ind else o["ref"])


def describe_cond(c, inds):
    """조건 트리를 한 문장으로. 묶음은 괄호로 감싼다"""
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        parts = [describe_cond(x, inds) for x in c[k]]
        if len(parts) == 1:
            return parts[0]
        # "A이면, B이면" → "(A이고 B이면)" / "(A이거나 B이면)"
        return "(" + " ".join(p.removesuffix("면") + ("고" if k == "all" else "거나") if i < len(parts) - 1 else p
                              for i, p in enumerate(parts)) + ")"
    left = _operand_ko(c["left"], inds)
    same = None if "value" in c["left"] else c["left"].get("offset", 0)
    right = _operand_ko(c["right"], inds, same)
    if c["left"].get("ref", "").endswith(".pct") and "value" in c["right"]:
        right += "%"
    op = c["op"]
    if op in ("cross_above", "cross_below"):
        return f"{left}{_josa(left, '이가')} {right}{_josa(right, '을를')}" + OP_KO[op][1:]
    return f"{left}{_josa(left, '이가')} {right}{OP_KO[op]}"


def describe(r):
    """규칙 JSON 을 사람이 읽는 문장 목록으로. 날짜는 체결일(오늘) 기준 (run 의 체결 규칙: 전일 종가 신호 → 오늘 시가 체결)"""
    inds = r.get("indicators") or []
    lines = [f"대상: {r.get('symbol')} 일봉, {r.get('qty', 1)}계약. 날짜는 주문이 체결되는 날(오늘) 기준입니다"]
    for side, ko in (("long", "매수"), ("short", "매도")):
        d = r.get(side)
        if not d:
            lines.append(f"{ko} 진입: 없음")
            continue
        lines.append(f"{ko} 진입: {describe_cond(d['entry'], inds)} 오늘 시가에 {ko}")
        if d.get("exit"):
            lines.append(f"{ko} 청산: {describe_cond(d['exit'], inds)} 오늘 시가에 청산")
    for k, ko in (("stop_loss", "손절"), ("take_profit", "익절")):
        x = r.get(k)
        if x:
            amt = f"{x['ticks']}틱" if "ticks" in x else f"{x['pct']}%"
            lines.append(f"{ko}: 진입가에서 {amt} " + ("불리하게" if k == "stop_loss" else "유리하게") + " 움직이면 장중 즉시")
    hb = r.get("hold_bars")
    if hb:
        lines.append("보유 기간: 진입한 날 종가에 청산" if hb == 1 else f"보유 기간: 보유 {hb}번째 날 종가에 청산")
    if not any((r.get(s) or {}).get("exit") for s in ("long", "short")) and not hb:
        lines.append("청산 조건 없음: 손절, 익절, 반대 방향 진입 신호로만 청산")
    span = f"{r['start']}부터 " if r.get("start") else "처음부터 "
    lines.append(f"학습 구간: {span}{r.get('test_start')} 전까지. 시험 구간({r.get('test_start')}부터)은 따로 요청할 때만 엽니다")
    return lines


# ---------------- 엔진 ----------------

def _fee_text(tab):
    return f"계약당 {tab['value']:,.0f} {tab['cur']}" if tab["kind"] == "fixed" else f"거래대금의 {tab['value']:.5%}"


def costs(r):
    """편도 수수료 함수와 왕복 슬리피지(가격 단위)"""
    v = r["_spec"]
    c = r.get("costs") or {}
    slip_ticks = c.get("slip_ticks", SLIP_TICKS_MIN)
    tab = core.FEE_TABLE.get(v["product"])
    if tab:
        fee = lambda px: core.fee_per_side(v["product"], px)
        why = "모의 체결로 확인" if tab["basis"] == "measured" else "수수료표 값, 체결 확인 전"
        fee_note = f"{_fee_text(tab)} 편도 ({core.FEE_SOURCE}, {why})"
    else:
        f = c["fee_per_side"]
        fee = lambda px: f
        fee_note = f"1계약 편도 {f} {v['cur']} (규칙 지정)"
    return fee, slip_ticks * v["tick"], {"slip_ticks_roundtrip": slip_ticks, "fee": fee_note,
                                         "stop_fill": "손절가에서 1틱 불리하게 (시장가 전환 가정), 갭이면 시가에서 1틱 불리하게"}


def _dist(x, entry, tick):
    if x is None:
        return None
    return x["ticks"] * tick if "ticks" in x else entry * x["pct"] / 100


def run(r, bars, lo, hi, ser=None):
    """bars[lo:hi] 구간 백테스트. 지표는 전체 bars 로 계산(앞쪽 데이터는 지표 준비에만 쓴다)
    체결 규칙:
      - i번째 봉 종가에 진입 신호 → i+1번째 봉 시가에 진입
      - 보유 중 같은 봉 안 순서: 손절 → 익절 (진입한 봉부터 본다. 시가 진입이라 그 봉의 고가, 저가가 진입 뒤에 생긴다고 가정)
        → 보유 봉 수(hold_bars) 도달하면 종가 청산
      - 종가에 청산 조건 또는 반대 방향 진입 신호 → 다음 봉 시가에 청산 (반대 신호면 같은 시가에 반대로 진입)
      - 구간 마지막 봉 종가에 남은 포지션 청산(final)
      - 손익 = 방향 × (청산가 - 진입가) × 승수 × 수량 - 왕복 슬리피지 - 수수료 2회"""
    ser = ser if ser is not None else compute(bars, r["indicators"])
    v = r["_spec"]
    tick, mult, qty = v["tick"], v["mult"], r.get("qty", 1)
    fee, slip, _ = costs(r)
    trades, equity = [], []
    pos = None     # {"side", "entry", "i", "date", "stop", "take", "n"}
    pending = signal_at(r, lo - 1, bars, ser) if lo > 0 else 0  # 다음 봉 시가에 진입할 방향. 구간 직전 봉 종가 신호도 받는다
    exit_next = False
    eq_real, prev_mark = 0.0, 0.0

    def close(i, px, why):
        nonlocal pos, eq_real
        gross = pos["side"] * (px - pos["entry"]) * mult * qty
        cost = (slip * mult + fee(pos["entry"]) + fee(px)) * qty
        t = {"entry_date": pos["date"], "exit_date": bars[i]["date"], "side": pos["side"], "entry": pos["entry"],
             "exit": round(px, 8), "bars": pos["n"], "reason": why, "gross": round(gross, 2), "cost": round(cost, 2),
             "pnl": round(gross - cost, 2)}
        trades.append(t)
        eq_real += t["pnl"]
        pos = None

    for i in range(lo, hi):
        b = bars[i]
        if pos and exit_next:
            close(i, b["open"], "exit")
        exit_next = False
        if pending and not pos:
            e = b["open"]
            sd = _dist(r.get("stop_loss"), e, tick)
            tp = _dist(r.get("take_profit"), e, tick)
            pos = {"side": pending, "entry": e, "i": i, "date": b["date"], "n": 0,
                   "stop": None if sd is None else e - pending * sd, "take": None if tp is None else e + pending * tp}
        pending = 0
        if pos:
            pos["n"] += 1
            s = pos["side"]
            st, tk = pos["stop"], pos["take"]
            if st is not None and ((s > 0 and b["low"] <= st + EPS) or (s < 0 and b["high"] >= st - EPS)):
                base = b["open"] if (s > 0 and b["open"] < st) or (s < 0 and b["open"] > st) else st
                close(i, base - s * tick, "stop_loss")
            elif tk is not None and ((s > 0 and b["high"] >= tk - EPS) or (s < 0 and b["low"] <= tk + EPS)):
                base = b["open"] if (s > 0 and b["open"] > tk) or (s < 0 and b["open"] < tk) else tk
                close(i, base, "take_profit")
            elif r.get("hold_bars") and pos["n"] >= r["hold_bars"]:
                close(i, b["close"], "hold_bars")
        last = i == hi - 1
        if last and pos:
            close(i, b["close"], "final")
        if not last:
            sig = signal_at(r, i, bars, ser)
            if pos:
                d = "long" if pos["side"] > 0 else "short"
                ex = (r[d].get("exit") is not None and holds(r[d]["exit"], i, bars, ser))
                if sig == -pos["side"]:
                    exit_next, pending = True, sig
                elif ex:
                    exit_next = True
            elif sig:
                pending = sig
        mark = eq_real + (pos["side"] * (b["close"] - pos["entry"]) * mult * qty if pos else 0.0)
        equity.append({"date": b["date"], "equity": round(mark, 2), "pnl": round(mark - prev_mark, 2)})
        prev_mark = mark
    # 반대 진입 신호면 exit_next 와 pending 이 같이 선다: 다음 봉 시가에 청산(close)하고 같은 시가에 반대로 진입한다
    return trades, equity


def stats(trades, equity, cur):
    """수치는 엔진 출력 그대로. 샤프는 일별 평가손익(보유하지 않은 날 0)의 평균/표준편차 × √250"""
    days = [e["pnl"] for e in equity]
    peak, mdd = -math.inf, 0.0
    for e in equity:
        peak = max(peak, e["equity"])
        mdd = min(mdd, e["equity"] - peak)
    out = {"period": f"{equity[0]['date']} ~ {equity[-1]['date']}" if equity else None, "days": len(equity),
           "currency": cur, "trades": len(trades)}
    if not trades:
        return out
    win = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [t["pnl"] for t in trades if t["pnl"] <= 0]
    m = sum(days) / len(days)
    sd = math.sqrt(sum((x - m) ** 2 for x in days) / (len(days) - 1)) if len(days) > 1 else 0
    reasons = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    return {**out, "long": sum(t["side"] > 0 for t in trades), "short": sum(t["side"] < 0 for t in trades),
            "win_rate": round(len(win) / len(trades), 3), "total": round(sum(t["pnl"] for t in trades), 2),
            "per_trade": round(sum(t["pnl"] for t in trades) / len(trades), 2),
            "profit_factor": round(sum(win) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "avg_bars": round(sum(t["bars"] for t in trades) / len(trades), 2),
            "max_drawdown": round(mdd, 2), "sharpe_annual": round(m / sd * math.sqrt(250), 2) if sd else None,
            "costs_total": round(sum(t["cost"] for t in trades), 2), "exit_reasons": reasons}


def hold_benchmark(r, bars, lo, hi):
    """같은 구간 1계약(규칙 수량) 단순 매수 보유: 첫 봉 시가 진입, 마지막 봉 종가 청산, 같은 비용. 월물 교체 갭 보정 없음"""
    if hi - lo < 1:
        return None
    v = r["_spec"]
    fee, slip, _ = costs(r)
    e, x = bars[lo]["open"], bars[hi - 1]["close"]
    q = r.get("qty", 1)
    return {"entry": e, "exit": x, "total": round((x - e) * v["mult"] * q - (slip * v["mult"] + fee(e) + fee(x)) * q, 2)}


def selfcheck():
    # 규칙 문장 (고도화 G): 12/06 오해 사례처럼 장중 변동과 전일 대비 수익률이 다른 문장으로 보인다
    d = describe({"symbol": "KTB10", "test_start": "2025-01-01", "indicators": [{"type": "intraday", "ref": "c"}, {"type": "ret", "ref": "r"}],
                  "long": {"entry": {"left": {"ref": "c.value"}, "op": ">=", "right": {"value": 0.2}}, "exit": None},
                  "short": {"entry": {"all": [{"left": {"ref": "r.pct", "offset": 1}, "op": "<=", "right": {"value": -0.2}},
                                              {"left": {"field": "close"}, "op": "cross_below", "right": {"field": "open"}}]}, "exit": None},
                  "hold_bars": 1})
    assert d[1] == "매수 진입: 전일 장중 변동폭(종가 - 시가, 포인트)이 0.2 이상이면 오늘 시가에 매수", d[1]
    assert d[2] == ("매도 진입: (2일 전 등락률(그 전날 종가 대비, %)이 -0.2% 이하이고 전일 종가가 시가를 위에서 아래로 돌파하면)"
                    " 오늘 시가에 매도"), d[2]
    assert d[3] == "보유 기간: 진입한 날 종가에 청산" and _josa("값", "이가") == "이" and _josa("종가", "이가") == "가"
    ok = {"name": "t-x", "symbol": "KTB10", "test_start": "2025-01-01", "indicators": [{"type": "rsi", "ref": "r"}],
          "long": {"entry": {"left": {"ref": "r.value"}, "op": "<", "right": {"value": 30}}, "exit": None}, "short": None}
    validate(ok)
    bad = {**ok, "description": "x", "indicators": [{"type": "macd", "ref": "m"}],
           "long": {"entry": {"left": {"ref": "r.value"}, "op": "cross_above", "right": {"value": 30}}}}
    try:
        validate(bad)
        raise AssertionError("검사 통과하면 안 됨")
    except RuleError as e:
        s = str(e)
        assert "description" in s and "macd" in s and "교차" in s and "r.value" in s, s
    try:
        validate({**ok, "symbol": "ES", "costs": {"slip_ticks": 0}})
        raise AssertionError
    except RuleError as e:
        assert "slip_ticks" in str(e), e
    try:
        validate({**ok, "symbol": "ES", "costs": {"fee_per_side": 0}})
        raise AssertionError("수수료 0 이 통과하면 안 됨")
    except RuleError as e:
        assert "0보다 큰" in str(e), e
    try:
        validate({**ok, "symbol": "ES", "costs": {"fee_per_side": 2.5}})
        raise AssertionError("수수료표에 있는 상품은 수수료 지정이 거부돼야 함")
    except RuleError as e:
        assert "수수료표" in str(e), e
    # 수수료표: 국채선물은 가격과 무관한 정액, 해외는 USD 정액, KQ150 은 비율
    assert core.fee_per_side("KTB10", 103.0) == core.fee_per_side("KTB10", 109.0) == 3460 and core.fee_per_side("KTB3", 100, 4) == 13840
    assert core.fee_per_side("ZN", 107) == 8 and round(core.fee_per_side("KQ150", 1200), 2) == 1176
    x =[1, 2, 3, 4, 5]
    assert _sma(x, 3) == [None, None, 2, 3, 4] and _ema(x, 3)[2:] == [2, 3, 4]
    return "rules selfcheck 통과"
