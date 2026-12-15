"""Compose the 30 canonical test pairs (expanded/test_pairs.json) -> submission.jsonl."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from vera.compose import compose

def load(d):
    return json.load(open(d))

def main(out="submission.jsonl", show=True):
    from vera.paths import EXPANDED as ex
    pairs = load(ex / "test_pairs.json")["pairs"]
    lines = []
    for p in pairs:
        trg = load(ex / "triggers" / f"{p['trigger_id']}.json")
        mer = load(ex / "merchants" / f"{p['merchant_id']}.json")
        cat = load(ex / "categories" / f"{mer['category_slug']}.json")
        cus = load(ex / "customers" / f"{p['customer_id']}.json") if p.get("customer_id") else None
        r = compose(cat, mer, trg, cus)
        row = {"test_id": p["test_id"], "body": r["body"], "cta": r["cta"], "send_as": r["send_as"],
               "suppression_key": r["suppression_key"], "rationale": r["rationale"]}
        lines.append(row)
        if show:
            print(f"--- {p['test_id']} {trg['kind']} | {mer['merchant_id']} | {r['send_as']} | {r['cta']} | {len(r['body'])}ch")
            print(r["body"]); print()
    with open(ROOT / out, "w") as f:
        for row in lines:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

if __name__ == "__main__":
    main()
