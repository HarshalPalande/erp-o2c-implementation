"""Render README images from REAL pipeline output (no mock-ups):
  docs/img/dashboard.png       copy of reports/dashboard.png (drawn by build_reports.py from the SQL reports)
  docs/img/reconciliation.png  the tables in reports/reconciliation.md, drawn with matplotlib
  docs/img/run_all.png         the actual output of ./run_all.sh (data/run_all.log), terminal style
There is deliberately no CI screenshot: the CI badge in the README is the evidence for that."""
import argparse
import re
import shutil
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img"


def md_tables(md: str, wanted: list[str]) -> dict[str, list[list[str]]]:
    """Return {section title: rows} for the first markdown table under each '## <title>' heading."""
    out = {}
    for title in wanted:
        m = re.search(rf"^## {re.escape(title)}\s*\n(.*?)(?=^## |\Z)", md, re.S | re.M)
        rows = [[c.strip() for c in line.strip().strip("|").split("|")]
                for line in (m.group(1).splitlines() if m else []) if line.startswith("|") and not re.match(r"\|[-| ]+\|$", line)]
        out[title] = rows
    return out


def reconciliation_image(md_path: Path, out: Path) -> None:
    md = md_path.read_text(encoding="utf-8")
    result = re.search(r"\*\*Result: (.*?)\*\*", md).group(1)
    tables = md_tables(md, ["Control totals", "Amounts", "Rejected orders by reason"])
    sizes = [len(t) for t in tables.values()]
    fig, axes = plt.subplots(3, 1, figsize=(13, 1.2 + 0.34 * sum(sizes) + 0.45 * 3),
                             gridspec_kw={"height_ratios": [max(s, 2) for s in sizes]})
    fig.suptitle(f"Legacy migration reconciliation  |  {result}", fontsize=14, fontweight="bold", x=0.02, ha="left")
    for ax, (title, rows) in zip(axes, tables.items()):
        ax.axis("off")
        ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
        if not rows:
            continue
        widths = {"Control totals": [0.46, 0.07, 0.47], "Amounts": [0.5, 0.5], "Rejected orders by reason": [0.5, 0.15]}[title]
        tab = ax.table(cellText=rows[1:], colLabels=rows[0], colWidths=widths, loc="upper left", cellLoc="left")
        tab.auto_set_font_size(False)
        tab.set_fontsize(9.5)
        tab.scale(1, 1.45)
        for (r, c), cell in tab.get_celld().items():
            cell.set_edgecolor("#cccccc")
            if r == 0:
                cell.set_facecolor("#e8eef7")
                cell.set_text_props(fontweight="bold")
            elif rows[r][c] == "PASS":
                cell.set_facecolor("#e3f4e6")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(out, dpi=110)
    plt.close(fig)


KEEP = re.compile(r"^(== |ALL STEPS PASSED|mapping:|\d+ passed|\d+/\d+ data-quality|\d+ statistical|orders loaded|\[customer_b\] onboarded|"
                  r"wrote docs/|Reconciliation|checks )|reconciliation checks|passed")


def terminal_image(log_path: Path, out: Path) -> None:
    lines = [l.rstrip() for l in log_path.read_text(encoding="utf-8").splitlines()]
    shown = []
    for l in lines:
        if KEEP.search(l) and "[PASS]" not in l:
            shown.append(l if len(l) <= 118 else l[:115] + "...")
    shown = [f"$ ./run_all.sh"] + shown
    h = 0.5 + 0.235 * len(shown)
    fig = plt.figure(figsize=(12.5, h), facecolor="#1e1e2e")
    ax = fig.add_axes([0, 0, 1, 1])
    ax.axis("off")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, len(shown) + 1)
    for i, l in enumerate(shown):
        y = len(shown) - i + 0.2
        color = "#89b4fa" if l.startswith("==") else "#a6e3a1" if "ALL STEPS PASSED" in l or "passed" in l else "#f9e2af" if l.startswith("$") else "#cdd6f4"
        ax.text(0.015, y, l, family="DejaVu Sans Mono", fontsize=9.2, color=color, va="center")
    fig.savefig(out, dpi=110, facecolor=fig.get_facecolor())
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=str(ROOT / "data" / "run_all.log"))
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "reports" / "dashboard.png", OUT / "dashboard.png")
    reconciliation_image(ROOT / "reports" / "reconciliation.md", OUT / "reconciliation.png")
    if Path(a.log).exists():
        terminal_image(Path(a.log), OUT / "run_all.png")
    print("wrote docs/img/dashboard.png, reconciliation.png, run_all.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
