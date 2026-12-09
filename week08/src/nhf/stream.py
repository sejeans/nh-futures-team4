# 실시간 시세 수신 (WebSocket). nhf watch --ws 가 쓴다
# 명세: API 참고자료/전체_API_문서.xlsx 의 web-socket-key, KA(국내 체결), KB(국내 호가), FA(해외 체결), FB(해외 호가)
# 접속 순서 (2026-12-05 모의 서버에서 국내, 해외 모두 확인, results/ws_probe/)
#   1) GET /permission/v1/web-socket-key → access_key (접속 1회용)
#   2) wss://.../trade/ws-stream?access_key=... 접속 후 session_init(JWT) → {"code":"INIT","msg":"INIT_SUCCESS"}
#   3) 구독 {"header":{"api_ver":"1","action":"A"},"body":{"action_code":"KA","action_sym":"A656C000"}}
#      → {"code":"RT_INIT","data":{...}} (명세 예시는 rt_cd 였지만 실제 응답 키는 code)
#   4) {"code":"pingpong"} 를 받으면 그대로 돌려보낸다. 안 보내면 서버가 끊는다
# 설계
#   - 스레드 하나가 접속, 수신, 구독 변경, 재접속을 전부 맡는다 (소켓을 한 스레드만 만진다)
#   - watch 는 want 에 종목을 넣고 quote() 로 최신값을 읽는다. 연결이 안 됐거나 구독 응답 전이면 None → watch 가 REST 로 조회
#   - 시작값은 REST 시세(seed). WebSocket 이 바꾼 필드만 덮어쓴다
#   - 실시간 메시지는 유형별 처음 SAMPLE_N 건과 구독 응답, 오류를 results/ws_log/ 에 남긴다 (형식 확인용)
# websocket-client 는 선택 의존성이다 (pip install "nhf[ws]"). core, CLI 는 여전히 표준 라이브러리만 쓴다
import json
import threading
import time
from datetime import datetime

from . import client as api
from . import core

CODES = {"domestic": ("KA", "KB"), "overseas": ("FA", "FB")}  # 체결, 호가
SAMPLE_N = 20
BACKOFF = [1, 2, 5, 10, 30]
INIT_TIMEOUT = 5.0


def hide(x):
    """api.mask 에 더해 action_acnt(O1 구독 응답의 계좌번호, 12/05)도 가린다"""
    x = api.mask(x)
    if isinstance(x, dict):
        return {k: "***" if k.endswith("acnt") else hide(v) for k, v in x.items()}
    return [hide(v) for v in x] if isinstance(x, list) else x


def parse(body):
    """실시간 body → 바뀐 시세 필드. 체결 메시지에서는 현재가(last_pric)만, 호가 메시지에서는 1호가(ask_pric_1,
    bid_pric_1)만 읽는다. 값이 비면 넣지 않는다
    체결 메시지(KA, FA)의 ask_best_pric, bid_best_pric 는 체결 시점의 호가다. 호가 메시지(KB, FB)가 준 최신 호가를
    덮어쓰므로 읽지 않는다 (12/07 ZN 측정)"""
    out = {}
    for src, dst in (("last_pric", "last"), ("ask_pric_1", "ask"), ("bid_pric_1", "bid")):
        if src in body:
            v = core.num(body[src])
            if v:
                out[dst] = v
    return out


class Stream:
    def __init__(self, market, wake=None, emit=None):
        self.market = market
        self.want = set()       # watch 가 정하는 구독 종목
        self.subs = {}          # 종목코드: RT_INIT 받은 action_code 집합
        self.q = {}             # 종목코드: 시세 dict (REST seed + 실시간)
        self.connected = False
        self.stats = {"msgs": 0, "ticks": 0, "pingpong": 0, "reconnects": 0, "rt_fail": 0}
        self.wake = wake or threading.Event()
        self.emit = emit or (lambda *a, **k: None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._samples = {}
        self._ws = None
        self._thread = threading.Thread(target=self._run, name=f"stream-{market}", daemon=True)

    @property
    def c(self):  # 접속할 때 만든다. selfcheck 는 키(.env) 없이 실행된다
        return core.client(self.market)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    # --- watch 가 부르는 쪽 ---
    def seed(self, code, q):
        """REST 시세로 시작값을 넣는다. 이미 있으면 그대로 둔다 (실시간으로 받은 값이 더 새롭다)"""
        with self._lock:
            self.q.setdefault(code, {**q, "t_ws": None})

    def quote(self, code):
        """구독이 살아 있으면 최신 시세 (REST seed 에 실시간 값을 덮은 것). 아니면 None"""
        with self._lock:
            if not self.connected or not set(CODES[self.market]) <= self.subs.get(code, set()) or code not in self.q:
                return None
            return dict(self.q[code])

    # --- 스레드 ---
    def _log(self, kind, msg, **kw):
        d = api.RESULTS / "ws_log"
        d.mkdir(parents=True, exist_ok=True)
        rec = {"t": datetime.now().isoformat(timespec="milliseconds"), "market": self.market, "kind": kind, **kw,
               "msg": hide(msg)}
        with open(d / f"{datetime.now():%Y%m%d}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _send(self, action, code, sym):
        body = {"action_code": code, "action_sym": sym}
        self._ws.send(json.dumps({"header": {"api_ver": "1", "action": action}, "body": body}))
        self._log("send", body, action=action)

    def _connect(self):
        import websocket  # 선택 의존성
        url = self.c.ws_url()
        t0 = time.perf_counter()
        ws = websocket.create_connection(url, timeout=10)
        self._ws = ws
        ws.send(json.dumps({"header": {"api_ver": "1", "action": "0"},
                            "body": {"action_code": "session_init", "session_token": self.c.jwt()}}))
        until = time.perf_counter() + INIT_TIMEOUT
        while time.perf_counter() < until:
            ws.settimeout(max(0.1, until - time.perf_counter()))
            m = json.loads(ws.recv())
            if m.get("code") == "pingpong":
                ws.send(json.dumps(m))
                continue
            self._log("init", m)
            if m.get("code") == "INIT" and m.get("msg") == "INIT_SUCCESS":
                with self._lock:  # 끊긴 동안의 시세는 버린다. watch 가 REST 로 다시 채운다 (seed)
                    self.subs, self.q, self.connected = {}, {}, True
                self.emit("실시간 연결", market=self.market, ms=round((time.perf_counter() - t0) * 1000))
                return
            raise api.NHError(f"session_init 실패: {m}")
        raise api.NHError("session_init 응답 없음")

    def _sync(self):
        """want 와 구독 상태를 맞춘다. RT_INIT 를 받기 전에는 보낸 것으로 기록해 중복 전송을 막는다"""
        for code in sorted(self.want - set(self._sent)):
            for ac in CODES[self.market]:
                self._send("A", ac, code)
            self._sent[code] = time.time()
        for code in sorted(set(self._sent) - self.want):
            for ac in CODES[self.market]:
                self._send("D", ac, code)
            del self._sent[code]
            with self._lock:
                self.subs.pop(code, None)

    def _handle(self, raw):
        self.stats["msgs"] += 1
        try:
            m = json.loads(raw)
        except ValueError:
            self._log("raw", {"raw": str(raw)[:500]})
            return
        if m.get("code") == "pingpong":
            self._ws.send(raw)
            self.stats["pingpong"] += 1
            return
        if m.get("header"):  # 실시간 데이터
            body, header = m.get("body") or {}, m.get("header") or {}
            if not isinstance(body, dict):
                self._log("unknown", m)
                return
            kind = header.get("action_code") or header.get("tr_cd") or ("book" if "ask_pric_1" in body else "trade")
            n = self._samples.get(kind, 0)
            if n < SAMPLE_N:
                self._samples[kind] = n + 1
                self._log("sample", m, n=n + 1)
            code = str(body.get("sym") or body.get("action_sym") or "").strip()
            upd = parse(body)
            if code and upd:
                with self._lock:
                    if code in self.q:
                        self.q[code].update(upd, t_ws=time.time())
                self.stats["ticks"] += 1
                self.wake.set()
            return
        code = m.get("code") or m.get("rt_cd")  # 구독 응답. 실제는 code, 명세 예시는 rt_cd
        data = m.get("data") or {}
        self._log("reply", m)
        if code == "RT_INIT" and data.get("action") == "A":
            with self._lock:
                self.subs.setdefault(data.get("action_sym", ""), set()).add(data.get("action_code"))
            self.wake.set()
        elif code == "RT_FAIL":
            self.stats["rt_fail"] += 1
            self.emit("실시간 구독 실패", market=self.market, reply=hide(m))

    def _run(self):
        import websocket
        fails = 0
        while not self._stop.is_set():
            self._sent = {}
            try:
                self._connect()
                fails = 0
                while not self._stop.is_set():
                    self._sync()
                    self._ws.settimeout(0.5)
                    try:
                        self._handle(self._ws.recv())
                    except websocket.WebSocketTimeoutException:
                        continue
            except Exception as e:
                if self._stop.is_set():
                    break
                with self._lock:
                    self.connected = False
                self.stats["reconnects"] += 1
                self._log("error", {"error": f"{type(e).__name__}: {e}"})
                wait = BACKOFF[min(fails, len(BACKOFF) - 1)]
                fails += 1
                self.emit("실시간 연결 끊김", market=self.market, error=f"{type(e).__name__}: {e}", retry_in=wait)
                self.wake.set()  # watch 가 바로 REST 로 넘어가게
                self._stop.wait(wait)
            finally:
                try:
                    if self._ws is not None:
                        self._ws.close()
                except Exception:
                    pass
                self._ws = None
        with self._lock:
            self.connected = False


def selfcheck():
    assert parse({"sym": "A656C000", "last_pric": "000103.65", "ask_best_pric": ["103.66"], "bid_best_pric": ""}) \
        == {"last": 103.65}  # 체결 메시지의 호가는 무시
    assert parse({"ask_pric_1": "103.66", "bid_pric_1": "103.65", "ask_pric_2": "103.67"}) == {"ask": 103.66, "bid": 103.65}
    assert parse({"last_pric": "", "ask_pric_1": "0"}) == {}  # 빈 값, 0 은 넣지 않는다
    assert hide({"data": {"action_acnt": "123", "action_sym": "X"}}) == {"data": {"action_acnt": "***", "action_sym": "X"}}
    s = Stream("domestic")  # 스레드 시작 안 함. 연결 전에는 quote 가 None (watch 가 REST 로 조회)
    s.seed("A656C000", {"last": 1.0, "bid": 1.0, "ask": 1.1})
    assert s.quote("A656C000") is None
    s.connected, s.subs["A656C000"] = True, {"KA"}
    assert s.quote("A656C000") is None  # 호가 구독 응답 전
    s.subs["A656C000"].add("KB")
    assert s.quote("A656C000")["ask"] == 1.1
    return "stream selfcheck 통과"
