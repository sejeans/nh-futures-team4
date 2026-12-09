# nhf 대시보드: 조회 전용 로컬 서버 (2026-12-06). mockup/dashboard.html 의 손으로 적은 값을 실제 조회로 바꿨다
#   uv run nhf-dashboard                 서버를 창 없이 뒤에 띄우고 브라우저를 연 뒤 바로 끝난다. 이미 떠 있으면 브라우저만 연다
#   uv run nhf-dashboard --foreground    터미널에서 실행 (오류 확인용, 종료 Ctrl+C)
# 띄워 둘 필요 없음: 화면이 30초마다 /api/ping 을 보내고, 요청이 IDLE_EXIT 초 동안 없으면(탭을 닫으면) 서버가 스스로 끝난다
# 화면은 /api/state 를 불러 그린다. 새로고침 버튼은 ?force=1 로 캐시까지 비우고, 자동 갱신(60초)은 캐시를 쓴다
# 안전: 127.0.0.1 에만 열고 GET 만 받는다. 주문, 승인, 취소 경로가 없다 (주문은 터미널의 nhf 와 확인 창으로만)
# nhf 하위 명령으로 넣지 않은 이유: nhf agent 가 nhf 도움말 전체를 프롬프트로 받는다. 명령이 늘면 프롬프트가 바뀐다
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

from . import core, plans

PAGE = Path(__file__).with_name("dashboard.html")
CACHE = core.RESULTS / "dashboard"  # 지난 날짜 1분봉 (API 는 최근 봉만 준다)
LOCK = threading.Lock()  # API 클라이언트(토큰 갱신)를 여러 요청이 같이 쓰지 않게
IDLE_EXIT = 600  # 마지막 요청 뒤 이 시간(초)이 지나면 서버 종료
# 180초였을 때 탭을 뒤에 둔 사이 서버가 꺼졌다 (12/09 사용자 평가). 백그라운드 탭은 브라우저가 타이머를 분 단위로 늦춘다.
# 너무 길면 코드를 고친 뒤에도 옛 서버가 응답하는 시간이 길어지므로 10분으로 둔다
LAST_HIT = [time.time()]
SLOW_TTL = 600  # 신호, 전략 상세: 하루 한 번 바뀌거나 묶어 둔 데이터라 10분 캐시
_slow = {}


def _cached(key, fn, force=False):
    hit = _slow.get(key)
    if hit and not force and time.time() - hit[0] < SLOW_TTL:
        return hit[1]
    v = fn()
    _slow[key] = (time.time(), v)
    return v


def _safe(fn):
    try:
        return fn()
    except Exception as e:  # 한 칸이 실패해도 나머지는 보여 준다
        return {"error": f"{type(e).__name__}: {e}"}


def _name(code, fallback=None):
    v = core.SYMBOLS.get(code)
    return (v or {}).get("name") or fallback or code


# ---------- 홈 ----------
def status():
    s = core.status()
    hb = None
    try:
        hb = json.loads(plans.HEARTBEAT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {"env": s["env"], "orders_allowed_env": s["orders_allowed_env"], "halted": s["halted"],
            "halt_reason": s["halt_reason"], "orders_sent_today": s["orders_sent_today"],
            "max_orders_per_day": s["limits"]["max_orders_per_day"], "watch_running": plans.watch_alive(),
            "watch_last": datetime.fromtimestamp(hb["t"]).isoformat(timespec="seconds") if hb else None,
            "watch_dry_run": (hb or {}).get("dry_run"), "roll_due": s["symbols_table"].get("roll_due")}


def account(market):
    """예탁자산은 영업일이어야 값이 나온다(주말 조회는 0). 오늘부터 거꾸로 첫 영업일 값 (core.latest_account)"""
    key = "예탁자산총액" if market == "domestic" else "예탁총액"
    a = core.latest_account(market)
    pos = core.positions(market)
    lim = core.limits()["max_daily_loss"][a["currency"]]
    total = a.get(key) if market == "domestic" else (a.get("평가예탁총액") or a.get(key))  # 해외는 실현손익이 들어간 평가 금액
    return {"market": market, "currency": a["currency"], "biz_dt": a["biz_dt"], "total": total,
            "detail": {k: v for k, v in a.items() if k not in ("market", "currency", "biz_dt", "basis")},
            "positions": [{"symbol": k, "name": _name(k), **p} for k, p in pos.items() if p["qty"]],
            "daily_loss_limit": lim}


def signals():
    from .strategies import registry, user
    out = []
    m = registry()["ktb10_reversal"]
    s = _safe(m.signal)
    out.append({"name": m.NAME, "title": "10년 국채 전일 반전", "origin": "검증된 전략", "sub": "10년 국채선물 · 09:00 진입, 15:30 청산",
                "side": s.get("side"), "qty": s.get("qty"), "for": s.get("for_session"), "bar": s.get("prev_day"),
                "why": s.get("reason") or s.get("error"), "warn": s.get("warn"), "error": s.get("error"),
                "cmd": f"nhf strategy signal {m.NAME}"})
    for n in user.names():
        s = _safe(lambda: user.signal(n))
        why = [f"{'매수' if d == 'long' else '매도'}: {c['left']} {c.get('left_value')} {c['op']} {c.get('right_value')} → {'충족' if c.get('ok') else '불충족'}"
               for d, c in (s.get("conditions") or {}).items() if isinstance(c, dict) and "op" in c]
        out.append({"name": n, "title": n, "origin": "내 전략", "sub": "내 전략 · " + (_name(s.get("symbol"), "") or ""),
                    "side": s.get("side"), "qty": s.get("qty"), "for": "다음 거래일 시가", "bar": s.get("bar"),
                    "why": " / ".join(why) or s.get("reason") or s.get("error"), "error": s.get("error"),
                    "cmd": f"nhf strategy signal {n}"})
    return out


# ---------- 주문 기록 ----------
def log_days():
    return sorted((p.stem.removeprefix("orders_") for p in core.RESULTS.glob("orders_*.jsonl")), reverse=True)


def _events(day):
    p = core.RESULTS / f"orders_{day}.jsonl"
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def _fill_row(kind, t, leg, stage, r, ms_key="ack_ms"):
    if not r:
        return None
    if r.get("error"):
        return {"kind": kind, "t": t, "name": _name(leg.get("symbol"), leg.get("name")), "side": leg.get("side"), "stage": stage,
                "qty": leg.get("qty"), "price": None, "st": "bad", "result": "실패", "ms": None, "tip": r["error"]}
    st = r.get("status", "")
    cls = "good" if st == "체결" else "bad" if st in ("거부", "실패") else "warn"
    ms = r.get("detect_to_ack_ms", r.get(ms_key))
    tip = [f"주문번호 {int(r['ord_no'])}" if str(r.get("ord_no", "")).isdigit() else None,
           f"슬리피지 {r['slippage_ticks']:g}틱" if r.get("slippage_ticks") is not None else None,
           f"조건 감지 → 접수 {r['detect_to_ack_ms']}ms" if r.get("detect_to_ack_ms") is not None else None]
    return {"kind": kind, "t": t, "name": _name(r.get("symbol") or leg.get("symbol"), leg.get("name")), "side": leg.get("side"),
            "stage": stage, "qty": r.get("filled_qty") or leg.get("qty"), "price": r.get("fill_price"), "st": cls,
            "result": st or "확인 필요", "ms": ms, "tip": ". ".join(x for x in tip if x)}


def order_log(day):
    """orders_YYYYMMDD.jsonl → 표 행, 체결, 조건부 주문 조건 구간"""
    ev = _events(day)
    known = {p["id"]: p for p in plans.all_plans()}
    rows, fills, conds, reg = [], [], [], {}
    for e in ev:
        t, k = e["t"][11:19], e["event"]
        if k == "미리보기":
            for leg in e.get("legs") or []:
                px = leg.get("price") if leg.get("type") == "limit" else leg.get("est_price")
                tip = [e.get("reason")] + (e.get("problems") or [])
                if leg.get("est_fee_krw"):
                    tip.append(f"예상 수수료 {leg['est_fee_krw']:,}원")
                rows.append({"kind": "order", "t": t, "name": _name(leg["symbol"], leg.get("name")), "side": leg.get("side"),
                             "stage": "미리보기", "qty": leg.get("qty"), "price": px,
                             "price_note": "시장가 예상" if leg.get("type") == "market" else "지정가",
                             "st": "idle" if e.get("ok") else "bad", "result": "주문표 발급" if e.get("ok") else "한도 거부",
                             "ms": None, "tip": ". ".join(x for x in tip if x)})
        elif k == "주문 결과":
            r = _fill_row("order", t, e.get("leg") or {}, "체결 확인", e.get("result"))
            if r:
                rows.append(r)
                if e["result"].get("fill_price"):
                    fills.append({"t": t, "symbol": e["result"]["symbol"], "side": 1 if e["leg"]["side"] == "buy" else -1,
                                  "px": e["result"]["fill_price"], "no": e["result"].get("ord_no"),
                                  "kind": ("시장가 " if e["leg"].get("type") == "market" else "지정가 ") + ("매수" if e["leg"]["side"] == "buy" else "매도")})
        elif k == "계획 등록":
            p = e["plan"]
            reg[p["id"]] = (t, p)
            rows.append({"kind": "plan", "t": t, "name": _name(p["leg"]["symbol"], p.get("name")), "side": p["leg"]["side"],
                         "stage": "조건부 등록", "qty": p["leg"]["qty"], "price": p["leg"].get("price"), "price_note": "지정가",
                         "st": "idle", "result": "승인 대기", "ms": None,
                         "tip": f"조건 {p['cond']['text']}. 만료 {p['expires'][11:16]}. {p.get('reason') or ''}"})
        elif k.startswith("계획"):
            pid = e.get("plan_id")
            p = known.get(pid) or (reg.get(pid) or (None, None))[1] or {}
            leg = p.get("leg") or {}
            if k == "계획 실행" and e.get("result"):
                r = _fill_row("plan", t, leg, "조건 충족 · 체결", e["result"], "detect_to_ack_ms")
                if r:
                    rows.append(r)
                if e["result"].get("fill_price"):
                    fills.append({"t": t, "symbol": e["result"]["symbol"], "side": 1 if leg.get("side") == "buy" else -1,
                                  "px": e["result"]["fill_price"], "no": e["result"].get("ord_no"),
                                  "kind": f"조건부 {'매수' if leg.get('side') == 'buy' else '매도'} (지정가 {leg.get('price')})"})
                if pid in reg and e.get("cond"):
                    conds.append({"from": reg[pid][0], "to": t, "value": e["cond"]["value"], "text": e["cond"]["text"],
                                  "symbol": leg.get("symbol"), "side": leg.get("side")})
                continue
            res = e.get("result") or {}
            st = {"계획 승인": ("idle", "감시 중"), "계획 취소": ("idle", "취소"), "계획 만료": ("idle", "만료"),
                  "계획 거부": ("bad", "한도 거부"), "계획 확인 필요": ("warn", "확인 필요"),
                  "계획 실행 거부": ("bad", "실행 거부"), "계획 실행(dry-run)": ("idle", "dry-run")}.get(k, ("idle", k))
            if k == "계획 거부":
                leg = e.get("leg") or leg
            tip = res.get("note") or "; ".join(res.get("problems") or e.get("problems") or []) or (f"계획 {pid}" if pid else "")
            rows.append({"kind": "plan", "t": t, "name": _name(leg.get("symbol"), leg.get("name")) if leg else "–",
                         "side": leg.get("side"), "stage": k.replace("계획 ", "조건부 "), "qty": leg.get("qty"),
                         "price": leg.get("price"), "price_note": "지정가" if leg.get("price") else None,
                         "st": st[0], "result": st[1], "ms": None, "tip": tip})
        elif k in ("주문 전송", "주문 종료"):
            continue  # 같은 주문의 미리보기, 결과 행과 겹친다
        else:  # 취소, STOP 시험 등
            res = e.get("result") or {}
            sym = e.get("symbol") or (e.get("body") or {}).get("sym")
            rows.append({"kind": "order", "t": t, "name": _name(sym), "side": e.get("side"), "stage": k, "qty": e.get("qty"),
                         "price": None, "st": "bad" if res.get("error") else "idle",
                         "result": "실패" if res.get("error") else "기록", "ms": None,
                         "tip": res.get("error") or (f"원주문 {int(e['org_ord_no'])}" if str(e.get("org_ord_no", "")).isdigit() else "")})
    return {"day": day, "rows": rows, "fills": fills, "conds": conds}


def _minute_rows(rows, day):
    out = []
    for r in rows:
        r = {k.removeprefix("occurs1_"): v for k, v in r.items()}
        d, tm = r.get("ref_dt") or r.get("trd_dt") or r.get("bsop_date"), r.get("exch_tm") or r.get("trd_tm") or r.get("kor_tm")
        if d != day or not tm:
            continue
        out.append({"t": str(tm)[:4], **{x: core.num(r.get(f"{n}_pric")) for x, n in
                                          (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"))}})
    return sorted({b["t"]: b for b in out}.values(), key=lambda b: b["t"])


def minute(code, day, force=False):
    """체결 위치 차트용 1분봉. 캐시가 있으면 쓰고, 없으면 최근 300봉에서 그 날짜만 고른다 (오래된 날짜는 없음)"""
    f = CACHE / f"minute_{code}_{day}.json"
    if f.exists() and not force:
        return json.loads(f.read_text(encoding="utf-8"))["bars"]
    bars = _minute_rows(core.bars(code, "1m", 300), day)
    if bars and day < f"{date.today():%Y%m%d}":  # 끝난 날만 저장 (오늘은 계속 바뀐다)
        CACHE.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"code": code, "day": day, "saved": datetime.now().isoformat(timespec="seconds"),
                                 "source": "nhf bars 1m", "bars": bars}, ensure_ascii=False), encoding="utf-8")
    return bars


def fills_chart(log, force=False):
    if not log["fills"]:
        return None
    by = {}
    for f in log["fills"]:
        by.setdefault(f["symbol"], []).append(f)
    code = max(by, key=lambda c: len(by[c]))  # 체결이 가장 많은 종목 하나
    v = core.SYMBOLS.get(code) or {}
    bars = _safe(lambda: minute(code, log["day"], force))
    return {"symbol": code, "name": _name(code), "tick": v.get("tick"), "fills": by[code],
            "conds": [c for c in log["conds"] if c["symbol"] == code],
            "bars": bars if isinstance(bars, list) else [], "bars_error": bars.get("error") if isinstance(bars, dict) else None}


def agent_log(day):
    p = core.RESULTS / "agent_log" / f"{day}.jsonl"
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        out.append({"t": r["t"][11:19], "user": r.get("user"), "model": r.get("model"),
                    "cmds": ["nhf " + " ".join(c.get("args") or []) for c in r.get("calls") or []],
                    "ok": all(c.get("ok") for c in r.get("calls") or []), "ms": r.get("total_ms")})
    return out[::-1][:30]


# ---------- 조건부 주문 ----------
def plan_rows():
    out = []
    for p in sorted(plans.all_plans(), key=lambda p: p.get("created", ""), reverse=True):
        r = p.get("result") or {}
        out.append({"id": p["id"], "created": p.get("created"), "name": p.get("name") or _name(p["leg"]["symbol"]),
                    "side": p["leg"]["side"], "qty": p["leg"]["qty"], "cond": p["cond"]["text"], "price": p["leg"].get("price"),
                    "type": p["leg"]["type"], "expires": p.get("expires"), "status": p["status"],
                    "fill": r.get("fill_price"), "ms": r.get("detect_to_ack_ms"), "reason": p.get("reason"),
                    "problems": r.get("problems")})
    return out


# ---------- 전략 ----------
def strategy_rows():
    from .strategies import registry, user
    out = [{"name": m.NAME, "origin": "검증된 전략", "week": m.WEEK, "title": m.TITLE, "headline": m.HEADLINE,
            "cmd": f"nhf strategy backtest {m.NAME}"} for m in registry().values()]
    for n in user.names():
        b = user.brief(n)
        saved = _latest_backtest(n)
        fz = (saved or {}).get("falsification") or {}
        out.append({"name": n, "origin": "내 전략", "title": b.get("rule"), "symbol": b.get("symbol"),
                    "test": (saved or {}).get("test") if "trades" in ((saved or {}).get("test") or {}) else None,
                    "verdict": (fz.get("test") or fz.get("train") or {}).get("verdict"), "criteria": fz.get("criteria"),
                    "detail": True, "cmd": f"nhf strategy backtest {n}"})
    return out


def _latest_backtest(name):
    fs = sorted((core.RESULTS / "strategy" / "user").glob(f"{name}_backtest_*.json"))
    return json.loads(fs[-1].read_text(encoding="utf-8")) if fs else None


def _operand(x):
    return str(x["value"]) if "value" in x else x.get("ref", "?")


def _cond_text(c):
    if not c:
        return None
    for k, j in (("all", " 그리고 "), ("any", " 또는 ")):
        if k in c:
            return "(" + j.join(_cond_text(x) for x in c[k]) + ")"
    return f"{_operand(c['left'])} {c['op']} {_operand(c['right'])}"


def strategy_detail(name):
    """사용자 전략 상세: 일봉, 거래, 누적 손익. 엔진(rules.run)으로 계산한다.
    시험 구간은 이미 --test 로 연 계열만 보여 주고, 대시보드는 조회 횟수(test_views.jsonl)를 늘리지 않는다"""
    from .strategies import rules, user
    r = user.get(name)
    bars, src = user.bars_for(r, False)
    ser = rules.compute(bars, r["indicators"])
    lo, mid, hi = user._segments(r, bars)
    opened = user.TEST_LOG.exists() and any(
        ln.strip() and json.loads(ln)["family"] == user.family(name) for ln in user.TEST_LOG.read_text(encoding="utf-8").splitlines())
    segs = [("train", lo, mid)] + ([("test", mid, hi)] if opened else [])
    trades, equity, base, stats = [], [], 0.0, {}
    for k, a, b in segs:
        t, e = rules.run(r, bars, a, b, ser)
        stats[k] = rules.stats(t, e, r["_spec"]["cur"])
        trades += [[x["entry_date"], x["exit_date"], x["side"], x["entry"], x["exit"], x["reason"], round(x["pnl"])] for x in t]
        equity += [[x["date"], round(base + x["equity"])] for x in e]
        if e:
            base += e[-1]["equity"]
    end = hi if opened else mid
    saved = _latest_backtest(name) or {}
    rule = {"symbol": r["_code"], "product": r["_spec"]["product"], "timeframe": r.get("timeframe"),
            "indicators": r["indicators"], "long": _cond_text((r.get("long") or {}).get("entry")),
            "short": _cond_text((r.get("short") or {}).get("entry")),
            "long_exit": _cond_text((r.get("long") or {}).get("exit")), "short_exit": _cond_text((r.get("short") or {}).get("exit")),
            "stop_loss": r.get("stop_loss"), "take_profit": r.get("take_profit"), "hold_bars": r.get("hold_bars"),
            "qty": r.get("qty", 1), "tick": r["_spec"]["tick"], "mult": r["_spec"]["mult"], "cur": r["_spec"]["cur"]}
    return {"name": name, "data": src, "test_start": r["test_start"], "test_opened": opened,
            "bars": [[b["date"], b["open"], b["high"], b["low"], b["close"]] for b in bars[lo:end]],
            "trades": trades, "equity": equity, "stats": stats, "rule": rule, "costs": rules.costs(r)[2],
            "falsification": saved.get("falsification"), "benchmark": saved.get("validated_benchmark")}


# ---------- 한도와 비용 ----------
def costs_table():
    from .strategies import rules
    seen, out = set(), []
    for v in core.SYMBOLS.values():
        p = v["product"]
        if p in seen:
            continue
        seen.add(p)
        name = v["name"].split(" 20")[0]  # 월물 표기 빼기
        fee = core.FEE_TABLE.get(p) or {"kind": "none"}
        out.append({"product": p, "name": name, "market": v["market"], "fee": fee, "slip_ticks": rules.SLIP_TICKS_MIN})
    return out


# ---------- 전체 ----------
def state(day=None, force=False):
    with LOCK:
        if force:
            _slow.clear()
        days = log_days()
        # 기본 날짜: 체결이 있었던 가장 최근 날 (미리보기만 있는 날은 건너뛴다)
        if not day:
            day = next((d for d in days if any(e["event"] in ("주문 결과", "계획 실행") for e in _events(d))), days[0] if days else None)
        log = order_log(day) if day else {"day": None, "rows": [], "fills": [], "conds": []}
        return {
            "asof": datetime.now().isoformat(timespec="seconds"),
            "status": _safe(status),
            "accounts": {m: _safe(lambda m=m: account(m)) for m in ("domestic", "overseas")},
            "signals": _safe(lambda: _cached("signals", signals)),
            "log_days": days, "log": log, "fills_chart": _safe(lambda: fills_chart(log, force)),
            "agent": agent_log(day) if day else [],
            "plans": _safe(plan_rows), "watch_running": plans.watch_alive(),
            "strategies": _safe(lambda: _cached("strategies", strategy_rows)),
            "limits": _safe(core.limits), "costs": _safe(costs_table),
        }


def detail(name, force=False):
    from .strategies import user
    if name not in user.names():
        raise ValueError(f"내 전략 {name!r} 없음")
    with LOCK:
        return _cached(f"detail:{name}", lambda: strategy_detail(name), force)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str), "application/json; charset=utf-8")

    def do_GET(self):
        LAST_HIT[0] = time.time()
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        force = q.get("force") == "1"
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, PAGE.read_text(encoding="utf-8"), "text/html; charset=utf-8")
            if u.path == "/api/ping":
                return self._json({"nhf_dashboard": True, "pid": os.getpid()})
            if u.path == "/api/state":
                day = q.get("day")
                if day and not (day.isdigit() and len(day) == 8):
                    return self._json({"error": "day 는 YYYYMMDD"}, 400)
                return self._json(state(day, force))
            if u.path == "/api/strategy":
                return self._json(detail(q.get("name", ""), force))
            self._json({"error": "없는 경로"}, 404)
        except Exception as e:
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def log_message(self, fmt, *args):  # 요청마다 찍지 않는다 (API 응답 원본은 client 가 api_log 에 남긴다)
        pass


def running(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return json.loads(r.read()).get("nhf_dashboard") is True
    except (OSError, ValueError):
        return False


def _idle_watch(srv, idle):
    while True:
        time.sleep(10)
        if time.time() - LAST_HIT[0] > idle:
            srv.shutdown()
            return


def serve(port, idle):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if idle:
        threading.Thread(target=_idle_watch, args=(srv, idle), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def spawn(port, idle):
    """창 없는 파이썬(pythonw)으로 서버를 따로 띄운다. 이 명령이 끝나도 서버는 남는다"""
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    cmd = [str(w if w.exists() else exe), "-m", "nhf.dashboard", "--foreground", "--no-browser", "--port", str(port), "--idle", str(idle)]
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, start_new_session=os.name != "nt", cwd=os.getcwd())
    for _ in range(50):  # 최대 10초
        if running(port):
            return True
        time.sleep(0.2)
    return False


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        if s is not None:  # pythonw 에서는 None
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="nhf-dashboard", description="nhf 조회 전용 대시보드 (이 PC 에서만 열린다)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 띄우지 않는다")
    ap.add_argument("--foreground", action="store_true", help="뒤로 띄우지 않고 이 터미널에서 실행 (종료 Ctrl+C)")
    ap.add_argument("--idle", type=int, default=IDLE_EXIT, help=f"요청이 없으면 이 초 뒤 종료 (기본 {IDLE_EXIT}, 0 이면 계속)")
    a = ap.parse_args(argv)
    url = f"http://127.0.0.1:{a.port}/"
    say = (lambda m: print(m, flush=True)) if sys.stdout else (lambda m: None)
    if running(a.port):
        say(f"이미 실행 중: {url}")
    elif a.foreground:
        say(f"nhf 대시보드 {url}  (조회 전용, 종료 Ctrl+C{f', 요청 없으면 {a.idle}초 뒤 종료' if a.idle else ''})")
        if not a.no_browser:
            threading.Timer(0.5, lambda: webbrowser.open(url)).start()
        serve(a.port, a.idle)
        return 0
    elif spawn(a.port, a.idle):
        say(f"nhf 대시보드 {url}  (조회 전용. 탭을 닫으면 {a.idle}초 뒤 서버가 스스로 끝난다)" if a.idle else f"nhf 대시보드 {url}")
    else:
        say("서버를 띄우지 못했다. 원인은 uv run nhf-dashboard --foreground 로 확인")
        return 1
    if not a.no_browser:
        webbrowser.open(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
