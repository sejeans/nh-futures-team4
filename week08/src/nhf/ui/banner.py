# 시작 화면: 맨 위 HUD 한 줄과 둥근 테두리의 히어로 배너
# 배너 왼쪽: 부제, NH / FUTURES 블록 글자(ANSI Shadow: 앞면 █ 에 세로 그라데이션, 오른쪽 아래 얇은 상자 문자 그림자), 우상향 스파크라인
# 배너 오른쪽: 팀 전용 캐릭터(별 더듬이 로봇). 16x14 점을 반 칸 문자(▀ ▄)로 일곱 줄에 그린다
import os
import shutil
import sys

from . import theme as T

LETTERS = {
    "N": ["███╗   ██╗", "████╗  ██║", "██╔██╗ ██║", "██║╚██╗██║", "██║ ╚████║", "╚═╝  ╚═══╝"],
    "H": ["██╗  ██╗", "██║  ██║", "███████║", "██╔══██║", "██║  ██║", "╚═╝  ╚═╝"],
    "F": ["███████╗", "██╔════╝", "█████╗  ", "██╔══╝  ", "██║     ", "╚═╝     "],
    "U": ["██╗   ██╗", "██║   ██║", "██║   ██║", "██║   ██║", "╚██████╔╝", " ╚═════╝ "],
    "T": ["████████╗", "╚══██╔══╝", "   ██║   ", "   ██║   ", "   ██║   ", "   ╚═╝   "],
    "R": ["██████╗ ", "██╔══██╗", "██████╔╝", "██╔══██╗", "██║  ██║", "╚═╝  ╚═╝"],
    "E": ["███████╗", "██╔════╝", "█████╗  ", "██╔══╝  ", "███████╗", "╚══════╝"],
    "S": ["███████╗", "██╔════╝", "███████╗", "╚════██║", "███████║", "╚══════╝"],
}
BOX = set("╗╝═║╚╔")
# 별 더듬이 로봇. P 분홍 별 더듬이, B 파란 헬멧, E 보라 귀, F 연보라 얼굴, W 하얀 눈과 입, . 투명
ROBOT = [
    "..PP........PP..",
    ".PPPP......PPPP.",
    "..PP........PP..",
    "...P........P...",
    "....BBBBBBBB....",
    "...BBBBBBBBBB...",
    "..BBFFFFFFFFBB..",
    ".EBBFFWFFWFFBBE.",
    "EEBBFFWFFWFFBBEE",
    "EEBBFFFFFFFFBBEE",
    ".EBBFFFWWFFFBBE.",
    "..BBFFFFFFFFBB..",
    "...BBBBBBBBBB...",
    "....BBBBBBBB....",
]
ROBOT_COLORS = {"P": "#FFC20E", "B": "#6B8AFF", "E": "#A982FF", "F": "#C9AEFF", "W": "#FFFFFF"}
# 스파크라인 장식용 우상향 수열 (실제 시세가 아니다)
DEMO_SERIES = [3, 2, 4, 3, 5, 4, 6, 5, 7, 6, 8, 7, 9, 10, 9, 11, 12, 11, 13, 14]


# Mac Terminal.app 에서만 배경색 칸과 터미널용 로봇을 쓴다. Windows 는 시험을 마친 기존 그림을 그대로 쓴다
MAC = sys.platform == "darwin"


def solid(color):
    """꽉 찬 한 칸. █ 대신 배경색을 칠한 빈칸을 쓴다 (12/10: Mac Terminal.app 은 █ ▀ ▄ 를 글꼴 모양대로 그려
    칸 위아래, 좌우에 틈이 생겨 배너와 로봇이 줄무늬로 보였다. 배경색은 칸 전체를 채운다)"""
    return f"{T.ESC}{T.sgr(color, bg=True)}m {T.ESC}0m" if T.COLOR and MAC else T.fg("█", color)


def letter_rows(word, gap=1):
    """ANSI Shadow 글자 여섯 줄. 앞면(█)은 줄마다 테마 그라데이션, 상자 문자는 그림자색"""
    face = T.grad(T.THEMES[T.THEME]["logo"], 6)
    out = []
    for r in range(6):
        line = ""
        for i, ch in enumerate(word):
            for c in LETTERS[ch][r] + (" " * gap if i < len(word) - 1 else ""):
                line += solid(face[r]) if c == "█" else T.fg(c, "shadow") if c in BOX else c
        out.append(line)
    return out


def halfblock(grid):
    """색 격자(None 은 투명)를 두 점 줄씩 한 줄로. 위 점은 글자색, 아래 점은 배경색"""
    out = []
    for y in range(0, len(grid), 2):
        top, bot = grid[y], grid[y + 1] if y + 1 < len(grid) else [None] * len(grid[y])
        s = ""
        for a, b in zip(top, bot):
            if a is None and b is None:
                s += " "
            elif a == b:
                s += solid(a)
            elif b is None:
                s += f"{T.ESC}{T.sgr(a)}m▀{T.ESC}0m"
            elif a is None:
                s += f"{T.ESC}{T.sgr(b)}m▄{T.ESC}0m"
            else:
                s += f"{T.ESC}{T.sgr(a)};{T.sgr(b, bg=True)}m▀{T.ESC}0m"
        out.append(s)
    return out


# 터미널용 로봇 (12/10). 한 칸 = 가로 1칸, 세로 점 2개 크기. 칸마다 한 색만 써서 배경색으로 꽉 채운다.
# 반 칸 문자(▀)로 위아래 다른 색을 그리면 Mac Terminal.app 에서 그 칸에만 틈이 생겨 눈이 두 점으로 쪼개지고
# 얼굴 가장자리가 계단처럼 보였다. q: 아래 반 칸 노랑(별), n: 아래 반 칸 흰색(입, 바탕은 얼굴색)
ROBOT_CELLS = [
    "..qPq......qPq..",
    "...P........P...",
    "...BBBBBBBBBB...",
    "..BBFFFFFFFFBB..",
    "EEBBFFWFFWFFBBEE",
    ".EBBFFFnnFFFBBE.",
    "...BBBBBBBBBB...",
]


def robot_rows():
    if not (T.COLOR and MAC):
        return halfblock([[ROBOT_COLORS.get(c) for c in row] for row in ROBOT])
    out = []
    for row in ROBOT_CELLS:
        line = ""
        for c in row:
            if c == ".":
                line += " "
            elif c == "q":
                line += f"{T.ESC}{T.sgr(ROBOT_COLORS['P'])}m▄{T.ESC}0m"
            elif c == "n":
                line += f"{T.ESC}{T.sgr(ROBOT_COLORS['W'])};{T.sgr(ROBOT_COLORS['F'], bg=True)}m▄{T.ESC}0m"
            else:
                line += solid(ROBOT_COLORS[c])
        out.append(line)
    return out


SPARK = "▁▂▃▄▅▆▇█"


def sparkline(values, colored=True):
    """숫자 목록을 ▁▂▃▄▅▆▇█ 한 줄로. colored 면 왼쪽에서 오른쪽으로 테마 그라데이션"""
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    chars = [SPARK[0 if hi == lo else round((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in vals]
    if not (colored and T.COLOR):
        return "".join(chars)
    cs = T.grad(T.THEMES[T.THEME]["spark"], len(chars))
    return "".join(T.fg(c, h) for c, h in zip(chars, cs))


def hud(model, path, env, cols):
    """맨 위 한 줄: 왼쪽 [● 모의투자] NHF PRO TERMINAL, 오른쪽 모델 · 경로 (양 끝 정렬)"""
    badge = "● 모의투자" if env in ("paper", None) else f"● 환경 {env}"
    left = T.fg("[", "sub") + T.fg(badge, "ok", bold=True) + T.fg("]", "sub") + " " + T.fg("NHF PRO TERMINAL", "accent", bold=True)
    room = cols - T.cells(left) - 3
    right_txt = T.fit(" · ".join(x for x in (f"모델 {model}" if model else "모델 없음", path) if x), room)
    return left + " " * max(1, cols - T.cells(left) - T.cells(right_txt) - 1) + T.fg(right_txt, "sub")


def hero(cols):
    """둥근 테두리 배너. 왼쪽 글자, 오른쪽 로봇(NH 옆, 세로 가운데)"""
    w = min(cols - 1, 84)
    inner = w - 4
    left = [T.fg("✦ ", "pink") + T.fg("NH선물 모의투자 AI 에이전트", "sub", bold=True), ""]
    left += letter_rows("NH") + [""] + letter_rows("FUTURES")
    spark = sparkline(DEMO_SERIES)
    left += ["", spark + "  " + T.fg("✦", "pink") + " " + T.fg("✧", "gold") + "  " + T.fg("시세 · 주문 · 조건부 주문 · 전략 백테스트", "sub")]
    bot = robot_rows()
    top_at = 1  # 로봇을 부제 다음 줄부터 NH 옆에 둔다 (일곱 줄: 빈 줄 + NH 여섯 줄)
    rows = []
    for i, ln in enumerate(left):
        r = bot[i - top_at] if 0 <= i - top_at < len(bot) else ""
        rw = len(ROBOT[0]) if r else 0
        body = T.pad(ln, inner - rw - (2 if r else 0)) + ("  " + r if r else "")
        rows.append(T.fg("│", "frame") + " " + T.pad(body, inner) + " " + T.fg("│", "frame"))
    edge = "─" * (w - 2)
    return [T.fg("╭" + edge + "╮", "frame")] + rows + [T.fg("╰" + edge + "╯", "frame")]


def banner(info):
    """info: {"model", "path", "env"}. 색이 꺼졌거나 창이 72칸보다 좁으면 글자 몇 줄만"""
    cols = shutil.get_terminal_size((80, 24)).columns
    if not T.COLOR or cols < 72:
        env = info.get("env")
        return "\n".join(["NH FUTURES  NH선물 모의투자 AI 에이전트",
                          "  모델 " + (info.get("model") or "없음") + " · 계좌 " + ("모의투자" if env in ("paper", None) else f"환경 {env}"),
                          "  " + (info.get("path") or "")])
    return "\n".join([hud(info.get("model"), info.get("path"), info.get("env"), cols), ""] + hero(cols))


def here():
    return os.getcwd().replace(os.path.expanduser("~"), "~")
