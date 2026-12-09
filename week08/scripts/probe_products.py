# 종목 정보 API 탐색 (조회만, 주문 없음). 응답 원본을 results/products/ 에 저장한다 (2026-12-05)
#   uv run python scripts/probe_products.py
# 국내: price-all-futures(prd 공백, 01, 05, 06), product-detail
# 해외: product-detail(선물 전체), market-operations(선물 전체), product-expiry(ZN, ZF 등)
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nhf import client as api, core  # noqa: E402

OUT = api.RESULTS / "products"


def save(name, obj):
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{name}_{datetime.now():%Y%m%d}.json"
    p.write_text(json.dumps(api.mask(obj), ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def safe(f, *a):
    try:
        return f(*a)
    except Exception as e:  # 탐색이라 실패도 기록한다
        return {"_error": repr(e)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    d, o = core.client("domestic"), core.client("overseas")
    out = {}
    for prd in ["", "01", "05", "06", "AG", "08", "04"]:
        out[f"all_futures_{prd or 'blank'}"] = safe(d.call, api.D + "price-all-futures", {"prd": prd})
    out["product_detail"] = safe(d.call, api.D + "product-detail", {})
    print("domestic ->", save("domestic", out))
    for k, v in out.items():
        rows = v.get("Occurs1") or [] if isinstance(v, dict) else []
        print(k, v.get("_error") if "_error" in v else len(rows))

    body = {"fut_opt_div_cd": "F", "prd_grp_cd": "", "exch_cd": "", "cur_cd": "", "sett_cd": "", "prd_cd": "", "prd_nm": ""}
    ov = {"product_detail": safe(o.pages, "product-detail", body),
          "market_operations": safe(o.pages, "market-operations", {k: v for k, v in body.items() if k != "sett_cd"})}
    for sym in ["ZN", "ZNH27", "ZF", "ES", ""]:
        ov[f"expiry_{sym or 'blank'}"] = safe(o.call, api.O + "product-expiry",
                                             {"rem_dy": "400", "sym": sym, "fut_opt_div_cd": "F", "nxt_key": ""})
    print("overseas ->", save("overseas", ov))
    for k, v in ov.items():
        n = len(v) if isinstance(v, list) else (v.get("_error") or len(v.get("Occurs1") or []))
        print(k, n)


if __name__ == "__main__":
    main()
