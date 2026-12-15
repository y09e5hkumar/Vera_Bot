"""In-memory, versioned, idempotent context store + conversation state + tick planner."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from .compose import compose, priority, CUSTOMER_KINDS
from .facts import parse_dt, humanize

SCOPES = ("category", "merchant", "customer", "trigger")
MAX_ACTIONS = 20


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.started = time.time()
        self.reset()

    def reset(self):
        self.ctx: dict[tuple[str, str], dict] = {}
        self.conversations: dict[str, dict] = {}
        self.mstate: dict[str, dict] = {}
        self.sent_keys: set[str] = set()
        self.now = None

    # ------------------------------------------------------------------ contexts
    def put(self, scope, cid, version, payload):
        with self.lock:
            cur = self.ctx.get((scope, cid))
            if cur and cur["version"] >= version:
                return False, cur["version"]             # same or older version: no-op, 409 per spec
            self.ctx[(scope, cid)] = {"version": version, "payload": payload}
            return True, version

    def get(self, scope, cid):
        if not cid:
            return None
        e = self.ctx.get((scope, cid))
        return e["payload"] if e else None

    def counts(self):
        out = {s: 0 for s in SCOPES}
        for (s, _) in self.ctx:
            out[s] = out.get(s, 0) + 1
        return out

    # ------------------------------------------------------------------ merchants / conversations
    def merchant_state(self, mid):
        return self.mstate.setdefault(mid or "_", {"auto_counts": {}, "opted_out": False})

    def opt_out(self, mid):
        self.merchant_state(mid)["opted_out"] = True

    def new_conversation(self, conv_id, mid, cid, trigger_id, kind, send_as, offer_line=None, why_line=None):
        conv = {"conversation_id": conv_id, "merchant_id": mid, "customer_id": cid, "trigger_id": trigger_id,
                "kind": kind, "send_as": send_as, "bodies": [], "turns": [], "bot_turns": 0,
                "delivered": False, "closed": False, "offer_line": offer_line, "why_line": why_line}
        self.conversations[conv_id] = conv
        return conv

    # ------------------------------------------------------------------ tick planning
    def plan_tick(self, now_s, trigger_ids):
        with self.lock:
            self.now = parse_dt(now_s) or datetime.now(timezone.utc)
            cands = []
            for tid in trigger_ids or []:
                trg = self.get("trigger", tid)
                if not trg:
                    continue
                trg = dict(trg)
                trg.setdefault("id", tid)
                mid = trg.get("merchant_id") or (trg.get("payload") or {}).get("merchant_id")
                merchant = self.get("merchant", mid)
                if not merchant:
                    continue  # never compose for a merchant we hold no context for
                category = self.get("category", merchant.get("category_slug") or (trg.get("payload") or {}).get("category"))
                if not category:
                    continue
                if self.merchant_state(mid)["opted_out"]:
                    continue
                cid = trg.get("customer_id")
                customer = self.get("customer", cid) if cid else None
                out = compose(category, merchant, trg, customer, now=self.now)
                if out["suppression_key"] in self.sent_keys:
                    continue
                recipient = (out["send_as"], cid if out["send_as"] != "vera" else mid)
                cands.append((priority(trg), tid, trg, mid, cid if out["send_as"] != "vera" else None, out, recipient))

            # one message per recipient per tick: keep the highest-priority signal
            cands.sort(key=lambda x: (-x[0], x[1]))
            chosen, used = [], set()
            for cand in cands:
                if cand[6] in used:
                    continue
                used.add(cand[6])
                chosen.append(cand)
                if len(chosen) >= MAX_ACTIONS:
                    break
            deferred = {c[3]: [] for c in chosen}
            for cand in cands:
                if cand not in chosen and cand[3] in deferred and cand[6][0] == "vera":
                    deferred[cand[3]].append(cand[2].get("kind"))

            actions = []
            for pr, tid, trg, mid, cid, out, recipient in chosen:
                conv_id = f"conv_{tid}" + (f"_{cid}" if cid else "")
                conv_id = conv_id.replace(" ", "_")
                base, n = conv_id, 2
                while conv_id in self.conversations:  # spec: a tick must never reuse a conversation_id
                    conv_id, n = f"{base}_{n}", n + 1
                why = out["rationale"]
                if out["send_as"] == "vera" and deferred.get(mid):
                    why += f" Chose this over {', '.join(sorted(set(deferred[mid])))} for the same merchant this tick (higher urgency/impact)."
                offer_line = _offer_line(out["body"])
                self.new_conversation(conv_id, mid, cid, tid, trg.get("kind"), out["send_as"],
                                      offer_line=offer_line, why_line=_why_line(out["body"]))
                self.conversations[conv_id]["bodies"].append(out["body"])
                self.conversations[conv_id]["bot_turns"] = 1
                self.sent_keys.add(out["suppression_key"])
                actions.append({
                    "conversation_id": conv_id,
                    "merchant_id": mid,
                    "customer_id": cid,
                    "send_as": out["send_as"],
                    "trigger_id": tid,
                    "template_name": out["template_name"],
                    "template_params": out["template_params"],
                    "body": out["body"],
                    "cta": out["cta"],
                    "suppression_key": out["suppression_key"],
                    "rationale": why,
                })
            return actions


def _offer_line(body: str) -> str:
    """Extract the 'what YES does' phrase from the composed CTA sentence, for follow-up turns."""
    import re
    m = re.search(r"Want me to ([^?]+)\?", body)
    if m:
        return m.group(1).strip()
    m = re.search(r"([^.?!]+?) kar doon\?", body)
    if m:
        return m.group(1).strip().split(": ")[-1]
    return "set it up"


def _why_line(body: str) -> str:
    import re
    parts = re.split(r"(?<=[.!?])\s+", body)
    return parts[1] if len(parts) > 2 else parts[0]
