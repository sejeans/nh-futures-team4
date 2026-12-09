# 사용자 전략 백테스트 결과 HTML 한 장: 누적 손익 곡선(학습, 시험), 구간별 지표 표, 청산 사유 분포
# 외부 라이브러리, 네트워크 없이 SVG 로 그린다. 수치는 backtest() 출력 그대로
import html as h
import json
from datetime import datetime

from .. import client as api

OUT = api.HOME / "results" / "strategy" / "user"
LABEL = {"train": "학습", "test": "시험"}
ROWS = [("period", "기간"), ("trades", "거래 수"), ("long", "매수 진입"), ("short", "매도 진입"), ("win_rate", "승률"),
        ("total", "총손익"), ("per_trade", "거래당 손익"), ("profit_factor", "손익비(이익 합/손실 합)"),
        ("avg_bars", "평균 보유 봉"), ("max_drawdown", "최대 낙폭"), ("sharpe_annual", "샤프(연환산)"),
        ("costs_total", "비용 합계")]
REASON = {"stop_loss": "손절", "take_profit": "익절", "exit": "청산 조건", "hold_bars": "보유 봉 수", "final": "구간 종료"}

CSS = """
.viz-root{color-scheme:light;--surface-1:#fff;--text-primary:#191919;--text-secondary:#666;--grid:#e7e7e7;
 --s1:#257de0;--s2:#f47230;background:var(--surface-1);color:var(--text-primary);
 font:14px/1.5 system-ui,'Malgun Gothic',sans-serif;margin:0;padding:24px;max-width:980px}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--surface-1:#191919;--text-primary:#efefef;
 --text-secondary:#9c9c9c;--grid:#303030;--s1:#338ced;--s2:#e76624}}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--text-secondary);margin:0 0 16px}
table{border-collapse:collapse;margin:8px 0 20px}td,th{padding:4px 12px;border-bottom:1px solid var(--grid);text-align:right}
th:first-child,td:first-child{text-align:left}th{color:var(--text-secondary);font-weight:500}
.legend span{display:inline-flex;align-items:center;gap:6px;margin-right:16px}
.sw{width:14px;height:3px;border-radius:2px;display:inline-block}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);border:1px solid var(--grid);padding:4px 8px;
 border-radius:4px;font-size:12px;display:none}
svg text{fill:var(--text-secondary);font-size:11px}
"""


def _fmt(k, v):
    if v is None:
        return "-"
    if k == "win_rate":
        return f"{v:.1%}"
    if isinstance(v, float) and k not in ("profit_factor", "avg_bars", "sharpe_annual"):
        return f"{v:,.0f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _chart(seg):
    """누적 평가손익. 시험 구간은 학습 구간 끝 값에서 이어 그린다(같은 축 하나)"""
    pts, base = [], 0.0
    for k in ("train", "test"):
        if k not in seg:
            continue
        eq = seg[k][1]
        pts += [(k, e["date"], base + e["equity"]) for e in eq]
        if eq:
            base += eq[-1]["equity"]
    if len(pts) < 2:
        return "<p>곡선을 그릴 봉이 없다</p>", []
    W, H, L, R, T, B = 920, 320, 80, 70, 12, 28
    ys = [p[2] for p in pts] + [0]
    y0, y1 = min(ys), max(ys)
    y1 = y1 if y1 > y0 else y0 + 1
    X = lambda i: L + (W - L - R) * i / (len(pts) - 1)
    Y = lambda v: T + (H - T - B) * (1 - (v - y0) / (y1 - y0))
    g = []
    for j in range(5):  # 가로 눈금 5개
        v = y0 + (y1 - y0) * j / 4
        g.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="var(--grid)" stroke-width="1"/>'
                 f'<text x="{L - 6}" y="{Y(v) + 4:.1f}" text-anchor="end">{v:,.0f}</text>')
    g.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(0):.1f}" y2="{Y(0):.1f}" stroke="var(--text-secondary)" stroke-width="1"/>')
    for i in (0, len(pts) - 1):
        g.append(f'<text x="{X(i):.1f}" y="{H - 8}" text-anchor="{"start" if i == 0 else "end"}">{pts[i][1]}</text>')
    for k, color in (("train", "var(--s1)"), ("test", "var(--s2)")):
        idx = [i for i, p in enumerate(pts) if p[0] == k]
        if not idx:
            continue
        if k == "test" and idx[0] > 0:
            idx = [idx[0] - 1] + idx  # 선이 끊기지 않게 직전 점부터
            g.append(f'<line x1="{X(idx[1]):.1f}" x2="{X(idx[1]):.1f}" y1="{T}" y2="{H - B}" stroke="var(--text-secondary)" stroke-dasharray="3 3"/>')
        d = " ".join(f"{'M' if n == 0 else 'L'}{X(i):.1f},{Y(pts[i][2]):.1f}" for n, i in enumerate(idx))
        g.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
        e = idx[-1]
        tx = (f'x="{X(e) + 6:.1f}" y="{Y(pts[e][2]) + 4:.1f}"' if e == len(pts) - 1 else  # 시험 구간이 이어지면 학습 끝점 위쪽 왼편
              f'x="{X(e) - 6:.1f}" y="{Y(pts[e][2]) - 10:.1f}" text-anchor="end"')
        g.append(f'<text {tx} style="fill:var(--text-primary)">{LABEL[k]}</text>')
    g.append(f'<line id="cx" y1="{T}" y2="{H - B}" stroke="var(--text-secondary)" stroke-width="1" style="display:none"/>')
    svg = (f'<svg id="ch" viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="누적 손익 곡선">{"".join(g)}'
           f'<rect x="{L}" y="{T}" width="{W - L - R}" height="{H - T - B}" fill="transparent"/></svg>')
    return svg, [[p[1], round(p[2]), LABEL[p[0]]] for p in pts], (W, L, R)


def html(out, seg):
    chart = _chart(seg)
    svg, data = chart[0], chart[1]
    geo = chart[2] if len(chart) > 2 else (1, 0, 0)
    keys = [k for k in ("train", "test") if k in seg]
    cur = out["train"].get("currency", "")
    rows = "".join(f"<tr><td>{name}{' (' + cur + ')' if k in ('total', 'per_trade', 'max_drawdown', 'costs_total') else ''}</td>"
                   + "".join(f"<td>{_fmt(k, out[s].get(k))}</td>" for s in keys) + "</tr>" for k, name in ROWS)
    rows += ("<tr><td>같은 구간 단순 매수 보유 (" + cur + ")</td>"
             + "".join(f"<td>{_fmt('total', (out[s].get('buy_hold') or {}).get('total'))}</td>" for s in keys) + "</tr>")
    reasons = sorted({r for s in keys for r in (out[s].get("exit_reasons") or {})})
    rtab = "".join(f"<tr><td>{REASON.get(r, r)}</td>" + "".join(f"<td>{(out[s].get('exit_reasons') or {}).get(r, 0)}</td>"
                                                               for s in keys) + "</tr>" for r in reasons)
    views = out.get("test_views")
    sub = [f"{out['symbol']}, 데이터 {h.escape(out['data'])}", f"비용: 왕복 슬리피지 {out['costs']['slip_ticks_roundtrip']}틱, 수수료 {out['costs']['fee']}",
           out["note"]]
    if views:
        sub.append(f"시험 구간 조회 {views['count']}회 (계열 {views['family']}, 이번 포함)")
    else:
        sub.append(f"시험 구간({out['rule']['test_start']}~)은 열지 않았다")
    if out.get("falsification"):
        fz = out["falsification"]
        sub.append(f"반증 기준 {fz['criteria']}: " + ", ".join(f"{LABEL[k]} {fz[k]['verdict']}" for k in ("train", "test") if k in fz))
    if out.get("validated_benchmark"):
        b = out["validated_benchmark"]
        sub.append(f"같은 상품의 검증된 전략 {b['strategy']}: {h.escape(b['headline'])}")
    legend = "".join(f'<span><i class="sw" style="background:var(--s{1 if k == "train" else 2})"></i>{LABEL[k]} 구간</span>' for k in keys)
    W, L, R = geo
    js = f"""<div id="tip"></div><script>
const D={json.dumps(data, ensure_ascii=False)},W={W},L={L},R={R};
const ch=document.getElementById('ch'),cx=document.getElementById('cx'),tip=document.getElementById('tip');
ch.addEventListener('mousemove',ev=>{{const b=ch.getBoundingClientRect(),x=(ev.clientX-b.left)*W/b.width;
 const i=Math.max(0,Math.min(D.length-1,Math.round((x-L)/(W-L-R)*(D.length-1))));const px=L+(W-L-R)*i/(D.length-1);
 cx.setAttribute('x1',px);cx.setAttribute('x2',px);cx.style.display='';
 tip.style.display='block';tip.style.left=(ev.clientX+12)+'px';tip.style.top=(ev.clientY+12)+'px';
 tip.textContent=D[i][0]+' '+D[i][2]+' 누적 '+D[i][1].toLocaleString()+' {cur}';}});
ch.addEventListener('mouseleave',()=>{{cx.style.display='none';tip.style.display='none'}});
</script>"""
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>{h.escape(out['strategy'])} 백테스트</title>
<style>{CSS}</style></head><body class="viz-root">
<h1>{h.escape(out['strategy'])} 백테스트 (nhf 사용자 전략)</h1>
<p class="sub">{'<br>'.join(h.escape(s) if '<' not in s else s for s in sub)}<br>생성 {datetime.now():%Y-%m-%d %H:%M}</p>
<div class="legend">{legend}</div>
{svg}
<h2 style="font-size:16px">구간별 지표</h2>
<table><tr><th></th>{"".join(f"<th>{LABEL[k]}</th>" for k in keys)}</tr>{rows}</table>
<h2 style="font-size:16px">청산 사유</h2>
<table><tr><th></th>{"".join(f"<th>{LABEL[k]}</th>" for k in keys)}</tr>{rtab}</table>
<h2 style="font-size:16px">규칙</h2><pre>{h.escape(json.dumps(out['rule'], ensure_ascii=False, indent=1))}</pre>
{js}</body></html>"""
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{out['strategy']}_{'test' if 'test' in seg else 'train'}_{datetime.now():%Y%m%d_%H%M%S}.html"
    p.write_text(page, encoding="utf-8")
    return p
