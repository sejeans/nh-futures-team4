# 실시간(WebSocket) 시세와 REST 0.2초 조회를 같은 종목에 나란히 걸어 감지 시각과 값 차이를 비교한다 (주문 없음, 2026-12-07)
# nhf watch --ws 는 실시간 값으로 조건을 감지한 뒤 REST 로 한 번 더 확인한다. 이 확인을 유지할지 정하려고 잰다
#   - 지연: 실시간으로 새 값(bid, ask, last 각각)이 들어온 시각과, REST 조회에서 같은 값이 처음 보인 시각의 차
#   - 놓침: 실시간으로는 들어왔지만 REST 조회에는 한 번도 보이지 않은 값 (0.2초 사이에 바뀌고 돌아간 값)
#   - 불일치: REST 응답을 받은 순간 실시간 쪽 최신값과 다른 경우
# 실행: uv run python scripts/ws_vs_rest.py KTB10 180     (종목, 초). 결과는 results/ws_compare/
import json
import statistics as st
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nhf import client as api  # noqa: E402
from nhf import core, stream  # noqa: E402

FIELDS = ("bid", "ask", "last")


def main(sym, secs, interval=0.2):
    code, v = core.spec(sym)
    s = stream.Stream(v["market"]).start()
    s.want = {code}
    t_wait = time.time() + 10  # 연결(INIT_SUCCESS) 때 시세를 비우므로 구독이 잡힌 뒤 seed 한다 (watch 는 매 순환 seed)
    while s.quote(code) is None and time.time() < t_wait:
        s.seed(code, core.quote(code))
        time.sleep(0.2)
    ws_rec, rest_rec = [], []
    stop = threading.Event()

    def watch_ws():  # 실시간 쪽 값이 바뀔 때마다 기록 (t_ws 는 수신 스레드가 값을 넣은 시각)
        last_t = None
        while not stop.is_set():
            q = s.quote(code)
            if q and q.get("t_ws") and q["t_ws"] != last_t:
                last_t = q["t_ws"]
                ws_rec.append({"t": q["t_ws"], **{k: q.get(k) for k in FIELDS}})
            time.sleep(0.002)

    th = threading.Thread(target=watch_ws, daemon=True)
    th.start()
    end = time.time() + secs
    mism = 0
    while time.time() < end:
        t0 = time.time()
        q = core.quote(code)
        t1 = time.time()
        wq = s.quote(code)
        diff = bool(wq) and any(wq.get(k) != q.get(k) for k in FIELDS)
        mism += diff
        rest_rec.append({"t_req": t0, "t": t1, **{k: q.get(k) for k in FIELDS}, "ws_diff": diff,
                         "ws": {k: wq.get(k) for k in FIELDS} if wq else None})
        time.sleep(max(0.0, interval - (time.time() - t0)))
    stop.set()
    th.join(1)
    s.stop()

    out = {"symbol": code, "secs": secs, "interval": interval, "ws_updates": len(ws_rec), "rest_polls": len(rest_rec),
           "rest_ms_median": round(st.median((r["t"] - r["t_req"]) * 1000 for r in rest_rec)),
           "rest_vs_ws_mismatch": mism, "stats": s.stats, "fields": {}}
    for f in FIELDS:
        changes = [r for i, r in enumerate(ws_rec) if r[f] is not None and (i == 0 or ws_rec[i - 1][f] != r[f])]
        lags, missed = [], 0
        for c in changes[1:]:  # 첫 값은 seed 와 같을 수 있어 뺀다
            hit = next((r for r in rest_rec if r["t"] >= c["t"] - 1.0 and r[f] == c[f]), None)
            if hit is None:
                missed += 1
            else:
                lags.append((hit["t"] - c["t"]) * 1000)
        out["fields"][f] = {"ws_changes": len(changes) - 1 if changes else 0, "rest_missed": missed,
                            "lag_ms_median": round(st.median(lags)) if lags else None,
                            "lag_ms_p90": round(sorted(lags)[int(len(lags) * 0.9)]) if lags else None,
                            "rest_first": sum(1 for x in lags if x < 0)}
    d = api.RESULTS / "ws_compare"
    d.mkdir(parents=True, exist_ok=True)
    name = d / f"{datetime.now():%Y%m%d_%H%M%S}_{code}"
    name.with_suffix(".json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(name.with_suffix(".jsonl"), "w", encoding="utf-8") as fp:
        for r in ws_rec:
            fp.write(json.dumps({"src": "ws", **r}) + "\n")
        for r in rest_rec:
            fp.write(json.dumps({"src": "rest", **r}) + "\n")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 180)
