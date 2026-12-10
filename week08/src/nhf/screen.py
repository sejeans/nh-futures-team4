# 대화창(nhf) 화면의 동작 부분: 답 본문(마크다운) 꾸미기, 기다리는 동안 캐릭터 스피너와 응답 틀, 입력 독 (2026-12-10)
# 색, 배너, 표 같은 부품은 nhf/ui 에 있다. 이 파일은 대화창(chat.py)이 쓰는 이름을 그대로 내보낸다
# 대화창에만 쓴다. JSON 한 줄을 출력하는 nhf 명령(에이전트용)은 꾸미지 않는다
# 다음 질문 추천은 prompt_toolkit 이 있을 때만 쓴다 (uv run --extra agent nhf). 없거나 NHF_PLAIN_INPUT=1 이면 input()
import json
import os
import re
import shlex
import sys
import threading
import time

from .ui import banner as B
from .ui import components as C
from .ui import theme as T
from .ui.theme import init, paint  # noqa: F401 (chat.py 가 screen.init, screen.paint 로 쓴다)


def color_on():
    return T.COLOR


def banner(info):
    return B.banner(info)


# 답 본문: 모델이 쓰는 마크다운 중 굵게, 코드, 제목, 목록, 표를 터미널 모양으로 바꾼다. 색이 꺼지면 원문 그대로
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
CODE_RE = re.compile(r"`([^`]+)`")


def _table(rows):
    """마크다운 표를 칸을 맞춘 글자 표로. 숫자 칸은 오른쪽 정렬"""
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows if not re.match(r"\s*\|?[\s:|-]+\|?\s*$", r)]
    cells = [[BOLD_RE.sub(r"\1", c) for c in r] for r in cells]
    n = max(len(r) for r in cells)
    cells = [r + [""] * (n - len(r)) for r in cells]
    num = re.compile(r"^[+-]?[\d,.]+%?$")
    aligns = ["r" if all(num.match(r[i]) or not r[i] for r in cells[1:]) and len(cells) > 1 else "l" for i in range(n)]
    return C.table(cells[0], cells[1:], aligns)


def markdown(text):
    if not T.COLOR:
        return text
    lines, table = [], []
    for ln in text.split("\n") + [""]:
        if ln.strip().startswith("|"):
            table.append(ln)
            continue
        if table:
            lines += _table(table)
            table = []
        m = re.match(r"\s*#{1,4}\s+(.*)", ln)
        if m:
            lines.append(T.fg(m.group(1), "accent", bold=True))
            continue
        ln = re.sub(r"^(\s*)[-*] ", lambda x: x.group(1) + T.fg("•", "accent") + " ", ln)
        ln = BOLD_RE.sub(lambda x: T.fg(x.group(1), "accent2", bold=True), ln)
        ln = CODE_RE.sub(lambda x: T.fg(x.group(1), "accent2"), ln)
        lines.append(ln)
    return "\n".join(lines[:-1])


def wrap(text, room):
    """표가 아닌 긴 줄을 room 칸에서 접는다. 터미널이 알아서 접으면 다음 줄에 ┃ 막대가 빠진다 (12/10)"""
    out = []
    for ln in text.split("\n"):
        if ln.strip().startswith("|") or T.cells(ln) <= room:
            out.append(ln)
            continue
        indent = re.match(r"\s*(?:[-*] )?", ln).group(0)
        cur, w = "", 0
        for word in ln.split(" "):
            ww = T.cells(word) + (1 if cur else 0)
            if cur and w + ww > room:
                out.append(cur)
                cur, w = " " * len(indent) + word, len(indent) + T.cells(word)
            else:
                cur, w = cur + (" " if cur else "") + word, w + ww
        out.append(cur)
    return "\n".join(out)


def short_cmd(cmd):
    """화면에 보이는 명령 줄에서 긴 JSON 인자를 줄인다 (12/10). 규칙 JSON 이 여러 줄을 차지했다.
    기록(agent_log)에는 원문이 그대로 남는다. 예: nhf strategy check '{...}' → nhf strategy check (규칙 ktb10-rsi30-buy)"""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return cmd
    out = []
    for a in parts:
        if a[:1] in "{[" and len(a) > 40:
            try:
                v = json.loads(a)
            except ValueError:
                v = None
            out.append(f"(규칙 {v['name']})" if isinstance(v, dict) and v.get("name")
                       else f"(주문 {len(v)}건)" if isinstance(v, list) else "(JSON)")
        else:
            out.append(shlex.quote(a))
    return " ".join(out)


def _num(v):
    """숫자를 짧게: 정수면 소수점 없이, 아니면 필요한 자리까지 (ZN 1/64 틱 0.078125 도 그대로)"""
    v = round(float(v), 6)
    return f"{v:,.0f}" if v == int(v) else f"{v:,.6f}".rstrip("0")


def _px(code, v):
    """가격: 호가 단위 자릿수에 맞춘다 (KTB10 0.01 → -0.20). ZN 처럼 1/64 틱은 _num 그대로"""
    from . import core
    tick = core.SYMBOLS.get(code, {}).get("tick")
    if tick and round(tick, 4) == tick:
        d = len(f"{tick:.4f}".rstrip("0").split(".")[1])
        return f"{float(v):,.{d}f}"
    return _num(v)


def _sym(code):
    from . import core
    return core.SYMBOLS.get(code, {}).get("product", code)


def _hm(t):
    t = str(t)
    return f"{t[:2]}:{t[2:4]}" if len(t) >= 4 else t


def result_line(args, result):
    """명령 줄 아래 '⎿' 한 줄 요약 (12/11, Claude Code 방식). 답의 숫자가 도구 결과에서 나왔다는 것을 화면에 보여 준다.
    도구 결과(JSON)만 보고 프로그램이 만든다. 모르는 명령이면 None (줄을 그리지 않는다)"""
    if not isinstance(args, list) or not args:
        return None
    cmd = args[0]
    if isinstance(result, dict) and result.get("ok") is False:
        return None if result.get("error", "").startswith("사용자가 실행을 거절") else f"오류: {result.get('error', '')}"
    try:
        if cmd == "quote" and isinstance(result, list):
            parts = []
            for q in result:
                last, prev = q.get("last"), q.get("prev_settle")
                c = q.get("symbol")
                chg = f" ({'+' if last - prev >= 0 else ''}{_px(c, last - prev)})" if last is not None and prev else ""
                parts.append(f"{_sym(c)} {_px(c, last) if last is not None else '-'}{chg}")
            return ", ".join(parts)
        if cmd == "bars" and isinstance(result, list) and result:
            ts = sorted((b.get("ref_dt", ""), str(b.get("exch_tm", ""))) for b in result)
            (d0, t0), (d1, t1) = ts[0], ts[-1]
            day = lambda d: f"{d[4:6]}/{d[6:8]}" if len(d) == 8 else d
            span = f"{day(d0)} {_hm(t0)}~{_hm(t1)}" if d0 == d1 else f"{day(d0)}~{day(d1)}"
            sp = C.spark(C.closes(result)[-24:], "sub")  # 최근 24개 종가 (12/11)
            return f"봉 {len(result)}개, {span}" + (f"  {sp}" if sp else "")
        if cmd == "book" and isinstance(result, dict) and result.get("levels"):
            top = result["levels"][0]
            c = result.get("symbol")
            return (f"{_sym(c)} 매도 {_px(c, top['ask'])} / 매수 {_px(c, top['bid'])}, "
                    f"전체 잔량 {_num(result.get('total_ask_qty', 0))} / {_num(result.get('total_bid_qty', 0))}")
        if cmd == "positions" and isinstance(result, dict):
            pos = result.get("positions") or {}
            if not pos:
                return "보유 없음"
            return ", ".join(f"{_sym(c)} {_num(p.get('qty', 0))}계약 (평균 {_num(p.get('avg', 0))}, 평가 {'+' if p.get('unrealized', 0) >= 0 else ''}{_num(p.get('unrealized', 0))})"
                             for c, p in pos.items())
        if cmd == "account" and isinstance(result, dict):
            cur = result.get("currency", "")
            keys = [k for k in ("평가예탁총액", "예탁자산총액", "주문가능총액", "인출가능금액", "미결제평가손익", "총손익") if k in result]
            return ", ".join(f"{k} {_num(result[k])}" for k in keys) + (f" {cur}" if cur else "") if keys else None
        if cmd == "orders" and isinstance(result, list):
            return f"오늘 주문 {len(result)}건"
        if cmd == "plan" and isinstance(result, dict) and "plans" in result:
            return f"조건부 주문 {len(result['plans'])}건, 감시 {'켜짐' if result.get('watch_running') else '꺼짐'}"
        if cmd in ("preview", "close") and isinstance(result, dict) and result.get("ticket_id"):
            n = len(result.get("problems") or [])
            return f"주문표 {result['ticket_id']} 발급, {f'문제 {n}건' if n else '문제 없음'} (아직 전송 안 함)"
        if cmd == "curve" and isinstance(result, dict) and result.get("kr_spread"):
            sp = result["kr_spread"]
            return ", ".join(f"{k.replace('y', '년 ', 1).replace('y', '년').replace('년 ', '-', 1)} {float(v['bp']):.1f}bp"
                             for k, v in sp.items())
    except (TypeError, ValueError, KeyError, AttributeError):
        return None
    return None


class Waiting:
    """LLM 을 기다리는 동안 캐릭터 스피너 '✧ [• ◡ •] ✦ 질문 확인 중… n초' 를 한 줄에 다시 그린다.
    답 본문은 '✦ NHF AGENT' 배지 아래 왼쪽 세로 막대(┃)를 붙여 명령 줄(시스템 기록)과 구분한다.
    터미널이 아니거나 색이 꺼져 있으면 스피너와 틀 없이 예전 출력 그대로"""

    def __init__(self, label="질문 확인 중"):
        self.label, self.t0, self.shown, self.badge = label, time.time(), False, False
        self.on = sys.stdout.isatty()
        self.lock, self.stop_ev, self.paused = threading.Lock(), threading.Event(), False
        self.th = threading.Thread(target=self._run, daemon=True)
        self.buf, self.table = "", []  # 스트리밍: 아직 줄바꿈이 오지 않은 글자, 모으는 중인 표 줄

    def __enter__(self):
        if self.on:
            self.th.start()
        return self

    def __exit__(self, *exc):
        self.stop_ev.set()
        if self.on:
            self.th.join(timeout=1)
        self._clear()

    def _clear(self):
        with self.lock:
            if self.shown:
                sys.stdout.write("\r" + " " * (C.width() - 1) + "\r")
                sys.stdout.flush()
                self.shown = False

    def _run(self):
        i = 0
        while not self.stop_ev.wait(0.1):
            with self.lock:
                if self.paused:
                    continue
                s = C.spinner(i, self.label, time.time() - self.t0) if T.COLOR else f"  . {self.label}… {time.time() - self.t0:.0f}초 (Ctrl+C 중단)"
                sys.stdout.write("\r  " + s)
                sys.stdout.flush()
                self.shown = True
            i += 1

    def out(self, text):
        """agent.turn 의 출력. '  $ nhf ...' 는 실행한 명령 줄, 나머지는 답 본문"""
        self._clear()
        if text.startswith("  $ "):
            self.label = step_label(text[4:])
        if not T.COLOR:  # 색이 없으면 기존 출력 그대로
            print(text)
        elif text.startswith("  $ "):
            print("  " + T.fg("●", "ok") + " " + T.fg(T.fit(short_cmd(text[4:]), C.width() - 5), "sub"))
        else:
            self._body(text)

    def result(self, args, result):
        """agent.turn 이 명령을 실행한 뒤 부른다. 명령 줄 아래에 결과 한 줄 요약을 그린다"""
        line = result_line(args, result)
        if not line:
            return
        self._clear()
        if not T.COLOR:
            print(f"    -> {line}")
        else:
            role = "err" if line.startswith("오류:") else "sub"
            print("    " + T.fg("⎿ " + T.fit(line, C.width() - 7), role))

    def _body(self, text):
        if not self.badge:
            print(C.agent_badge())
            self.badge = True
        print("\n".join(C.agent_bar() + ln for ln in markdown(wrap(text, C.width() - 3)).split("\n")))

    def delta(self, text):
        """스트리밍 (고도화 F): agent.chat 이 답 조각을 보낸다. None 은 그 응답의 끝.
        줄이 끝날 때마다 그 줄을 그린다. 표는 줄마다 폭이 달라지지 않게 표가 끝날 때 한 번에 그린다"""
        if not T.COLOR:  # 색이 없으면 받은 글자를 그대로
            with self.lock:
                self.paused = text is not None
            self._clear()
            sys.stdout.write(text if text is not None else "\n")
            sys.stdout.flush()
            return
        with self.lock:
            self.paused = text is not None  # 글이 나오는 동안 스피너를 멈추고, 응답이 끝나면(도구 실행 등) 다시 돌린다
        self._clear()
        if text is None:
            self.buf += "\n"
        else:
            self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.lstrip().startswith("|"):
                self.table.append(line)
                continue
            if self.table:
                self._body("\n".join(self.table))
                self.table = []
            if line.strip() or self.badge:
                self._body(line)
        if text is None:
            if self.table:
                self._body("\n".join(self.table))
                self.table = []
            self.buf = ""

    def ask(self, prompt):
        """승인 질문(y/n). 스피너를 멈추고 묻는다"""
        with self.lock:
            self.paused = True
        self._clear()
        try:
            return input(T.fg(prompt, "warn"))
        finally:
            with self.lock:
                self.paused = False


PLACEHOLDER = '무엇을 확인할까요? 예: "10년 국채 호가 보여줘", "내 포지션"'
PLACEHOLDER_BUILDER = '전략을 말로 설명해 주세요. 예: "10년 국채, RSI 30 아래면 매수". 나가려면 /order'
# 도구 실행 중 스피너 문구 (12/10: 무엇을 하든 "시장 데이터 분석 중"이었다)
STEP = {"quote": "시세", "book": "호가", "bars": "봉", "positions": "잔고", "account": "예수금", "orders": "주문 내역",
        "preview": "주문표", "close": "청산 주문표", "plan": "조건부 주문", "curve": "국채 커브", "status": "계좌 상태",
        "symbols": "종목표", "submit": "주문 전송", "cancel": "주문 취소"}
STRATEGY_STEP = {"check": "규칙 검사", "save": "규칙 저장", "backtest": "백테스트", "signal": "전략 신호", "list": "전략 목록", "schema": "규칙 형식"}


def step_label(cmd):
    """'nhf strategy backtest x' → '백테스트 결과 확인 중'"""
    try:
        parts = shlex.split(cmd)[1:]
    except ValueError:
        return "결과 확인 중"
    name = (STRATEGY_STEP.get(parts[1]) if parts[:1] == ["strategy"] and len(parts) > 1 else STEP.get(parts[0] if parts else ""))
    return f"{name} 결과 확인 중" if name else "결과 확인 중"


def complete_cmd(typed, commands):
    """/ 명령 자동 완성 (12/10). "/stra" 를 치면 남은 글자 "tegy" 를 회색으로 보여 주고 Tab 이나 → 로 채운다.
    commands 순서가 우선순위다 (/s 는 /strategy 가 /status 보다 먼저)"""
    if not typed.startswith("/") or " " in typed or len(typed) < 2:
        return None
    head = typed[1:].lower()
    if head in commands:  # "/order" 는 이미 완성된 명령이다 ("/orders" 를 권하지 않는다)
        return None
    return next((c[len(head):] for c in commands if c.startswith(head) and c != head), None)


class Prompt:
    """입력 독. 위아래 가로줄로 대화 기록과 구분하고, 아래 가로줄 오른쪽에 지금 창과 감시 상태, 그 밑에 단축 명령 한 줄.
    prompt_toolkit 이 있으면 다음 질문 추천을 회색으로 보여 주고 Tab 이나 → 로 채운다. 없으면 input() 에 위 가로줄만"""

    def __init__(self):
        self.session, self.hint, self.commands = None, None, ()
        if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("NHF_PLAIN_INPUT") != "1":
            try:
                from prompt_toolkit import PromptSession
                from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
                from prompt_toolkit.key_binding import KeyBindings
                from prompt_toolkit.styles import Style
            except ImportError:
                return
            owner = self

            class Hint(AutoSuggest):
                def get_suggestion(self, buffer, document):
                    hint, typed = owner.hint or "", document.text
                    rest = complete_cmd(typed, owner.commands)  # "/stra" → "tegy"
                    if rest:
                        return Suggestion(rest)
                    return Suggestion(hint[len(typed):]) if typed and hint.startswith(typed) and hint != typed else None

            kb = KeyBindings()

            @kb.add("tab")
            def _(event):
                b = event.current_buffer
                if b.suggestion:
                    b.insert_text(b.suggestion.text)
                elif not b.text and owner.hint:  # 빈 입력칸의 회색 추천(placeholder)을 채운다
                    b.insert_text(owner.hint)

            # 아래 줄은 반전 배경 없이 (터미널 기본 배경 유지)
            self.session = PromptSession(auto_suggest=Hint(), key_bindings=kb,
                                         style=Style.from_dict({"bottom-toolbar": "noreverse"}))
            # 입력칸이 남은 화면 높이를 다 차지하지 않게 한다. 그래야 아래 줄이 화면 맨 아래가 아니라 입력칸 바로 밑에 붙는다
            from prompt_toolkit.filters import to_filter
            from prompt_toolkit.layout.controls import BufferControl
            for win in self.session.layout.find_all_windows():
                if isinstance(win.content, BufferControl) and win.content.buffer is self.session.default_buffer:
                    win.dont_extend_height = to_filter(True)

    @staticmethod
    def rule(label=""):
        return C.rule(C.width(), label)

    def read(self, label, hint=None, status="", role="trade"):
        if not self.session:
            print(self.rule())
            return input(label)
        from prompt_toolkit.application import get_app
        from prompt_toolkit.formatted_text import ANSI
        self.hint = hint
        bar = self.rule(status) + "\n" + C.dock(C.width(), C.DOCK_BUILDER if role == "builder" else C.DOCK)
        # 회색 글자는 입력 중에만 보인다. Enter 를 누른 뒤에도 남으면 빈 입력이 그 문장을 보낸 것처럼 보인다
        # (12/10: 추천만 보이는 상태에서 Enter 를 세 번 눌렀는데 답이 없어 무반응으로 보였다)
        shown = ANSI(T.fg(hint + "   (Tab)", "sub") if hint else T.fg(PLACEHOLDER_BUILDER if role == "builder" else PLACEHOLDER, "sub"))
        while True:
            text = self.session.prompt(ANSI(self.rule() + "\n" + T.fg(label, "accent", bold=True)),
                                       placeholder=lambda: "" if get_app().is_done else shown,
                                       bottom_toolbar=ANSI(bar))
            if text.strip():
                return text
            sys.stdout.write("\033[2A\033[J")  # 빈 Enter 는 가로줄과 빈 입력 줄을 지우고 같은 자리에 다시 묻는다
            sys.stdout.flush()


def selfcheck():
    # 명령 결과 한 줄 요약 (12/11): 호가 단위 자릿수, 거절은 줄 없음, 모르는 명령은 줄 없음
    assert result_line(["quote", "KTB10"], [{"symbol": "A676C000", "last": 109.95, "prev_settle": 110.15}]) == "KTB10 109.95 (-0.20)"
    assert result_line(["positions", "domestic"], {"positions": {}}) == "보유 없음"
    assert result_line(["submit", "x"], {"ok": False, "error": "사용자가 실행을 거절했다"}) is None
    assert result_line(["describe"], {}) is None
    rule = '{"name": "ktb10-rsi30-buy", "symbol": "KTB10", "indicators": [{"type": "rsi", "ref": "rsi"}]}'
    assert short_cmd("nhf strategy check " + shlex.quote(rule)) == "nhf strategy check (규칙 ktb10-rsi30-buy)"
    legs = json.dumps([{"symbol": "KTB3", "side": "buy", "qty": 3}, {"symbol": "KTB10", "side": "sell", "qty": 1}])
    assert short_cmd("nhf preview --legs " + shlex.quote(legs) + " --reason 'a b'") == "nhf preview --legs (주문 2건) --reason 'a b'"
    assert short_cmd("nhf quote KTB10") == "nhf quote KTB10"
    cmds = ("strategy", "status", "quote", "brief", "orders", "order")
    assert complete_cmd("/stra", cmds) == "tegy" and complete_cmd("/st", cmds) == "rategy" and complete_cmd("/sta", cmds) == "tus"
    assert complete_cmd("/strategy", cmds) is None and complete_cmd("/q KTB", cmds) is None and complete_cmd("stra", cmds) is None
    assert complete_cmd("/order", cmds) is None and complete_cmd("/ord", cmds) == "ers"
    assert step_label("nhf strategy backtest x --reject 'a<1'") == "백테스트 결과 확인 중" and step_label("nhf quote ZN") == "시세 결과 확인 중"
    keep_c, keep_t = T.COLOR, T.THEME
    try:
        T.COLOR = False
        assert markdown("**굵게** `nhf`") == "**굵게** `nhf`" and banner({"model": "m"}).startswith("NH FUTURES")
        assert C.table(["a", "b"], [["1", "2"]])[0].strip().startswith("a") and B.sparkline([1, 2, 3], False) == "▁▅█"
        T.COLOR = True
        assert "\033[" in markdown("**굵게**") and "**" not in markdown("**굵게**")
        t = markdown("호가\n| 단계 | 매도호가 |\n|---|---|\n| 1 | 110.16 |\n끝")
        assert "|" not in t and "110.16" in t and t.endswith("끝") and t.startswith("호가")
        assert all(len(set(len(r) for r in B.LETTERS[k])) == 1 for k in B.LETTERS)  # 글자마다 여섯 줄 폭이 같다
        assert len(B.ROBOT) == 14 and all(len(r) == 16 for r in B.ROBOT) and len(B.robot_rows()) == 7
        assert T.xterm("#29B6F6") == 39 and T.fit("가나다라", 5) == "가…" and T.cells(T.fg("가a", "up")) == 3
        assert T.grad(("#000000", "#808080", "#FFFFFF"), 3) == ["#000000", "#808080", "#FFFFFF"]
        for th in T.THEMES:
            T.THEME = th
            for ln in B.hero(80) + [B.hud("m", "~/x", "paper", 80), C.dock(80)]:
                assert T.cells(ln) <= 80, (th, T.cells(ln))
            hb = C.orderbook({"levels": [{"ask": 1.5, "ask_qty": 10.0, "bid": 1.4, "bid_qty": 5.0}], "total_ask_qty": 10, "total_bid_qty": 5})
            assert len({T.cells(x) for x in hb}) == 1  # 상자 줄 폭이 모두 같다
        assert C.hbar(1, 2, 4, "up").count("█") == 2
        assert all(T.cells(x) <= 20 for x in wrap("가나다 " * 20, 20).split("\n")) and wrap("| a |", 2) == "| a |"
    finally:
        T.COLOR, T.THEME = keep_c, keep_t
    return "screen selfcheck 통과"
