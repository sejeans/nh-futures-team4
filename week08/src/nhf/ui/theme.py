# 색과 테마. ANSI 코드를 직접 쓴다 (표준 라이브러리만)
# 색을 끄는 경우: NO_COLOR, 터미널이 아닌 출력(파이프, 파일), TERM=dumb, Windows 콘솔 VT 모드를 켜지 못한 경우
# 테마: light(흰 바탕) / dark(검은 바탕). 고르는 순서는 detect_theme
# 24비트 색을 지원하는 터미널(COLORTERM=truecolor, Windows Terminal)은 지정한 색 그대로, 나머지는 가장 가까운 256색
import os
import re
import sys
import time
import unicodedata

ESC = "\033["
COLOR = False
THEME = "light"
# 공통: 한국 금융 관례로 상승, 매수, 이익은 빨강, 하락, 매도, 손실은 파랑
# NH 노랑(nh): NH선물 로고의 파랑 글자 + 노랑 심볼 조합을 따른다 (12/10). 파랑은 배너 글자와 강조(accent),
# 노랑은 별, 배지 ✦, 표정 같은 작은 포인트에만 쓴다. 흰 바탕에서는 노랑 글자가 잘 안 보여 진한 금색을 쓴다.
# 경고(warn)는 노랑과 헷갈리지 않게 주황
COMMON = {"up": "#EF4444", "down": "#3B82F6", "flat": "#9CA3AF", "ok": "#16A34A",
          "warn": "#F97316", "err": "#EF4444", "white": "#FFFFFF", "nh_bright": "#FFC20E"}
THEMES = {
    "light": {"logo": ("#29B6F6", "#1976D2", "#1565C0"), "shadow": "#3B6EA5", "frame": "#CBD5E1",
              "sub": "#64748B", "accent": "#1976D2", "accent2": "#0E7490", "spark": ("#29B6F6", "#1565C0"), "nh": "#D99A00"},
    "dark": {"logo": ("#60A5FA", "#818CF8", "#A78BFA"), "shadow": "#475569", "frame": "#475569",
             "sub": "#94A3B8", "accent": "#3B82F6", "accent2": "#67E8F9", "spark": ("#60A5FA", "#A78BFA"), "nh": "#FFC20E"},
}
# 예전 이름(chat.py 의 paint 호출)을 역할로 바꾼다. pink, gold 는 NH 노랑으로 바꿨다
ALIAS = {"dim": "sub", "blue": "accent", "cyan": "accent2", "yellow": "warn", "green": "ok", "red": "err", "navy": "shadow",
         "pink": "nh", "gold": "nh"}


def _enable_windows_vt():
    """Windows 콘솔에 ANSI 처리(VT 모드)를 켠다. 실패하면 False (색 없이 출력)"""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not k.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        return bool(k.SetConsoleMode(h, mode.value | 0x0004))  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        return False


def _osc11(timeout=0.15):
    """터미널에 배경색을 묻는다 (OSC 11). 답이 없거나 Windows 면 None. 답 예: ESC ]11;rgb:ffff/ffff/ffff BEL"""
    if os.name == "nt" or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    try:
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            sys.stdout.write("\033]11;?\033\\")
            sys.stdout.flush()
            buf, end = b"", time.time() + timeout
            while time.time() < end and not (buf.endswith(b"\007") or buf.endswith(b"\033\\")):
                r, _, _ = select.select([fd], [], [], max(0, end - time.time()))
                if not r:
                    break
                buf += os.read(fd, 64)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        m = re.search(rb"rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)", buf)
        if not m:
            return None
        return tuple(int(v, 16) / (16 ** len(v) - 1) for v in m.groups())
    except Exception:
        return None


def detect_theme():
    """순서: NHF_THEME=light|dark, COLORFGBG(배경 번호 0~6, 8 이면 어두움), OSC 11 질의(밝기 0.5 미만이면 어두움). 모두 실패하면 light"""
    t = os.environ.get("NHF_THEME", "").lower()
    if t in THEMES:
        return t
    fgbg = os.environ.get("COLORFGBG", "")
    if fgbg:
        try:
            return "dark" if int(fgbg.split(";")[-1]) in (0, 1, 2, 3, 4, 5, 6, 8) else "light"
        except ValueError:
            pass
    rgb = _osc11()
    if rgb:
        return "dark" if 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2] < 0.5 else "light"
    return "light"


def init():
    global COLOR, THEME
    COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    if COLOR and os.name == "nt":
        COLOR = _enable_windows_vt()
    if COLOR:
        THEME = detect_theme()
    return COLOR


def color(role):
    """역할 이름(accent, up 등)이나 #RRGGBB 를 색 값으로"""
    role = ALIAS.get(role, role)
    return role if role.startswith("#") else THEMES[THEME].get(role) or COMMON[role]


def rgb(h):
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def grad(stops, n):
    """여러 색을 n 단계로 나눈 그라데이션"""
    if n == 1:
        return [stops[0]]
    out = []
    for i in range(n):
        t = i / (n - 1) * (len(stops) - 1)
        k = min(int(t), len(stops) - 2)
        f = t - k
        a, b = rgb(stops[k]), rgb(stops[k + 1])
        out.append("#%02X%02X%02X" % tuple(round(x + (y - x) * f) for x, y in zip(a, b)))
    return out


def xterm(h):
    """가장 가까운 256색 번호 (6x6x6 색 상자와 회색 띠 중에서)"""
    r, g, b = rgb(h)
    steps = [0, 95, 135, 175, 215, 255]
    idx = [min(range(6), key=lambda i: abs(steps[i] - v)) for v in (r, g, b)]
    cube = (16 + 36 * idx[0] + 6 * idx[1] + idx[2], sum((steps[i] - v) ** 2 for i, v in zip(idx, (r, g, b))))
    gi = max(0, min(23, round(((r + g + b) / 3 - 8) / 10)))
    gv = 8 + 10 * gi
    gray = (232 + gi, sum((gv - v) ** 2 for v in (r, g, b)))
    return min(cube, gray, key=lambda t: t[1])[0]


def truecolor():
    return os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") or bool(os.environ.get("WT_SESSION"))


def sgr(h, bg=False):
    if truecolor():
        return ("48;2;" if bg else "38;2;") + ";".join(map(str, rgb(h)))
    return ("48;5;" if bg else "38;5;") + str(xterm(h))


def fg(text, role, bold=False, bg=None):
    """글자색(역할 또는 #RRGGBB). 색이 꺼져 있으면 원문"""
    if not COLOR or not text:
        return text
    codes = (["1"] if bold else []) + [sgr(color(role))] + ([sgr(color(bg), bg=True)] if bg else [])
    return f"{ESC}{';'.join(codes)}m{text}{ESC}0m"


def paint(text, *styles):
    """예전 호출 방식: paint(text, "dim", "bold"). 'bold' 외에는 역할 이름"""
    if not COLOR or not styles:
        return text
    roles = [s for s in styles if s != "bold"]
    return fg(text, roles[0] if roles else "sub", bold="bold" in styles) if roles else f"{ESC}1m{text}{ESC}0m"


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def cells(s):
    """색 코드를 뺀 화면 폭. 동아시아 전각 문자(한글)는 두 칸"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in ANSI_RE.sub("", s))


def fit(text, room):
    """색 코드 없는 글자를 room 칸에 맞게 자른다 (넘치면 …)"""
    out, w = "", 0
    for ch in text:
        cw = cells(ch)
        if w + cw > room:
            return (out[:-1] + "…") if out else ""
        out, w = out + ch, w + cw
    return out


def pad(s, width, right=False):
    """색 코드가 섞인 문자열을 width 칸으로 채운다"""
    gap = " " * max(0, width - cells(s))
    return gap + s if right else s + gap
