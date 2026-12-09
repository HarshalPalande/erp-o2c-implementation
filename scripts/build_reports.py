"""Run reports/*.sql against the database and build reports/dashboard.png + reports/dashboard.html."""
import argparse
import html
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db import connect  # noqa: E402

REPORTS = ["ar_ageing", "revenue_by_month", "top_customers", "dso"]


def run(conn, as_of: str) -> dict:
    out = {}
    for name in REPORTS:
        cur = conn.execute((ROOT / "reports" / f"{name}.sql").read_text(), {"as_of": as_of})
        cols = [d[0] for d in cur.description]
        out[name] = (cols, [tuple(r) for r in cur.fetchall()])
    return out


def lakh(x, _=None):
    return f"{x / 1e5:.0f}L"


def build(conn, as_of: str, out_dir: Path) -> dict:
    data = run(conn, as_of)
    fig, ax = plt.subplots(2, 2, figsize=(13, 8))
    fig.suptitle(f"Order-to-Cash dashboard (as of {as_of})", fontsize=15, fontweight="bold")

    cols, rows = data["revenue_by_month"]
    months = [r[0] for r in rows]
    ax[0, 0].bar(months, [r[2] for r in rows], label="Invoiced", color="#3b6ea5")
    ax[0, 0].plot(months, [r[3] for r in rows], label="Collected", color="#e07b39", marker="o", ms=3)
    ax[0, 0].set_title("Revenue invoiced vs cash collected (INR)")
    ax[0, 0].yaxis.set_major_formatter(lakh)
    ax[0, 0].tick_params(axis="x", rotation=70, labelsize=7)
    ax[0, 0].legend()

    cols, rows = data["ar_ageing"]
    ax[0, 1].bar([r[0][3:] for r in rows], [r[2] for r in rows], color="#c0504d")
    for i, r in enumerate(rows):
        ax[0, 1].text(i, r[2], f"{r[1]} inv", ha="center", va="bottom", fontsize=8)
    ax[0, 1].set_title("AR ageing: open balance by days past due (INR)")
    ax[0, 1].yaxis.set_major_formatter(lakh)

    cols, rows = data["top_customers"]
    ax[1, 0].barh([r[0] for r in rows][::-1], [r[3] for r in rows][::-1], color="#4f8f5b")
    ax[1, 0].set_title("Top 10 customers by invoiced revenue (INR)")
    ax[1, 0].xaxis.set_major_formatter(lakh)

    cols, rows = data["dso"]
    open_ar, rev90, dso = rows[0]
    ax[1, 1].axis("off")
    ax[1, 1].text(0.5, 0.62, f"{dso} days", ha="center", fontsize=36, fontweight="bold", color="#3b6ea5")
    ax[1, 1].text(0.5, 0.45, "DSO (90-day window)", ha="center", fontsize=13)
    ax[1, 1].text(0.5, 0.25, f"Open AR ₹{open_ar:,.0f}  |  Revenue last 90d ₹{rev90:,.0f}", ha="center", fontsize=11)
    fig.tight_layout()
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_dir / "dashboard.png", dpi=110)
    plt.close(fig)

    parts = [f"<html><head><meta charset='utf-8'><title>O2C dashboard</title><style>body{{font-family:Arial;margin:24px}}"
             f"table{{border-collapse:collapse;margin-bottom:24px}}td,th{{border:1px solid #ccc;padding:4px 8px;font-size:13px}}"
             f"th{{background:#eef}}</style></head><body><h1>Order-to-Cash dashboard</h1><p>As of {as_of}. "
             f"Generated from <code>reports/*.sql</code>.</p><img src='dashboard.png' width='100%'>"]
    for name, (cols, rows) in data.items():
        parts.append(f"<h2>{name.replace('_', ' ').title()}</h2><table><tr>"
                     + "".join(f"<th>{html.escape(c)}</th>" for c in cols) + "</tr>")
        for r in rows:
            parts.append("<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in r) + "</tr>")
        parts.append("</table>")
    (out_dir / "dashboard.html").write_text("".join(parts) + "</body></html>", encoding="utf-8")
    return data


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--as-of", default="2026-12-09")
    a = ap.parse_args()
    d = build(connect(a.db), a.as_of, ROOT / "reports")
    print("AR ageing:", d["ar_ageing"][1])
    print("DSO:", d["dso"][1])
    print("Top customer:", d["top_customers"][1][0])
