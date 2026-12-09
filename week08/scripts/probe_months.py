# 후보 월물의 만기와 모의 시세 유무 확인 (조회만, 2026-12-05). 원본은 results/products/months_YYYYMMDD.json
import json, sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nhf import client as api, core  # noqa: E402

DOM = ["A016C000", "A0173000", "A056C000", "A0571000", "A066C000", "A0673000", "A656C000", "A6573000", "A666C000",
       "A6663000", "A676C000", "A6773000", "A706C000", "A7063000", "A756C000", "A7571000", "A7572000"]
OV = ["ZTH27", "ZFH27", "ZNH27", "ZBH27", "UBH27", "TNH27", "ESZ26", "ESH27", "MESZ26", "MESH27", "NQZ26", "NQH27",
      "MNQZ26", "MNQH27", "CLF27", "CLG27", "MCLF27", "MCLG27", "GCG27", "GCZ26", "MGCG27", "6EZ26", "6EH27"]


def safe(f, *a):
    try:
        return f(*a)
    except Exception as e:
        return {"_error": repr(e)}


sys.stdout.reconfigure(encoding="utf-8")
d, o = core.client("domestic"), core.client("overseas")
out = {"domestic": {}, "overseas_price": {}, "overseas_expiry": {}}
for s in DOM:
    out["domestic"][s] = r = safe(d.price, s)
    g = lambda k: str(r.get(k, "")).strip()  # noqa: E731
    print(s, r.get("_error") or (g("sym_nm") or g("kor_sym_nm"), g("last_pric"), g("bid_pric"), g("ask_pric"), g("trd_qty"), "mult", g("mltplr"), "rem", g("rem_dy"), g("lst_trd_dt")))
for s in OV:
    out["overseas_price"][s] = p = safe(o.price, s)
    out["overseas_expiry"][s] = e = safe(o.call, api.O + "product-expiry", {"rem_dy": "400", "sym": s, "fut_opt_div_cd": "F", "nxt_key": ""})
    er = (e.get("Occurs1") or [{}])[0] if "_error" not in e else e
    g = lambda k: str(p.get("occurs1_" + k, "")).strip()  # noqa: E731
    print(s, p.get("_error") or (g("last_pric"), g("bid_pric"), g("ask_pric"), g("cum_trd_qty")), "| exp", er.get("occurs1_exp_dt"), "fnd", er.get("occurs1_fst_ntf_dt"), "rem", er.get("occurs1_rem_dy"))
p = api.RESULTS / "products" / f"months_{datetime.now():%Y%m%d}.json"
p.write_text(json.dumps(api.mask(out), ensure_ascii=False, indent=1), encoding="utf-8")
print(p)
