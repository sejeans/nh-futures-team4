# nhf watch: 승인된(active) 조건부 주문 계획의 시세를 감시하다가 조건이 충족되면 한도를 재검사하고 전송한다
# 터미널 하나에 띄워 둔다. 이벤트는 JSON 한 줄씩 출력한다. Ctrl+C 로 끈다
# 실행 경로에 LLM 과 사람이 없다: 시세 감지 → 한도 재검사 → 전송까지 이 프로세스가 처리한다
# 기록: 감지 시각, 전송 시각, 접수 지연, 체결가, 감지 시점 호가 대비 슬리피지 (results/orders_YYYYMMDD.jsonl)
import json
import os
import time
from datetime import datetime

from . import client as api
from . import core, notify, plans

HEARTBEAT_EVERY = 1.0
PNL_EVERY, PNL_MAX_AGE = 10.0, 30.0  # 손익은 감시 루프에서 미리 조회해 둔다. 조건 충족 후 전송 경로에 API 호출을 늘리지 않기 위해
PNL = {}  # 통화: (조회 시각, daily_pnl)
NOTIFY = True
DOMESTIC_HOURS = ("08:45", "15:45")  # 국채선물 정규장 (KRX). 장 밖에서는 조건이 맞아도 보내지 않는다


def market_open(code, now=None):
    """국내는 평일 정규장 시간만 True. 해외(CME)는 거의 24시간이라 검사하지 않는다 (서버 거부에 맡긴다)"""
    if core.SYMBOLS[code]["market"] != "domestic":
        return True
    now = now or datetime.now()
    return now.weekday() < 5 and DOMESTIC_HOURS[0] <= f"{now:%H:%M}" < DOMESTIC_HOURS[1]


def refresh_pnl(markets):
    for m in markets:
        try:
            d = core.daily_pnl(m)
            PNL[d["currency"]] = (time.time(), d)
        except Exception as e:  # 실패하면 기존 값이 낡아 가고, PNL_MAX_AGE 가 지나면 포지션을 늘리는 주문이 막힌다
            emit("손익 조회 오류", market=m, error=f"{type(e).__name__}: {e}")


def pnl_fresh():
    now = time.time()
    return {cur: d for cur, (t, d) in PNL.items() if now - t < PNL_MAX_AGE}


def alert(title, body):
    if NOTIFY:
        notify.notify(title, body)


def emit(event, **kw):
    print(json.dumps({"t": datetime.now().isoformat(timespec="milliseconds"), "event": event, **kw},
                     ensure_ascii=False, default=str), flush=True)


def heartbeat(interval, dry_run):
    api._write_atomic(plans.HEARTBEAT, json.dumps({"t": time.time(), "pid": os.getpid(),
                                                   "interval": interval, "dry_run": dry_run}))


def recover():
    """지난번 watch 가 전송 도중 멈췄으면 그 계획을 unknown 으로 둔다. 체결됐을 수 있어 다시 보내지 않는다"""
    plans.PLANS.mkdir(parents=True, exist_ok=True)
    for p in plans.PLANS.glob("*.firing"):
        plan = json.loads(p.read_text(encoding="utf-8"))
        plan["status"] = "unknown"
        plan["result"] = {"note": "전송 도중 watch 가 중단됨. 재전송하지 않는다. nhf orders, positions 로 확인"}
        plans.release(plan)
        core.journal("계획 확인 필요", plan_id=plan["id"], result=plan["result"])
        emit("확인 필요", plan_id=plan["id"], **plan["result"])


def fire(pid, q, t_detect, dry_run):
    plan = plans.claim(pid)
    if plan is None:  # 다른 watch 가 먼저 꺼냈거나 취소됨
        return
    leg = dict(plan["leg"])
    code, v = core.spec(leg["symbol"])
    side_px = q["ask"] if leg["side"] == "buy" else q["bid"]
    leg["est_price"] = side_px  # 감지 시점에 체결될 수 있던 가격. 슬리피지 기준
    timing = {"t_detect": datetime.fromtimestamp(t_detect).isoformat(timespec="milliseconds"),
              "quote_at_detect": {k: q[k] for k in ("last", "bid", "ask")}}
    lim = core.limits()
    problems = []
    if core.HALT.exists():
        problems.append(f"정지 스위치가 켜져 있음: {core.HALT.read_text(encoding='utf-8')}")
    if core.client("domestic").env != "paper":
        problems.append("모의 환경(NH_ENV=paper)이 아님")
    if core.sent_today() + 1 > lim["max_orders_per_day"]:
        problems.append(f"하루 주문 한도 {lim['max_orders_per_day']}건 초과")
    if not market_open(code):
        problems.append("국내 정규장 시간이 아님 (평일 08:45~15:45)")
    pos_all = core.positions(v["market"])
    pos = pos_all.get(code, {"qty": 0})["qty"]
    problems += core.check_leg(leg, q, pos, lim)  # 실행 직전 전체 재검사 (현재가 대비 괴리, 주문 금액 포함)
    problems += core.portfolio_check([leg], {v["market"]: pos_all}, lim, pnl_fresh())  # 총 노출, 손실 한도
    t_checked = time.time()
    timing["check_ms"] = round((t_checked - t_detect) * 1000)
    if dry_run:
        plan["status"] = "dry_run"
        plan["result"] = {"dry_run": True, "would_send": not problems, "problems": problems, "leg": leg,
                          "position_before": pos, **timing}
        plans.release(plan)
        core.journal("계획 실행(dry-run)", plan_id=pid, result=plan["result"])
        emit("dry-run", plan_id=pid, **plan["result"])
        alert(f"[dry-run] {plan['name']}", f"{'전송 가능' if not problems else '거부: ' + problems[0]} ({plan['cond']['text']})")
        return
    if problems:
        plan["status"], plan["result"] = "failed", {"problems": problems, **timing}
        plans.release(plan)
        core.journal("계획 실행 거부", plan_id=pid, result=plan["result"])
        emit("실행 거부", plan_id=pid, problems=problems)
        alert(f"조건부 주문 거부: {plan['name']}", problems[0])
        return
    t_send = time.time()
    r = core._send(leg)  # 전송 + 체결 확인. 응답이 없으면 재주문하지 않는다
    timing["detect_to_send_ms"] = round((t_send - t_detect) * 1000)
    if r.get("ack_ms") is not None:
        timing["detect_to_ack_ms"] = timing["detect_to_send_ms"] + r["ack_ms"]
    plan["status"] = ("done" if r["status"] in ("체결", "부분 체결", "접수(체결 미확인)")
                      else "unknown" if r["status"] == "응답 없음" else "failed")
    plan["result"] = {**r, **timing}
    plans.release(plan)
    core.journal("계획 실행", plan_id=pid, cond=plan["cond"], result=plan["result"])
    emit("실행", plan_id=pid, **plan["result"])
    side = "매수" if leg["side"] == "buy" else "매도"
    alert(f"조건부 주문 {r['status']}: {plan['name']}",
          f"{side} {leg['qty']}계약, 조건 {plan['cond']['text']}, 감지부터 접수까지 {timing.get('detect_to_ack_ms', '?')}ms")


def fire_crashed(pid, e):
    """fire 도중 예외. 전송했는지 알 수 없으므로 unknown 으로 두고 재전송하지 않는다"""
    f = plans._path(pid, ".firing")
    if not f.exists():
        return
    plan = json.loads(f.read_text(encoding="utf-8"))
    plan["status"] = "unknown"
    plan["result"] = {"error": f"{type(e).__name__}: {e}", "note": "재전송하지 않는다. nhf orders, positions 로 확인"}
    plans.release(plan)
    core.journal("계획 확인 필요", plan_id=pid, result=plan["result"])
    emit("확인 필요", plan_id=pid, **plan["result"])
    alert("조건부 주문 확인 필요", f"{plan.get('name', pid)}: 전송 여부 불명. nhf orders 로 확인")


def run(interval=0.2, once=False, dry_run=False):
    recover()
    emit("시작", interval=interval, dry_run=dry_run, halted=core.HALT.exists())
    last_hb, last_pnl, halt_noted = 0.0, 0.0, False
    while True:
        t0 = time.time()
        if t0 - last_hb > HEARTBEAT_EVERY:
            heartbeat(interval, dry_run)
            last_hb = t0
        halted = core.HALT.exists()
        if halted != halt_noted:
            emit("정지 스위치 켜짐" if halted else "정지 스위치 꺼짐")
            halt_noted = halted
        active = [p for p in plans.all_plans() if p["status"] == "active"]
        for p in active:
            if t0 > p["expires_ts"]:
                p["status"] = "expired"
                plans.save(p)
                core.journal("계획 만료", plan_id=p["id"])
                emit("만료", plan_id=p["id"])
        active = [p for p in active if p["status"] == "active"]
        if active and t0 - last_pnl > PNL_EVERY:
            refresh_pnl(sorted({core.SYMBOLS[p["leg"]["symbol"]]["market"] for p in active}))
            last_pnl = t0
        if not halted:
            for code in sorted({p["leg"]["symbol"] for p in active}):
                try:
                    q = core.quote(code)
                except Exception as e:  # 응답 형식 이상 등도 감시를 멈추지 않는다
                    emit("시세 오류", symbol=code, error=f"{type(e).__name__}: {e}")
                    continue
                t_q = time.time()
                for p in active:
                    if p["leg"]["symbol"] == code and plans.cond_met(p["cond"], q):
                        emit("조건 충족", plan_id=p["id"], cond=p["cond"]["text"],
                             quote={k: q[k] for k in ("last", "bid", "ask")})
                        try:
                            fire(p["id"], q, t_q, dry_run)
                        except Exception as e:
                            fire_crashed(p["id"], e)
        if once:
            return
        time.sleep(max(0.0, interval - (time.time() - t0)))


def main(interval, once, dry_run, notify_on=True):
    global NOTIFY
    NOTIFY = notify_on
    try:
        run(interval, once, dry_run)
    except KeyboardInterrupt:
        emit("종료")
    finally:
        plans.HEARTBEAT.unlink(missing_ok=True)
    return 0


def selfcheck():
    assert market_open("A656C000", datetime(2026, 11, 23, 9, 0))        # 월 09:00
    assert not market_open("A656C000", datetime(2026, 11, 23, 8, 44))   # 장 시작 전
    assert not market_open("A656C000", datetime(2026, 11, 23, 15, 45))  # 장 마감
    assert not market_open("A656C000", datetime(2026, 11, 21, 10, 0))   # 토요일
    assert market_open("ZFH27", datetime(2026, 11, 21, 3, 0))           # 해외는 검사 안 함
    return "watch selfcheck 통과"
