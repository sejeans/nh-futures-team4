# 조건부 주문 계획: "조건이 되면 이 주문을 보낸다"를 파일로 저장한다. 실행은 watch.py 가 한다
# 흐름: plan add (한도 사전 검사, pending) → 사람이 plan approve (active) → watch 가 조건 충족 시 한도 재검사 후 전송
# 사람의 승인은 계획 단계에서 한 번만 받는다. 조건이 충족된 뒤에는 LLM 과 사람을 거치지 않는다 (판단 지연으로 생기는 슬리피지 제거)
# 상태: pending(승인 대기) active(감시 중) done(전송 완료) failed(거부, 오류) expired(만료) cancelled(취소) unknown(전송 중 중단, 확인 필요)
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta

from . import client as api
from . import core

PLANS = core.STATE / "plans"
HEARTBEAT = core.STATE / "watch.json"
COND_RE = re.compile(r"^\s*(last|bid|ask)\s*(<=|>=)\s*([0-9]+(?:\.[0-9]+)?)\s*$")


def parse_cond(text):
    """'ask<=104.50' → {"field": "ask", "op": "<=", "value": 104.5}. 필드는 last, bid, ask, 비교는 <=, >= 만"""
    m = COND_RE.match(text or "")
    if not m:
        raise ValueError(f"조건 형식 오류: {text!r}. 예: 'ask<=104.50', 'last>=109.60' (필드 last|bid|ask, 비교 <=|>=)")
    return {"field": m[1], "op": m[2], "value": float(m[3]), "text": f"{m[1]}{m[2]}{m[3]}"}


def cond_met(cond, q):
    x = q.get(cond["field"])
    if not x:  # None 이나 0 (호가 없음)은 충족으로 보지 않는다
        return False
    return x <= cond["value"] + 1e-9 if cond["op"] == "<=" else x >= cond["value"] - 1e-9


DAYS = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6,
        "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
REL_RE = re.compile(r"^(오늘|내일|today|tomorrow|[월화수목금토일](?:요일)?|mon|tue|wed|thu|fri|sat|sun)\s+(\d{1,2}):(\d{2})$")


def parse_expiry(text, now=None):
    """'15:45' (오늘), '내일 15:00', '월 15:00' (가장 가까운 월요일), '2026-11-23 15:45'. 지난 시각이면 오류
    요일, 내일 표현을 프로그램이 해석한다. LLM 에게 날짜 계산을 맡기면 틀린다 (2026-11-21 '월요일 15시'를 오늘 15:30 으로 넣은 사례)"""
    now = now or datetime.now()
    s = text.strip().lower()
    try:
        m = REL_RE.match(s)
        if re.fullmatch(r"\d{1,2}:\d{2}", s):
            h, mi = map(int, s.split(":"))
            t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        elif m:
            w, h, mi = m[1], int(m[2]), int(m[3])
            base = now.replace(hour=h, minute=mi, second=0, microsecond=0)
            if w in ("오늘", "today"):
                t = base
            elif w in ("내일", "tomorrow"):
                t = base + timedelta(days=1)
            else:
                ahead = (DAYS[w[:3] if w.isascii() else w[0]] - now.weekday()) % 7
                t = base + timedelta(days=ahead)
                if t <= now:  # 오늘이 그 요일인데 시각이 지났으면 다음 주
                    t += timedelta(days=7)
        else:
            t = datetime.strptime(s, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError(f"만료 시각 형식 오류: {text!r}. 예: '15:45', '내일 15:00', '월 15:00', '2026-11-23 15:45'") from None
    if t <= now:
        raise ValueError(f"만료 시각 {t:%Y-%m-%d %H:%M} 이 이미 지났다")
    if t - now > timedelta(days=7):
        raise ValueError("만료 시각은 7일 이내")
    return t


# ---------- 파일 ----------
def _path(pid, suffix=".json"):
    if not str(pid).isalnum():
        raise ValueError("plan_id 형식 오류")
    return PLANS / f"{pid}{suffix}"


def load(pid):
    p = _path(pid)
    if not p.exists():
        if _path(pid, ".firing").exists():
            raise ValueError(f"{pid} 는 지금 전송 중")
        raise ValueError(f"없는 plan_id {pid}")
    return json.loads(p.read_text(encoding="utf-8"))


def save(plan):
    plan["updated"] = datetime.now().isoformat(timespec="milliseconds")
    api._write_atomic(_path(plan["id"]), json.dumps(plan, ensure_ascii=False, default=str))


def all_plans():
    PLANS.mkdir(parents=True, exist_ok=True)
    out = []
    for p in sorted(PLANS.glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue  # 쓰는 중이거나 이름이 바뀐 직후
    return out


def claim(pid):
    """active 계획을 실행용으로 꺼낸다. 이름 바꾸기가 원자적이라 watch 가 두 개 떠 있어도 한 번만 실행된다"""
    try:
        os.rename(_path(pid), _path(pid, ".firing"))
    except FileNotFoundError:
        return None
    return json.loads(_path(pid, ".firing").read_text(encoding="utf-8"))


def release(plan):
    """실행 결과를 저장하고 .firing 파일을 지운다"""
    save(plan)
    _path(plan["id"], ".firing").unlink(missing_ok=True)


# ---------- 명령 ----------
def _precheck(leg):
    """등록, 승인 시점의 한도 검사. 현재가 대비 괴리는 보지 않는다 (조건 가격은 지금 가격과 멀 수 있다. 실행 직전에 다시 본다)"""
    code, v = core.spec(leg["symbol"])
    lim = core.limits()
    pos = core.positions(v["market"]).get(code, {"qty": 0})["qty"]
    problems = core.check_leg(leg, {}, pos, lim)
    if core.HALT.exists():
        problems.append(f"정지 스위치가 켜져 있음: {core.HALT.read_text(encoding='utf-8')}")
    if core.client("domestic").env != "paper":
        problems.append("모의 환경(NH_ENV=paper)이 아님")
    return problems, pos


def add(side, symbol, qty, when, expires, reason, limit=None, market=False):
    cond = parse_cond(when)
    exp = parse_expiry(expires)
    code, v = core.spec(symbol)
    if market:
        leg = {"symbol": code, "side": side, "qty": qty, "type": "market", "price": None}
    else:  # 가격을 안 주면 조건 가격을 지정가로 쓴다. 조건보다 불리한 가격에는 체결되지 않는다
        px = limit if limit is not None else cond["value"]
        leg = {"symbol": code, "side": side, "qty": qty, "type": "limit", "price": px}
    problems, pos = _precheck(leg)
    q = core.quote(code, full=False)
    res = {"ok": not problems, "problems": problems}
    if problems:
        core.journal("계획 거부", leg=leg, cond=cond, problems=problems, reason=reason)
        return res
    pid = uuid.uuid4().hex[:8]
    plan = {"id": pid, "status": "pending", "created": datetime.now().isoformat(timespec="seconds"),
            "leg": leg, "name": v["name"], "cond": cond, "expires": exp.isoformat(timespec="minutes"),
            "expires_ts": exp.timestamp(), "reason": reason, "position_at_add": pos,
            "quote_at_add": {k: q[k] for k in ("last", "bid", "ask")}}
    if leg["type"] == "limit":
        plan["worst_price"] = leg["price"]
        plan["worst_notional"] = round(leg["price"] * v["mult"] * qty, 2)
    save(plan)
    core.journal("계획 등록", plan=plan)
    res.update(plan_id=pid, plan=plan, next="사용자에게 보여 주고 동의를 받은 뒤 사람이 'nhf plan approve <plan_id>'")
    if cond_met(cond, q):
        res["warning"] = f"조건이 이미 충족됨 ({cond['field']}={q[cond['field']]}). 승인하면 watch 가 즉시 실행한다"
    if not watch_alive():
        res["warning_watch"] = "nhf watch 가 실행 중이 아니다. 승인해도 watch 를 켜야 실행된다"
    return res


def approve(pid):
    plan = load(pid)
    if plan["status"] != "pending":
        return {"ok": False, "error": f"{pid} 상태가 {plan['status']} (pending 만 승인 가능)"}
    if time.time() > plan["expires_ts"]:
        plan["status"] = "expired"
        save(plan)
        return {"ok": False, "error": f"{pid} 만료됨 ({plan['expires']})"}
    problems, _ = _precheck(plan["leg"])
    if problems:
        return {"ok": False, "problems": problems}
    plan["status"], plan["approved_at"] = "active", datetime.now().isoformat(timespec="seconds")
    save(plan)
    core.journal("계획 승인", plan_id=pid)
    out = {"ok": True, "plan_id": pid, "status": "active"}
    if not watch_alive():
        out["warning_watch"] = "nhf watch 가 실행 중이 아니다. 'nhf watch' 를 켜야 실행된다"
    return out


def cancel(pid):
    plan = load(pid)
    if plan["status"] not in ("pending", "active"):
        return {"ok": False, "error": f"{pid} 상태가 {plan['status']} (pending, active 만 취소 가능)"}
    plan["status"] = "cancelled"
    save(plan)
    core.journal("계획 취소", plan_id=pid)
    return {"ok": True, "plan_id": pid, "status": "cancelled"}


def listing(show_all=False):
    rows = [p for p in all_plans() if show_all or p["status"] in ("pending", "active", "unknown")]
    keep = ("id", "status", "name", "leg", "cond", "expires", "reason", "result")
    return {"watch_running": watch_alive(), "plans": [{k: p[k] for k in keep if k in p} for p in rows]}


def watch_alive(max_age=5):
    try:
        hb = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
        return time.time() - hb["t"] < max_age
    except (OSError, ValueError, KeyError):
        return False


def selfcheck():
    c = parse_cond("ask <= 104.50")
    assert c == {"field": "ask", "op": "<=", "value": 104.5, "text": "ask<=104.50"}
    assert cond_met(c, {"ask": 104.5}) and cond_met(c, {"ask": 104.49}) and not cond_met(c, {"ask": 104.51})
    assert not cond_met(c, {"ask": None}) and not cond_met(c, {"ask": 0.0})
    assert cond_met(parse_cond("last>=109.6"), {"last": 109.6}) and not cond_met(parse_cond("last>=109.6"), {"last": 109.59})
    for bad in ("ask<104", "price<=1", "ask<=", "ask<=1;rm"):
        try:
            parse_cond(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    sat = datetime(2026, 11, 21, 23, 0)
    assert parse_expiry("월 15:00", sat) == parse_expiry("월요일 15:00", sat) == parse_expiry("Mon 15:00", sat) == datetime(2026, 11, 23, 15, 0)
    assert parse_expiry("내일 09:00", sat) == datetime(2026, 11, 22, 9, 0)
    now = datetime(2026, 11, 23, 10, 0)
    assert parse_expiry("월 15:00", now) == datetime(2026, 11, 23, 15, 0)   # 오늘이 월요일, 아직 안 지남
    assert parse_expiry("월 09:00", now) == datetime(2026, 11, 30, 9, 0)    # 지났으면 다음 주
    assert parse_expiry("15:45", now) == datetime(2026, 11, 23, 15, 45)
    for bad in ("09:00", "2026-12-31 10:00", "내일"):
        try:
            parse_expiry(bad, now)
            raise AssertionError(bad)
        except ValueError:
            pass
    return "plans selfcheck 통과"
