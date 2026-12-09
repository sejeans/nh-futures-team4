# NH선물 REST API 클라이언트 (국내 NH, 해외 NHOverseas)
# 원본: week02/nh.py (토큰 재사용, 호출 간격, 재시도, 응답 로그, 실주문 차단), week03/nh_os.py (해외 경로)
# 바꾼 점 (2026-11-21)
#   1) urllib (매 호출 새 연결 + TLS 핸드셰이크) 대신 http.client 연결 재사용. 로그에 conn=new|reuse 를 남겨 효과를 잰다
#   2) 토큰을 .nhf/token_*.json 에 저장해 여러 프로세스(nhf 명령, watch, MCP 서버)가 같은 토큰을 쓴다
#   3) .env, 로그 위치를 NHF_HOME 기준으로 찾는다 (week 폴더 import 없이 단독 실행)
import http.client
import json
import os
import socket
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

# 두 가지 실행 방식 (12/05 설치 한 줄 대응)
#   저장소에서 (uv run nhf): 패키지 위에 pyproject.toml 이 있다. HOME = 저장소 폴더 (final/, week08/)
#   설치해서 (uv tool install ...): HOME = ~/.nhf. .env, 주문표, 결과가 여기에 쌓인다
# 패키지와 함께 배포하는 파일(symbols.json, limits.json, 전략 원본 데이터)은 PKG 안에 있다. HOME 에 같은 이름이 있으면 그것을 쓴다
PKG = Path(__file__).resolve().parent
SOURCE = (PKG.parents[1] / "pyproject.toml").exists()
HOME = Path(os.environ.get("NHF_HOME") or (PKG.parents[1] if SOURCE else Path.home() / ".nhf"))
STATE = HOME / (".nhf" if SOURCE else "state")  # 토큰, 주문표, 계획 (gitignore). 설치본은 ~/.nhf/state
RESULTS = HOME / "results"
LOG_DIR = RESULTS / "api_log"
LOG_NAME = "{:%Y%m%d}_" + socket.gethostname() + ".jsonl"  # PC 이름을 붙인다: 두 PC가 같은 파일에 쓰면 git 충돌 (11/11)

BASE_URLS = {"paper": "https://apidemo.futures.co.kr", "real": "https://api.futures.co.kr"}
TIMEOUT = 10
RETRIES = 3
BACKOFF = [0.5, 1, 2, 4]
MIN_GAP = {"quote": 0.1, "account": 0.1, "order": 0.2, "auth": 0.34}  # 초당 시세 10, 계좌 10, 주문 5, 인증 3 (운영안내 17p)
ORDER_FRESH_SEC = 3  # 주문 직전 연결이 이만큼 놀았으면 새로 연결한다. 끊긴 연결로 보내면 접수 여부를 알 수 없다
ORDER_PATHS = {"order", "modify", "cancel", "order-night", "modify-night", "cancel-night"}
ACCOUNT_PATHS = {"deposit", "open-interest", "order-history", "order-error", "orderable-quantity", "cumulative-pl"}
RATE_CODES = {"EGW020", "EGW036"}   # 허용량, 속도 초과 (운영안내 22p)
TOKEN_CODES = {"EGW018", "EGW052", "EGW023"}  # 토큰 만료, 무효. EGW023 은 발급 직후 1회 401, 다음 호출은 정상 (2026-11-08 로그)
MASK_SUFFIX = ("ac_no", "ac_nm", "ip_addr", "user_id")  # 로그와 출력에 남기지 않는다 (국내 user_ip_addr, 해외 ip_addr, user_id)
BAL_SIDE = {"1": 1, "2": -1}  # 국내 잔고 trd_div 1 매수, 2 매도 (10/26 확인)
EXCH = "FCME"  # 해외: F(선물) + 거래소코드 (명세 overseas/price)
D, O = "/trade/v1/domestic/", "/trade/v1/overseas/"


class NHError(Exception):
    pass


class OrderUnknown(NHError):
    """주문 응답을 못 받음. 체결됐을 수 있으니 재주문 전에 주문내역과 잔고를 먼저 본다 (운영안내 22p)"""


def _kind(path):
    seg = path.rstrip("/").rsplit("/", 1)[-1]
    return "order" if seg in ORDER_PATHS else "account" if seg in ACCOUNT_PATHS else "quote"


def mask(x):
    if isinstance(x, dict):
        return {k: "***" if k.endswith(MASK_SUFFIX) else mask(v) for k, v in x.items()}
    if isinstance(x, list):
        return [mask(v) for v in x]
    return x


def _codes(res):
    text = json.dumps(res, ensure_ascii=False)
    return {c for c in RATE_CODES | TOKEN_CODES if c in text}


def find_env_file():
    if os.environ.get("NHF_ENV_FILE"):
        return Path(os.environ["NHF_ENV_FILE"])
    for d in (HOME, *HOME.parents, Path.cwd()):
        if (d / ".env").exists():
            return d / ".env"
    raise NHError(f".env 를 찾지 못함 ({HOME} 와 상위 폴더, 현재 폴더). NHF_ENV_FILE 로 지정하거나 {HOME / '.env'} 에 만든다")


def config_file(name):
    """읽을 설정 파일: HOME 에 있으면 그것(사용자가 고친 한도 등), 없으면 패키지 기본값"""
    p = HOME / name
    return p if p.exists() and not SOURCE else PKG / name


def config_target(name):
    """쓸 위치: 저장소에서는 패키지 파일 그대로(커밋 대상), 설치본에서는 HOME"""
    return PKG / name if SOURCE else HOME / name


def load_env(path):
    env = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class NH:
    KEY = "NH_DOMESTIC"  # 국내, 해외 권한이 키마다 따로라 .env 에 두 쌍을 둔다 (2026-11-08)

    def __init__(self, env_file=None):
        env = load_env(env_file or find_env_file())
        self.env = env.get("NH_ENV", "paper")
        self.base = BASE_URLS[self.env]
        self._host = urllib.parse.urlsplit(self.base).hostname
        self._key, self._secret = env[f"{self.KEY}_APP_KEY"], env[f"{self.KEY}_APP_SECRET"]
        self._token_file = STATE / f"token_{self.KEY.lower()}_{self.env}.json"
        self._token, self._token_until = None, 0.0  # until 은 벽시계(epoch). 프로세스끼리 공유하므로 perf_counter 를 쓰지 않는다
        self._last = {}
        self._conn, self._conn_used = None, 0.0

    # --- 연결 ---
    def _close(self):
        if self._conn is not None:
            self._conn.close()
        self._conn = None

    def _http(self, path, data, headers, kind):
        gap = MIN_GAP[kind] - (time.perf_counter() - self._last.get(kind, 0.0))
        if gap > 0:
            time.sleep(gap)
        self._last[kind] = time.perf_counter()
        if kind == "order" and time.perf_counter() - self._conn_used > ORDER_FRESH_SEC:
            self._close()
        for fresh_retry in (False, True):
            reused = self._conn is not None
            if not reused:
                self._conn = http.client.HTTPSConnection(self._host, timeout=TIMEOUT)
            t0 = time.perf_counter()
            try:
                self._conn.request("POST", path, body=data, headers=headers)
                r = self._conn.getresponse()
                status, text = r.status, r.read().decode("utf-8", "replace")
            except (OSError, http.client.HTTPException) as e:
                self._close()
                # 재사용 연결이 서버 쪽에서 닫혀 있었으면 조회는 새 연결로 한 번 더. 주문은 접수됐을 수 있어 올려 보낸다
                if reused and kind != "order" and not fresh_retry:
                    continue
                if isinstance(e, OSError):
                    raise
                raise OSError(repr(e)) from e  # IncompleteRead 등. call() 이 OSError 로 받아 처리한다
            self._conn_used = time.perf_counter()
            if r.getheader("Connection", "").lower() == "close":
                self._close()
            break
        try:
            res = json.loads(text)
        except ValueError:
            res = {"_raw": text[:500]}
        return status, res, round(time.perf_counter() - t0, 4), "reuse" if reused else "new"

    # --- 토큰 (파일 공유) ---
    def _read_token_file(self):
        try:
            t = json.loads(self._token_file.read_text(encoding="utf-8"))
            return t["token"], float(t["until"])
        except (OSError, ValueError, KeyError):
            return None, 0.0

    def _ensure_token(self, rejected=None):
        """쓸 수 있는 토큰을 준비한다. rejected 는 방금 서버가 거부한 토큰: 파일에 같은 토큰이 있으면 새로 발급한다"""
        if self._token and self._token != rejected and time.time() < self._token_until:
            return
        tok, until = self._read_token_file()
        if tok and tok != rejected and time.time() < until:  # 다른 프로세스가 이미 새로 받아 둔 토큰
            self._token, self._token_until = tok, until
            return
        self._auth()

    def _auth(self):
        body = urllib.parse.urlencode({"grant_type": "client_credentials",
                                       "appkey": self._key, "appsecret": self._secret}).encode()
        status, res, _, _ = self._http("/auth-service/v1/token", body,
                                       {"Content-Type": "application/x-www-form-urlencoded"}, "auth")
        if status != 200 or "access_token" not in res:
            raise NHError(f"토큰 발급 실패 HTTP {status} {_codes(res) or ''}")  # 응답 본문은 찍지 않는다
        self._token = f"{res.get('token_type') or 'Bearer'} {res['access_token']}"
        # expires_in 이 없으면 하루로 둔다. 그 전에 만료되면 만료 오류코드를 받고 재발급한다
        self._token_until = time.time() + (int(res["expires_in"]) - 60 if res.get("expires_in") else 86400)
        _write_atomic(self._token_file, json.dumps({"token": self._token, "until": self._token_until}))

    # --- 호출 ---
    def _log(self, path, body, status, res, elapsed, attempt, conn):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        rec = {"ts": datetime.now().isoformat(timespec="milliseconds"), "env": self.env, "path": path,
               "request": mask(body), "status": status, "elapsed": elapsed, "conn": conn, "attempt": attempt,
               "pid": os.getpid(), "response": mask(res)}
        with open(LOG_DIR / LOG_NAME.format(datetime.now()), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def call(self, path, body):
        kind = _kind(path)
        if kind == "order" and (self.env != "paper" or self.base != BASE_URLS["paper"]):
            raise NHError("주문은 모의(NH_ENV=paper)에서만 보낸다")
        rejected = None
        for attempt in range(RETRIES + 1):
            self._ensure_token(rejected)
            headers = {"Authorization": self._token, "Content-Type": "application/json"}
            try:
                status, res, elapsed, conn = self._http(path, json.dumps(body).encode(), headers, kind)
            except OSError as e:  # 타임아웃, 연결 끊김, SSL 오류 (11/09 응답 읽다가 SSLV3_ALERT_BAD_RECORD_MAC)
                self._log(path, body, None, {"_error": repr(e)}, None, attempt, None)
                if kind == "order":
                    raise OrderUnknown(f"주문 응답 없음 ({e!r})") from e
                time.sleep(BACKOFF[attempt])
                continue
            self._log(path, body, status, res, elapsed, attempt, conn)
            codes = _codes(res)
            if codes & TOKEN_CODES:          # 게이트웨이에서 막힌 요청이라 주문도 재전송해도 된다
                rejected, self._token = self._token, None
                continue
            if codes & RATE_CODES or status == 429:
                time.sleep(BACKOFF[attempt])
                continue
            if status >= 500:
                if kind == "order":
                    raise OrderUnknown(f"주문 HTTP {status}")
                time.sleep(BACKOFF[attempt])
                continue
            if status != 200:
                raise NHError(f"HTTP {status} {path} {res.get('errorCode') or res.get('msg_cd', '')} "
                              f"{res.get('errorMessage') or res.get('msg_cntn', '')}".strip())
            return res
        raise NHError(f"{path}: {RETRIES}회 재시도 후 실패")

    # --- WebSocket 키 (stream.py) ---
    WS_BASE = {"paper": "wss://apidemo.futures.co.kr", "real": "wss://api.futures.co.kr"}

    def ws_url(self):
        """접속 1회용 access_key 를 받아 wss 주소를 만든다. 명세 web-socket-key 는 GET (다른 경로는 전부 POST)
        국내, 해외 키가 따로라 시장마다 따로 받는다 (12/05 둘 다 INIT_SUCCESS)"""
        rejected = None
        for attempt in range(2):
            self._ensure_token(rejected)
            conn = http.client.HTTPSConnection(self._host, timeout=TIMEOUT)
            try:
                conn.request("GET", "/permission/v1/web-socket-key", headers={"Authorization": self._token})
                r = conn.getresponse()
                status, text = r.status, r.read().decode("utf-8", "replace")
            finally:
                conn.close()
            try:
                res = json.loads(text)
            except ValueError:
                res = {"_raw": text[:200]}
            self._log("/permission/v1/web-socket-key", {}, status, {k: "***" if k == "access_key" else v
                                                                    for k, v in res.items()}, None, attempt, "new")
            if _codes(res) & TOKEN_CODES and attempt == 0:
                rejected, self._token = self._token, None
                continue
            if status != 200 or not res.get("access_key"):
                raise NHError(f"웹소켓 키 발급 실패 HTTP {status} {_codes(res) or ''}")
            return f"{self.WS_BASE[self.env]}/trade/ws-stream?access_key={res['access_key']}"
        raise NHError("웹소켓 키 발급 실패 (토큰 재발급 후에도)")

    def jwt(self):
        """session_init 에 넣는 토큰. 'Bearer ' 을 뗀 값으로 INIT_SUCCESS (12/05)"""
        self._ensure_token()
        return self._token.split(" ", 1)[-1]

    # --- 국내 시세 ---
    def price(self, sym):
        return self.call(D + "price", {"sym": sym})

    def price_bid(self, sym):
        return self.call(D + "price-bid", {"exch_cd": "KSP", "sym": sym})

    def chart_minute(self, sym, dcnt=5, req_qty=40):
        return self.call(D + "chart-minute", {"nght_tp": "1", "sym": sym, "dcnt": str(dcnt), "req_qty": str(req_qty)})

    # --- 국내 계좌 ---
    # TODO: open_interest, order_history 는 첫 페이지만 읽는다 (team-09 제보 11/16). 최종프로젝트_아이디어.md "수정할 사항"
    def deposit(self, biz_dt=None):  # 영업일이어야 값이 나온다 (일요일 조회는 전부 0, 10/25)
        return self.call(D + "deposit", {"biz_dt": biz_dt or f"{datetime.now():%Y%m%d}"})

    def open_interest(self):
        return self.call(D + "open-interest", {"nxt_key": ""})

    def order_history(self):
        return self.call(D + "order-history",
                         {"trd_div": "0", "exec_div": "0", "trd_tm_div_cd": "0", "ord_div_cd": "0", "nxt_key": ""})

    def find_fill(self, ord_no, tries=5):
        """주문내역에서 체결(또는 거부)을 찾는다. 못 찾으면 None"""
        key = str(ord_no).strip().lstrip("0")
        for _ in range(tries):
            for r in self.order_history().get("Occurs1") or []:
                if r.get("occurs1_ord_no", "").strip().lstrip("0") != key:
                    continue
                qty = float(r.get("occurs1_exec_qty") or 0)
                reject = (r.get("occurs1_ord_rejt_rsn") or "").strip()
                if qty > 0 or reject:
                    px = float(r.get("occurs1_avg_exec_pric") or 0) or float(r.get("occurs1_exec_pric") or 0)
                    return {"qty": qty, "px": px or None, "status": r.get("occurs1_ord_sts_nm"),
                            "time": r.get("occurs1_exch_exec_tm"), "reject": reject}
            time.sleep(1)
        return None


class NHOverseas(NH):
    KEY = "NH_OVERSEAS"

    def pages(self, name, body, start="", max_pages=100):
        """nxt_key 를 따라가며 Occurs1 을 모은다. 키가 비거나 9 로만 채워지면 끝.
        chart-minute 은 마지막 페이지에 9 32자리를 주고, 그 키로 다시 부르면 처음 페이지로 돌아간다 (2026-11-01)"""
        out, key = [], start
        for _ in range(max_pages):
            r = self.call(O + name, {**body, "nxt_key": key})
            out += r.get("Occurs1") or []
            nxt = (r.get("nxt_key") or "").strip()
            if not r.get("Occurs1") or set(nxt) <= {"9"} or nxt == key:
                return out
            key = nxt
        raise NHError(f"{name}: {max_pages}페이지를 넘었다 (nxt_key 반복 의심)")

    def price(self, sym):
        # 한 번에 한 종목만. 2종목을 넣으면 빈 응답 (11/01 확인, 11/17 운영진 답변: 1종목씩이 정상)
        return self.call(O + "price", {"Iccurs1": [{"iccurs1_exch_cd": EXCH, "iccurs1_sym": sym}]})["Occurs1"][0]

    def chart_minute(self, sym, dcnt=5, req_qty=300):
        # req_qty 를 9999 로 줘도 한 페이지에 495봉까지만 온다 (2026-11-01)
        body = {"exch_cd": EXCH, "sym": sym, "inq_strt_dt": "00000000", "strt_tm": "000000", "inq_ed_dt": "99999999",
                "ed_tm": "235959", "req_qty": str(req_qty), "dcnt": str(dcnt), "cidx_yn": "0", "nxt_key": "99999999"}
        return self.call(O + "chart-minute", body).get("Occurs1") or []

    def deposit(self, cur="USD", biz_dt=""):
        # biz_dt 를 빈 문자열로 보내면 400 ETR018. 당일 조회는 키 자체를 뺀다 (운영진 답변 11/17)
        body = {"cur_cd": cur, "cvs_div": "1"}
        if biz_dt:
            body["biz_dt"] = biz_dt
        return self.call(O + "deposit", body)

    def open_interest(self):
        return self.pages("open-interest", {})

    def order_history(self):
        return self.pages("order-history", {"inq_div": "0", "prd_cd": "", "trd_div_cd": "0"})

    def find_fill(self, ord_no, tries=5):
        """주문내역에서 체결(또는 거부)을 찾는다. 못 찾으면 None. 주문상태 6=전체체결 9=거부 (명세)"""
        key = str(ord_no).strip().lstrip("0")
        for _ in range(tries):
            for r in self.order_history():
                if r.get("occurs1_ord_no", "").strip().lstrip("0") != key:
                    continue
                qty = float(r.get("occurs1_exec_qty") or 0)
                reject = (r.get("occurs1_rejt_rsn") or "").strip()
                if qty > 0 or reject or r.get("occurs1_ord_sts", "").strip() == "9":
                    px = float(r.get("occurs1_ord_avg_pric") or 0) or float(r.get("occurs1_exec_pric") or 0)
                    return {"qty": qty, "px": px or None, "status": r.get("occurs1_ord_sts"),
                            "time": r.get("occurs1_exec_tm"), "reject": reject or r.get("occurs1_err_msg", "").strip()}
            time.sleep(1)
        return None


def selfcheck():
    assert _kind(D + "order") == "order" and _kind(D + "order-history") == "account" and _kind(D + "price") == "quote"
    m = mask({"Occurs1": [{"occurs1_ac_no": "1", "occurs1_ac_nm": "홍", "occurs1_user_ip_addr": "1.2.3.4",
                           "occurs1_ip_addr": "x", "occurs1_user_id": "y", "sym": "A"}]})
    assert m == {"Occurs1": [{"occurs1_ac_no": "***", "occurs1_ac_nm": "***", "occurs1_user_ip_addr": "***",
                              "occurs1_ip_addr": "***", "occurs1_user_id": "***", "sym": "A"}]}
    assert _codes({"rsp_cd": "EGW020"}) == {"EGW020"}
