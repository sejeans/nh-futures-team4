# nhf: NH선물 REST API 명령행 도구. 사람과 LLM 에이전트가 같은 명령을 쓴다. 결과는 JSON 한 줄, 실패하면 종료 코드 1
import argparse
import json
import os
import sys

from . import core, plans, watch

EPILOG = """\
예시:
  nhf quote KTB3 KTB10                     시세 (여러 종목)
  nhf positions domestic                   국내 잔고
  nhf preview buy KTB3 1 --reason "..."    1계약 매수 미리보기. 가격을 안 주면 최우선 호가 지정가
  nhf preview sell KTB3 2 --limit 104.55 --reason "..."
  nhf preview buy KTB3 1 --market --reason "..."
  nhf preview --legs '[{"symbol":"KTB3","side":"buy","qty":3,"type":"market"},
                       {"symbol":"KTB10","side":"sell","qty":1,"type":"market"}]' --reason "스프레드"
  nhf submit <ticket_id>                   사용자가 미리보기에 동의한 뒤에만. 주문표는 120초, 1회용
  nhf plan add buy KTB3 1 --when "ask<=103.70" --expires 15:30 --reason "..."
                                           조건부 주문 등록. 가격을 안 주면 조건 가격이 지정가(최대 가격)
  nhf plan approve <plan_id>               사용자가 계획에 동의한 뒤에만. 이후 watch 가 조건 충족 시 즉시 전송
  nhf plan list                            대기, 감시 중 계획과 watch 실행 여부
  nhf watch                                감시 프로그램 (터미널에 띄워 둔다)
규칙: 주문은 preview → 사용자 동의 → submit, 조건부는 plan add → 사용자 동의 → plan approve 순서.
      submit, plan approve, cancel 은 실행하면 프로그램이 사람에게 직접 묻는다(콘솔 또는 확인 창). 거절되면 다시 시도하지 않는다.
      한도 위반은 problems 에 사유가 온다.
종목: KTB3(3년 국채), KTB10(10년 국채), KQ150(코스닥150), ZN(미국 10년 국채), ZF(미국 5년 국채). ZN, ZF 는 해외. market: domestic | overseas"""


def _leg_args(p):
    p.add_argument("side", nargs="?", choices=["buy", "sell"])
    p.add_argument("symbol", nargs="?")
    p.add_argument("qty", nargs="?", type=int)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--limit", type=float, metavar="PRICE", help="지정가 (기본: 최우선 호가 지정가)")
    g.add_argument("--market", action="store_true", help="시장가")
    p.add_argument("--legs", help="여러 종목 주문 JSON 배열 (스프레드)")
    p.add_argument("--reason", required=True, help="주문 근거. 기록 파일에 남는다")


def build_parser():
    ap = argparse.ArgumentParser(prog="nhf", description="NH선물 모의 거래 도구. 결과는 JSON.", epilog=EPILOG,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pretty", action="store_true", help="JSON 들여쓰기")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="명령")
    sub.add_parser("status", help="환경, 한도, 정지 여부, 오늘 주문 건수")
    sub.add_parser("symbols", help="종목 목록 (코드, 별칭, 호가 단위, 1틱 금액)")
    p = sub.add_parser("quote", help="현재가, 최우선 호가")
    p.add_argument("symbols", nargs="+")
    p = sub.add_parser("book", help="5단계 호가")
    p.add_argument("symbol")
    p = sub.add_parser("bars", help="최근 봉")
    p.add_argument("symbol")
    p.add_argument("--interval", default="5m", help="1m 5m 15m 30m 60m 1d")
    p.add_argument("--count", type=int, default=40)
    for name, h in (("account", "예수금"), ("positions", "잔고"), ("orders", "오늘 주문내역")):
        p = sub.add_parser(name, help=h)
        p.add_argument("market", choices=["domestic", "overseas"])
    _leg_args(sub.add_parser("preview", help="주문 미리보기, 한도 검사, 주문표 발급 (주문 안 보냄)"))
    p = sub.add_parser("close", help="보유 포지션 청산 미리보기 (시장가)")
    p.add_argument("symbol")
    p.add_argument("--reason", required=True)
    p = sub.add_parser("submit", help="주문표로 주문 전송. 사용자 동의 후에만")
    p.add_argument("ticket_id")
    p = sub.add_parser("cancel", help="미체결 주문 취소")
    p.add_argument("symbol")
    p.add_argument("side", choices=["buy", "sell"], help="원주문 방향")
    p.add_argument("qty", type=int)
    p.add_argument("order_no")
    p = sub.add_parser("halt", help="정지 스위치 켜기 (해제는 사람이 HALT 파일 삭제)")
    p.add_argument("reason")
    p = sub.add_parser("plan", help="조건부 주문 (add, approve, list, cancel)")
    ps = p.add_subparsers(dest="plan_cmd", required=True, metavar="동작")
    pa = ps.add_parser("add", help="계획 등록 (승인 대기)")
    pa.add_argument("side", choices=["buy", "sell"])
    pa.add_argument("symbol")
    pa.add_argument("qty", type=int)
    pa.add_argument("--when", required=True, help="조건. 'ask<=103.70', 'last>=109.60' (last|bid|ask, <=|>=)")
    pa.add_argument("--expires", required=True, help="만료 시각. '15:30' (오늘), '내일 15:00', '월 15:00' (가장 가까운 월요일), '2026-11-23 15:30'. 요일, 날짜는 프로그램이 계산한다")
    g = pa.add_mutually_exclusive_group()
    g.add_argument("--limit", type=float, metavar="PRICE", help="지정가 (기본: 조건 가격)")
    g.add_argument("--market", action="store_true", help="시장가 (가격 상한 없음)")
    pa.add_argument("--reason", required=True)
    for name, h in (("approve", "계획 승인. 사용자 동의 후에만"), ("cancel", "계획 취소")):
        ps.add_parser(name, help=h).add_argument("plan_id")
    ps.add_parser("list", help="계획 목록").add_argument("--all", action="store_true", help="끝난 계획 포함")
    p = sub.add_parser("watch", help="조건부 주문 감시 프로그램. 이벤트를 JSON 한 줄씩 출력")
    p.add_argument("--interval", type=float, default=0.2, help="시세 조회 간격 초 (기본 0.2)")
    p.add_argument("--once", action="store_true", help="한 번만 검사하고 끝냄")
    p.add_argument("--dry-run", action="store_true", help="전송 직전까지만 실행 (장 시간 검사는 결과에만 표시)")
    p.add_argument("--no-notify", action="store_true", help="Windows 알림 끄기 (기본: 전송, 거부, 확인 필요 시 알림)")
    p = sub.add_parser("agent", help="LLM 에이전트 (사람용. Ollama, Claude, Gemini, OpenAI 등 OpenAI 호환 서버)")
    p.add_argument("--llm", help="'제공자:모델' (예: ollama:gemma4:12b, claude:claude-sonnet-5-5, gemini:gemini-2.5-flash). 생략하면 .env 의 NHF_LLM")
    p.add_argument("--base-url", help="목록에 없는 OpenAI 호환 서버 주소 (--model 과 함께). localhost 대신 127.0.0.1 (Windows 에서 localhost 는 IPv6 를 먼저 시도해 접속마다 약 2초 지연)")
    p.add_argument("--model", help="--base-url 과 함께 쓴다. --base-url 없이 주면 Ollama 로 간주")
    p.add_argument("--api-key", default="local")
    p.add_argument("--temperature", type=float, default=0.2)
    p.add_argument("--prompt", help="요청 하나만 처리하고 지표를 출력 (측정용, 승인 필요한 명령은 자동 거절)")
    p.add_argument("--no-think", action="store_true", help="생각(reasoning) 단계 끄기. 빠르지만 판단이 단순해진다")
    p.add_argument("--lang", choices=["en", "ko"], default="ko", help="시스템 프롬프트 언어 (답변은 항상 한국어). qwen3:14b 시험에서 ko 가 정확했다 (2026-11-21)")
    sub.add_parser("selfcheck", help="API 호출 없이 내부 검사")
    return ap


def _legs(a):
    if a.legs:
        legs = json.loads(a.legs)
        if not isinstance(legs, list):
            raise ValueError("--legs 는 JSON 배열")
        return legs
    if not (a.side and a.symbol and a.qty):
        raise ValueError("preview 는 'side symbol qty' 또는 --legs 가 필요")
    t = "market" if a.market else "limit"
    return [{"symbol": a.symbol, "side": a.side, "qty": a.qty, "type": t, "price": a.limit}]


def run(a):
    c = a.cmd
    if c == "status":
        return core.status()
    if c == "symbols":
        return core.symbols()
    if c == "quote":
        return [core.quote(core.spec(s)[0]) for s in a.symbols]
    if c == "book":
        return core.orderbook(a.symbol)
    if c == "bars":
        return core.bars(a.symbol, a.interval, a.count)
    if c == "account":
        return core.account(a.market)
    if c == "positions":
        return {"market": a.market, "positions": core.positions(a.market)}
    if c == "orders":
        return core.orders(a.market)
    if c == "preview":
        return core.preview(_legs(a), a.reason)
    if c == "close":
        return core.preview_close(a.symbol, a.reason)
    if c == "submit":
        return core.submit(a.ticket_id)
    if c == "cancel":
        return core.cancel(a.symbol, a.side, a.qty, a.order_no)
    if c == "halt":
        return core.halt(a.reason)
    if c == "plan":
        pc = a.plan_cmd
        if pc == "add":
            return plans.add(a.side, a.symbol, a.qty, a.when, a.expires, a.reason, a.limit, a.market)
        if pc == "approve":
            return plans.approve(a.plan_id)
        if pc == "cancel":
            return plans.cancel(a.plan_id)
        return plans.listing(a.all)
    if c == "selfcheck":
        from . import agent
        from . import confirm, intent, notify
        return {"ok": True, "result": [core.selfcheck(), plans.selfcheck(), watch.selfcheck(), agent.selfcheck(), notify.selfcheck(), intent.selfcheck(), confirm.selfcheck()]}
    raise ValueError(c)


def _order_args(a):
    """사람 승인이 필요한 명령이면 승인 화면용 인자 목록, 아니면 None"""
    if a.cmd == "submit":
        return ["submit", a.ticket_id]
    if a.cmd == "cancel":
        return ["cancel", a.symbol, a.side, str(a.qty), a.order_no]
    if a.cmd == "plan" and a.plan_cmd == "approve":
        return ["plan", "approve", a.plan_id]
    return None


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    a = build_parser().parse_args(argv)
    if a.cmd == "watch":  # 계속 도는 명령. 결과 한 개 대신 이벤트를 줄마다 출력한다
        return watch.main(a.interval, a.once, a.dry_run, not a.no_notify)
    if a.cmd == "agent":  # 대화형. cli 를 import 하는 모듈이라 여기서 불러온다
        from . import agent
        if a.model:  # 직접 지정: --base-url --model (기존 방식)
            base_url, model, key = a.base_url or agent.PROVIDERS["ollama"][0], a.model, a.api_key
        else:
            env = agent.env_file_values()
            spec = a.llm or os.environ.get("NHF_LLM") or env.get("NHF_LLM")
            if not spec:
                print(json.dumps({"ok": False, "error": "--llm 제공자:모델 또는 .env 의 NHF_LLM 이 필요하다"}, ensure_ascii=False))
                return 2
            try:
                base_url, model, key = agent.resolve_llm(spec, env)
            except ValueError as e:
                print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
                return 2
        return agent.main(base_url, model, key, a.temperature, a.prompt, a.no_think, a.lang)
    order_args = _order_args(a)
    if order_args:  # 단독 실행 승인 (confirm.py). nhf agent 는 run 을 직접 불러 이 단계를 거치지 않는다
        from . import confirm
        ok, how = confirm.ask(order_args)
        if not ok:
            print(json.dumps({"ok": False, "error": "사람이 승인하지 않았다", "asked": how}, ensure_ascii=False))
            return 1
    try:
        res = run(a)
        if order_args and isinstance(res, dict):
            res["approved"] = how  # 어디서 승인받았는지 결과에 남긴다
        code = 1 if isinstance(res, dict) and res.get("ok") is False else 0
    except Exception as e:  # 에이전트가 읽을 수 있게 오류도 JSON 으로
        res, code = {"ok": False, "error": f"{type(e).__name__}: {e}"}, 1
    print(json.dumps(res, ensure_ascii=False, indent=1 if a.pretty else None, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
