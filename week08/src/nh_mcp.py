# NH선물 REST API MCP 서버: LLM(Claude 등)이 시세, 계좌 조회와 모의 주문을 도구로 호출한다
#   실행: .venv/Scripts/python.exe final/src/nh_mcp.py   (stdio. 보통은 .mcp.json 을 통해 MCP 클라이언트가 띄운다)
#   점검: .venv/Scripts/python.exe final/src/nh_mcp.py --selfcheck   (API 호출 없이 한도 검사 로직만 시험)
# 2026-11-21 부터 기능은 nhf.core 에 있고 이 파일은 MCP 도구로 연결만 한다. nhf CLI 와 같은 한도, 주문표, 기록을 쓴다
# 주문 안전장치 설명은 nhf/core.py 머리 주석 참고
# MCP 규격, SDK: https://modelcontextprotocol.io , https://github.com/modelcontextprotocol/python-sdk (MCPServer 예제 참고)
# stdio 서버는 stdout 이 프로토콜 통로다. 이 파일과 nhf 는 print 를 쓰지 않는다
import sys

from nhf import core

if "--selfcheck" in sys.argv:
    sys.stderr.write(core.selfcheck() + "\n")
    sys.exit(0)

from mcp.server.mcpserver import MCPServer  # noqa: E402  (mcp 2.x. 1.x 에서는 mcp.server.fastmcp.FastMCP)

mcp = MCPServer("nh-futures")


# ---------- 조회 도구 ----------
@mcp.tool()
def get_status() -> dict:
    """서버 상태: 접속 환경(모의/실전), 주문 한도, 정지 스위치, 오늘 보낸 주문 건수. 주문 전에 먼저 확인한다."""
    return core.status()


@mcp.tool()
def list_symbols() -> list[dict]:
    """주문, 조회할 수 있는 종목 목록(종목코드, 별칭, 국내/해외, 호가 단위, 가격 1.0 의 금액, 통화).
    다른 도구의 symbol 인자에는 종목코드와 별칭(KTB3, KTB10, ZN, ZF 등)을 모두 쓸 수 있다."""
    return core.symbols()


@mcp.tool()
def get_quote(symbols: list[str]) -> list[dict]:
    """현재가, 최우선 매수/매도 호가, 시고저, 전일 정산가, 거래량. 여러 종목을 한 번에 조회한다.
    국내 국채선물은 가격 0.01 = 10,000원, 미국 국채선물 가격은 소수(1/64, 1/128 단위)로 온다."""
    return [core.quote(core.spec(s)[0]) for s in symbols]


@mcp.tool()
def get_orderbook(symbol: str) -> dict:
    """5단계 호가(가격, 잔량). 체결 가능 수량과 스프레드를 확인할 때 쓴다."""
    return core.orderbook(symbol)


@mcp.tool()
def get_bars(symbol: str, interval: str = "5m", count: int = 40) -> list[dict]:
    """최근 봉(시가, 고가, 저가, 종가, 거래량). interval 은 '1m','5m','15m','30m','60m' 또는 '1d'. count 는 최대 300.
    해외 분봉 시각은 한국 시간으로 보인다 [추정]. 응답 필드는 API 원본에서 occurs1_ 접두어만 뗀 것이다."""
    return core.bars(symbol, interval, count)


@mcp.tool()
def get_account(market: str) -> dict:
    """예수금 요약. market 은 'domestic'(원화) 또는 'overseas'(USD). 예탁총액, 주문가능금액, 수수료, 평가손익 등."""
    return core.account(market)


@mcp.tool()
def get_positions(market: str) -> dict:
    """보유 포지션. market 은 'domestic' 또는 'overseas'. 종목별 순수량(+매수/-매도), 평균가, 평가손익."""
    return {"market": market, "positions": core.positions(market)}


@mcp.tool()
def get_orders(market: str) -> list[dict]:
    """오늘 주문내역(체결, 미체결, 거부 포함). market 은 'domestic' 또는 'overseas'. 계좌번호 등은 가려서 돌려준다."""
    return core.orders(market)


# ---------- 주문 도구 ----------
@mcp.tool()
def preview_order(legs: list[dict], reason: str) -> dict:
    """주문 미리보기(1단계). 실제 주문은 보내지 않는다. 한도를 검사하고 통과하면 ticket_id 를 돌려준다.
    legs 의 각 항목: {"symbol": 종목코드 또는 별칭, "side": "buy"|"sell", "qty": 정수, "type": "market"|"limit",
    "price": 지정가(type 이 limit 인데 생략하면 최우선 호가)}. 스프레드 주문은 legs 에 두 종목을 넣는다.
    reason 에는 사용자가 요청한 내용과 주문 근거를 한국어로 적는다. 기록 파일에 남는다.
    결과를 사용자에게 보여 주고 동의를 받은 뒤에만 submit_order 를 호출한다."""
    return core.preview(legs, reason)


@mcp.tool()
def submit_order(ticket_id: str) -> dict:
    """주문 전송(2단계). preview_order 가 준 ticket_id 로만 보낼 수 있고, 사용자가 미리보기 내용에 동의한 뒤에만 호출한다.
    시장가는 미리보기 뒤 가격이 불리하게 움직였으면 보내지 않는다. legs 를 순서대로 보내고 체결을 확인한다.
    한 건이라도 체결되지 않으면 남은 legs 는 보내지 않고 멈춘다(이미 체결된 leg 는 되돌리지 않는다. 사용자에게 묻는다)."""
    return core.submit(ticket_id)


@mcp.tool()
def preview_close(symbol: str, reason: str) -> dict:
    """보유 포지션 전량을 시장가로 청산하는 주문 미리보기. 포지션이 한도보다 크면 주문당 한도만큼만 줄인다.
    돌려준 ticket_id 를 사용자 동의 후 submit_order 에 넘긴다."""
    return core.preview_close(symbol, reason)


@mcp.tool()
def cancel_order(symbol: str, side: str, qty: int, order_no: str) -> dict:
    """미체결 주문 취소. side 는 원주문의 buy|sell, qty 는 취소할 수량(미체결 잔량 이하), order_no 는 원주문번호.
    get_orders 로 미체결 잔량을 확인한 뒤 호출한다."""
    return core.cancel(symbol, side, qty, order_no)


@mcp.tool()
def halt_trading(reason: str) -> dict:
    """정지 스위치를 켠다. 이후 preview_order, submit_order 가 전부 거부된다(조회와 취소는 가능).
    이상 징후(연속 거부, 예상과 다른 잔고, 사용자의 중단 요청)가 있으면 호출한다.
    해제는 사람이 final/results/HALT 파일을 지워야 한다. 도구로는 해제할 수 없다."""
    return core.halt(reason)


if __name__ == "__main__":
    mcp.run()
