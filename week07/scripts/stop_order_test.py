# 해외 STOP-L 주문 접수, 조회, 취소 시험 (모의 서버, 2026-12-01 세진 승인)
#   uv run python scripts/stop_order_test.py
# 목적: 거래소(CME)가 STOP 주문을 받는지 확인한다. 받으면 해외 조건부 주문은 로컬 감시(watch) 대신 거래소에 맡길 수 있다
# 체결되지 않게 현재 매도호가보다 64틱 위에 매수 스탑을 건다. 접수를 확인하면 바로 취소한다
# 주문 본문 형식: 명세 overseas/order (glb_ord_tp_cd 4=STOP-L, ord_pric=지정가, stop_pric=스탑가격)
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nhf import client as api, core  # noqa: E402

SYM, TICKS_AWAY, LIMIT_EXTRA = "ZFH27", 64, 4


def find(c, ord_no):
    key = str(ord_no).strip().lstrip("0")
    return [r for r in c.order_history() if r.get("occurs1_ord_no", "").strip().lstrip("0") == key]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    c = core.client("overseas")
    if c.env != "paper":
        raise SystemExit("모의 환경에서만 실행한다")
    tick = core.SYMBOLS[SYM]["tick"]
    q = core.quote(SYM)
    stop = round(q["ask"] + TICKS_AWAY * tick, 7)
    limit = round(stop + LIMIT_EXTRA * tick, 7)
    log = {"t": datetime.now().isoformat(timespec="seconds"), "symbol": SYM, "quote": q, "stop": stop, "limit": limit}
    body = {"qt_div_cd": "1", "sym": SYM, "trd_div_cd": "1", "glb_ord_tp_cd": "4", "ord_qty": "1",
            "ord_pric": str(limit), "stop_pric": str(stop), "org_ord_no": "0"}
    log["order_body"] = body
    core.journal("STOP 시험 전송", body=body)
    t0 = time.time()
    try:
        res = c.call(api.O + "order", body)
        log["order_response"] = res
    except api.NHError as e:
        log["order_error"] = str(e)
        res = {}
    log["ack_ms"] = round((time.time() - t0) * 1000)
    ord_no = str(res.get("ord_no", "")).strip()
    print(json.dumps({"order": log.get("order_response") or log.get("order_error"), "ack_ms": log["ack_ms"]}, ensure_ascii=False))
    if ord_no.lstrip("0"):
        time.sleep(2)
        log["history_after_order"] = api.mask(find(c, ord_no))
        log["positions_after_order"] = core.positions("overseas")
        log["cancel"] = core.cancel(SYM, "buy", 1, ord_no)
        time.sleep(2)
        log["history_after_cancel"] = api.mask(find(c, ord_no))
        log["positions_after_cancel"] = core.positions("overseas")
    out = core.RESULTS / f"stop_test_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(log, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: log.get(k) for k in ("history_after_order", "cancel", "history_after_cancel",
                                              "positions_after_cancel")}, ensure_ascii=False, default=str)[:3000])
    print(out)


if __name__ == "__main__":
    main()
