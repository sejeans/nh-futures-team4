# REST 직접 방식(비교 평가)에 LLM 에게 줄 API 명세 텍스트를 만든다
#   원본: API 참고자료/전체_API_문서.xlsx (주최 측 배포 명세). 필요한 시트만 골라 입력은 전부, 출력은 키와 한글명만 남긴다
#   uv run python eval/rest_doc.py   → eval/rest_api_doc.txt
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "API 참고자료" / "전체_API_문서.xlsx"
OUT = Path(__file__).with_name("rest_api_doc.txt")
# nhf 가 쓰는 기능과 같은 범위 (시세, 호가, 봉, 예수금, 잔고, 주문내역, 주문, 취소)
SHEETS = ["domestic_price", "domestic_price-bid", "domestic_chart-minute", "domestic_chart-daily", "domestic_deposit",
          "domestic_open-interest", "domestic_order-history", "domestic_order", "domestic_cancel",
          "overseas_price", "overseas_bid-price", "overseas_chart-minute", "overseas_chart-daily", "overseas_deposit",
          "overseas_open-interest", "overseas_order-history", "overseas_order"]


def sheet_text(ws):
    rows = [[c for c in r] for r in ws.iter_rows(values_only=True)]
    meta, inp, out, mode = {}, [], [], None
    for r in rows:
        v = [c for c in r if c not in (None, "")]
        if not v:
            continue
        if v[0] in ("INPUT", "OUTPUT"):
            mode = v[0]
            continue
        if v[0] in ("Request JSON (Input)", "Response JSON (Output)"):
            mode = None
            continue
        if mode is None and len(v) >= 2 and v[0] in ("URL 명", "API 명", "설명"):
            meta[v[0]] = str(v[1]).strip()
            continue
        if mode and v[0] != "상위 Object" and v[0] != "Key":
            # 열: 상위 Object, Key, 한글명, Type, 길이, Meta 타입, 배열 길이, 샘플, 설명, 필수|마스킹, 기본값
            cells = list(r[:11]) + [None] * 11
            parent, k, name, desc, req = cells[0], cells[1], cells[2], cells[8], cells[9]
            if not k:
                continue
            s = f"{parent + '.' if parent else ''}{k}({name})"
            if mode == "INPUT":
                s += f" 필수={req}" + (f": {desc}" if desc else "")
                inp.append(s)
            else:
                out.append(s + (f": {desc}" if desc else ""))
    lines = [f"## POST {meta.get('URL 명', '')}  {meta.get('API 명', '')}"]
    lines.append("입력: " + ("; ".join(inp) if inp else "없음"))
    lines.append("출력: " + ", ".join(out))
    return "\n".join(lines)


def build():
    import openpyxl
    wb = openpyxl.load_workbook(SRC, read_only=True)
    return "\n\n".join(sheet_text(wb[s]) for s in SHEETS)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    text = build()
    OUT.write_text(text, encoding="utf-8")
    print(f"{OUT} {len(text)}자")
