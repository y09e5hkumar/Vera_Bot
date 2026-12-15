#!/usr/bin/env python3
"""Walk through full conversations against a running bot (BOT_URL, default localhost:8080)."""
import json, os, sys
from pathlib import Path
from urllib import request
BOT = os.environ.get("BOT_URL", "http://localhost:8080").rstrip("/")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vera.paths import EXPANDED as EX
L = lambda p: json.load(open(p))
def call(path, body):
    r = request.urlopen(request.Request(BOT + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}), timeout=15)
    return json.loads(r.read())
def push(scope, cid, payload, v=1):
    try:
        call("/v1/context", {"scope": scope, "context_id": cid, "version": v, "payload": payload, "delivered_at": "2026-04-26T10:00:00Z"})
    except Exception:
        pass  # 409 = already have this version
def convo(tid, replies, role="merchant"):
    t = L(EX / "triggers" / f"{tid}.json"); m = L(EX / "merchants" / f"{t['merchant_id']}.json")
    push("category", m["category_slug"], L(EX / "categories" / f"{m['category_slug']}.json"))
    push("merchant", m["merchant_id"], m)
    if t.get("customer_id"): push("customer", t["customer_id"], L(EX / "customers" / f"{t['customer_id']}.json"))
    push("trigger", tid, t)
    acts = call("/v1/tick", {"now": "2026-04-26T10:30:00Z", "available_triggers": [tid]})["actions"]
    print(f"\n######## {tid}")
    if not acts: print("(no action)"); return
    a = acts[0]; print(f"VERA [{a['send_as']}]: {a['body']}")
    for i, msg in enumerate(replies, 2):
        print(f"  {role.upper()}: {msg}")
        r = call("/v1/reply", {"conversation_id": a["conversation_id"], "merchant_id": a["merchant_id"], "customer_id": a.get("customer_id"),
                               "from_role": role, "message": msg, "received_at": "2026-04-26T10:40:00Z", "turn_number": i})
        print(f"VERA <{r['action']}>: {r.get('body') or ''}{' wait=' + str(r.get('wait_seconds')) if r.get('wait_seconds') else ''}  // {r['rationale'][:90]}")
        if r["action"] == "end": break
if __name__ == "__main__":
    convo("trg_001_research_digest_dentists", ["Yes please send the abstract", "CONFIRM", "thanks"])
    convo("trg_013_corporate_thali_planning", ["kitna time lagega setup mein?", "haan theek hai, kar do"])
    convo("trg_005_renewal_due_bharat", ["How much is it?", "busy right now, tomorrow"])
    convo("trg_008_curious_ask_studio11", ["Balayage mostly, and keratin", "ok"])
    convo("trg_018_supply_atorvastatin_recall", ["yes"])
    convo("trg_003_recall_due_priya", ["1"], role="customer")
    convo("trg_009_winback_glamour", ["You idiot, can you file my GST?", "not interested"])
