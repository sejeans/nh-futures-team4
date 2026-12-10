# nhf 대화창 (2026-12-06): 인자 없이 `nhf` 를 실행하면 열린다. 사용자는 말로 요청하고, 아래 슬래시 명령만 알면 된다
#   /order      주문 창 (기본). 조회, 주문 미리보기, 조건부 주문. nhf agent 와 같다
#   /strategy   전략 만들기 창. nhf agent --builder 와 같다. 주문 명령은 쓸 수 없다
#   /watch      감시 상태만 보여 준다. /watch on 으로 켜고 /watch off 로 끈다. 대화창을 닫으면 같이 꺼진다
#               (12/06 사용자 평가: '/watch 상태', '/watch of' 가 감시를 켰다. 이제 on, off 외의 입력은 아무것도 바꾸지 않는다)
#   /quote, /positions, /orders, /account  LLM 없이 바로 조회 (LLM 설정이 없어도 쓸 수 있다)
#   /dashboard  조회 전용 대시보드를 브라우저로 연다
#   /brief      아침 요약: 계좌, 잔고, 조건부 주문, 커브, 전략 신호 (LLM 없이 조회, 주문 안 함)
#   /status     환경, 정지 스위치, 오늘 주문 건수, 감시 실행 여부
#   /help, /exit
# 창 전환은 프로그램이 한다(LLM 이 정하지 않는다). 주문 창 프롬프트에 전환 안내를 넣으면 평가가 바뀌기 때문이다(12/06 기록).
# 두 창은 대화 기록과 시스템 프롬프트를 따로 가진다. 프롬프트는 nhf agent 와 같아 기존 평가 수치가 그대로 적용된다
# 감시를 켜는 것은 사람이 /watch on 을 직접 입력할 때만이다. 에이전트는 watch 를 실행할 수 없다(agent.BLOCKED)
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime

from . import agent, core, plans, screen, watch
from .ui import components as C

LABEL = {"trade": "주문", "builder": "전략"}
# 주문 창에서 이런 말이 나오면 전략 만들기 창으로 넘긴다 ("검증된 전략 뭐 있어", "전략 신호" 는 넘기지 않는다)
MAKE_STRATEGY_RE = re.compile(
    r"전략\S*\s*(?:하나\s*)?(?:새로\s*)?(?:만들|짜|설계|세우|개발|작성)|(?:만들|짜|세우)\S*\s*(?:싶은|고\s*싶|려는|려고)\s*\S*\s*전략"
    r"|새\s*(?:로운\s*)?전략|전략\s*(?:만들기|빌더)|매매\s*규칙\S*\s*(?:만들|짜)")
# 전략 창에서 주문하려는 말: 자동 전환하지 않고 /order 안내만 한다 (전략 설명에도 매수, 매도가 자주 나온다)
ORDER_RE = re.compile(r"(?:사|팔아|매수해|매도해|주문해|청산해)\s*(?:줘|주세요|줄래)|주문\s*(?:넣|보내)")
# /help 표 (12/11, stocksTUI 의 ? 단축키 표 참고). 색이 꺼졌거나 창이 좁으면 아래 HELP 글자 그대로
HELP_ROWS = [("/order", "주문 창 (주문 전송은 확인 창에서 승인)"), ("/strategy", "전략 만들기 창 (주문 안 함)"),
             ("/brief", "요약: 시세판, 계좌, 잔고, 커브, 신호"), ("/quote 종목", "시세와 호가 (예: /quote KTB10)"),
             ("/chart 종목 [일봉]", "봉 미니 차트 (예: /chart ZN 일봉)"), ("/positions /orders /account", "잔고, 주문, 계좌 (LLM 없이)"),
             ("/watch on|off", "조건부 주문 감시 켜기, 끄기"), ("/status", "환경, 정지 스위치, 오늘 주문 건수"),
             ("/dashboard", "조회 전용 대시보드 (브라우저)"), ("/exit", "종료 (이 창에서 켠 감시도 꺼짐)")]
KEY_ROWS = [("Tab", "회색 추천 문장이나 명령 이름 채우기"), ("빈 Enter", "추천 문장 다시 보기"),
            ("Ctrl+C", "답을 기다리는 중이면 그 요청만 중단, 입력 줄이면 종료")]


def help_view():
    if not screen.color_on():
        return HELP
    t = C.table(["명령", "하는 일"], [[C.T.fg(a, "accent", bold=True), b] for a, b in HELP_ROWS], title="명령 (나머지는 말로 요청)")
    k = C.table(["키", "동작"], [[C.T.fg(a, "accent", bold=True), b] for a, b in KEY_ROWS], title="키")
    if max(C.T.cells(x) for x in t + k) > C.width() - 1:
        return HELP
    return "\n".join(t + k)


HELP = """명령 (나머지는 말로 요청하세요)
  /order      주문 창: 시세, 잔고, 주문 미리보기, 조건부 주문 (주문 전송은 확인 창에서 승인)
  /strategy   전략 만들기 창: 말로 설명한 매매 규칙을 만들고 백테스트 (주문 안 함)
  /watch      조건부 주문 감시 상태. 켜기 /watch on, 끄기 /watch off (승인한 조건부 주문은 감시가 켜져 있어야 전송됩니다)
  /quote 종목 /positions /orders /account   LLM 없이 바로 조회 (예: /quote KTB10, /positions overseas)
  /chart 종목 [일봉]   봉 미니 차트, 종가 기준 (예: /chart KTB10, /chart ZN 일봉)
  /dashboard  조회 전용 대시보드 (브라우저)
  /brief      아침 요약: 계좌, 잔고, 조건부 주문, 커브, 전략 신호 (LLM 없이 조회, 주문 안 함)
  /status     환경, 정지 스위치, 오늘 주문 건수, 감시 실행 여부
  /exit       종료 (Ctrl+C 도 됩니다). 이 창에서 켠 감시도 같이 꺼집니다"""


def wants_strategy(text):
    return bool(MAKE_STRATEGY_RE.search(text))


def wants_order(text):
    return bool(ORDER_RE.search(text))


# 전략 창에서 나가려는 말 (12/10: "전략종료", "전략을 벗어나고 싶다고"가 LLM 으로 가서 창이 그대로였다).
# 전략 설명("20일선으로 돌아가면", "장 종료 때 청산")과 섞이지 않게 짧은 입력만 본다
LEAVE_RE = re.compile(r"전략\S*\s*(?:창\S*\s*)?(?:종료|나가|나갈|벗어|그만|끝내|끝)|주문\s*창\S*\s*(?:으로|가|이동|돌아|갈|열)"
                      r"|^(?:나가|나갈래|그만|그만할래|종료|끝|끝낼래|나가기)\S{0,3}$")


def wants_leave(text):
    return len(text) <= 30 and bool(LEAVE_RE.search(text.strip()))


class Watch:
    """이 대화창에서 켠 nhf watch --ws 프로세스. 출력은 results/watch_YYYYMMDD.log 로 보낸다"""

    def __init__(self):
        self.proc, self.log = None, None

    def on(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.on():
            return f"이미 켜져 있습니다 (pid {self.proc.pid}). 기록: {self.log}"
        if plans.watch_alive():
            return "다른 곳에서 감시가 이미 실행 중입니다. 감시는 하나만 켭니다"
        core.RESULTS.mkdir(parents=True, exist_ok=True)
        self.log = core.RESULTS / f"watch_{datetime.now():%Y%m%d}.log"
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with open(self.log, "a", encoding="utf-8") as f:
            self.proc = subprocess.Popen([sys.executable, "-m", "nhf", "watch", "--ws"], stdin=subprocess.DEVNULL,
                                         stdout=f, stderr=subprocess.STDOUT, creationflags=flags)
        for _ in range(50):  # 첫 heartbeat 까지 최대 10초
            if plans.watch_alive():
                break
            if self.proc.poll() is not None:
                return f"감시가 시작 직후 종료됐습니다. 기록을 확인해 주세요: {self.log}"
            time.sleep(0.2)
        active = sum(1 for p in plans.all_plans() if p["status"] == "active")
        return (f"감시를 켰습니다 (승인된 조건부 주문 {active}건). 조건이 맞으면 한도를 다시 검사한 뒤 전송하고 "
                + ("Windows 알림을 띄웁니다. " if sys.platform == "win32" else "Mac 알림을 띄웁니다. " if sys.platform == "darwin"
                   else "결과는 아래 기록 파일에 남습니다 (Windows, Mac 이 아니라 알림은 없습니다). ")
                + f"끄려면 /watch off. 기록: {self.log.relative_to(core.HOME)}")

    def stop(self):
        if not self.on():
            return "이 창에서 켠 감시가 없습니다" + (" (다른 곳에서 실행 중인 감시는 그 터미널에서 꺼 주세요)" if plans.watch_alive() else "")
        # 정지 파일 이름은 감시 프로세스가 heartbeat 에 적은 pid 로 정한다. 가상환경의 python.exe 는 런처라
        # Popen 의 pid 가 실제 파이썬 프로세스와 다르다 (12/06 확인)
        try:
            pid = json.loads(plans.HEARTBEAT.read_text(encoding="utf-8"))["pid"]
        except (OSError, ValueError, KeyError):
            pid = self.proc.pid
        stop = watch.STOP_FILE.with_name(f"watch_stop_{pid}")
        stop.write_text("chat", encoding="utf-8")
        try:
            self.proc.wait(timeout=5)  # 루프 맨 앞에서 확인하므로 전송 도중에 끊기지 않는다
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        stop.unlink(missing_ok=True)
        self.proc = None
        return "감시를 껐습니다. 승인된 조건부 주문은 감시를 다시 켤 때까지 전송되지 않습니다"


def watch_state(w):
    return "켜짐 (이 창)" if w.on() else "켜짐 (다른 곳)" if plans.watch_alive() else "꺼짐"


def watch_command(w, arg):
    """상태를 바꾸는 입력은 on, off 둘뿐이다. 나머지는 상태만 보여 준다 (오타로 감시가 켜지지 않게)"""
    if arg in ("on", "start"):
        return w.start()
    if arg in ("off", "stop"):
        return w.stop()
    act = sum(1 for p in plans.all_plans() if p["status"] == "active")
    head = "" if arg in ("", "status", "상태") else f"'{arg}' 는 모르는 입력이라 아무것도 바꾸지 않았습니다. "
    return f"{head}감시 {watch_state(w)}, 승인된 조건부 주문 {act}건. 켜기 /watch on, 끄기 /watch off"


COND_RE = re.compile(r"이하|이상|넘으면|되면|오면|떨어지면|오르면|내리면|까지|조건")
# 주문표만 보려는 말: 장이 닫혀 있어도 막지 않는다 (12/06 평가: "KTB10 1계약 매도 주문표만 미리 보여줘. 전송하지 마" 가 막혔다)
PREVIEW_ONLY_RE = re.compile(r"미리\s*보|주문표|전송\s*(?:하지|말|전)|보내지\s*마|안\s*보내")


def next_open_day(start, now):
    """다음 개장일. 평일이고 아직 start 전이면 오늘, 아니면 다음 평일 (공휴일은 확인하지 않는다)"""
    from datetime import timedelta
    if now.weekday() < 5 and f"{now:%H:%M}" < start:
        return now.date()
    day = now.date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


MARKET_PRODUCT = "KTB10"  # 하단 상태 줄의 국내 장 시간 기준 (국채선물 09:00~15:45). 코드는 월물이 바뀌면 달라져 상품명으로 찾는다


def market_line(now=None):
    """하단 상태 줄의 국내 장 상태 (12/11, stocksTUI 의 'NYSE: Closed (Opens Tue 08:30)' 참고).
    열림이면 마감 시각, 닫힘이면 다음 개장 시각. 입력 줄을 그릴 때마다 다시 계산한다. 공휴일은 확인하지 않는다"""
    now = now or datetime.now()
    sym = next((v for v in core.SYMBOLS.values() if v.get("product") == MARKET_PRODUCT), {})
    h = re.fullmatch(r"(\d\d:\d\d)~(\d\d:\d\d)", sym.get("hours", "").replace(" ", ""))
    start, end = h.groups() if h else watch.DOMESTIC_HOURS
    if now.weekday() < 5 and start <= f"{now:%H:%M}" < end:
        return f"국내장 열림 ~{end}"
    day = next_open_day(start, now)
    when = "오늘" if day == now.date() else f"{day:%m/%d}({'월화수목금토일'[day.weekday()]})"
    return f"국내장 닫힘, {when} {start} 개장"


def closed_reply(text, now=None):
    """지금 바로 내는 국내 주문 요청인데 장이 닫혀 있으면 LLM 을 부르지 않고 안내문을 돌려준다. 아니면 None.
    12/06(일) 밤 시험: 미리보기, 동의, 확인 창까지 세 번 입력한 뒤에야 거래소가 "개장전"으로 거부했다.
    조건부 주문(조건, 만료 시각이 있는 말)은 장 밖에서 미리 등록할 수 있으므로 막지 않는다"""
    from . import intent
    p = intent.parse(text)
    if (p["side"] not in ("buy", "sell", "close") or not p["symbols"] or p["fields"] or p["expiry"]
            or COND_RE.search(text) or PREVIEW_ONLY_RE.search(text)):
        return None
    shut = [c for c in p["symbols"] if not watch.market_open(c, now)]
    if not shut or len(shut) < len(p["symbols"]):
        return None
    now = now or datetime.now()
    names = ", ".join(core.SYMBOLS[c]["name"] for c in shut)
    hours = {core.SYMBOLS[c].get("hours") or "~".join(watch.DOMESTIC_HOURS) for c in shut}
    start = min(h.replace(" ", "").split("~")[0] for h in hours)
    day = next_open_day(start, now)
    wd = "월화수목금토일"[day.weekday()]
    # 예시는 사용자가 말한 종목, 방향, 수량을 그대로 쓴다 (12/06 평가: KTB10 매도를 물었는데 KTB3 매수 예시가 나왔다)
    prod, qty = core.SYMBOLS[shut[0]].get("product", shut[0]), (p["qty"] or [1])[0]
    if p["side"] == "close":
        example = f"주문표만 먼저 보려면 \"{prod} 청산 주문표만 미리 보여줘\" 라고 요청해 주세요"
    else:
        cond = "이하면 사줘" if p["side"] == "buy" else "이상이면 팔아줘"
        example = (f"주문표만 먼저 보려면 \"{prod} {qty}계약 {'매수' if p['side'] == 'buy' else '매도'} 주문표만 미리 보여줘\", "
                   f"장이 열린 뒤 바로 보내려면 조건부 주문으로 미리 걸어 두세요. 예: \"{prod} {qty}계약 (가격) {cond}, {wd}요일 15시까지\"")
    return (f"지금은 정규장 시간이 아니라 주문을 보낼 수 없습니다 ({names}: 평일 {', '.join(sorted(hours))}). "
            f"다음 장은 {day:%m/%d}({wd}) {start}에 시작합니다 (공휴일은 확인하지 않습니다). {example}")


def ticket_text(res, now=None):
    """미리보기 결과(도구 출력)를 프로그램이 직접 요약한다. LLM 이 주문표 내용을 빼고 동의만 묻는 일이 있어서다
    (12/06 gemma4:12b: preview 뒤 종목, 가격 없이 "동의하시나요?"만 답함). 국내 장 시간 밖이면 경고를 붙인다
    (같은 날 일요일 22시에 주문표가 발급되고 승인 뒤 거래소가 "개장전"으로 거부함). core.preview 는 바꾸지 않는다: 평가 기준과 같게 둔다"""
    lines = []
    for l in res.get("legs", []):
        side = {"buy": "매수", "sell": "매도"}.get(l.get("side"), l.get("side"))
        price = f"지정가 {l['price']}" if l.get("type") == "limit" else "시장가"
        amt = f", 예상 금액 {l['notional']:,.0f} {l.get('currency', '')}" if l.get("notional") else ""
        fee = f", 수수료 약 {l['est_fee_krw']:,}원" if l.get("est_fee_krw") else ""
        lines.append(f"  {l.get('name', l.get('symbol'))} {side} {l.get('qty')}계약 {price} "
                     f"(매수호가 {l.get('bid')} / 매도호가 {l.get('ask')}){amt}{fee}")
        code = l.get("symbol")
        if code in core.SYMBOLS and not watch.market_open(code, now):
            hours = core.SYMBOLS[code].get("hours") or "평일 " + "~".join(watch.DOMESTIC_HOURS)
            lines.append(f"  주의: 지금은 정규장 시간({hours}, 평일)이 아닙니다. 승인해도 거래소가 거부합니다")
    for p in res.get("problems", []):
        lines.append(f"  문제: {p}")
    # 첫 줄만 보고도 주문이 나갔는지 알 수 있게 한다 (12/06 사용자 평가)
    head = (f"[모의 주문 미리보기, 아직 전송 안 함] 주문표 {res['ticket_id']}: {res.get('expires_in_sec', '')}초 안에 동의하면 "
            f"전송 전 확인 창이 한 번 더 뜹니다" if res.get("ticket_id") else "[모의 주문 미리보기] 주문표가 발급되지 않았습니다 (전송 안 함)")
    return "\n".join([head] + lines)


def tickets_in(new_messages):
    """이번 요청에서 실행된 도구 결과 중 미리보기(preview, close) 결과만 꺼낸다"""
    out = []
    for msg in new_messages:
        if msg.get("role") != "tool":
            continue
        try:
            r = json.loads(msg["content"])
        except (ValueError, TypeError):
            continue
        if isinstance(r, dict) and "legs" in r and "problems" in r and "account" in r:
            out.append(r)
    return out


def _day(yyyymmdd):
    d = datetime.strptime(yyyymmdd, "%Y%m%d")
    return f"{d:%m/%d}({'월화수목금토일'[d.weekday()]})"


def basis_lines(new_messages, now=None):
    """예수금, 시세 도구 결과에 기준일과 장 상태를 프로그램이 직접 붙인다. LLM 답에서 기준일이 빠지거나
    예탁자산과 주문가능금액이 섞이는 일이 있었고(12/06 평가: 일요일 "예수금 0.0원"), 거래시간도 답마다 달랐다
    (휴장 안내 09:00, LLM 답 08:45). 거래시간은 종목표 값만 쓴다"""
    out = []
    for msg in new_messages:
        if msg.get("role") != "tool":
            continue
        try:
            r = json.loads(msg["content"])
        except (ValueError, TypeError):
            continue
        if isinstance(r, dict) and r.get("biz_dt") and r.get("market") in ("domestic", "overseas"):
            note = " (오늘은 휴장일이라 금액이 없어 직전 영업일 값)" if r.get("basis") else ""
            if r["market"] == "domestic":
                out.append(f"[nhf 예수금] 국내 {_day(r['biz_dt'])} 기준{note}: 예탁자산총액 {r.get('예탁자산총액') or 0:,.0f}원, "
                           f"주문가능총액 {r.get('주문가능총액') or 0:,.0f}원")
            else:
                out.append(f"[nhf 예수금] 해외 {_day(r['biz_dt'])} 기준{note}: 예탁총액 ${r.get('예탁총액') or 0:,.2f}, "
                           f"평가예탁총액 ${r.get('평가예탁총액') or 0:,.2f}")
        if isinstance(r, dict) and isinstance(r.get("rule_text"), list):  # 전략 규칙 문장 (고도화 G). LLM 이 요약을 바꿔 써도 원문이 보인다
            out += [f"[nhf 규칙] {ln}" for ln in r["rule_text"]]
        for q in (r if isinstance(r, list) else []):
            code = q.get("symbol") if isinstance(q, dict) else None
            if code not in core.SYMBOLS or "last" not in q:
                continue
            v = core.SYMBOLS[code]
            if v["market"] == "domestic" and not watch.market_open(code, now):
                hours = v.get("hours") or "~".join(watch.DOMESTIC_HOURS)
                t = now or datetime.now()
                # 평일 장 마감 뒤에는 오늘 마지막 가격이다 (12/10 저녁 조회에 "직전 거래일 가격"이라고 안내했다).
                # 평일 휴장일은 종목표로 알 수 없어 함께 적는다
                when = ("오늘 마감 뒤라 오늘 마지막 가격입니다. 오늘이 휴장일이면 직전 거래일 가격입니다."
                        if t.weekday() < 5 and f"{t:%H:%M}" >= hours.split("~")[-1].strip() else "직전 거래일 가격입니다.")
                out.append(f"[nhf 시세] {v['name']} {q['last']}: 장 닫힘 (정규장 평일 {hours}). {when} "
                           f"국내 시세 응답에는 체결 시각이 없습니다")
            elif v["market"] == "overseas" and q.get("quote_time_kst"):
                out.append(f"[nhf 시세] {v['name']} {q['last']}: 체결 시각 {q['quote_time_kst']} (한국 시간)")
    return list(dict.fromkeys(out))


def quick(cmd, arg):
    """LLM 을 거치지 않는 조회 명령. 대상이 아니면 None"""
    from . import cli
    args = {"quote": ["quote", *(arg.split() or ["KTB10"])], "positions": ["positions", arg or "domestic"],
            "orders": ["orders", arg or "domestic"], "account": ["account", arg or "domestic"]}.get(cmd)
    if args is None:
        return None
    try:
        r = cli.run(cli.build_parser().parse_args(args))
    except SystemExit:
        return f"형식: /quote 종목..., /positions [domestic|overseas], /orders [domestic|overseas], /account [domestic|overseas]"
    except Exception as e:
        return f"조회 실패 ({type(e).__name__}: {e})"
    msg = [{"role": "tool", "content": json.dumps(r, ensure_ascii=False, default=str)}]
    if cmd == "quote":
        lines = [f"{q['name']} 현재가 {q['last']} (매수호가 {q['bid']} / 매도호가 {q['ask']})" for q in r]
    elif cmd == "positions":
        pos = {k: p for k, p in r["positions"].items() if p["qty"]}
        lines = [f"{core.SYMBOLS.get(k, {}).get('name', k)} {'매수' if p['qty'] > 0 else '매도'} {abs(p['qty'])}계약, 평균 {p['avg']}"
                 for k, p in pos.items()] or ["보유 포지션 없음"]
    elif cmd == "orders":
        lines = [json.dumps(o, ensure_ascii=False, default=str) for o in (r if isinstance(r, list) else [r])] or ["오늘 주문 없음"]
    else:
        lines = []
    return "\n  ".join(lines + basis_lines(msg))


def status_text(w, model=None):
    s = core.status()
    act = sum(1 for p in plans.all_plans() if p["status"] == "active")
    return ((f"모델 {model}, " if model else "") + f"환경 {'모의투자' if s['env'] == 'paper' else s['env']}, 정지 스위치 {'켜짐: ' + (s['halt_reason'] or '') if s['halted'] else '꺼짐'}, "
            f"오늘 주문 {s['orders_sent_today']}/{s['limits']['max_orders_per_day']}건, 승인된 조건부 주문 {act}건, "
            f"감시 {watch_state(w)}"
            + (f"\n월물 교체 필요: {', '.join(s['symbols_table']['roll_due'])} → 터미널에서 nhf symbols --refresh" if s["symbols_table"].get("roll_due") else ""))


def llm_chain():
    """[(제공자:모델, 주소, 모델, 키)]. NHF_LLM 다음에 NHF_LLM_FALLBACK(쉼표 구분) 순서. 키가 없는 예비는 건너뛴다
    12/09 시연 대비: 학교 게이트웨이나 와이파이 문제로 LLM 이 막히면 .env 를 고치지 않고 다음 LLM 으로 넘어간다"""
    env = agent.env_file_values()
    first = os.environ.get("NHF_LLM") or env.get("NHF_LLM")
    if not first:
        raise ValueError(".env 에 NHF_LLM=제공자:모델 이 필요합니다 (예: ollama:gemma4:12b)")
    rest = (os.environ.get("NHF_LLM_FALLBACK") or env.get("NHF_LLM_FALLBACK") or "").split(",")
    chain = [(first, *agent.resolve_llm(first, env))]
    for spec in (x.strip() for x in rest):
        try:
            if spec:
                chain.append((spec, *agent.resolve_llm(spec, env)))
        except ValueError:
            pass
    return chain


# 다음 LLM 으로 넘어갈 오류: 연결 실패, HTTP 오류(429 사용량, 5xx), 시간 초과. 출력 상한(CAP_MSG)이나 입력 잘림은 제외
SWITCH_ON = ("LLM 서버 HTTP", "LLM 서버에 연결하지 못함", "안에 답하지 않았다")


def switchable(e):
    return isinstance(e, TimeoutError) or any(s in str(e) for s in SWITCH_ON)


def use_llm(sess, link):
    """열린 창(주문, 전략 만들기)의 LLM 을 바꾼다. 대화 기록은 그대로 둔다"""
    _, base_url, model, key = link
    for cfg, _ in sess.values():
        cfg.update(base_url=base_url, model=model, api_key=key, last_pt=0)


def session(base_url, model, key, role):
    # 평가와 같은 설정: 생각 단계 끔, 한국어 프롬프트, 온도 0.2 (README 6절). NHF_THINK=1 이면 생각 단계를 켠다
    cfg = {"base_url": base_url, "model": model, "api_key": key, "temperature": 0.2,
           "extra": None if os.environ.get("NHF_THINK") == "1" else {"reasoning_effort": "none"}, "lang": "ko", "role": role}
    return cfg, [{"role": "system", "content": agent.system_prompt("ko", role)}]


FIRST_SCREEN = """무엇을 확인할까요? 예: "10년 국채 호가 보여줘", "내 포지션", "미체결 있어?"
AI 없이 즉시 조회: /brief  /quote KTB10  /positions  /orders  /account
명령은 /help, 끝내려면 /exit"""


def next_hint(role, calls, watching=False):
    """다음 질문 추천 (규칙 기반, LLM 호출 없음, 12/10). 주문 동의 문장("응, 보내줘")은 추천하지 않는다:
    Tab 한 번으로 주문에 동의하는 실수를 막는다. calls 는 직전 요청에서 실행한 nhf 명령 목록"""
    if role != "trade":
        return None
    if not calls:
        return "10년 국채 호가 보여줘"
    args = calls[-1].get("args") or []
    head = args[0] if args else ""
    if head in ("quote", "book") and len(args) > 1:
        return f"{args[1]} 5분봉 최근 흐름 보여줘" if head == "book" else f"{args[1]} 5단계 호가 보여줘"
    if head in ("preview", "close", "submit", "cancel"):
        return None
    if head == "plan":
        return None if watching else "/watch on"
    if head == "bars" and len(args) > 1:
        return f"{args[1]} 호가 보여줘"
    return {"positions": "미체결 주문 있어?", "orders": "내 포지션 보여줘", "account": "내 포지션 보여줘"}.get(head)


def banner_info(model, base_url, env):
    return {"model": model, "env": env, "path": os.getcwd().replace(os.path.expanduser("~"), "~")}


def quick_visual(cmd, arg):
    """색이 켜진 터미널의 즉시 조회: 시세 표와 호가 막대, 포지션 표, 계좌 표. 대상이 아니거나 실패하면 None (글자 출력으로)"""
    from . import cli
    try:
        if cmd == "quote":
            syms = arg.split() or ["KTB10"]
            quotes = cli.run(cli.build_parser().parse_args(["quote", *syms]))
            out = C.quote_rows(quotes)
            for q in quotes[:2]:  # 호가는 앞의 두 종목만 (화면이 길어지지 않게)
                book = cli.run(cli.build_parser().parse_args(["book", q["symbol"]]))
                out += [""] + C.orderbook(book, f"{C.short(q['symbol'])} 호가  {q['name']}")
        elif cmd in ("positions", "account"):
            r = cli.run(cli.build_parser().parse_args([cmd, arg or "domestic"]))
            out = C.positions_panel(r) if cmd == "positions" else C.account_panel(r)
        else:
            return None
    except (Exception, SystemExit):
        return None
    msg = [{"role": "tool", "content": json.dumps(quotes if cmd == "quote" else r, ensure_ascii=False, default=str)}]
    return "\n".join(out + [screen.paint("  " + x, "dim") for x in basis_lines(msg)])


def chart_view(arg):
    """/chart 종목 [일봉]: 봉 미니 차트 (12/11). LLM 없이 nhf bars 결과만 그린다"""
    from . import cli
    words = (arg or "").split()
    daily = any(w.lower() in ("1d", "일봉", "day", "daily") for w in words)
    sym = next((w.upper() for w in words if w.lower() not in ("1d", "일봉", "day", "daily", "5m", "5분봉")), "KTB10")
    cols = max(10, C.width() - 20)
    try:
        bars = cli.run(cli.build_parser().parse_args(["bars", sym, "--interval", "1d" if daily else "5m", "--count", str(min(cols, 120))]))
    except (Exception, SystemExit) as e:
        return "  " + C.face_warn(f"봉 조회 실패 ({type(e).__name__}: {e}). 종목은 /quote 처럼 KTB10, ZN 형식", "warn")
    kind = "일봉" if daily else "5분봉"
    out = C.bar_chart(bars, f"{C.short(core.spec(sym)[0])} {kind} {len(bars)}개 (종가)")
    note = "막대 색: 앞 봉보다 오르면 빨강, 내리면 파랑. 국내장이 닫혀 있으면 직전 거래일 봉입니다"
    return "\n".join(out + [screen.paint("  " + note, "dim")])


BOARD = ("KTB3", "KTB10", "KTB30", "ZN")  # /brief 시세판 종목 (12/11)


BRIEF_SIGNALS = ("zn_tsmom", "ktb10_reversal")  # 일봉 검증 전략만 (5분봉, 스프레드 z 는 30초 이상 걸려 제외)


def brief():
    """/brief 아침 요약 (고도화 H, 12/10). LLM 없이 nhf 조회 결과만 줄로 정리한다. 주문하지 않는다.
    한 조회가 실패해도 나머지는 보여 준다"""
    from . import cli
    cache = {}

    def run(*a):  # 한눈에 줄과 아래 구역이 같은 조회를 쓴다. 한 번만 부른다
        if a not in cache:
            cache[a] = cli.run(cli.build_parser().parse_args(list(a)))
        return cache[a]
    now = datetime.now()
    out = [f"아침 요약  {now:%m/%d}({'월화수목금토일'[now.weekday()]}) {now:%H:%M}  (LLM 없이 조회, 주문하지 않음)"]

    def section(label, fn):
        try:
            lines = fn() or ["없음"]
        except (Exception, SystemExit) as e:
            lines = [f"조회 실패 ({type(e).__name__})"]
        out.extend("  " + C.T.pad(label if i == 0 else "", 9) + ln for i, ln in enumerate(lines))

    def account():
        d, o = run("account", "domestic"), run("account", "overseas")
        return [f"국내 예탁자산총액 {d.get('예탁자산총액') or 0:,.0f}원, 주문가능 {d.get('주문가능총액') or 0:,.0f}원",
                f"해외 평가예탁총액 ${o.get('평가예탁총액') or 0:,.2f}, 미결제평가손익 ${o.get('미결제평가손익') or 0:,.2f}"]

    def positions():
        lines = []
        for m in ("domestic", "overseas"):
            for k, p in run("positions", m)["positions"].items():
                if p.get("qty"):
                    pnl = p.get("unrealized")
                    money = "" if pnl is None else (f", 평가손익 {pnl:+,.0f}원" if m == "domestic"
                                                    else f", 평가손익 {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}")
                    lines.append(f"{C.short(k)} {'매수' if p['qty'] > 0 else '매도'} {abs(p['qty'])}계약, 평균 {p['avg']}{money}")
        return lines or ["보유 포지션 없음"]

    def pending():
        live = [p for p in plans.all_plans() if p["status"] in ("pending", "active")]
        state = "감시 켜짐" if plans.watch_alive() else "감시 꺼짐"
        return [f"{p['id']} {p.get('name', '')} ({'승인됨' if p['status'] == 'active' else '승인 대기'}, {state})" for p in live]

    def curve():
        c = run("curve")
        kr = ", ".join(f"{x['product']} {x['yield_pct']:.3f}%({x['yield_chg_bp']:+.1f}bp)" for x in c["kr"] if x.get("yield_pct"))
        sp = c.get("kr_spread") or {}
        us = ", ".join(f"{x['product']} {x['chg_ticks']:+.0f}틱" for x in c["us"] if x.get("chg_ticks") is not None)
        return [kr, f"3-10년 {sp['3y10y']['bp']}bp, 10-30년 {sp['10y30y']['bp']}bp" if sp else "",
                f"미국 전일 정산가 대비 {us}" if us else ""]

    def signals():
        names = list(BRIEF_SIGNALS)
        try:
            names += [x["name"] for x in run("strategy", "list")["strategies"] if x.get("origin") != "검증된 전략"]
        except (Exception, SystemExit):
            pass
        lines = []
        for n in names:
            try:
                g = run("strategy", "signal", n)
            except (Exception, SystemExit) as e:
                lines.append(f"{n}: 조회 실패 ({type(e).__name__})")
                continue
            raw = (g.get("target_position") or g.get("side") or "").split()
            side = {"short": "매도", "sell": "매도", "long": "매수", "buy": "매수"}.get(raw[0] if raw else "", "신호 없음")
            qty = f" {raw[1] if len(raw) > 1 else g.get('qty', 1)}계약" if side != "신호 없음" else ""
            basis = g.get("as_of") or g.get("bar") or g.get("prev_day") or ""
            basis = f"{basis[:4]}-{basis[4:6]}-{basis[6:]}" if len(basis) == 8 else basis
            lines.append(f"{n}: {side}{qty} ({basis} 종가 기준" + (f", {g['for_session']} 장 진입)" if g.get("for_session") else ")"))
        return lines

    def glance():
        """맨 위 한 줄 (12/11, ticker 의 요약 줄 참고): 보유 종목 수와 평가손익, 조건부 주문 수, 국내장 상태"""
        held, pnl = 0, {}
        for m in ("domestic", "overseas"):
            for p in run("positions", m)["positions"].values():
                if p.get("qty"):
                    held += 1
                    if p.get("unrealized") is not None:
                        pnl[m] = pnl.get(m, 0) + p["unrealized"]
        money = ", ".join((f"국내 {v:+,.0f}원" if m == "domestic" else f"해외 {'+' if v >= 0 else '-'}${abs(v):,.2f}")
                          for m, v in pnl.items())
        live = sum(1 for p in plans.all_plans() if p["status"] in ("pending", "active"))
        head = f"보유 {held}종목" + (f" (평가손익 {money})" if money else "") if held else "보유 포지션 없음"
        return [f"{head}, 조건부 주문 {live}건", market_line(now)]  # 좁은 창에서 줄이 넘어가지 않게 두 줄

    def board():
        """시세판 (12/11, ticker, pftui 참고): 종목별 현재가, 전일 정산가 대비, 최근 5분봉 24개 종가 스파크라인"""
        qs = run("quote", *BOARD)
        w = max(len(b) for b in BOARD)
        lines = []
        for q in qs:
            last, prev = q.get("last"), q.get("prev_settle")
            chg = last - prev if isinstance(last, (int, float)) and prev else None
            role = "up" if (chg or 0) > 0 else "down" if (chg or 0) < 0 else "flat"
            try:
                sp = C.spark(C.closes(run("bars", q["symbol"], "--count", "24")), role)
            except (Exception, SystemExit):
                sp = ""
            nd = 4 if abs(chg or 0) < 1 and C.short(q["symbol"]) in ("ZN", "ZB", "ZF", "ZT") else 2
            lines.append(f"{C.short(q['symbol']).ljust(w)}  {C.T.fg(C.num(last).rjust(10), role, bold=True)}  "
                         f"{C.T.pad(C.signed(chg, nd), 9, right=True)}  {sp}")
        return lines

    section("시세판", board)
    section("계좌", account)
    section("잔고", positions)
    section("조건부", pending)
    section("커브", lambda: [x for x in curve() if x])
    section("전략신호", signals)
    rest = out[1:]
    del out[1:]
    section("한눈에", glance)
    out.extend(rest)
    out.append("  시세판 그래프는 최근 5분봉 24개 종가입니다. 신호와 커브는 참고용이며, 주문하려면 말로 요청해 주문표(preview)를 먼저 만드세요")
    return "\n".join(out)


NO_LLM = """말로 요청하려면 LLM 설정이 필요합니다: {err}
그 전에도 바로 조회할 수 있습니다: /quote KTB10, /positions, /orders, /account, /status, /dashboard"""


COMMANDS = ("help", "order", "strategy", "watch", "brief", "quote", "chart", "positions", "orders", "account", "dashboard", "status", "exit", "quit")
# 기호 한 글자 + 명령 이름. Mac 한글 입력 상태에서 친 / 는 NFKC 로도 / 가 되지 않는 글자였다 ("/ help" 가 LLM 으로 감, 12/09 2회)
CMD_RE = re.compile(r"[^\w\s]\s*(" + "|".join(COMMANDS) + r")(?:\s+(.*))?$", re.I)
# / 없이 명령 이름만 들어온 입력. Mac 한글 입력 상태에서 / 가 화면에만 보이고 프로그램에는 "help" 로 들어왔다 (12/09 repr 확인).
# 입력 전체가 명령 이름(+ 인자 한 단어)일 때만 명령으로 본다. "help me" 같은 문장이나 한국어 문장은 그대로 LLM 에 간다
BARE_RE = re.compile(r"(" + "|".join(COMMANDS) + r")(?:\s+([A-Za-z0-9.]+))?$", re.I)


def slash_command(text):
    """(명령, 인자) 또는 None. "/" 로 시작하면 명령이다 ("/ help" 처럼 / 뒤 공백 허용).
    다른 기호로 시작해도 바로 뒤가 아는 명령 이름이면 명령으로 본다. "1/2 계약" 같은 문장은 기호로 시작하지 않아 그대로 LLM 에 간다.
    정규화는 판정에만 쓰고 LLM 에는 원문을 넘긴다"""
    norm = unicodedata.normalize("NFKC", text).strip()
    m = CMD_RE.match(norm)
    if m:
        return m.group(1).lower(), (m.group(2) or "").strip().lower()
    if norm.startswith("/"):
        cmd, _, arg = norm[1:].strip().partition(" ")
        # 명령 이름 끝에 잘못 눌린 기호는 뗀다 ("/help[" 가 없는 명령이 됨, 12/10 Mac)
        return re.sub(r"[^\w]+$", "", cmd).lower(), arg.strip().lower()
    m = BARE_RE.match(norm)
    if m and m.group(1).isascii():
        return m.group(1).lower(), (m.group(2) or "").lower()
    return None


def main():
    # 첫 화면은 모델 이름과 [주문] 대신 계좌 종류와 첫 질문 예시를 보여 준다 (12/06 사용자 평가). 모델은 /status 에 있다
    try:
        chain = llm_chain()
        _, base_url, model, key = chain[0]
        llm_err = None
    except ValueError as e:
        chain, base_url, model, key = [], None, None, None
        llm_err = str(e)
    link = 0  # chain 에서 지금 쓰는 LLM
    sess, role, w = {}, "trade", Watch()
    try:
        env = core.status()["env"]
    except Exception:
        env = None
    screen.init()
    ui = screen.Prompt()
    # / 명령 자동 완성 순서 (앞쪽이 우선): 자주 쓰는 것부터
    ui.commands = ("brief", "quote", "chart", "positions", "orders", "account", "strategy", "order", "watch", "status", "help",
                   "dashboard", "exit")
    print(screen.banner(banner_info(model, base_url, env)))
    print()
    if not screen.color_on():  # 색이 켜져 있으면 예시는 입력칸 회색 글자, 즉시 조회는 아래 독에 있다
        print(FIRST_SCREEN)
    if llm_err:
        print(screen.paint(NO_LLM.format(err=llm_err), "yellow"))
    try:
        if not plans.watch_alive() and any(p["status"] == "active" for p in plans.all_plans()):
            print(screen.paint("  승인된 조건부 주문이 있지만 감시가 꺼져 있습니다. 전송하려면 /watch on", "yellow"))
    except OSError:
        pass
    hint = next_hint(role, [])
    try:
        while True:
            print()
            status = " · ".join([f"{LABEL[role]} 창", market_line(), "감시 켜짐" if w.on() else "감시 꺼짐"])
            text = ui.read("❯ " if role == "trade" else f"[{LABEL[role]}] ❯ ", hint, status, role).strip()
            if not text:  # 빈 Enter: 같은 추천을 다시 보여 준다
                continue
            hint = None
            sc = slash_command(text)
            if sc:
                cmd, arg = sc
                if cmd in ("exit", "quit"):
                    break
                if cmd == "help":
                    out_help = help_view()
                    print(out_help if out_help != HELP else re.sub(r"(?m)^(  /\S+)", lambda x: screen.paint(x.group(1), "cyan"), HELP))
                    hint = next_hint(role, [])
                elif cmd in ("order", "strategy"):
                    role = "trade" if cmd == "order" else "builder"
                    print(f"  {LABEL[role]} 창입니다" + (" (주문 명령은 쓸 수 없습니다)" if role == "builder" else ""))
                elif cmd == "watch":
                    print("  " + watch_command(w, arg))
                    hint = "조건부 주문 목록 보여줘" if role == "trade" and w.on() else None
                elif cmd in ("quote", "positions", "orders", "account"):
                    a = arg.upper() if cmd == "quote" else arg
                    print((screen.color_on() and quick_visual(cmd, a)) or "  " + quick(cmd, a))
                elif cmd == "chart":
                    print(chart_view(arg))
                elif cmd == "brief":
                    with screen.Waiting("조회 중"):
                        text_out = brief()
                    rows = text_out.split("\n")
                    print("\n".join([screen.paint(rows[0], "accent", "bold"), *rows[1:-1], screen.paint(rows[-1], "dim")]))
                    hint = "내 포지션 보여줘" if role == "trade" else None
                elif cmd == "dashboard":
                    from . import dashboard
                    dashboard.main([])
                elif cmd == "status":
                    print("  " + status_text(w, model))
                else:
                    print("  " + C.face_warn(f"없는 명령 /{cmd}. /help 로 확인", "warn"))
                continue
            if llm_err:
                print(screen.paint("  LLM 설정이 없어 말로 하는 요청은 처리할 수 없습니다. /help 의 조회 명령을 써 주세요", "yellow"))
                continue
            if role == "builder" and wants_leave(text):  # LLM 을 부르지 않고 주문 창으로
                role = "trade"
                print(screen.paint("  주문 창으로 돌아왔습니다. 전략 창은 /strategy", "cyan"))
                hint = next_hint(role, [])
                continue
            if role == "trade" and wants_strategy(text):
                role = "builder"
                print(screen.paint("  전략 만들기 창으로 전환했습니다 (주문 명령은 쓸 수 없습니다). 돌아가려면 /order", "cyan"))
            if role == "trade":
                closed = closed_reply(text)
                if closed:  # LLM 을 부르지 않고 기록에도 남기지 않는다
                    print(screen.paint("  " + closed, "yellow"))
                    continue
            if role not in sess:
                sess[role] = session(base_url, model, key, role)
            cfg, messages = sess[role]
            before = len(messages)
            while True:
                try:
                    with screen.Waiting("규칙 검토 중" if role == "builder" else "질문 확인 중") as wait:
                        cfg["on_result"] = wait.result  # 명령 줄 아래 결과 한 줄 요약
                        cfg["on_text"] = wait.delta  # 클라우드 LLM 이면 답을 만들어지는 대로 보여 준다 (NHF_STREAM=0 으로 끈다)
                        m = agent.turn(cfg, messages, text, ask=wait.ask, out=wait.out)
                    break
                except KeyboardInterrupt:  # 답을 기다리는 중 Ctrl+C: 이 요청만 멈추고 대화창은 유지한다 (12/11). 입력 줄에서 누르면 종료
                    ran_tool = any(x["role"] == "tool" for x in messages[before:])
                    del messages[before:]
                    print()
                    print("  " + C.face_warn("요청을 중단했습니다." + (" 실행한 명령이 있었습니다. 주문이었다면 /orders 로 확인해 주세요"
                                                                     if ran_tool else ""), "warn"))
                    m = None
                    break
                except Exception as e:  # LLM 서버 시간 초과, 연결 끊김: 이 요청만 실패로 두고 대화창은 유지한다
                    ran_tool = any(x["role"] == "tool" for x in messages[before:])
                    del messages[before:]  # 답을 못 받은 요청은 기록에서 뺀다
                    if switchable(e) and link + 1 < len(chain):
                        link += 1
                        use_llm(sess, chain[link])
                        _, base_url, model, key = chain[link]  # 아직 열지 않은 창도 새 LLM 으로 연다
                        print("  " + C.face_warn(f"LLM 전환: {chain[link - 1][0]} 응답 실패 ({str(e).splitlines()[0][:60]}) → {chain[link][0]}", "warn"))
                        if not ran_tool:  # 도구를 실행하기 전에 실패했으면 같은 요청을 새 LLM 으로 다시 보낸다
                            continue
                        print(screen.paint("  명령을 실행하던 중이었습니다. 같은 요청을 다시 입력해 주세요", "yellow"))
                    else:
                        print("  " + C.face_warn(f"LLM 호출 실패 ({type(e).__name__}: {e}). 다시 요청하거나 LLM 서버를 확인해 주세요"))
                    m = None
                    break
            if m is None:
                continue
            for r in tickets_in(messages[before:]):
                head, _, rest = ticket_text(r).partition("\n")
                print(C.face_warn(head, "warn") + ("\n" + rest if rest else ""))
            for line in basis_lines(messages[before:]):
                print(screen.paint("  " + line, "dim"))
            done = f"({m['total_ms'] / 1000:.1f}초, 도구 {len(m['calls'])}회)"
            print("  " + (C.face_ok("완료 " + done) if screen.color_on() else done))
            hint = next_hint(role, m["calls"], w.on())
            if role == "builder" and wants_order(text):
                print("  주문은 주문 창에서 요청한다: /order")
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        if w.on():
            print("  " + w.stop())
    return 0


def selfcheck():
    # 2순위 화면 (12/11): /chart 명령, /help 표 내용, 스파크라인
    assert slash_command("/chart ZN 일봉")[0] == "chart" and all(r[0].split()[0] in HELP for r in HELP_ROWS)
    assert C.closes([{"close_pric": "2"}, {"close_pric": "1"}]) == [1.0, 2.0] and C.T.ANSI_RE.sub("", C.spark([1, 2, 3])) == "▁▅█"
    # 하단 상태 줄 장 상태 (12/11): 금 16:30 은 다음 월요일, 월 08:00 은 오늘 개장
    assert market_line(datetime(2026, 12, 11, 10, 0)) == "국내장 열림 ~15:45"
    assert market_line(datetime(2026, 12, 11, 16, 30)) == "국내장 닫힘, 12/14(월) 09:00 개장"
    assert market_line(datetime(2026, 12, 14, 8, 0)) == "국내장 닫힘, 오늘 09:00 개장"
    assert slash_command("/help[") == ("help", "") and slash_command("/quote; KTB10")[0] == "quote"
    # 다음 질문 추천: 주문 동의는 추천하지 않는다 (12/10)
    assert next_hint("trade", []) and next_hint("builder", []) is None
    assert next_hint("trade", [{"args": ["preview", "buy", "KTB3", "1"]}]) is None
    assert next_hint("trade", [{"args": ["quote", "KTB10"]}]) == "KTB10 5단계 호가 보여줘"
    assert next_hint("trade", [{"args": ["bars", "ZN"]}]) == "ZN 호가 보여줘"
    assert next_hint("trade", [{"args": ["plan", "add"]}]) == "/watch on" and next_hint("trade", [{"args": ["plan", "add"]}], True) is None
    for t in ("전략종료", "아니 전략을 벗어나고 싶다고", "전략 창 나갈래", "주문 창으로 가자", "나가", "그만할래", "종료"):
        assert wants_leave(t), t
    for t in ("종가가 20일선으로 돌아가면 청산", "장 종료 때 청산하는 전략 만들어줘", "RSI 30 아래면 매수하고 50 넘으면 끝내",
              "볼린저 하단 아래면 매수, 중심선 위면 청산, 손절 30틱"):
        assert not wants_leave(t), t
    assert "AI 없이 즉시 조회" in FIRST_SCREEN and "/brief" in FIRST_SCREEN and slash_command("/brief") == ("brief", "")
    # 슬래시 명령 판정 (12/09 Mac 한글 입력)
    # LLM 전환 조건 (12/09)
    assert switchable(RuntimeError("LLM 서버 HTTP 429: quota")) and switchable(RuntimeError("LLM 서버에 연결하지 못함 (x): y"))
    assert switchable(TimeoutError()) and not switchable(RuntimeError(agent.CAP_MSG.format(cap=1024)))
    assert not switchable(RuntimeError(agent.CTX_MSG.format(pt=1)))
    for t in ("/help", "／help", "/ help", "∕help", "⁄ help", "/HELP"):
        assert slash_command(t) == ("help", ""), t
    assert slash_command("∕quote KTB10") == ("quote", "ktb10") and slash_command("/없는명령") == ("없는명령", "")
    for t in ("help", "HELP", " help "):  # / 가 빠져 들어온 입력
        assert slash_command(t) == ("help", ""), t
    assert slash_command("watch on") == ("watch", "on") and slash_command("quote KTB10") == ("quote", "ktb10")
    for t in ("1/2 계약 사줘", "도움말", "KTB3/KTB10 스프레드", "help me please", "status 알려줘", "KTB3 1계약 사줘"):
        assert slash_command(t) is None, t
    for t in ("나 이런 전략 만들고 싶어", "전략 하나 짜줘", "새 전략 만들래", "만들고 싶은 전략이 있어", "매매 규칙 만들어줘", "전략을 새로 만들자"):
        assert wants_strategy(t), t
    for t in ("검증된 전략 뭐 있어?", "ktb10_reversal 전략 신호 알려줘", "전략 백테스트 해줘", "KTB3 1계약 사줘", "내 전략 목록 보여줘"):
        assert not wants_strategy(t), t
    for t in ("KTB3 1계약 사줘", "10년물 팔아줘", "주문 넣어줘"):
        assert wants_order(t), t
    for t in ("어제 크게 오르면 오늘 매도하고 크게 내리면 매수", "손절은 50틱"):
        assert not wants_order(t), t
    # 12/06(일) 22:46 실제 미리보기 결과 (results/orders_20261206.jsonl)
    k3 = next(c for c, v in core.SYMBOLS.items() if v.get("product") == "KTB3")
    res = {"account": "모의", "ok": True, "problems": [], "ticket_id": "50d8d3bc", "expires_in_sec": 120,
           "legs": [{"symbol": k3, "side": "buy", "qty": 1, "type": "limit", "price": 103.46, "name": "한국 3년 국채선물",
                     "bid": 103.45, "ask": 103.46, "notional": 103460000.0, "currency": "KRW", "est_fee_krw": 3460}]}
    t = ticket_text(res, datetime(2026, 12, 6, 22, 46))
    assert "매수 1계약 지정가 103.46" in t and "103,460,000" in t and "정규장 시간" in t, t
    assert "정규장 시간" not in ticket_text(res, datetime(2026, 12, 7, 10, 0))  # 월요일 장중
    msgs = [{"role": "tool", "content": json.dumps(res)}, {"role": "tool", "content": '{"ok": true, "last": 1}'},
            {"role": "assistant", "content": "x"}]
    assert tickets_in(msgs) == [res]
    sun, mon = datetime(2026, 12, 6, 22, 46), datetime(2026, 12, 7, 10, 0)
    r = closed_reply("KTB3 1계약 사줘", sun)
    assert r and "12/07(월) 09:00" in r, r
    assert "12/07(월) 09:00" in closed_reply("ktb3 1계약 사줘", datetime(2026, 12, 7, 7, 0))  # 월요일 장 전
    assert "12/08(화)" in closed_reply("KTB10 2계약 팔아줘", datetime(2026, 12, 7, 16, 0))  # 월요일 장 마감 뒤
    for t in ("KTB3 1계약 사줘",):
        assert closed_reply(t, mon) is None
    for t in ("KTB3 103.40 이하면 1계약 사줘", "KTB3 시세 알려줘", "1계약 사줘", "KTB3 매도호가 얼마야"):
        assert closed_reply(t, sun) is None, t
    assert all(f"/{c}" in HELP for c in ("order", "strategy", "watch", "dashboard", "status", "exit"))
    # 12/06 사용자 평가 사례
    r = closed_reply("KTB10 1계약 매도 해줘", sun)
    assert "KTB10 1계약 매도" in r and "이상이면 팔아줘" in r and "KTB3" not in r, r
    for t in ("KTB10 1계약 매도 주문표만 미리 보여줘. 전송하지 마", "KTB10 1계약 매도 미리보기만"):
        assert closed_reply(t, sun) is None, t
    assert ticket_text(res, sun).startswith("[모의 주문 미리보기, 아직 전송 안 함]")

    class W:  # 감시: on, off 외의 입력은 상태만 보여 주고 아무것도 켜거나 끄지 않는다
        calls = []
        start = lambda self: self.calls.append("start") or "started"  # noqa: E731
        stop = lambda self: self.calls.append("stop") or "stopped"  # noqa: E731
        on = lambda self: False  # noqa: E731
    w = W()
    for a in ("", "상태", "status", "of", "켜", "onn"):
        assert "켜기 /watch on" in watch_command(w, a) and not w.calls, a
    assert watch_command(w, "of").startswith("'of' 는 모르는 입력")
    assert watch_command(w, "on") == "started" and watch_command(w, "off") == "stopped" and w.calls == ["start", "stop"]

    k10 = next(c for c, v in core.SYMBOLS.items() if v.get("product") == "KTB10")
    acct = {"market": "domestic", "currency": "KRW", "biz_dt": "20261204", "예탁자산총액": 100000000.0, "주문가능총액": 99000000.0,
            "basis": "x"}
    msgs = [{"role": "tool", "content": json.dumps(acct, ensure_ascii=False)},
            {"role": "tool", "content": json.dumps([{"symbol": k10, "last": 108.83, "bid": 108.82, "ask": 108.83}])}]
    b = basis_lines(msgs, sun)
    assert "12/04(금) 기준" in b[0] and "100,000,000원" in b[0] and "99,000,000원" in b[0] and "휴장일" in b[0], b
    hrs = core.SYMBOLS[k10]["hours"]
    assert "장 닫힘" in b[1] and hrs in b[1] and "직전 거래일 가격입니다" in b[1], b  # 일요일
    eve = basis_lines(msgs, mon.replace(hour=21))
    assert "오늘 마감 뒤라 오늘 마지막 가격입니다" in eve[-1], eve  # 평일 장 마감 뒤
    assert "오늘 마지막" not in basis_lines(msgs, mon.replace(hour=7))[-1]  # 평일 장 시작 전은 직전 거래일
    assert "오늘 마지막" not in b[1]  # 일요일
    assert len(basis_lines(msgs, mon)) == 1  # 장중에는 시세 기준 줄을 붙이지 않는다
    return "chat selfcheck 통과"
