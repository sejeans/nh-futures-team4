# 검증된 전략 호출: 2~6주차에 사람이 기간을 나눠 검증한 규칙을 그대로 부른다. LLM 이 전략 코드를 쓰지 않는다
#   nhf strategy list                       전략 목록, 원본 위치, 원래 주차 수치
#   nhf strategy backtest NAME              원래 주차가 받은 응답 원본(strategies/data/)으로 다시 돌려 원래 수치와 대조
#   nhf strategy backtest NAME --fresh      API 로 지금까지의 봉을 새로 받아 돌린다 (원래 시험 구간 이후가 추가 검증 구간)
#   nhf strategy signal NAME                오늘 신호와 근거. 주문은 하지 않는다 (주문은 preview 경로로만)
#   사용자 전략(규칙 JSON)은 check, save 후 같은 backtest, signal 로 부른다 (user.py, rules.py)
# 각 전략 모듈: NAME, WEEK, TITLE, SOURCE(원본 파일), SUMMARY(원래 주차 결과 파일), REFERENCE(원래 수치),
#               backtest(fresh) -> dict, signal() -> dict
# pandas 없이 표준 라이브러리로 다시 짰다(nhf 는 의존성이 없다). 그래서 원래 수치와 같은지 대조가 필요하다
import gzip
import json
import math
from datetime import datetime
from pathlib import Path

from .. import client as api

DATA = Path(__file__).resolve().parent / "data"  # 패키지와 함께 배포
OUT = api.HOME / "results" / "strategy"


def occurs(path):
    """원래 주차가 저장한 응답 원본 → Occurs1 행 목록. 세 형식을 받는다"""
    path = Path(path)
    raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()  # 원본을 gzip 으로만 줄였다
    rec = json.loads(raw.decode("utf-8"))
    if isinstance(rec, dict):  # {"data": 행 목록} (5주차) 또는 호출 한 건 {"response": ...} (2주차 5분봉)
        return rec["data"] if "data" in rec else rec["response"].get("Occurs1") or []
    return [o for r in rec for o in (r["response"].get("Occurs1") or [])]


def save_raw(name, rows):
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{name}_{datetime.now():%Y%m%d_%H%M%S}.json"
    p.write_text(json.dumps({"called_at": datetime.now().isoformat(timespec="seconds"), "data": rows},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def daily_bars(rows):
    """일봉 행 → 날짜순 [{date, open, high, low, close}]. 같은 날짜는 나중 행을 남긴다 (pandas drop_duplicates keep=last 와 같음)"""
    by = {}
    for o in rows:
        o = {k.removeprefix("occurs1_"): v for k, v in o.items()}
        by[o["ref_dt"]] = {"date": f"{o['ref_dt'][:4]}-{o['ref_dt'][4:6]}-{o['ref_dt'][6:]}",
                           **{k: float(o[f"{k}_pric"]) for k in ("open", "high", "low", "close")}}
    return [by[k] for k in sorted(by)]


def mean(x):
    return sum(x) / len(x)


def stdev(x):
    m = mean(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))


def compare(got, ref, keys):
    """원래 수치와 다시 돌린 수치. same 이 False 면 diff 에 다른 항목"""
    diff = {k: {"원래": ref.get(k), "다시": got.get(k)} for k in keys if ref.get(k) != got.get(k)}
    return {"same": not diff, "diff": diff}


def registry():
    from . import kq150_bollinger, kq150_risk, ktb10_reversal, ktb_spread, zn_tsmom
    return {m.NAME: m for m in (kq150_bollinger, zn_tsmom, ktb_spread, ktb10_reversal, kq150_risk)}


def info(m):
    return {"name": m.NAME, "week": m.WEEK, "title": m.TITLE, "rule": m.RULE, "source": m.SOURCE,
            "summary_file": m.SUMMARY, "reference": m.REFERENCE}


def run(action, name=None, fresh=False, test=False, reject=None):
    from . import user
    reg = registry()
    if action == "list":
        return {"strategies": [{k: v for k, v in info(m).items() if k != "reference"} | {"origin": "검증된 전략", "headline": m.HEADLINE}
                               for m in reg.values()]
                + [{"name": n, **user.brief(n), "origin": "내 전략"} for n in user.names()],
                "note": "이 목록은 전략 설명이다. 오늘 신호는 strategy signal 이름 으로 조회한다. "
                        "사용자 요청에 맞는 전략이 목록에 없으면 새로 만들지 말고, 전략 만들기 창(nhf agent --builder)에서 만들어 오라고 안내한다"}
    if action == "schema":
        return user.schema()
    if action in ("check", "save"):
        if not name:
            raise ValueError(f"strategy {action} FILE (규칙 JSON 파일 경로)")
        return user.check(name) if action == "check" else user.save(name)
    if name in user.names():
        if action == "backtest":
            return user.backtest(name, test=test, fresh=fresh, reject=reject)
        if action == "signal":
            return user.signal(name)
        raise ValueError(action)
    if test:
        raise ValueError("--test 는 사용자 전략에만 쓴다 (검증된 전략은 원래 주차의 구간 구분을 그대로 쓴다)")
    if name not in reg:
        raise ValueError(f"전략 {name!r} 없음. 있는 것: {', '.join(list(reg) + user.names())}. "
                         "원하는 전략이 없으면 전략 만들기 창(nhf agent --builder)에서 만든다")
    m = reg[name]
    if action == "backtest":
        return {"strategy": m.NAME, "source": m.SOURCE, **m.backtest(fresh=fresh)}
    if action == "signal":
        return {"strategy": m.NAME, **m.signal(), "note": "신호만 준다. 주문하려면 사용자 동의를 받아 preview 로 주문표를 만든다"}
    raise ValueError(action)


def selfcheck():
    from . import rules, user
    for m in registry().values():
        m.selfcheck()
    rules.selfcheck()
    user.selfcheck()
    return "strategy selfcheck 통과"
