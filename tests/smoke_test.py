#!/usr/bin/env python3
"""Endpoint smoke test: replays the request sequence of judge_simulator.py's scenarios
(warmup, phase2_short, auto_reply_hell, intent_transition, hostile, full_evaluation)
against a running bot and checks contract + behaviour. No scoring.

    python server.py &          # in one terminal
    python tests/smoke_test.py  # BOT_URL defaults to http://localhost:8080
"""
import json, os, re, sys
from datetime import datetime, timezone
from pathlib import Path
from urllib import request, error

BOT = os.environ.get("BOT_URL", "http://localhost:8080").rstrip("/")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vera.paths import DATASET as DS
REQ = ["conversation_id", "merchant_id", "send_as", "trigger_id", "body", "cta", "suppression_key", "rationale"]
fails = []


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = request.Request(BOT + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        r = request.urlopen(req, timeout=15)
        return r.status, json.loads(r.read())
    except error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load():
    cats = {json.load(open(f))["slug"]: json.load(open(f)) for f in (DS / "categories").glob("*.json")}
    m = {x["merchant_id"]: x for x in json.load(open(DS / "merchants_seed.json"))["merchants"]}
    c = {x["customer_id"]: x for x in json.load(open(DS / "customers_seed.json"))["customers"]}
    t = {x["id"]: x for x in json.load(open(DS / "triggers_seed.json"))["triggers"]}
    return cats, m, c, t


def check_action(a):
    for k in REQ:
        check(k in a, f"action has '{k}'")
    check(bool(a.get("body")), "body non-empty")
    check(not re.search(r"https?://|www\.", a.get("body", "")), "no URL in body")
    check(a.get("send_as") in ("vera", "merchant_on_behalf"), "send_as valid")


def main():
    cats, ms, cs, ts = load()
    print("== warmup")
    s, h = call("GET", "/v1/healthz"); check(s == 200 and h.get("status") == "ok", "healthz 200")
    s, md = call("GET", "/v1/metadata"); check(s == 200 and "team_name" in md, "metadata 200")
    for slug, cat in cats.items():
        s, r = call("POST", "/v1/context", {"scope": "category", "context_id": slug, "version": 1, "payload": cat, "delivered_at": now()})
        check(r.get("accepted"), f"category/{slug} accepted")
    for mid, m in ms.items():
        s, r = call("POST", "/v1/context", {"scope": "merchant", "context_id": mid, "version": 1, "payload": m, "delivered_at": now()})
    s, r = call("POST", "/v1/context", {"scope": "merchant", "context_id": "m_001_drmeera_dentist_delhi", "version": 1, "payload": ms["m_001_drmeera_dentist_delhi"], "delivered_at": now()})
    check(s == 409 and r.get("reason") == "stale_version", "same version re-push -> 409 stale_version")
    s, r = call("POST", "/v1/context", {"scope": "bogus", "context_id": "x", "version": 1, "payload": {}, "delivered_at": now()})
    check(s == 400, "invalid scope -> 400")

    print("== phase2_short (first 3 seed triggers, no customers pushed)")
    trigs = list(ts)[:3]
    for tid in trigs:
        call("POST", "/v1/context", {"scope": "trigger", "context_id": tid, "version": 1, "payload": ts[tid], "delivered_at": now()})
    s, r = call("POST", "/v1/tick", {"now": now(), "available_triggers": trigs})
    acts = r.get("actions", [])
    check(s == 200 and len(acts) >= 1, f"tick returned {len(acts)} action(s)")
    for a in acts:
        check_action(a)
        print("     >", a["trigger_id"], "|", a["body"][:140])
    s, r = call("POST", "/v1/tick", {"now": now(), "available_triggers": trigs})
    check(not any(a["trigger_id"] == acts[0]["trigger_id"] for a in r.get("actions", [])), "same suppression_key not re-sent next tick")

    mid = list(ms)[0]
    print("== auto_reply_hell (judge uses a new conversation_id each turn)")
    auto = "Thank you for contacting us! Our team will respond shortly."
    seq = []
    for i in range(1, 5):
        s, r = call("POST", "/v1/reply", {"conversation_id": f"conv_auto_{i}", "merchant_id": mid, "customer_id": None,
                                          "from_role": "merchant", "message": auto, "received_at": now(), "turn_number": i + 1})
        seq.append(r.get("action"))
        if r.get("action") == "end":
            break
    print("     actions:", seq)
    check("end" in seq, "bot ends after repeated auto-replies")

    print("== intent_transition")
    s, r = call("POST", "/v1/reply", {"conversation_id": "conv_intent_1", "merchant_id": mid, "customer_id": None,
                                      "from_role": "merchant", "message": "Ok lets do it. Whats next?", "received_at": now(), "turn_number": 2})
    b = (r.get("body") or "").lower()
    print("     >", (r.get("body") or "")[:300].replace("\n", " / "))
    qualifying = ["would you", "do you", "can you tell", "what if", "how about"]
    actioning = ["done", "sending", "draft", "here", "confirm", "proceed", "next"]
    check(r.get("action") == "send" and any(w in b for w in actioning) and not any(w in b for w in qualifying), "switched to ACTION mode")

    print("== hostile")
    s, r = call("POST", "/v1/reply", {"conversation_id": "conv_hostile", "merchant_id": mid, "customer_id": None,
                                      "from_role": "merchant", "message": "Stop messaging me. This is useless spam.", "received_at": now(), "turn_number": 2})
    check(r.get("action") == "end", "hostile -> end")
    s, r = call("POST", "/v1/tick", {"now": now(), "available_triggers": trigs})
    check(not any(a["merchant_id"] == mid for a in r.get("actions", [])), "opted-out merchant gets no more ticks")

    print("== off-topic curveball (new merchant)")
    m2 = list(ms)[2]
    s, r = call("POST", "/v1/reply", {"conversation_id": "conv_gst", "merchant_id": m2, "customer_id": None, "from_role": "merchant",
                                      "message": "Btw can you also help me with my GST filing this month?", "received_at": now(), "turn_number": 2})
    print("     >", r.get("body"))
    check(r.get("action") == "send" and "gst" not in (r.get("body") or "").lower().replace("gst filing", ""), "off-topic declined + redirected")

    print("== full_evaluation (all seed triggers, batches of 5)")
    for tid, t in ts.items():
        call("POST", "/v1/context", {"scope": "trigger", "context_id": tid, "version": 1, "payload": t, "delivered_at": now()})
    tids, total = list(ts), 0
    for i in range(0, len(tids), 5):
        s, r = call("POST", "/v1/tick", {"now": now(), "available_triggers": tids[i:i + 5]})
        for a in r.get("actions", []):
            total += 1
            check_action(a)
    print(f"     {total} actions across {len(tids)} triggers")
    s, h = call("GET", "/v1/healthz")
    print("     contexts_loaded:", h.get("contexts_loaded"))

    print(f"\n{'ALL CHECKS PASSED' if not fails else str(len(fails)) + ' FAILURES'}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
