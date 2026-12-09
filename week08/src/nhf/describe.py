# nhf describe: 명령 정의(argparse)를 JSON 으로. 에이전트가 도움말 글 대신 구조로 읽는다
#   nhf describe              모든 명령 요약 (이름, 설명, 사람 승인 필요 여부)
#   nhf describe preview      한 명령의 인자 (위치/옵션, 타입, 선택지, 필수, 기본값)
#   nhf describe --agents-md  AGENTS.md 본문 (규칙은 nhf agent 시스템 프롬프트와 같은 원문에서 가져온다)
# 손으로 적은 명령 목록이 없다: cli.build_parser 를 읽으므로 명령을 추가하면 describe, AGENTS.md 가 같이 바뀐다
import argparse

from . import cli

APPROVAL = {"submit", "plan approve", "cancel"}  # 실행하면 사람이 콘솔 또는 확인 창에서 y 를 눌러야 한다 (confirm.py)
HUMAN_ONLY = {"watch": "계속 도는 감시 프로그램. 사람이 별도 터미널에서 실행", "agent": "사람용 대화 프로그램",
              "symbols --refresh": "종목표 갱신. 사람이 실행"}
NOT_ARGS = {"help"}


def _subparsers(p):
    return next((a for a in p._actions if isinstance(a, argparse._SubParsersAction)), None)


def _arg(a):
    d = {"name": a.dest if not a.option_strings else a.option_strings[-1],
         "kind": "option" if a.option_strings else "positional"}
    if isinstance(a, (argparse._StoreTrueAction,)):
        d["type"] = "flag"
    elif a.type is not None:
        d["type"] = getattr(a.type, "__name__", str(a.type))
    else:
        d["type"] = "str"
    if a.choices:
        d["choices"] = list(a.choices)
    if a.option_strings and a.required:
        d["required"] = True
    if not a.option_strings:
        d["required"] = a.nargs not in ("?", "*")
        if a.nargs in ("+", "*"):
            d["many"] = True
    if a.default not in (None, False, argparse.SUPPRESS):
        d["default"] = a.default
    if a.metavar and a.option_strings:
        d["metavar"] = a.metavar
    if a.help:
        d["help"] = a.help
    return d


def _help_of(sub, name):
    return next((c.help for c in sub._choices_actions if c.dest == name), "")


def commands():
    """[{name, help, approval, human_only?, args}] 하위 명령까지 펼친다 (plan add 등)"""
    p = cli.build_parser()
    sub = _subparsers(p)
    out = []
    for name, sp in sub.choices.items():
        inner = _subparsers(sp)
        if inner:
            for n2, sp2 in inner.choices.items():
                out.append(_cmd(f"{name} {n2}", _help_of(inner, n2), sp2))
        else:
            out.append(_cmd(name, _help_of(sub, name), sp))
    return out


def _cmd(name, help_, p):
    d = {"name": name, "help": p.description or help_, "approval": name in APPROVAL,  # description 이 있으면 그쪽 (strategy: cli.py 주석)
         "args": [_arg(a) for a in p._actions if a.dest not in NOT_ARGS and not isinstance(a, argparse._SubParsersAction)],
         "usage": p.format_usage().strip().removeprefix("usage: ")}
    if name in HUMAN_ONLY:
        d["human_only"] = HUMAN_ONLY[name]
    return d


def describe(name=None):
    cmds = commands()
    if name:
        hit = [c for c in cmds if c["name"] == name or c["name"].startswith(name + " ")]
        if not hit:
            raise ValueError(f"명령 {name!r} 없음. 있는 것: {', '.join(c['name'] for c in cmds)}")
        return hit[0] if len(hit) == 1 else hit
    return {"program": "nhf", "output": "JSON 한 줄. 실패하면 {\"ok\": false, \"error\": ...} 와 종료 코드 1",
            "rules": rules(), "symbols": "상품 별칭(KTB3, KOSPI200, ZN 등)은 근월물 코드로 바뀐다. 목록은 nhf symbols",
            "commands": [{k: c[k] for k in ("name", "help", "approval") } | ({"human_only": c["human_only"]} if "human_only" in c else {})
                         for c in cmds],
            "detail": "nhf describe <명령> 으로 인자"}


def rules():
    """nhf agent 시스템 프롬프트(SYSTEM_KO)의 규칙 문단. 도구 호출 형식 줄은 셸에서 쓰는 에이전트에 맞지 않아 뺀다"""
    from . import agent
    body = agent.SYSTEM_KO.split("규칙\n", 1)[1].split("nhf 도움말", 1)[0]
    out, cur = [], None
    for line in body.splitlines():
        if line.startswith("- "):
            cur = line[2:].strip()
            out.append(cur)
        elif line.startswith("  ") and out:
            out[-1] += " " + line.strip()
    return [r for r in out if not r.startswith("도구 인자 command")]


def agents_md():
    d = describe()
    lines = ["# AGENTS.md: nhf (NH선물 모의 거래 CLI)", "",
             "이 파일은 `nhf describe --agents-md` 로 생성한다. 직접 수정하지 않는다 (명령은 `src/nhf/cli.py`, 규칙은 `src/nhf/agent.py` SYSTEM_KO).", "",
             "AI 에이전트(Claude Code, Codex, Gemini CLI 등)가 셸에서 `nhf` 명령으로 NH선물 **모의 계좌**의 시세를 조회하고 주문을 준비할 때 읽는 안내다.",
             "모든 명령은 JSON 한 줄을 출력한다. 명령별 인자는 `nhf describe <명령>` 으로 확인한다.", "",
             "## 규칙", ""]
    lines += [f"- {r}" for r in d["rules"]]
    lines += ["- 셸에서 실행할 때 `submit`, `plan approve`, `cancel` 은 프로그램이 확인 창(또는 콘솔)으로 사람에게 직접 묻는다. 에이전트가 대신 승인할 수 없다.",
              "- `nhf watch`, `nhf agent`, `nhf symbols --refresh`(종목표 갱신)는 사람이 실행한다.",
              "", "## 명령", "", "| 명령 | 설명 | 사람 승인 |", "| --- | --- | --- |"]
    for c in d["commands"]:
        note = "필요" if c["approval"] else ("사람만 실행: " + c["human_only"] if c.get("human_only") else "")
        lines.append(f"| `nhf {c['name']}` | {c['help']} | {note} |")
    from .strategies import user
    lines += ["", "## 사용자 전략 (규칙 JSON)", "",
              "`nhf strategy check|save|backtest|signal` 로 사용자가 만든 일봉 규칙을 검사, 저장, 백테스트한다. "
              "계산은 nhf 엔진이 하고 에이전트는 규칙(데이터)만 작성한다. 이때 지킬 규칙:", ""]
    lines += [f"- {r}" for r in user.AGENT_RULES]
    lines += ["", "## 예시", "", "```", cli.EPILOG.split("규칙:", 1)[0].removeprefix("예시:\n").rstrip(), "```", "",
              "## 설치와 설정", "",
              "```",
              'uv tool install "git+https://github.com/sejeans/nh-futures-team4#subdirectory=week08"',
              "nhf status        # .env 위치와 모의 서버 연결 확인",
              "```", "",
              "- 키는 `~/.nhf/.env` 에 둔다 (`.env.example` 참고). 저장소에서 실행하면 저장소 폴더의 `.env`.",
              "- 한도를 변경하려면 `~/.nhf/limits.json` 을 만든다 (없으면 패키지 기본값을 쓴다).", ""]
    return "\n".join(lines)


def selfcheck():
    d = describe()
    names = {c["name"] for c in d["commands"]}
    assert {"preview", "submit", "plan add", "plan approve", "strategy", "describe"} <= names, names
    assert describe("submit")["approval"] and not describe("preview")["approval"]
    pv = {a["name"]: a for a in describe("preview")["args"]}
    assert pv["side"]["choices"] == ["buy", "sell"] and pv["--reason"]["required"] and pv["--limit"]["type"] == "float"
    assert any("모의 계좌" in r for r in d["rules"]) and not any(r.startswith("도구 인자") for r in d["rules"])
    from . import client as api
    md = api.HOME / "AGENTS.md"
    if api.SOURCE and md.exists():  # 저장소의 AGENTS.md 가 코드와 어긋나면 알린다
        assert md.read_text(encoding="utf-8").rstrip() == agents_md().rstrip(), "AGENTS.md 가 코드와 다르다: nhf describe --agents-md > AGENTS.md"
    return "describe selfcheck 통과"
