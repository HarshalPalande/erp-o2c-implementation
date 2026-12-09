"""AI-assisted migration mapping: propose legacy-column -> target-field mappings with confidence scores.

Offline and deterministic. Two signals are blended:
  1. NAME similarity: abbreviation expansion (cust->customer, dt->date, ...) then character-trigram TF-IDF cosine
     and difflib ratio against a short description of each target field.
  2. VALUE profiling: what the column's values actually look like (date / money / integer / code / status / text),
     compared with the type the target field expects.
confidence = 0.55 * name + 0.45 * profile. Below --threshold a mapping is flagged `needs_review`; the migration
refuses to run on unresolved mappings, so a human decision (config/mapping_overrides.json) is always in the loop.

Optional LLM hook: if OPENAI_API_KEY is set, columns needing review are sent to an OpenAI-compatible chat endpoint
(OPENAI_BASE_URL, OPENAI_MODEL) and the answer is stored as `llm_suggestion` only. It never changes a mapping.
Without a key the hook is skipped. No LLM output is produced or used in this repository's committed results.

Usage: python scripts/ai_field_mapper.py --legacy data/legacy [--overrides config/mapping_overrides.json]
"""
import argparse
import csv
import difflib
import json
import math
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# target entity -> field -> (expected value type, required, description used for name matching)
TARGETS = {
    "customers": {
        "code": ("code", True, "customer code number id account client"),
        "name": ("text", True, "customer name client party company"),
        "credit_limit": ("money", True, "customer credit limit amount inr"),
    },
    "products": {
        "sku": ("code", True, "product item sku code number"),
        "name": ("text", True, "product item description name"),
        "unit_price": ("money", True, "product item list price amount"),
    },
    "orders": {
        "order_no": ("code", True, "sales order number document id"),
        "customer_code": ("code", True, "customer code number id account client"),
        "order_date": ("date", True, "order date"),
        "status": ("status", True, "order status state"),
        "total": ("money", True, "order total amount value"),
        "paid_date": ("date", False, "payment paid date"),
    },
    "order_lines": {
        "order_no": ("code", True, "sales order number document id"),
        "sku": ("code", True, "product item sku code number"),
        "qty": ("int", True, "order line quantity ordered units"),
        "unit_price": ("money", True, "order line unit price rate per unit"),
    },
}

ABBR = {"cust": "customer", "custno": "customer number", "nm": "name", "dt": "date", "amt": "amount",
        "prc": "price", "prce": "price", "cr": "credit", "ord": "order", "so": "sales order", "desc": "description",
        "qty": "quantity", "no": "number", "num": "number", "nbr": "number", "lmt": "limit", "stat": "status",
        "sts": "status", "pymt": "payment", "pmt": "payment", "tot": "total", "ttl": "total", "itm": "item",
        "prod": "product", "inr": "", "rs": "", "val": "value", "cd": "code", "id": "id", "pay": "payment"}

COMPAT = {  # expected type -> {detected profile: score}
    "code": {"code": 1.0, "text": 0.4, "int": 0.4},
    "text": {"text": 1.0, "code": 0.3},
    "money": {"money": 1.0, "int": 0.7},
    "int": {"int": 1.0, "money": 0.4},
    "date": {"date": 1.0},
    "status": {"status": 1.0, "text": 0.5},
}


def tokens(col: str) -> list[str]:
    col = re.sub(r"([a-z])([A-Z])", r"\1 \2", col)
    out = []
    for t in re.split(r"[^A-Za-z]+", col.lower()):
        if t:
            out.extend(ABBR.get(t, t).split())
    return out


def trigrams(text: str) -> Counter:
    s = f"  {text} "
    return Counter(s[i:i + 3] for i in range(len(s) - 2))


class NameModel:
    """Character-trigram TF-IDF over the descriptions of all target fields."""
    def __init__(self):
        self.docs = {(e, f): " ".join(f.split("_") + [e.replace("_", " ")] + d.split())
                     for e, fs in TARGETS.items() for f, (_, _, d) in fs.items()}
        grams = {k: trigrams(v) for k, v in self.docs.items()}
        n = len(grams)
        df = Counter(g for c in grams.values() for g in c)
        self.idf = {g: math.log((1 + n) / (1 + c)) + 1 for g, c in df.items()}
        self.vecs = {k: self._vec(c) for k, c in grams.items()}

    def _vec(self, counts: Counter) -> dict:
        v = {g: c * self.idf.get(g, 1.0) for g, c in counts.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {g: x / norm for g, x in v.items()}

    def score(self, column: str, entity: str, field: str) -> float:
        q = " ".join(tokens(column))
        qv = self._vec(trigrams(q))
        tv = self.vecs[(entity, field)]
        cos = sum(x * tv.get(g, 0.0) for g, x in qv.items())
        ratio = difflib.SequenceMatcher(None, q, self.docs[(entity, field)]).ratio()
        key_ratio = difflib.SequenceMatcher(None, q, " ".join(field.split("_"))).ratio()
        return min(1.0, 0.6 * cos + 0.2 * ratio + 0.2 * key_ratio + 0.15 * (set(q.split()) >= set(field.split("_"))))


DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4}|\d{2}-[A-Za-z]{3}-\d{4})$")
MONEY_RE = re.compile(r"^(₹|INR\s?|Rs\.?\s?)?\d{1,3}(,\d{2,3})*(\.\d{1,2})?$|^(₹|INR\s?|Rs\.?\s?)?\d+\.\d{1,2}$")
CODE_RE = re.compile(r"^[A-Za-z]{1,6}[-_ ]?\d{2,}$")


def profile_column(values: list[str]) -> dict:
    vals = [v.strip() for v in values if v is not None and v.strip()]
    n = len(vals) or 1
    frac = {
        "date": sum(bool(DATE_RE.match(v)) for v in vals) / n,
        "code": sum(bool(CODE_RE.match(v)) for v in vals) / n,
        "int": sum(bool(re.fullmatch(r"-?\d+", v)) for v in vals) / n,
        "money": sum(bool(MONEY_RE.match(v)) and not re.fullmatch(r"\d+", v) for v in vals) / n,
    }
    distinct = {v.lower() for v in vals}
    frac["status"] = 1.0 if len(distinct) <= 8 and all(v.isalpha() for v in distinct) and len(vals) > 20 else 0.0
    detected = "text"
    for t in ("date", "code", "status", "money", "int"):
        if frac[t] >= 0.6:
            detected = t
            break
    return {"detected": detected, "fractions": {k: round(v, 2) for k, v in frac.items()},
            "distinct": len(distinct), "empty_pct": round(100 * (1 - len(vals) / (len(values) or 1)), 1),
            "examples": sorted(set(vals))[:3]}


def propose(columns: dict[str, list[str]], model: NameModel | None = None, threshold: float = 0.65) -> dict:
    """columns: header -> values. Returns the best entity and a 1:1 column->field assignment with confidences."""
    model = model or NameModel()
    profiles = {c: profile_column(v) for c, v in columns.items()}
    best = None
    for entity, fields in TARGETS.items():
        cand = []
        for col, prof in profiles.items():
            for field, (ftype, _, _) in fields.items():
                ns = model.score(col, entity, field)
                ps = COMPAT[ftype].get(prof["detected"], 0.0)
                cand.append((0.55 * ns + 0.45 * ps, ns, ps, col, field))
        cand.sort(reverse=True)
        used_c, used_f, assign = set(), set(), {}
        for conf, ns, ps, col, field in cand:
            if col in used_c or field in used_f:
                continue
            used_c.add(col)
            used_f.add(field)
            assign[col] = (field, conf, ns, ps)
        entity_score = sum(a[1] for a in assign.values()) / max(len(fields), len(columns))
        if best is None or entity_score > best[1]:
            best = (entity, entity_score, assign, cand)
    entity, entity_score, assign, cand = best
    out = {}
    for col in columns:
        if col not in assign:
            out[col] = {"target": None, "confidence": 0.0, "status": "unmapped", "profile": profiles[col]["detected"],
                        "examples": profiles[col]["examples"]}
            continue
        field, conf, ns, ps = assign[col]
        alts = [{"target": f, "confidence": round(c, 3)} for c, _, _, cc, f in cand if cc == col and f != field][:2]
        out[col] = {"target": field, "confidence": round(conf, 3), "name_score": round(ns, 3),
                    "profile_score": round(ps, 3), "profile": profiles[col]["detected"],
                    "examples": profiles[col]["examples"], "alternatives": alts,
                    "status": "auto" if conf >= threshold else "needs_review"}
    return {"entity": entity, "entity_confidence": round(entity_score, 3), "columns": out}


def llm_suggest(column: str, examples: list[str], entity: str, llm_call=None) -> str | None:
    """Optional hook. Returns a suggested target field, or None when skipped. Never auto-applied."""
    key = os.environ.get("OPENAI_API_KEY")
    if llm_call is None and not key:
        return None
    prompt = (f"Legacy column '{column}' with example values {examples}. Target entity '{entity}' has fields "
              f"{list(TARGETS[entity])}. Answer with exactly one field name or NONE.")
    if llm_call is None:
        import httpx
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")

        def llm_call(p):
            r = httpx.post(f"{base}/chat/completions", timeout=20,
                           headers={"Authorization": f"Bearer {key}"},
                           json={"model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                                 "messages": [{"role": "user", "content": p}], "temperature": 0})
            return r.json()["choices"][0]["message"]["content"]
    try:
        ans = llm_call(prompt).strip().strip("'\".")
    except Exception:
        return None
    return ans if ans in TARGETS[entity] else None


def read_columns(path: Path, sample: int = 2000) -> dict[str, list[str]]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))[:sample]
    return {h: [r[h] for r in rows] for h in (rows[0].keys() if rows else [])}


def build_spec(legacy_dir: Path, overrides: dict | None = None, threshold: float = 0.65, llm_call=None) -> dict:
    model, overrides = NameModel(), overrides or {}
    files, review, reviewed = {}, 0, 0
    for path in sorted(legacy_dir.glob("legacy_*.csv")):
        res = propose(read_columns(path), model, threshold)
        for col, m in res["columns"].items():
            ov = overrides.get(path.name, {}).get(col)
            if ov:
                m["proposed_target"], m["target"], m["status"] = m["target"], ov, "reviewed"
            reviewed += m["status"] == "reviewed"
            if m["status"] == "needs_review":
                m["llm_suggestion"] = llm_suggest(col, m["examples"], res["entity"], llm_call)
                review += 1
        files[path.name] = res
    return {"threshold": threshold, "llm_hook": "used" if (llm_call or os.environ.get("OPENAI_API_KEY")) else "skipped (no key)",
            "files": files, "needs_review": review, "reviewed": reviewed}


def unresolved(spec: dict) -> list[str]:
    """Required target fields with no usable (auto/reviewed) mapping, plus any pending needs_review columns."""
    problems = []
    for fname, res in spec["files"].items():
        ok = {m["target"] for m in res["columns"].values() if m["status"] in ("auto", "reviewed")}
        for col, m in res["columns"].items():
            if m["status"] == "needs_review":
                problems.append(f"{fname}: column '{col}' -> '{m['target']}' (confidence {m['confidence']}) needs review")
        for field, (_, required, _) in TARGETS[res["entity"]].items():
            if required and field not in ok:
                problems.append(f"{fname}: required field '{res['entity']}.{field}' has no confirmed mapping")
    return problems


def column_map(spec: dict, filename: str) -> dict[str, str]:
    """legacy header -> target field, for confirmed mappings only."""
    return {c: m["target"] for c, m in spec["files"][filename]["columns"].items()
            if m["status"] in ("auto", "reviewed") and m["target"]}


def write_report(spec: dict, path: Path) -> None:
    md = ["# AI-assisted field mapping report", "",
          f"Deterministic offline model (name TF-IDF/difflib + value profiling). Review threshold {spec['threshold']}. "
          f"LLM hook: {spec['llm_hook']}. Columns flagged for human review: **{spec['needs_review'] + spec.get('reviewed', 0)}** (still pending: {spec['needs_review']}, confirmed by reviewer: {spec.get('reviewed', 0)}).", ""]
    for fname, res in spec["files"].items():
        md += [f"## {fname} -> `{res['entity']}` (entity confidence {res['entity_confidence']})", "",
               "| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |",
               "|---|---|---|---|---|---|---|---|"]
        for col, m in res["columns"].items():
            tgt = m["target"] or "-"
            if m.get("proposed_target") and m["proposed_target"] != m["target"]:
                tgt += f" (model proposed `{m['proposed_target']}`)"
            md.append(f"| `{col}` | `{tgt}` | {m['confidence']} | {m.get('name_score', '-')} | {m.get('profile_score', '-')} | "
                      f"{m['profile']} | {m['status']} | {', '.join(m['examples'])} |")
        md.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(md) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--legacy", default=str(ROOT / "data" / "legacy"))
    ap.add_argument("--overrides", default=None, help="JSON {file: {legacy_col: target_field}} = human review decisions")
    ap.add_argument("--threshold", type=float, default=0.65)
    ap.add_argument("--out", default=str(ROOT / "reports" / "mapping_spec.json"))
    ap.add_argument("--report", default=str(ROOT / "reports" / "mapping_report.md"))
    a = ap.parse_args()
    ov = json.loads(Path(a.overrides).read_text()) if a.overrides and Path(a.overrides).exists() else {}
    spec = build_spec(Path(a.legacy), ov, a.threshold)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")
    write_report(spec, Path(a.report))
    total = sum(len(r["columns"]) for r in spec["files"].values())
    by = Counter(m["status"] for r in spec["files"].values() for m in r["columns"].values())
    print(f"mapped {total} columns: {dict(by)}; LLM hook: {spec['llm_hook']}")
    for p in unresolved(spec):
        print("  REVIEW:", p)
    return 0 if not unresolved(spec) else 2


if __name__ == "__main__":
    sys.exit(main())
