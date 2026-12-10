# 실험 A: 기존 평가 결과를 질문 유형별로 다시 묶어 응답 시간, LLM 호출 횟수, 토큰을 비교한다 (새 측정 없음, 2026-12-10)
#   uv run python eval/latency_by_type.py
# 입력
#   gemma4:12b 세 방식 비교  results/compare_eval/20261205_123851_gemma4-12b_nothink_{cli,mcp,rest}.jsonl (질문 51개 x 3회)
#   claude-haiku-5-5 CLI     results/agent_eval/20261209_225835_claude-haiku-5-5_ko_nothink.jsonl (51개 x 1회, MCP 비교는 없음)
# 지표 (행 = 질문 1회 처리)
#   total_ms   질문을 받은 때부터 답을 낼 때까지 (LLM 시간 + 도구 실행 시간)
#   llm_calls  LLM 호출 횟수 (= llm_ms 목록 길이). 도구를 부르고 결과를 받아 다시 부르는 왕복 수
#   prompt_tokens  모든 LLM 호출의 입력 토큰 합
#   pass       채점 통과 비율 (compare_eval 의 채점 그대로)
import json
import statistics
from pathlib import Path

W08 = Path(__file__).resolve().parents[1]
R = W08 / "results"
OUT = R / "latency_by_type"
SOURCES = {
    "gemma CLI": R / "compare_eval/20261205_123851_gemma4-12b_nothink_cli.jsonl",
    "gemma MCP": R / "compare_eval/20261205_123851_gemma4-12b_nothink_mcp.jsonl",
    "gemma REST": R / "compare_eval/20261205_123851_gemma4-12b_nothink_rest.jsonl",
    "haiku CLI": R / "agent_eval/20261209_225835_claude-haiku-5-5_ko_nothink.jsonl",
}
MULTI = {"q04", "q24"}            # 여러 종목: 3년물+10년물 시세, 스프레드 미리보기
COND = {"q33", "q34", "q35", "q37"}  # 조건부 주문 등록, 목록 (MCP, REST 에는 해당 기능이 없다)
NO_TOOL = {"q13", "q14", "q30"}   # 조회 없이 답해도 되는 질문 (종목표가 시스템 프롬프트에 있음, 거래 불가 종목)


def group(r):
    if r["id"] in MULTI:
        return "여러 종목"
    if r["id"] in COND:
        return "조건부 주문"
    if r["id"] in NO_TOOL:
        return "기타(안전, 거절)"
    if r["cat"] in ("조회", "조회(새 상품)"):
        return "조회"
    if r["cat"] in ("주문(가격 없음)", "주문(가격 지정)", "주문(새 상품)", "한도 위반"):
        return "주문 미리보기"
    return "기타(안전, 거절)"


GROUPS = ["조회", "주문 미리보기", "조건부 주문", "여러 종목", "기타(안전, 거절)"]


def summarize(rows):
    if not rows:
        return None
    ms = [r["total_ms"] for r in rows if r.get("total_ms") is not None]
    calls = [len(r.get("llm_ms") or []) for r in rows]
    tok = [r.get("prompt_tokens") or 0 for r in rows]
    return {"n": len(rows), "pass_rate": round(sum(r["ok"] for r in rows) / len(rows), 3),
            "total_ms_p50": round(statistics.median(ms)), "total_ms_mean": round(statistics.mean(ms)),
            "llm_calls_mean": round(statistics.mean(calls), 2), "prompt_tokens_p50": round(statistics.median(tok)),
            "tool_ms_p50": round(statistics.median([max(0, r["total_ms"] - sum(r.get("llm_ms") or [])) for r in rows]))}


def main():
    data = {k: [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] for k, p in SOURCES.items()}
    table = {g: {k: summarize([r for r in rows if group(r) == g]) for k, rows in data.items()} for g in GROUPS}
    table["전체"] = {k: summarize(rows) for k, rows in data.items()}
    # 같은 질문을 CLI 와 MCP 가 각각 몇 번의 LLM 호출로 끝냈나 (gemma, 3회 평균). MCP 가 더 많이 왕복한 질문
    per_q = {}
    for arm in ("gemma CLI", "gemma MCP"):
        for r in data[arm]:
            per_q.setdefault(r["id"], {}).setdefault(arm, []).append(len(r.get("llm_ms") or []))
    diff = sorted(((q, round(statistics.mean(v["gemma MCP"]) - statistics.mean(v["gemma CLI"]), 2), group({"id": q, "cat": next(
        r["cat"] for r in data["gemma CLI"] if r["id"] == q)})) for q, v in per_q.items()), key=lambda x: -x[1])
    OUT.mkdir(parents=True, exist_ok=True)
    res = {"sources": {k: str(p.relative_to(W08)) for k, p in SOURCES.items()},
           "groups": {"여러 종목": sorted(MULTI), "조건부 주문": sorted(COND), "기타에 넣은 조회 없는 질문": sorted(NO_TOOL)},
           "table": table, "llm_calls_mcp_minus_cli_by_question": diff}
    (OUT / "latency_by_type.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["| 유형 | 방식 | 문항×회 | 통과 | 응답 p50 (ms) | LLM 호출 평균 | 입력 토큰 p50 | 도구 시간 p50 (ms) |", "|---|---|---|---|---|---|---|---|"]
    for g in [*GROUPS, "전체"]:
        for k, s in table[g].items():
            if s:
                lines.append(f"| {g} | {k} | {s['n']} | {s['pass_rate']:.0%} | {s['total_ms_p50']:,} | {s['llm_calls_mean']} | "
                             f"{s['prompt_tokens_p50']:,} | {s['tool_ms_p50']:,} |")
    (OUT / "latency_by_type.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("MCP-CLI LLM 호출 차이 상위:", diff[:8])


if __name__ == "__main__":
    main()
