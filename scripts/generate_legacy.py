"""Generate a deliberately messy legacy CSV export (fixed seed, reproducible).
Problems injected: exact duplicate rows, conflicting duplicate order numbers, mixed date formats,
invalid dates, mixed currency formatting, unparseable amounts, unknown customers, orphan lines,
unknown SKUs, negative quantities, header totals that don't match their lines, duplicate customers."""
import argparse
import csv
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AS_OF = date(2026, 12, 9)
CITIES = ["Pune", "Mumbai", "Nashik", "Nagpur", "Thane", "Kolhapur", "Aurangabad", "Satara"]
KINDS = ["Traders", "Distributors", "Retail", "Mart", "Enterprises", "Stores", "Wholesale", "Agencies"]
ITEMS = ["Basmati Rice 25kg", "Sunflower Oil 15L", "Toor Dal 30kg", "Sugar 50kg", "Atta 10kg",
         "Tea 1kg", "Detergent 5kg", "Soap Carton", "Biscuits Carton", "Salt 25kg", "Ghee 15kg",
         "Besan 30kg", "Poha 25kg", "Jaggery 30kg", "Coffee 500g", "Spices Kit", "Rava 25kg",
         "Groundnut Oil 15L", "Moong Dal 30kg", "Chana 30kg"]


def money(rng, rupees: float) -> str:
    fmt = rng.random()
    if fmt < 0.4:
        return f"{rupees:.2f}"
    if fmt < 0.65:
        return f"₹{rupees:,.2f}"
    if fmt < 0.85:
        return f"INR {rupees:,.2f}"
    return f"Rs. {rupees:.2f}"


def fmt_date(rng, d: date) -> str:
    r = rng.random()
    if r < 0.6:
        return d.isoformat()
    if r < 0.85:
        return d.strftime("%d/%m/%Y")
    return d.strftime("%d-%b-%Y")


def generate(out_dir: Path, seed: int = 42, n_orders: int = 400) -> dict:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)

    customers = []
    for i in range(1, 41):
        name = f"{rng.choice(CITIES)} {rng.choice(KINDS)} {i}"
        limit = rng.choice([300000, 500000, 750000, 1000000, 1500000])
        customers.append([f"C{i:03d}", name, money(rng, limit)])
    cust_rows = customers + [
        [" c005 ", customers[4][1].upper(), customers[4][2]],   # duplicate with whitespace/case
        ["C012", customers[11][1], customers[11][2]],           # exact duplicate
        ["C041", "", "500000"],                                 # missing name
    ]

    products = []
    for i, item in enumerate(ITEMS, start=1):
        products.append([f"P-{1000 + i}", item, round(rng.uniform(150, 4500), 2)])
    prod_rows = [[p[0], p[1], money(rng, p[2])] for p in products]

    orders, lines = [], []
    start = date(2025, 1, 1)
    span = (date(2026, 11, 30) - start).days
    for n in range(n_orders):
        order_no = f"ORD-{10001 + n}"
        d = start + timedelta(days=rng.randint(0, span))
        cust = rng.choice(customers)[0]
        total = 0.0
        for _ in range(rng.randint(1, 4)):
            sku, _, price = rng.choice(products)
            qty = rng.randint(1, 40)
            total += qty * price
            lines.append([order_no, sku, qty, f"{price:.2f}"])
        age = (AS_OF - d).days
        r = rng.random()
        if r < 0.05:
            status = "CANCELLED"
        elif age < 45:
            status = "OPEN" if r < 0.35 else ("INVOICED" if r < 0.85 else "PAID")
        elif age < 150:
            status = "INVOICED" if r < 0.45 else "PAID"
        else:
            status = "INVOICED" if r < 0.08 else "PAID"
        paid = ""
        if status == "PAID":
            pd_ = min(d + timedelta(days=rng.randint(7, 75)), AS_OF)
            paid = pd_.isoformat()
        status_txt = rng.choice([status, status.lower(), status.title() + " "])
        orders.append([order_no, cust, fmt_date(rng, d), status_txt, money(rng, round(total, 2)), paid])

    # --- inject problems (each index chosen from the fixed-seed RNG) ---
    idx = rng.sample(range(n_orders), 40)
    for i in idx[0:6]:
        orders[i][2] = rng.choice(["31/02/2025", "", "N/A", "2025-13-01", "00-00-0000", "TBD"])
    for i in idx[6:11]:
        orders[i][4] = rng.choice(["TBD", "", "see email", "#VALUE!", "--"])
    for i in idx[11:16]:
        orders[i][1] = rng.choice(["C999", "C404", "WALKIN"])
    for i in idx[16:20]:                       # header total doesn't match lines
        orders[i][4] = f"{float(orders[i][4].replace('₹', '').replace('INR', '').replace('Rs.', '').replace(',', '')) + rng.choice([100, 250.5, 999]):.2f}"
    for i in idx[20:35]:                       # exact duplicate rows (re-exported)
        orders.append(list(orders[i]))
    for i in idx[35:38]:                       # conflicting duplicates: same order_no, different total
        clash = list(orders[i])
        clash[4] = "12345.00"
        orders.append(clash)
    for k in range(12):                        # orphan lines (order never exported)
        sku, _, price = rng.choice(products)
        lines.append([f"ORD-9{k:04d}", sku, rng.randint(1, 10), f"{price:.2f}"])
    for i in idx[0:4]:                         # junk extra lines on real orders (not in header total)
        lines.append([orders[i][0], "P-9999", 5, "100.00"])
    for i in idx[4:7]:
        lines.append([orders[i][0], products[0][0], -3, f"{products[0][2]:.2f}"])
    for i in idx[7:10]:                        # duplicated line rows
        first = next(l for l in lines if l[0] == orders[i][0])
        lines.append(list(first))
    rng.shuffle(orders)

    def write(name, header, rows):
        with open(out_dir / name, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)

    write("legacy_customers.csv", ["CUST_CODE", "CUST_NAME", "CREDIT_LIMIT"], cust_rows)
    write("legacy_products.csv", ["SKU", "DESCRIPTION", "LIST_PRICE"], prod_rows)
    write("legacy_orders.csv", ["ORDER_NO", "CUST_CODE", "ORDER_DATE", "STATUS", "ORDER_TOTAL", "PAID_DATE"], orders)
    write("legacy_order_lines.csv", ["ORDER_NO", "SKU", "QTY", "UNIT_PRICE"], lines)
    return {"customers": len(cust_rows), "products": len(prod_rows), "orders": len(orders), "lines": len(lines)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "data" / "legacy"))
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    print(generate(Path(args.out), args.seed))
