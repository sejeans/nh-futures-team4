# 금융 데이터와 대화 화면 부품: 종목 배지, 수평 막대, 둥근 테두리 표, 호가 막대, 시세/포지션/계좌 패널,
# 캐릭터 표정, 응답 틀(✦ NHF AGENT + 왼쪽 ┃), 입력 독. 색이 꺼져 있으면 각 함수는 테두리 없는 글자만 만든다
import shutil

from .. import core
from . import theme as T

EIGHTHS = " ▏▎▍▌▋▊▉█"


def pill(sym):
    """종목 배지 [KTB10]. 색이 켜져 있으면 포인트색 바탕에 흰 글자"""
    return T.fg(f" {sym} ", "white", bold=True, bg="accent") if T.COLOR else f"[{sym}]"


def hbar(value, top, width, role, right=False):
    """value/top 비율의 수평 막대 (1/8 칸 단위). right 면 오른쪽 정렬 (매도 쪽)"""
    n = 0 if not top else max(0.0, min(1.0, value / top)) * width
    full, part = int(n), round((n - int(n)) * 8)
    if part == 8:
        full, part = full + 1, 0
    bar = "█" * full + (EIGHTHS[part] if part else "")
    s = (" " * (width - len(bar)) + bar) if right else (bar + " " * (width - len(bar)))
    return T.fg(s, role)


def num(v, nd=None):
    if v is None:
        return "-"
    if isinstance(v, float) and nd is None:
        s = f"{v:,.6f}".rstrip("0").rstrip(".")
        return s
    return f"{v:,.{nd or 0}f}"


def signed(v, nd=2, suffix=""):
    """+빨강 / -파랑 / 0 회색"""
    if v is None:
        return "-"
    s = f"{v:+,.{nd}f}{suffix}"
    return T.fg(s, "up" if v > 0 else "down" if v < 0 else "flat")


def table(headers, rows, aligns=None, title=None):
    """둥근 테두리 표. aligns: 'l' 또는 'r' 목록. 색이 꺼지면 테두리 없이 칸만 맞춘다"""
    aligns = aligns or ["l"] * len(headers)
    w = [max(T.cells(str(r[i])) for r in [headers] + rows) for i in range(len(headers))]

    def line(r, bold=False):
        cs = [T.pad(T.fg(str(c), "sub", bold=True) if bold else str(c), w[i], right=aligns[i] == "r") for i, c in enumerate(r)]
        return (T.fg("│", "frame") + " " + (" " + T.fg("│", "frame") + " ").join(cs) + " " + T.fg("│", "frame")) if T.COLOR else "  " + "  ".join(cs)

    if not T.COLOR:
        return ([title] if title else []) + [line(headers)] + [line(r) for r in rows]
    seg = ["─" * (x + 2) for x in w]
    plain = "╭" + "┬".join(seg) + "╮"
    t = f"─ {title} " if title else ""
    if title and T.cells(t) + 2 < len(plain):
        top = T.fg("╭─ ", "frame") + T.fg(title, "accent", bold=True) + T.fg(" " + plain[1 + T.cells(t):], "frame")
    else:
        top = T.fg(plain, "frame")
    return [top, line(headers, True), T.fg("├" + "┼".join(seg) + "┤", "frame")] + [line(r) for r in rows] + \
        [T.fg("╰" + "┴".join(seg) + "╯", "frame")]


def box(lines, title=None, width=None):
    """둥근 테두리 상자"""
    if not T.COLOR:
        return ([title] if title else []) + lines
    width = width or max([T.cells(x) for x in lines] + [T.cells(title or "") + 4]) + 4
    inner = width - 4
    head = "╭─" + (f" {title} " if title else "") + "─" * (width - 3 - (T.cells(title) + 2 if title else 0)) + "╮"
    if title:
        head = T.fg("╭─ ", "frame") + T.fg(title, "accent", bold=True) + T.fg(" " + "─" * (width - 5 - T.cells(title)) + "╮", "frame")
    else:
        head = T.fg(head, "frame")
    return [head] + [T.fg("│", "frame") + " " + T.pad(x, inner) + " " + T.fg("│", "frame") for x in lines] + \
        [T.fg("╰" + "─" * (width - 2) + "╯", "frame")]


def name_of(code):
    return core.SYMBOLS.get(code, {}).get("name", code)


def short(code):
    """종목표 코드를 별칭으로 (A676C000 → KTB10, ZNH27 → ZN). 없으면 그대로"""
    return core.SYMBOLS.get(code, {}).get("product") or code


def orderbook(book, title=None, bar_w=14):
    """5단계 호가 막대. 위는 매도(파랑, 높은 가격부터), 아래는 매수(빨강). 막대 길이는 잔량"""
    lv = book.get("levels", [])
    top = max([x.get("ask_qty") or 0 for x in lv] + [x.get("bid_qty") or 0 for x in lv] + [1])
    pw = max([len(num(x.get("ask"))) for x in lv] + [len(num(x.get("bid"))) for x in lv] + [6])
    rows = []
    for x in reversed(lv):
        q = x.get("ask_qty") or 0
        rows.append(hbar(q, top, bar_w, "down", right=True) + " " + T.pad(T.fg(num(q, 0), "down"), 7, True) +
                    "  " + T.pad(T.fg(num(x.get("ask")), "down", bold=True), pw, True) + "  " + " " * (7 + 1 + bar_w))
    rows.append(T.fg("─" * (bar_w + 8) + " " * 2 + "─" * pw + " " * 2 + "─" * (bar_w + 8), "frame"))
    for x in lv:
        q = x.get("bid_qty") or 0
        rows.append(" " * (bar_w + 8) + "  " + T.pad(T.fg(num(x.get("bid")), "up", bold=True), pw, True) + "  " +
                    T.pad(T.fg(num(q, 0), "up"), 7) + " " + hbar(q, top, bar_w, "up"))
    ta, tb = book.get("total_ask_qty") or 0, book.get("total_bid_qty") or 0
    tot = (ta + tb) or 1
    gauge = 30
    na = round(ta / tot * gauge)
    rows += ["", T.fg(f"매도 {num(ta, 0)}", "down") + " " + T.fg("█" * na, "down") + T.fg("█" * (gauge - na), "up") + " " +
             T.fg(f"매수 {num(tb, 0)}", "up")]
    return box(rows, title)


SPARK = "▁▂▃▄▅▆▇█"


def closes(bars):
    """봉 목록(nhf bars, 최신이 앞)을 오래된 것부터의 종가 목록으로"""
    out = []
    for b in reversed(bars or []):
        try:
            out.append(float(b["close_pric"]))
        except (KeyError, TypeError, ValueError):
            pass
    return out


def spark(values, role="sub"):
    """종가 목록을 ▁▂▃▄▅▆▇█ 한 줄로 (12/11, ticker, pftui 의 스파크라인 참고)"""
    if not values:
        return ""
    lo, hi = min(values), max(values)
    s = "".join(SPARK[0 if hi == lo else round((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in values)
    return T.fg(s, role)


def solid(color):
    from .banner import solid as _solid  # Mac 터미널은 █ 사이에 틈이 생겨 배경색 칸으로 채운다 (12/10 배너와 같은 처리)
    return _solid(color)


def bar_chart(bars, title=None, height=8, max_cols=None):
    """봉 미니 차트 (12/11, stonks-cli, pftui 차트 참고). 종가를 세로 막대로, 1/8 칸 단위.
    전 봉보다 오르면 빨강, 내리면 파랑. 왼쪽에 최고/최저 종가, 아래에 첫 봉과 마지막 봉 시각"""
    max_cols = max_cols or max(10, width() - 20)
    rows = list(reversed(bars or []))[-max_cols:]
    vals = closes(list(reversed(rows)))
    if len(vals) < 2:
        return box(["봉이 부족합니다"], title)
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    lv = [1 + round((v - lo) / span * (height * 8 - 1)) for v in vals]  # 최저도 1/8 칸은 보이게
    roles = ["flat"] + ["up" if b > a else "down" if b < a else "flat" for a, b in zip(vals, vals[1:])]
    lab_hi, lab_lo = num(hi), num(lo)
    lw = max(len(lab_hi), len(lab_lo))
    lines = []
    for r in range(height - 1, -1, -1):
        cells = ""
        for n, role in zip(lv, roles):
            k = max(0, min(8, n - r * 8))
            cells += (solid(T.color(role)) if k == 8 else T.fg(SPARK[k - 1], role)) if k else " "
        label = lab_hi if r == height - 1 else lab_lo if r == 0 else ""
        lines.append(T.fg(label.rjust(lw), "sub") + " " + T.fg("┤", "frame") + cells)

    def when(b):
        t, d = str(b.get("exch_tm", "")), str(b.get("ref_dt", ""))
        return f"{t[:2]}:{t[2:4]}" if len(t) >= 4 else f"{d[4:6]}/{d[6:8]}" if len(d) == 8 else ""
    first, last = when(rows[0]), when(rows[-1])
    lines.append(" " * lw + " " + T.fg("└" + "─" * len(vals), "frame"))
    lines.append(" " * (lw + 2) + T.fg(first + " " * max(1, len(vals) - len(first) - len(last)) + last, "sub"))
    return box(lines, title)


def quote_rows(quotes):
    """시세 표: 종목, 현재가, 전일 정산가 대비, 매수/매도호가, 고가/저가"""
    rows = []
    for q in quotes:
        last, prev = q.get("last"), q.get("prev_settle")
        chg = (last - prev) if isinstance(last, (int, float)) and isinstance(prev, (int, float)) and prev else None
        pct = chg / prev * 100 if chg is not None else None
        rows.append([pill(short(q["symbol"])), T.fg(num(last), "up" if (chg or 0) > 0 else "down" if (chg or 0) < 0 else "flat", bold=True),
                     signed(chg, 4 if abs(chg or 0) < 1 else 2) + (" " + signed(pct, 2, "%") if pct is not None else ""),
                     T.fg(num(q.get("bid")), "up") + T.fg(" / ", "sub") + T.fg(num(q.get("ask")), "down"),
                     f"{num(q.get('high'))} / {num(q.get('low'))}"])
    t = table(["종목", "현재가", "전일 대비", "매수 / 매도호가", "고가 / 저가"], rows, ["l", "r", "r", "r", "r"], title="시세")
    if max(T.cells(x) for x in t) > width() - 1:  # 80칸 창에서는 고가/저가 칸을 뺀다
        t = table(["종목", "현재가", "전일 대비", "매수 / 매도호가"], [r[:4] for r in rows], ["l", "r", "r", "r"], title="시세")
    return t


def positions_panel(res):
    pos = {k: p for k, p in (res.get("positions") or {}).items() if p.get("qty")}
    if not pos:
        return [T.fg("  보유 포지션 없음", "sub")]
    rows = []
    for k, p in pos.items():
        side = T.fg("매수", "up", bold=True) if p["qty"] > 0 else T.fg("매도", "down", bold=True)
        rows.append([pill(short(k)), T.fg(T.fit(name_of(k), max(10, width() - 58)), "sub"), side, str(abs(p["qty"])), num(p.get("avg")),
                     signed(p.get("unrealized")) if p.get("unrealized") is not None else "-"])
    mk = "해외" if res.get("market") == "overseas" else "국내"
    return table(["종목", "이름", "구분", "수량", "평균가", "평가손익"], rows, ["l", "l", "l", "r", "r", "r"], title=f"{mk} 포지션")


def account_panel(res):
    cur = res.get("currency", "")
    pnl_keys = ("실현손익", "미결제평가손익", "평가손익")
    rows = []
    for k, v in res.items():
        if k in ("market", "currency", "biz_dt") or not isinstance(v, (int, float)):
            continue
        rows.append([T.fg(k, "sub"), signed(v, 2 if cur == "USD" else 0) if k in pnl_keys else num(v, 2 if cur == "USD" else 0)])
    mk = "해외" if res.get("market") == "overseas" else "국내"
    return table(["항목", f"금액 ({cur})" if cur else "금액"], rows, ["l", "r"], title=f"{mk} 계좌 {res.get('biz_dt', '')}".strip())


# 캐릭터 표정 (한 줄)
FACE_OK = "★ [★ ◡ ★]"
FACE_WARN = "! [• _ •]"
SPIN = ("✧ [• ◡ •] ✦", "✦ [• ◡ •] ✧")


def face_ok(text):
    return T.fg(FACE_OK, "gold", bold=True) + " " + T.fg(text, "sub") if T.COLOR else text


def face_warn(text, role="err"):
    return T.fg(FACE_WARN, role, bold=True) + " " + T.fg(text, role) if T.COLOR else text


def spinner(i, label, secs):
    f = SPIN[(i // 4) % 2]
    return T.fg(f[0], "pink") + T.fg(f[1:-1], "accent", bold=True) + T.fg(f[-1], "gold") + " " + T.fg(f"{label}… {secs:.0f}초", "sub") + T.fg("  Ctrl+C 중단", "sub")


def agent_badge():
    return T.fg(" ✦", "nh_bright", bold=True, bg="accent") + T.fg(" NHF AGENT ", "white", bold=True, bg="accent")


def agent_bar():
    return T.fg("┃", "accent") + " "


DOCK = [("/brief", "요약"), ("/quote KTB10", "시세"), ("/positions", "포지션"), ("/orders", "미체결"), ("/account", "계좌"), ("/help", ""), ("/exit", "")]


DOCK_BUILDER = [("/order", "주문 창으로"), ("/brief", "요약"), ("/help", ""), ("/exit", "")]


def dock(cols, items=None):
    """입력칸 아래 한 줄 단축 명령. 창 폭을 넘는 항목은 뺀다"""
    out, used = T.fg("▸ ", "nh"), 2
    for cmd, label in (items or DOCK):
        item = "[" + T.fg(cmd, "accent", bold=True) + (" " + label if label else "") + "]"
        w = T.cells(item) + 2
        if used + w > cols - 1:
            break
        out += T.fg(item, "sub") if not T.COLOR else T.fg("[", "sub") + T.fg(cmd, "accent", bold=True) + (T.fg(" " + label, "sub") if label else "") + T.fg("]", "sub")
        out += "  "
        used += w
    return out.rstrip()


def rule(cols, label=""):
    """가로줄. label 이 있으면 오른쪽 끝에 흐린 글자로"""
    n = max(20, cols - 1)
    if not label:
        return T.fg("─" * n, "frame")
    lab = T.fit(label, n - 6)
    return T.fg("─" * (n - T.cells(lab) - 3) + " ", "frame") + T.fg(lab, "sub") + T.fg(" ──", "frame")


def width():
    return shutil.get_terminal_size((80, 24)).columns
