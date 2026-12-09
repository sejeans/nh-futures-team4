# 단독 실행 승인: 사람이나 외부 에이전트(Claude Code 등)가 nhf 를 직접 실행할 때, 주문으로 이어지는 명령
# (submit, plan approve, cancel)은 프로그램이 사람에게 직접 묻는다 (2026-12-01)
# nhf agent 는 자기 화면에서 y/n 을 묻고 cli.run 을 직접 부르므로 이 경로를 거치지 않는다 (두 번 묻지 않음)
# 표준입력은 읽지 않는다. `echo y | nhf submit ...` 처럼 다른 프로그램이 넘긴 y 로 통과하지 못하게 한다
# 묻는 곳: 1) 사람이 보는 콘솔 창이 있으면 콘솔 장치(Windows CONIN$, 그 외 /dev/tty)
#          2) Windows 에서 보이는 콘솔이 없으면(에이전트가 창 없이 실행) 확인 창(MessageBox)
#          3) 둘 다 없으면 거절. --yes 같은 생략 옵션은 두지 않는다
# 한계: 실수를 막는 장치다. 셸 권한이 있는 프로그램은 core 함수를 직접 부르거나 .env 의 키로 API 를 직접 호출할 수 있다
import re
import sys

TIMEOUT_S = 110  # 주문표 유효 시간(120초) 안에 답이 없으면 거절
MARGIN_S = 5     # 확인 창은 주문표 만료보다 이만큼 먼저 닫는다 (승인 직후 전송할 시간)
LEFT_RE = re.compile(r" / 남은 시간 (-?\d+)초")
SIDE_KO = {"buy": "매수", "sell": "매도"}


def describe(args):
    """승인 화면 내용. LLM 이 아니라 프로그램이 주문표, 계획 파일을 직접 읽는다 (agent 와 같은 함수)"""
    if args[0] == "cancel":
        _, symbol, side, qty, order_no = args
        return f"  주문 {order_no} 취소: {symbol} {SIDE_KO.get(side, side)} {qty}계약"
    from . import agent  # agent 가 cli 를 import 하므로 여기서 불러온다
    return agent.approval_text(args)


def _visible_console():
    """사람이 볼 수 있는 콘솔 창이 붙어 있는가. 창 없이 실행된 프로세스(CREATE_NO_WINDOW)는 콘솔이 있어도 보이지 않는다"""
    if sys.platform != "win32":
        return True
    import ctypes
    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    return bool(hwnd) and bool(ctypes.windll.user32.IsWindowVisible(hwnd))


def _ask_console(text):
    """콘솔 장치에서 직접 읽는다. 열 수 없으면 None"""
    dev_in, dev_out = ("CONIN$", "CONOUT$") if sys.platform == "win32" else ("/dev/tty", "/dev/tty")
    try:
        with open(dev_out, "w", encoding="utf-8") as out, open(dev_in, encoding="utf-8") as inp:
            out.write(f"\n[nhf 승인]\n{text}\n실행할까요? (y/n) ")
            out.flush()
            return inp.readline().strip().lower() in ("y", "yes")
    except OSError:
        return None


def window_body(text):
    """확인 창 본문과 대기 시간. 창에는 시간을 한 번만 적는다 (12/06 캡처에서 '남은 시간 120초'와 '110초 안에'가 같이 보여 헷갈림)
    주문표의 남은 시간 줄은 빼고, 창이 실제로 기다리는 시간(남은 시간 - MARGIN_S, 최대 TIMEOUT_S)만 질문에 적는다"""
    m = LEFT_RE.search(text)
    wait = TIMEOUT_S if not m else max(1, min(TIMEOUT_S, int(m.group(1)) - MARGIN_S))
    return f"{LEFT_RE.sub('', text)}\n\n실행할까요? ({wait}초 안에 답하지 않으면 자동으로 거절합니다)", wait


def _ask_window(text):
    """Windows 확인 창. 기본 버튼은 '아니요', 대기 시간 안에 답이 없으면 거절"""
    import ctypes
    flags = 0x4 | 0x30 | 0x100 | 0x1000 | 0x10000 | 0x40000  # 예/아니요, 경고, 기본 아니요, 시스템 모달, 앞으로, 맨 위
    body, wait = window_body(text)
    user32 = ctypes.windll.user32
    try:
        r = user32.MessageBoxTimeoutW(None, body, "nhf 주문 승인", flags, 0, wait * 1000)
    except AttributeError:
        r = user32.MessageBoxW(None, body, "nhf 주문 승인", flags)
    return r == 6  # IDYES. 시간 초과는 32000


def ask(args, console=None, window=None):
    """(승인 여부, 물은 곳). console, window 는 시험용 대체 함수"""
    text = f"nhf {' '.join(args)}\n{describe(args)}"
    console = console or _ask_console
    window = window or _ask_window
    if _visible_console():
        r = console(text)
        if r is not None:
            return r, "console"
    if sys.platform == "win32":
        return window(text), "window"
    return False, "none"


def selfcheck():
    no, yes, none = (lambda _: False), (lambda _: True), (lambda _: None)
    args = ["cancel", "KTB3", "buy", "1", "123"]
    assert "주문 123 취소" in describe(args) and "매수 1계약" in describe(args)
    assert ask(args, console=no, window=no)[0] is False
    assert ask(args, console=yes, window=yes)[0] is True
    if sys.platform == "win32":  # 콘솔을 열 수 없으면 확인 창으로 넘어간다
        assert ask(args, console=none, window=yes) == (True, "window")
    body, wait = window_body("  [모의]\n  사유: 시험 / 남은 시간 120초")
    assert wait == 110 and "남은 시간" not in body and body.count("초") == 1
    assert window_body("  사유: 시험 / 남은 시간 40초")[1] == 35      # 만료가 가까우면 창도 그만큼 일찍 닫는다
    assert window_body("  주문 1 취소")[1] == TIMEOUT_S                # 주문표가 없는 명령(cancel, plan approve)
    return {"confirm": "ok"}
