"""Customer B's export: same business data as the demo customer, but a different ERP's column names
(think SAP-style 'Party Code', 'Doc Date', 'Net Value'). Used to prove the second deployment reuses the pipeline.
  python scripts/make_customer_b.py            # data/legacy -> data/customer_b"""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RENAMES = {
    "legacy_customers.csv": {"CUST_NO": "Party Code", "CUSTOMER_NM": "Party Name", "CR_LMT_INR": "Credit Limit (Rs)"},
    "legacy_products.csv": {"ITEM_CD": "Material No", "ITEM_DESC": "Material Description", "LIST_PRC": "Std Rate"},
    "legacy_orders.csv": {"SO_NUMBER": "Doc No", "CUST_NO": "Party Code", "ORD_DT": "Doc Date",
                          "ORD_STATUS": "Doc Status", "ORD_AMT": "Net Value", "PYMT_DT": "Receipt Date"},
    "legacy_order_lines.csv": {"SO_NUMBER": "Doc No", "ITEM_CD": "Material No", "QTY_ORD": "Order Qty",
                               "UNIT_PRC": "Rate"},
}


def main(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for name, ren in RENAMES.items():
        rows = list(csv.reader((src / name).open(encoding="utf-8", newline="")))
        rows[0] = [ren[h] for h in rows[0]]
        with (dst / name).open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)
    print(f"wrote {len(RENAMES)} files to {dst}")


if __name__ == "__main__":
    main(ROOT / "data" / "legacy", Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "customer_b")
