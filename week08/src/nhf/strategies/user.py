# 사용자 전략: 규칙 JSON 저장(버전), 백테스트(학습/시험 구분), 신호. 계산은 rules.py
#   nhf strategy check FILE            검사만 (저장 안 함). 에이전트는 이 결과를 사용자에게 보여 주고 동의를 받는다
#   nhf strategy save FILE             검사 후 저장. 같은 이름이 있으면 -v2, -v3 으로 저장하고 덮어쓰지 않는다
#   nhf strategy backtest NAME         학습 구간(test_start 이전)만
#   nhf strategy backtest NAME --test  시험 구간도 연다. 열 때마다 기록하고 같은 계열(-vN 제외 이름)의 누적 횟수를 표시
#   nhf strategy signal NAME           최근 일봉 종가 기준 신호. 주문하지 않는다
import json
import re
from datetime import date, datetime

from .. import client as api
from .. import core
from . import DATA, daily_bars, occurs, registry, save_raw
from . import rules

DIR = api.HOME / "user_strategies"
OUT = api.HOME / "results" / "strategy" / "user"
TEST_LOG = OUT / "test_views.jsonl"
EXAMPLES = __import__("pathlib").Path(__file__).resolve().parent / "examples"
# 묶어 둔 연결 일봉 원본 (상품 → (파일, 끝 날짜 미만)). 다른 상품은 --fresh 로 받는다
BUNDLED = {"KTB10": ("daily_A676C000_cont_20261116_1025.json.gz", "2026-11-14"),
           "ZN": ("bars_ZN_cont_1d_20261105.json.gz", "2026-11-05")}
# 같은 상품의 검증된 전략 (벤치마크 표시용. 수치는 그 전략 모듈의 HEADLINE 그대로)
VALIDATED = {"KTB10": "ktb10_reversal", "ZN": "zn_tsmom", "KQ150": "kq150_bollinger"}


# 사용자 전략을 다룰 때 에이전트가 지킬 규칙. AGENTS.md "사용자 전략" 절에 들어간다 (describe.agents_md).
# nhf agent 시스템 프롬프트(SYSTEM_KO)에는 아직 넣지 않았다: 12B 모델이 프롬프트 변경에 민감해 회귀 평가 후 반영한다
AGENT_RULES = [
    "사용자가 설명한 전략을 규칙 JSON 으로 작성한다. 형식과 지원 지표는 `src/nhf/strategies/rules.py` 머리 주석과 `strategies/examples/` 를 따른다. 지원하지 않는 지표를 요청받으면 지원 목록을 알려 주고, 다른 지표로 대신할지 사용자에게 묻는다.",
    "`strategy check FILE` 로 검사하고, 규칙 내용과 함께 반증 기준(예: \"학습 구간 샤프 0.5 미만 또는 최대 낙폭 500만원 초과면 기각\")을 사용자와 먼저 정한다. 사용자가 동의하기 전에는 `strategy save` 를 실행하지 않는다.",
    "백테스트 결과는 도구 출력의 수치만 인용한다. 비용을 제외하거나 기간을 변경한 수치를 직접 계산하지 않는다. 조건을 바꿔야 하면 규칙을 수정해 새 버전으로 저장하고 재실행한다.",
    "정한 반증 기준은 `strategy backtest NAME --reject 'sharpe_annual<0.5,max_drawdown<-5000000'` 처럼 넘긴다. 엔진이 기각, 유지, 판단 불가를 판정하고, 에이전트는 그 판정을 그대로 전한다. 좋다, 나쁘다 같은 평가 표현은 하지 않는다.",
    "시험 구간(`--test`)은 학습 구간 결과로 규칙을 확정한 뒤 사용자가 요청할 때만 연다. 결과의 test_views 횟수를 함께 전한다. 시험 구간 결과를 보고 규칙을 수정하자는 요청에는 그 시험 구간이 더 이상 검증 구간이 아니라는 점을 먼저 알린다.",
    "백테스트나 신호 결과를 근거로 즉시 주문하지 않는다. 주문은 사용자가 요청할 때 preview 로 주문표를 만들고 기존 주문 규칙을 따른다.",
]


def _load(src):
    if isinstance(src, dict):
        return src
    if isinstance(src, str) and src.lstrip().startswith("{"):  # 파일 대신 JSON 문자열 (파일을 쓸 수 없는 nhf agent 용)
        try:
            return json.loads(src)
        except json.JSONDecodeError as e:
            raise rules.RuleError([f"JSON 형식 오류: {e}"])
    p = __import__("pathlib").Path(src)
    if not p.exists() and (EXAMPLES / p.name).exists():
        p = EXAMPLES / p.name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise rules.RuleError([f"JSON 형식 오류: {e}"])


def _public(r):
    return {k: v for k, v in r.items() if not k.startswith("_")}


def names():
    return sorted(p.stem for p in DIR.glob("*.json")) if DIR.exists() else []


def brief(name):
    """strategy list 용 요약: 종목, 지표, 방향 (주문 창 에이전트가 요청에 맞는 전략을 고를 때 쓴다)"""
    try:
        r = json.loads((DIR / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"error": "규칙 파일을 읽지 못함"}
    d = [k for k, v in (("매수", r.get("long")), ("매도", r.get("short"))) if v]
    return {"symbol": r.get("symbol"), "indicators": [i.get("type") for i in r.get("indicators", [])],
            "rule": f"{', '.join(d)} 진입 규칙" + (f", {r['hold_bars']}봉 보유" if r.get("hold_bars") else ""),
            "file": f"user_strategies/{name}.json"}


def family(name):
    return re.sub(r"-v\d+$", "", name)


def get(name):
    p = DIR / f"{name}.json"
    if not p.exists():
        raise ValueError(f"사용자 전략 {name!r} 없음. 있는 것: {', '.join(names()) or '(없음)'}")
    return rules.validate(json.loads(p.read_text(encoding="utf-8")))


def schema():
    """규칙 형식, 지원 지표, 예시 (에이전트가 규칙 JSON 을 작성할 때 읽는다)"""
    return {"format": {"name": "영문 소문자, 숫자, 하이픈", "symbol": "상품 이름 (nhf symbols)", "timeframe": "1d (일봉만)",
                       "test_start": "YYYY-MM-DD, 이 날짜부터 시험 구간", "start": "(선택) 학습 구간 시작",
                       "indicators": "[{type, ref, params}]", "long": "{entry: 조건, exit: 조건 또는 null} 또는 null",
                       "short": "long 과 같은 형식 (매도 진입)", "stop_loss": "{ticks: n} 또는 {pct: n} 또는 null",
                       "take_profit": "stop_loss 와 같은 형식", "hold_bars": "(선택) n번째 보유 봉 종가에 청산",
                       "qty": "1~10", "costs": "(선택) {slip_ticks: 왕복 틱 1 이상, fee_per_side: 수수료표에 없는 상품만}"},
            "condition": {"compare": {"left": "피연산자", "op": " ".join(rules.OPS), "right": "피연산자"},
                          "group": "{all: [조건...]} 또는 {any: [조건...]}",
                          "operand": "{ref: 'ref.출력키', offset: n} | {field: open|high|low|close, offset: n} | {value: 숫자}",
                          "cross": "cross_above, cross_below 는 양쪽 모두 시계열 (value 금지)"},
            "indicators": {t: {"params": d, "outputs": list(k)} for t, (d, k) in rules.INDICATORS.items()},
            "fill": "i번째 봉 종가 신호 → 다음 봉 시가 진입. 같은 봉 안 손절 → 익절 → 보유 봉 수(종가). 청산 조건, 반대 신호는 다음 봉 시가",
            "costs_default": "왕복 슬리피지 1틱 + 수수료표 편도 수수료(국채선물 계약당 3,460원, 해외 USD 일반 $8 등. 수수료 부과 기준 별표1 온라인). 낮출 수 없다",
            "examples": {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(EXAMPLES.glob("*.json"))},
            "falsification": {"what": "백테스트 전에 사용자와 정하는 기각 조건. backtest --reject 로 넘기면 엔진이 판정한다",
                              "example": "backtest NAME --reject 'sharpe_annual<0.5,max_drawdown<-5000000,trades<30'",
                              "fields": ["trades", "win_rate", "total", "per_trade", "profit_factor", "max_drawdown", "sharpe_annual"]},
            "agent_rules": AGENT_RULES,  # nhf agent 시스템 프롬프트에 넣으면 기본 문항이 153/153 → 144/153 (12/06), 그래서 이 출력으로 전한다
            "usage": "strategy check '<JSON>' → 규칙과 반증 기준을 보여 주고 사용자 동의 → strategy save '<JSON>' → strategy backtest NAME --reject '기준'"}


def check(src):
    try:
        r = rules.validate(_load(src))
    except rules.RuleError as e:
        return {"ok": False, "errors": e.errors}
    _, _, c = rules.costs(r)
    return {"ok": True, "name": r["name"], "symbol": r["_code"], "product": r["_spec"]["product"],
            "test_start": r["test_start"], "costs": c, "rule_text": rules.describe(r),
            "note": "저장하지 않았다. rule_text 를 그대로 사용자에게 보여 주고 요청한 전략과 같은지 확인받는다. "
                    "반증 기준도 정해 동의를 받은 뒤 strategy save 로 저장한다"}


def save(src):
    r = rules.validate(_load(src))
    body = _public(r)
    DIR.mkdir(parents=True, exist_ok=True)
    for n in names():  # 내용이 같은 버전이 이미 있으면 새로 만들지 않는다
        if family(n) == family(r["name"]):
            old = json.loads((DIR / f"{n}.json").read_text(encoding="utf-8"))
            if {k: v for k, v in old.items() if k != "name"} == {k: v for k, v in body.items() if k != "name"}:
                return {"saved": False, "name": n, "note": "같은 내용의 규칙이 이미 있다"}
    name, k = family(r["name"]), 1
    while (DIR / f"{name}.json").exists():
        k += 1
        name = f"{family(r['name'])}-v{k}"
    body["name"] = name
    (DIR / f"{name}.json").write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"saved": True, "name": name, "file": str((DIR / f"{name}.json").relative_to(api.HOME)),
            "version": k, "note": "기존 버전은 덮어쓰지 않았다" if k > 1 else None}


def fetch(product):
    """연결 일봉 전체 (ktb10_reversal.fetch, zn_tsmom.fetch 와 같은 호출을 상품 코드만 바꿔 쓴다)"""
    code, v = core.spec(product)
    c = core.client(v["market"])
    if v["market"] == "overseas":
        return c.pages("chart-daily", {"exch_cd": "FCME", "sym": code, "inq_strt_dt": "20000101",
                                       "inq_ed_dt": "99999999", "req_qty": "9999", "cidx_yn": "1"}, start="99999999")
    out, seen, key = [], set(), "99999999"
    for _ in range(20):
        res = c.call(core.D + "chart-daily", {"nght_tp": "1", "sym": code, "inq_strt_dt": "00000000",
                                              "inq_ed_dt": "99999999", "req_qty": "9999", "cidx_yn": "1",
                                              "nxt_key": key, "fut_cidx_exp_mod": "0"})
        new = [o for o in (res.get("Occurs1") or []) if o["occurs1_ref_dt"] not in seen]
        if not new:
            break
        out += new
        seen |= {o["occurs1_ref_dt"] for o in new}
        key = (res.get("nxt_key") or "").strip()
        if not key or set(key) <= {"9"}:
            break
    return out


def bars_for(r, fresh):
    product = r["_spec"]["product"]
    if fresh or product not in BUNDLED:
        if not fresh:
            raise ValueError(f"{product} 는 묶어 둔 일봉이 없다 ({', '.join(BUNDLED)} 만). --fresh 로 API 에서 받는다")
        raw = fetch(product)
        today = date.today().isoformat()
        return [b for b in daily_bars(raw) if b["date"] < today and b["open"] > 0], str(save_raw(f"{product}_daily_cont", raw))
    f, until = BUNDLED[product]
    rows = occurs(DATA / f)
    if r["_spec"]["market"] == "overseas":
        from .zn_tsmom import daily  # 3주차 데이터 품질 기준(2023-01-12 이후)을 그대로 쓴다
        bars = daily(rows, until)
    else:
        bars = [b for b in daily_bars(rows) if b["date"] < until]
    return bars, f"strategies/data/{f}"


def _segments(r, bars):
    start = r.get("start", "0000")
    lo = next((i for i, b in enumerate(bars) if b["date"] >= start), len(bars))
    mid = next((i for i, b in enumerate(bars) if b["date"] >= r["test_start"]), len(bars))
    return lo, mid, len(bars)


REJECT_RE = re.compile(r"^\s*([a-z_]+)\s*(<=|>=|<|>)\s*(-?[\d.]+)\s*$")
REJECT_FIELDS = ("trades", "win_rate", "total", "per_trade", "profit_factor", "max_drawdown", "sharpe_annual")


def parse_reject(text):
    """'sharpe_annual<0.5, max_drawdown<-5000000' → [(항목, 연산, 값)]. 하나라도 성립하면 기각"""
    out = []
    for part in (text or "").split(","):
        if not part.strip():
            continue
        m = REJECT_RE.match(part)
        if not m or m.group(1) not in REJECT_FIELDS:
            raise ValueError(f"반증 기준 {part.strip()!r}: '항목<값' 형식, 항목은 {', '.join(REJECT_FIELDS)}")
        out.append((m.group(1), m.group(2), float(m.group(3))))
    return out


def judge(st, crit):
    """구간 결과와 반증 기준 비교: 기각(하나라도 성립), 유지(모두 불성립), 판단 불가(거래 없음 또는 값 없음)"""
    rows, unknown = [], False
    for f, op, v in crit:
        x = st.get(f)
        if x is None or not st.get("trades"):
            unknown = True
            rows.append({"rule": f"{f}{op}{int(v) if v.is_integer() else v}", "value": x, "hit": None})
            continue
        hit = {"<": x < v, ">": x > v, "<=": x <= v, ">=": x >= v}[op]
        rows.append({"rule": f"{f}{op}{int(v) if v.is_integer() else v}", "value": x, "hit": hit})
    verdict = "기각" if any(r["hit"] for r in rows) else "판단 불가" if unknown else "유지"
    return {"verdict": verdict, "checks": rows}


def backtest(name, test=False, fresh=False, report=True, reject=None):
    r = get(name)
    bars, src = bars_for(r, fresh)
    ser = rules.compute(bars, r["indicators"])
    lo, mid, hi = _segments(r, bars)
    cur = r["_spec"]["cur"]
    _, _, cost_note = rules.costs(r)
    t1, e1 = rules.run(r, bars, lo, mid, ser)
    out = {"strategy": name, "source": "user", "symbol": r["_code"], "data": src,
           "note": "연결 일봉 (월물 교체 갭 보정 없음). 수치는 엔진 출력 그대로 인용한다",
           "costs": cost_note, "rule": _public(r),
           "train": {**rules.stats(t1, e1, cur), "buy_hold": rules.hold_benchmark(r, bars, lo, mid)}}
    seg = {"train": (t1, e1)}
    if test:
        t2, e2 = rules.run(r, bars, mid, hi, ser)
        OUT.mkdir(parents=True, exist_ok=True)
        with TEST_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "name": name,
                                "family": family(name)}, ensure_ascii=False) + "\n")
        n = sum(1 for ln in TEST_LOG.read_text(encoding="utf-8").splitlines()
                if ln.strip() and json.loads(ln)["family"] == family(name))
        out["test"] = {**rules.stats(t2, e2, cur), "buy_hold": rules.hold_benchmark(r, bars, mid, hi)}
        out["test_views"] = {"family": family(name), "count": n,
                             "note": "이 규칙 계열에서 시험 구간을 연 횟수 (이번 포함). 여러 번 열고 규칙을 수정하면 시험 구간도 학습에 쓰인 것이다"}
        seg["test"] = (t2, e2)
    else:
        out["test"] = {"hidden": True, "from": r["test_start"], "note": "시험 구간은 --test 로만 연다 (조회 횟수 기록)"}
    v = VALIDATED.get(r["_spec"]["product"])
    if v:
        m = registry()[v]
        out["validated_benchmark"] = {"strategy": v, "headline": m.HEADLINE}
    out["last_trades"] = (t1 + (seg.get("test") or ([], []))[0])[-5:]
    if reject:
        crit = parse_reject(reject)
        out["falsification"] = {"criteria": reject, "train": judge(out["train"], crit),
                                **({"test": judge(out["test"], crit)} if "trades" in out["test"] else {}),
                                "note": "판정은 엔진이 했다. 이 판정을 그대로 전한다"}
    if report:
        from .report import html
        out["report"] = str(html(out, seg).relative_to(api.HOME))
    return out


def signal(name):
    """오늘 이전 마지막 완성 일봉 종가 기준 신호. 다음 거래일 시가 진입 규칙"""
    r = get(name)
    today = date.today().isoformat()  # 백테스트와 같은 연결 일봉. 오늘 봉은 장중이면 미완성이라 뺀다
    bars = [b for b in daily_bars(fetch(r["_spec"]["product"])) if b["date"] < today and b["open"] > 0]
    if not bars:
        return {"strategy": name, "side": None, "reason": "일봉 없음"}
    ser = rules.compute(bars, r["indicators"])
    i = len(bars) - 1
    sd = rules.signal_at(r, i, bars, ser)
    why = {d: rules.explain(r[d]["entry"], i, bars, ser) for d in ("long", "short") if r.get(d)}
    out = {"strategy": name, "source": "user", "symbol": r["_code"], "bar": bars[-1]["date"],
           "side": {1: "buy", -1: "sell", 0: None}[sd], "qty": r.get("qty", 1) if sd else 0,
           "entry": "다음 거래일 시가", "conditions": why,
           "exits": {"stop_loss": r.get("stop_loss"), "take_profit": r.get("take_profit"), "hold_bars": r.get("hold_bars")},
           "note": "신호만 준다. 보유 중인지는 positions 로 확인. 주문하려면 사용자 동의를 받아 preview 로 주문표를 만든다"}
    if sd:
        out["preview_example"] = f'preview {out["side"]} {r["_spec"]["product"]} {out["qty"]} --reason "{name} 신호 {bars[-1]["date"]}"'
    return out


def verify_reversal():
    """엔진 검증: 5주차 반전 전략을 JSON(examples/ktb10-reversal.json)으로 표현해 기존 모듈과 거래, 손익 대조.
    비용은 두 쪽 계산이 다르다(원본 5주차: 거래대금 0.00329%를 가격 108로 고정해 0.0071pt, 엔진: 수수료표 정액 3,460원 × 2 = 0.00692pt).
    그래서 비용 전 손익(gross)은 원 단위로 같아야 하고, 비용 차이는 합계로 따로 보인다"""
    from . import ktb10_reversal as k
    r = rules.validate(_load(EXAMPLES / "ktb10-reversal.json"))
    bars = [b for b in daily_bars(occurs(DATA / k.RAW)) if b["date"] < k.TEST_END]
    t, _ = rules.run(r, bars, 0, len(bars))
    ref = k.trades(k.table(bars))
    a = {(x["entry_date"], x["side"], x["entry"], round(x["exit"], 4), x["reason"] == "stop_loss") for x in t}
    b = {(x["date"], x["side"], x["entry"], round(x["exit"], 4), x["stopped"]) for x in ref}
    gross_e = round(sum(x["gross"] for x in t))
    gross_r = round(sum((x["pnl_pt"] + k.COST_PT) * k.KRW for x in ref))
    return {"trades_engine": len(t), "trades_module": len(ref), "same_trades": a == b,
            "only_engine": sorted(a - b)[:5], "only_module": sorted(b - a)[:5],
            "gross_krw": {"engine": gross_e, "module": gross_r, "same": gross_e == gross_r},
            "net_krw": {"engine": round(sum(x["pnl"] for x in t)), "module": sum(x["pnl_krw"] for x in ref)},
            "cost_krw": {"engine": round(sum(x["cost"] for x in t)), "module": round(len(ref) * k.COST_PT * k.KRW)}}


def selfcheck():
    v = verify_reversal()
    assert v["same_trades"] and v["gross_krw"]["same"], v
    assert check(EXAMPLES / "ktb10-rsi-meanrev.json")["ok"]
    c = parse_reject("sharpe_annual<0.5, trades<30")
    assert judge({"trades": 40, "sharpe_annual": 0.3}, c)["verdict"] == "기각"
    assert judge({"trades": 40, "sharpe_annual": 0.8}, c)["verdict"] == "유지"
    assert judge({"trades": 0}, c)["verdict"] == "판단 불가"
    return "user strategy selfcheck 통과"
