# 도구 호출 지연 측정: LLM 없이 nhf CLI(명령마다 새 파이썬 프로세스)와 MCP 서버(stdio, 계속 떠 있음)의 비용을 잰다 (2026-12-10)
#   uv run python eval/latency_bench.py b --n 50     B: 조회 4종(시세, 호가, 잔고, 주문 미리보기) 각 50회. CLI, MCP, core(같은 프로세스) 번갈아
#   uv run python eval/latency_bench.py d --n 10     D: MCP 서버 기동 후 첫 호출과 이후 호출, CLI 첫 실행. 서버를 n번 새로 띄운다
#   uv run python eval/latency_bench.py c --n 5      C: 해외 모의 ZN 지정가 주문(체결되지 않을 가격) 전송부터 NH 접수 응답까지. CLI, MCP 각 n회 후 즉시 취소
#
# 비교하는 경로
#   cli   `python -m nhf <명령>` 을 하위 프로세스로 실행 (Claude Code 같은 외부 에이전트가 셸로 nhf 를 부르는 경우). 파이썬 기동과 import 포함
#   mcp   week08/src/nh_mcp.py 를 stdio 로 한 번 띄워 두고 call_tool (MCP 클라이언트가 쓰는 경우). JSON-RPC 왕복 포함
#   core  측정 프로세스 안에서 core 함수를 바로 호출 (nhf agent 대화창이 cli.run 을 부르는 경우와 같다). 순수 API 비용 기준선
#
# B, D 는 NHF_HOME 을 임시 폴더로 바꿔 돌린다. 미리보기 기록, 주문표가 week08/results 와 .nhf 에 쌓이지 않게 하기 위해서다
#   토큰 파일은 복사해 쓴다 (새 토큰을 받지 않는다). .env 는 NHF_ENV_FILE 로 지정한다
# C 는 실제 HOME(week08)을 쓴다. 모의 주문이 orders_YYYYMMDD.jsonl 에 그대로 남는다
#   CLI 의 submit 은 사람 승인(confirm.ask)을 거친다. 실험 정의가 "승인 이후 submit 부터 접수 응답까지"이므로
#   CLI 하위 프로세스 안에서 confirm.ask 를 승인으로 바꿔 실행한다 (이 측정 스크립트에서만. nhf 코드는 그대로)
#   주문은 매수 지정가 = 최우선 매수호가 - 16틱으로 넣어 체결되지 않게 하고, 접수 직후 core.cancel 로 취소한다
import argparse
import asyncio
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

W08 = Path(__file__).resolve().parents[1]
ROOT = W08.parent
PY = sys.executable
OUT = W08 / "results" / "latency_bench"
REASON = "지연 측정 (eval/latency_bench.py)"

# 조회 4종: (이름, CLI 인자, MCP 도구, MCP 인자). 미리보기는 둘 다 최우선 호가 지정가
OPS = [
    ("quote", ["quote", "KTB3"], "get_quote", {"symbols": ["KTB3"]}),
    ("book", ["book", "KTB3"], "get_orderbook", {"symbol": "KTB3"}),
    ("positions", ["positions", "domestic"], "get_positions", {"market": "domestic"}),
    ("preview", ["preview", "buy", "KTB3", "1", "--reason", REASON], "preview_order",
     {"legs": [{"symbol": "KTB3", "side": "buy", "qty": 1, "type": "limit"}], "reason": REASON}),
]


def scratch_home():
    """B, D 용 임시 HOME. 토큰만 복사"""
    home = Path(tempfile.mkdtemp(prefix="nhf_bench_"))
    (home / ".nhf").mkdir()
    for f in (W08 / ".nhf").glob("token_*.json"):
        shutil.copy(f, home / ".nhf" / f.name)
    return home


def child_env(home=None):
    env = {**os.environ, "PYTHONPATH": str(W08 / "src"), "PYTHONUTF8": "1", "NHF_ENV_FILE": str(ROOT / ".env")}
    if home:
        env["NHF_HOME"] = str(home)
    return env


def run_cli(args, env):
    t0 = time.perf_counter()
    p = subprocess.run([PY, "-X", "utf8", "-m", "nhf", *args], cwd=W08, env=env, capture_output=True, text=True,
                       encoding="utf-8")
    ms = (time.perf_counter() - t0) * 1000
    try:
        res = json.loads(p.stdout)
    except json.JSONDecodeError:
        res = {"ok": False, "error": (p.stdout + p.stderr)[-300:]}
    return ms, res


def ok_of(res):
    if isinstance(res, dict) and (res.get("ok") is False or res.get("error")):
        return False
    return True


def stats(xs):
    xs = sorted(xs)
    if not xs:
        return None
    q = lambda p: xs[min(len(xs) - 1, round(p * (len(xs) - 1)))]  # noqa: E731
    return {"n": len(xs), "p50": round(statistics.median(xs), 1), "p90": round(q(0.9), 1), "mean": round(statistics.mean(xs), 1),
            "min": round(xs[0], 1), "max": round(xs[-1], 1)}


class MCP:
    """stdio MCP 서버 하나. MCP 클라이언트(Claude Code 등)가 .mcp.json 으로 띄우는 것과 같은 명령"""

    def __init__(self, env):
        from mcp import ClientSession, StdioServerParameters
        self.params = StdioServerParameters(command=PY, args=["-X", "utf8", str(W08 / "src" / "nh_mcp.py")], env=env,
                                            cwd=str(W08))
        self.ClientSession = ClientSession

    async def __aenter__(self):
        from contextlib import AsyncExitStack
        from mcp.client.stdio import stdio_client
        self.stack = AsyncExitStack()
        t0 = time.perf_counter()
        r, w = await self.stack.enter_async_context(stdio_client(self.params))
        self.session = await self.stack.enter_async_context(self.ClientSession(r, w))
        await self.session.initialize()
        self.start_ms = (time.perf_counter() - t0) * 1000  # 프로세스 기동 + import + initialize 왕복
        return self

    async def __aexit__(self, *exc):
        await self.stack.aclose()

    async def call(self, tool, args):
        t0 = time.perf_counter()
        r = await self.session.call_tool(tool, args)
        ms = (time.perf_counter() - t0) * 1000
        sc = getattr(r, "structured_content", None) or getattr(r, "structuredContent", None)
        if sc is None:
            try:
                sc = json.loads(r.content[0].text)
            except Exception:
                sc = {"text": str(r.content)[:300]}
        if isinstance(sc, dict) and set(sc) == {"result"}:
            sc = sc["result"]
        is_err = bool(getattr(r, "is_error", None) or getattr(r, "isError", None))
        return ms, sc, is_err


def core_call(name):
    from nhf import core
    f = {"quote": lambda: [core.quote(core.spec("KTB3")[0])],
         "book": lambda: core.orderbook("KTB3"),
         "positions": lambda: {"market": "domestic", "positions": core.positions("domestic")},
         "preview": lambda: core.preview([{"symbol": "KTB3", "side": "buy", "qty": 1, "type": "limit"}], REASON)}[name]
    t0 = time.perf_counter()
    res = f()
    return (time.perf_counter() - t0) * 1000, res


# ---------- B ----------
async def bench_b(n, env):
    rows = []
    async with MCP(env) as m:
        for name, _, tool, targs in OPS:  # 준비 호출 1회씩 (첫 호출 비용은 D 에서 따로 잰다)
            await m.call(tool, targs)
            core_call(name)
        for i in range(n):
            for name, cargs, tool, targs in OPS:  # 같은 시점의 네트워크 상태에서 비교하려고 세 경로를 번갈아 부른다
                ms, res = run_cli(cargs, env)
                rows.append({"i": i, "op": name, "arm": "cli", "ms": round(ms, 1), "ok": ok_of(res)})
                ms, res, err = await m.call(tool, targs)
                rows.append({"i": i, "op": name, "arm": "mcp", "ms": round(ms, 1), "ok": ok_of(res) and not err})
                ms, res = core_call(name)
                rows.append({"i": i, "op": name, "arm": "core", "ms": round(ms, 1), "ok": ok_of(res)})
            print(f"B {i + 1}/{n}", flush=True)
    # 파이썬 기동 + import 만 (API 호출 없음): CLI 고정 비용의 크기
    imp = []
    for _ in range(min(n, 20)):
        t0 = time.perf_counter()
        subprocess.run([PY, "-X", "utf8", "-c", "import nhf.cli"], cwd=W08, env=env, check=True)
        imp.append((time.perf_counter() - t0) * 1000)
    summary = {}
    for name, *_ in OPS:
        summary[name] = {arm: stats([r["ms"] for r in rows if r["op"] == name and r["arm"] == arm and r["ok"]])
                         for arm in ("cli", "mcp", "core")}
        summary[name]["fail"] = {arm: sum(1 for r in rows if r["op"] == name and r["arm"] == arm and not r["ok"])
                                 for arm in ("cli", "mcp", "core")}
    summary["python_start_import_nhf_cli"] = stats(imp)
    return {"rows": rows, "summary": summary}


# ---------- D ----------
async def bench_d(n, env, home):
    rows = []
    for i in range(n):
        for f in (home / ".nhf").glob("http_*"):  # 혹시 있을 연결 상태 파일 (없음). 토큰 파일은 유지
            f.unlink()
        async with MCP(env) as m:
            calls = []
            for _ in range(5):
                ms, res, err = await m.call("get_quote", {"symbols": ["KTB3"]})
                calls.append(round(ms, 1))
            rows.append({"i": i, "arm": "mcp", "start_ms": round(m.start_ms, 1), "first_call_ms": calls[0],
                         "next_calls_ms": calls[1:]})
        cli = [round(run_cli(["quote", "KTB3"], env)[0], 1) for _ in range(3)]
        rows.append({"i": i, "arm": "cli", "calls_ms": cli})
        print(f"D {i + 1}/{n} mcp start {m.start_ms:.0f} first {calls[0]} next {calls[1:]} / cli {cli}", flush=True)
    mcp_rows = [r for r in rows if r["arm"] == "mcp"]
    cli_all = [x for r in rows if r["arm"] == "cli" for x in r["calls_ms"]]
    summary = {
        "mcp_start": stats([r["start_ms"] for r in mcp_rows]),
        "mcp_first_call": stats([r["first_call_ms"] for r in mcp_rows]),
        "mcp_next_calls": stats([x for r in mcp_rows for x in r["next_calls_ms"]]),
        "mcp_start_plus_first": stats([r["start_ms"] + r["first_call_ms"] for r in mcp_rows]),
        "cli_each_call": stats(cli_all),
    }
    return {"rows": rows, "summary": summary}


# ---------- C ----------
CLI_SUBMIT = r"""
import json, sys, time
from nhf import cli, confirm
confirm.ask = lambda args, **k: (True, "latency_bench")  # 실험 정의: 사람 승인 시간은 뺀다 (이 하위 프로세스에서만)
sys.stderr.write(json.dumps({"t_main": time.time()}) + "\n")
sys.exit(cli.main(["submit", sys.argv[1]]))
"""


def journal_after(path, offset):
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        f.seek(offset)
        return [json.loads(x) for x in f.read().splitlines() if x.strip()]


def ts(s):
    return datetime.fromisoformat(s).timestamp()


async def bench_c(n, symbol):
    from nhf import client as api, core
    env = child_env(None)
    jpath = core.RESULTS / f"orders_{datetime.now():%Y%m%d}.jsonl"
    code, v = core.spec(symbol)
    tick = v["tick"]
    before = core.positions(v["market"])
    rows = []

    def make_ticket():
        q = core.quote(code, full=False)
        px = round(q["bid"] - 16 * tick, 6)
        r = core.preview([{"symbol": code, "side": "buy", "qty": 1, "type": "limit", "price": px}], REASON)
        if not r.get("ok"):
            raise RuntimeError(f"미리보기 실패: {r.get('problems')}")
        return r["ticket_id"], px, q["bid"]

    def after_submit(arm, i, t0, wall_ms, res, px, bid, extra=None):
        ev = journal_after(jpath, off)
        send = next((e for e in ev if e["event"] == "주문 전송"), None)
        result = next((e for e in ev if e["event"] == "주문 결과"), None)
        r = (result or {}).get("result", {})
        ack = r.get("ack_ms")
        row = {"arm": arm, "i": i, "price": px, "bid_at_preview": bid, "status": r.get("status"), "ord_no": r.get("ord_no"),
               "wall_ms": round(wall_ms, 1), "ack_ms": ack,
               # 클라이언트가 submit 을 부른 시각 → core 가 주문을 보내기 시작한 시각 (프로세스 기동, 승인 대체, JSON-RPC, 주문표 확인)
               "to_send_ms": round((ts(send["t"]) - t0) * 1000, 1) if send else None,
               **(extra or {})}
        row["to_ack_ms"] = round(row["to_send_ms"] + ack, 1) if (ack is not None and row["to_send_ms"] is not None) else None
        if r.get("ord_no") and r.get("status") != "체결":
            row["cancel"] = core.cancel(code, "buy", 1, r["ord_no"])
        rows.append(row)
        print(f"C {arm} {i}: to_send {row['to_send_ms']} ack {ack} to_ack {row['to_ack_ms']} wall {row['wall_ms']:.0f} "
              f"status {row['status']}", flush=True)

    async with MCP(env) as m:
        await m.call("get_status", {})  # 준비 호출
        for i in range(n):
            for arm in ("cli", "mcp"):
                tid, px, bid = make_ticket()
                off = jpath.stat().st_size if jpath.exists() else 0
                if arm == "cli":
                    t0 = time.time()
                    p = subprocess.run([PY, "-X", "utf8", "-c", CLI_SUBMIT, tid], cwd=W08, env=env, capture_output=True,
                                       text=True, encoding="utf-8")
                    wall = (time.time() - t0) * 1000
                    try:
                        res = json.loads(p.stdout)
                    except json.JSONDecodeError:
                        res = {"error": (p.stdout + p.stderr)[-300:]}
                    t_main = next((json.loads(x)["t_main"] for x in p.stderr.splitlines() if x.startswith('{"t_main"')), None)
                    after_submit(arm, i, t0, wall, res, px, bid,
                                 {"proc_to_main_ms": round((t_main - t0) * 1000, 1) if t_main else None})
                else:
                    t0 = time.time()
                    ms, res, err = await m.call("submit_order", {"ticket_id": tid})
                    after_submit(arm, i, t0, ms, res, px, bid)
                await asyncio.sleep(1.0)
    time.sleep(2)
    after = core.positions(v["market"])
    hist = [api.mask(r) for r in core.client(v["market"]).order_history()]
    mine = {str(r["ord_no"]).lstrip("0") for r in rows if r.get("ord_no")}
    hist = [h for h in hist if str(h.get("occurs1_ord_no", "")).strip().lstrip("0") in mine]
    summary = {arm: {k: stats([r[k] for r in rows if r["arm"] == arm and r.get(k) is not None])
                     for k in ("to_send_ms", "ack_ms", "to_ack_ms", "wall_ms")} for arm in ("cli", "mcp")}
    summary["cli"]["proc_to_main_ms"] = stats([r["proc_to_main_ms"] for r in rows if r["arm"] == "cli" and r.get("proc_to_main_ms")])
    return {"symbol": code, "tick": tick, "positions_before": before, "positions_after": after,
            "filled": [r for r in rows if r.get("status") in ("체결", "부분 체결")], "rows": rows,
            "order_history": hist, "summary": summary}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["b", "c", "d"])
    ap.add_argument("--n", type=int, default=None)
    ap.add_argument("--symbol", default="ZN")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    meta = {"mode": a.mode, "started": datetime.now().isoformat(timespec="seconds"), "python": sys.version.split()[0],
            "platform": sys.platform}
    if a.mode in ("b", "d"):
        home = scratch_home()
        os.environ.update(NHF_HOME=str(home), NHF_ENV_FILE=str(ROOT / ".env"))
        sys.path.insert(0, str(W08 / "src"))
        env = child_env(home)
        res = asyncio.run(bench_b(a.n or 50, env) if a.mode == "b" else bench_d(a.n or 10, env, home))
        shutil.rmtree(home, ignore_errors=True)
    else:
        os.environ.setdefault("NHF_ENV_FILE", str(ROOT / ".env"))
        sys.path.insert(0, str(W08 / "src"))
        res = asyncio.run(bench_c(a.n or 5, a.symbol))
    meta["finished"] = datetime.now().isoformat(timespec="seconds")
    out = OUT / f"{a.mode}_{stamp}.json"
    out.write_text(json.dumps({**meta, **res}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(res["summary"], ensure_ascii=False, indent=1))
    print(out)


if __name__ == "__main__":
    main()
