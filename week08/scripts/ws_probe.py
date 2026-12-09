# WebSocket 연결 시험 (주문 없음, 조회 전용)
# 순서 (명세: API 참고자료/전체_API_문서.xlsx 의 web-socket-key, KA, FA, O1 시트)
#   1) GET /permission/v1/web-socket-key 로 access_key 발급 (접속 1회용)
#   2) wss://{도메인}/trade/ws-stream?access_key=... 접속
#   3) session_init 전송 → {"code":"INIT","msg":"INIT_SUCCESS"}
#   4) 구독 {"header":{"api_ver":"1","action":"A"},"body":{"action_code":"KA","action_sym":"A656C000"}} → rt_cd RT_INIT/RT_FAIL
#   5) {"code":"pingpong"} 를 받으면 그대로 돌려보낸다
# 주고받은 메시지를 results/ws_probe/ 에 남긴다. 키, 토큰은 남기지 않고 계좌번호는 가린다
# 실행: .venv/Scripts/python.exe scripts/ws_probe.py domestic 20     (시장, 수신 초)
import http.client
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import websocket  # websocket-client

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nhf import client as api  # noqa: E402
from nhf import core  # noqa: E402

WS_BASE = {"paper": "wss://apidemo.futures.co.kr", "real": "wss://api.futures.co.kr"}
SUBS = {"domestic": [("KA", "KTB3"), ("KB", "KTB3"), ("KA", "KTB10"), ("O1", None)],
        "overseas": [("FA", "ZN"), ("FB", "ZN"), ("O1", None)]}
OUT = api.RESULTS / "ws_probe"


def hide_acnt(x):
    if isinstance(x, dict):
        return {k: "***" if k.endswith("acnt") else hide_acnt(v) for k, v in x.items()}
    return [hide_acnt(v) for v in x] if isinstance(x, list) else x


def ws_key(c):
    """access_key 발급. client.call 은 POST 만 하므로 GET 을 직접 보낸다"""
    c._ensure_token()
    conn = http.client.HTTPSConnection(c._host, timeout=10)
    conn.request("GET", "/permission/v1/web-socket-key", headers={"Authorization": c._token})
    r = conn.getresponse()
    status, body = r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    conn.close()
    return status, body


def main(market="domestic", seconds=20, token_form="raw"):
    c = core.client(market)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{datetime.now():%Y%m%d_%H%M%S}_{market}.jsonl"
    log = open(path, "a", encoding="utf-8")

    def rec(kind, msg, **kw):
        # O1 구독 응답의 data.action_acnt 에 계좌번호가 온다 (12/05). api.mask 의 접미사(ac_no 등)에 안 걸려 따로 가린다
        msg = hide_acnt(msg)
        line = {"t": datetime.now().isoformat(timespec="milliseconds"), "kind": kind, **kw, "msg": api.mask(msg)}
        log.write(json.dumps(line, ensure_ascii=False) + "\n")
        log.flush()
        print(json.dumps(line, ensure_ascii=False)[:300])

    status, body = ws_key(c)
    key = body.get("access_key")
    rec("key", {k: ("***" if k == "access_key" and v else v) for k, v in body.items()}, http=status)
    if status != 200 or not key:
        return path

    t0 = time.perf_counter()
    ws = websocket.create_connection(f"{WS_BASE[c.env]}/trade/ws-stream?access_key={key}", timeout=10)
    rec("connect", {}, ms=round((time.perf_counter() - t0) * 1000))

    jwt = c._token.split(" ", 1)[1] if token_form == "raw" else c._token
    init = {"header": {"api_ver": "1", "action": "0"}, "body": {"action_code": "session_init", "session_token": jwt}}
    ws.send(json.dumps(init))
    rec("send", {"body": {"action_code": "session_init", "session_token": f"*** ({token_form})"}})

    def drain(until):
        while time.perf_counter() < until:
            ws.settimeout(max(0.1, until - time.perf_counter()))
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                return
            except websocket.WebSocketConnectionClosedException:
                rec("closed", {})
                return "closed"
            try:
                m = json.loads(raw)
            except ValueError:
                rec("recv_raw", {"raw": str(raw)[:500]})
                continue
            if m.get("code") == "pingpong":
                ws.send(raw)
                rec("pingpong", m)
            else:
                rec("recv", m)

    if drain(time.perf_counter() + 3) == "closed":
        return path
    for code, sym in SUBS[market]:
        b = {"action_code": code, **({"action_sym": core.spec(sym)[0]} if sym else {})}
        ws.send(json.dumps({"header": {"api_ver": "1", "action": "A"}, "body": b}))
        rec("send", b, action="A")
        if drain(time.perf_counter() + 1) == "closed":
            return path
    if drain(time.perf_counter() + seconds) != "closed":
        for code, sym in SUBS[market]:
            b = {"action_code": code, **({"action_sym": core.spec(sym)[0]} if sym else {})}
            ws.send(json.dumps({"header": {"api_ver": "1", "action": "D"}, "body": b}))
            rec("send", b, action="D")
        drain(time.perf_counter() + 2)
        ws.close()
    return path


if __name__ == "__main__":
    a = sys.argv[1:]
    print(main(a[0] if a else "domestic", int(a[1]) if len(a) > 1 else 20, a[2] if len(a) > 2 else "raw"))
