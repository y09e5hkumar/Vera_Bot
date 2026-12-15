"""Compose every trigger in expanded/ (100) and run hard checks:
determinism, required keys, no URL, no taboo words, no template leaks, number provenance."""
import json, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from vera.compose import compose
from vera.paths import EXPANDED as EX
L = lambda p: json.load(open(p))
cats = {p.stem: L(p) for p in (EX / "categories").glob("*.json")}
issues, n = [], 0
for tp in sorted((EX / "triggers").glob("*.json")):
    t = L(tp)
    m = L(EX / "merchants" / f"{t['merchant_id']}.json")
    cat = cats[m["category_slug"]]
    cu = L(EX / "customers" / f"{t['customer_id']}.json") if t.get("customer_id") and (EX / "customers" / f"{t['customer_id']}.json").exists() else None
    a = compose(cat, m, t, cu); b = compose(cat, m, t, cu); n += 1
    body = a["body"]
    tag = f"{t['id']} ({t['kind']})"
    if a != b: issues.append((tag, "non-deterministic"))
    for k in ("body", "cta", "send_as", "suppression_key", "rationale"):
        if not a.get(k): issues.append((tag, f"missing {k}"))
    if re.search(r"https?://|www\.", body): issues.append((tag, "URL"))
    if re.search(r"\bNone\b|\{|\}|\bnan\b|\[\]|''", body): issues.append((tag, "template leak: " + body[:120]))
    for tb in cat["voice"].get("vocab_taboo", []):
        if tb.split(" (")[0].lower() in body.lower(): issues.append((tag, "taboo " + tb))
    for q in ["would you", "do you", "what if", "how about"]:
        pass
    # number provenance: every number in body must appear in the input contexts, or be a derived value we allow
    src = json.dumps([cat, m, t, cu], ensure_ascii=False)
    src_nums = set(re.findall(r"\d+(?:\.\d+)?", src.replace(",", "")))
    for x in re.findall(r"\d[\d,]*(?:\.\d+)?", body):
        v = x.replace(",", "").rstrip(".")
        if v in src_nums: continue
        try: f = float(v)
        except ValueError: continue
        pcts = {str(round(float(s) * 100)) for s in src_nums if "." in s} | {str(round(float(s) * 100, 1)) for s in src_nums if "." in s}
        if v in pcts or v.rstrip("0").rstrip(".") in pcts: continue
        issues.append((tag, f"derived/unsourced number {x}"))
print(f"{n} triggers composed")
for i in issues: print("  ", *i)
