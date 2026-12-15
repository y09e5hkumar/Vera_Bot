"""Multi-turn reply handling: deterministic intent routing.

Order of checks matters:
  opt-out/hostile  ->  auto-reply  ->  not-interested  ->  later  ->  off-topic
  ->  commitment (action mode)  ->  question  ->  neutral
"""
from __future__ import annotations

import re

from .facts import Ctx, num, humanize
from .deliver import deliver

MAX_BOT_TURNS = 5

R_STOP = re.compile(r"\b(stop|unsubscribe|block|spam|don'?t (message|text|contact)|do not (message|text|contact)|leave me alone|"
                    r"band karo|mat bhejo|message mat|pareshan|useless|bothering|harass|report you)\b", re.I)
R_ABUSE = re.compile(r"\b(idiot|stupid|nonsense|bakwas|bloody|shut up|pagal|chutiya|bewakoof|rubbish|fraud|scam)\b", re.I)
R_AUTO = re.compile(r"(thank(s| you) for (contacting|reaching|your message|messaging)|we will get back|will get back to you|"
                    r"our team will (respond|reply|get back|contact)|currently (unavailable|closed|away)|automated (reply|message|assistant)|"
                    r"i am an automated|this is an auto|auto[- ]?reply|business hours are|out of office|"
                    r"aapki jaankari ke liye|aapki madad ke liye shukriya|hamari team tak|jald hi sampark)", re.I)
R_NOTINT = re.compile(r"\b(not interested|no thanks|no thank you|nahi chahiye|nahin chahiye|zarurat nahi|need nahi|"
                      r"not now,? not ever|we'?re fine|i'?m fine|don'?t need)\b", re.I)
R_LATER = re.compile(r"\b(busy|later|baad mein|baad me|in a meeting|call you back|kal baat|tomorrow|kal|next week|"
                     r"after some time|thodi der|abhi nahi)\b", re.I)
R_OFFTOPIC = re.compile(r"\b(gst|income tax|itr|tax filing|loan|insurance|ca\b|chartered accountant|electricity bill|"
                        r"bank account|passport|aadhaar|pan card|visa|legal notice|lawyer|court)\b", re.I)
R_YES = re.compile(r"^\s*(yes|yess+|yeah|yep|ya|haan|han|haa|ha|ji|ji haan|ok|okay|okk|k|sure|done|confirm|confirmed|go ahead|"
                   r"proceed|please do|do it|chalo|chalega|theek hai|thik hai|kar do|karo|bhej do|send|1|2)\b|"
                   r"let'?s do it|lets do it|let'?s go|go for it|sounds good|i want to join|want to join|judna hai|start karo|"
                   r"ready|please send|send it|send me|draft it|go live|whats next|what'?s next", re.I)
R_NO = re.compile(r"^\s*(no|nope|nah|nahi|nahin|na)\b[.!]?\s*$", re.I)
R_Q = re.compile(r"\?|\b(how|what|why|when|which|kitna|kitne|kaise|kya|kab|kyun|price|cost|charge|fees?)\b", re.I)
R_TIME = re.compile(r"\b(how long|kitna time|kitne din|kitni der|kab tak|when will|kab hoga|time lagega|how soon)\b", re.I)
R_THANKS = re.compile(r"^\s*(thanks|thank you|thx|ty|shukriya|dhanyavaad|great|nice|cool|perfect|👍|🙏)\b", re.I)
R_PRICE = re.compile(r"\b(price|cost|charge|fees?|kitna|kitne|paise|amount|how much)\b", re.I)
R_HI = re.compile(r"[ऀ-ॿ]|\b(haan|nahi|nahin|kya|karo|kar do|hai|hain|mujhe|aap|theek|bhej|chahiye|kaise|kitna|abhi|baad)\b", re.I)


def detect_hi(msg: str, default: bool) -> bool:
    if R_HI.search(msg or ""):
        return True
    if re.search(r"[A-Za-z]{3,}", msg or ""):
        return False
    return default


def classify(msg: str) -> str:
    m = (msg or "").strip()
    if not m:
        return "empty"
    if R_STOP.search(m):
        return "stop"
    if R_AUTO.search(m):
        return "auto"
    if R_NOTINT.search(m) or R_NO.match(m):
        return "not_interested"
    if R_OFFTOPIC.search(m):
        return "offtopic_abuse" if R_ABUSE.search(m) else "offtopic"
    if R_ABUSE.search(m):
        return "abuse"
    if R_YES.search(m):
        return "yes"
    if R_LATER.search(m):
        return "later"
    if R_Q.search(m):
        return "question"
    return "neutral"


def _norm(s: str) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


KIND_OFFER = {
    "research_digest": "send the summary + a patient-ready WhatsApp draft",
    "regulation_change": "send the 1-page audit checklist",
    "cde_opportunity": "register you and add it to your calendar",
    "perf_dip": "apply the fix on your profile today",
    "perf_spike": "draft the follow-up post",
    "seasonal_perf_dip": "draft the 4-week member challenge",
    "renewal_due": "raise the renewal request",
    "winback_eligible": "reactivate the plan and send the win-back message",
    "festival_upcoming": "draft the festive package and post it",
    "curious_ask_due": "turn your answer into a Google post + WhatsApp reply",
    "ipl_match_today": "draft the delivery banner + Insta story",
    "review_theme_emerged": "draft the review replies for your approval",
    "milestone_reached": "send the review request to your regulars",
    "active_planning_intent": "publish the draft as a Google post + WhatsApp note",
    "supply_alert": "send the filtered customer list + WhatsApp note",
    "category_seasonal": "draft the summer-essentials post + WhatsApp",
    "gbp_unverified": "start your Google verification",
    "competitor_opened": "draft and pin the post",
    "dormant_with_vera": "draft that message for your approval",
}


def _cta_line(conv: dict, hi: bool) -> str:
    what = KIND_OFFER.get(conv.get("kind")) or conv.get("offer_line")
    if hi:
        return "YES reply karein — baaki main sambhal lungi."
    return f"Reply YES and I'll {what}." if what else "Reply YES and I'll take it from there."


def handle_reply(store, body: dict) -> dict:
    conv_id = body.get("conversation_id") or "conv_unknown"
    mid = body.get("merchant_id")
    msg = body.get("message") or ""
    role = body.get("from_role") or "merchant"
    conv = store.conversations.get(conv_id)
    if conv is None:
        conv = store.new_conversation(conv_id, mid, body.get("customer_id"), trigger_id=None, kind="_history",
                                      send_as="merchant_on_behalf" if role == "customer" else "vera")
    mid = mid or conv.get("merchant_id")
    mstate = store.merchant_state(mid)
    conv["turns"].append({"from": role, "msg": msg, "at": body.get("received_at")})
    if conv.get("closed"):
        return {"action": "end", "rationale": "Conversation already closed; not re-opening."}
    if conv.get("closed_after_send") and not R_Q.search(msg):
        conv["closed"] = True
        return {"action": "end", "rationale": "Task executed and confirmed; merchant's follow-up needs no reply — closing cleanly."}

    merchant = store.get("merchant", mid) or {}
    category = store.get("category", merchant.get("category_slug", "")) or {}
    trigger = store.get("trigger", conv.get("trigger_id") or "") or {}
    customer = store.get("customer", conv.get("customer_id") or "") if conv.get("customer_id") else None
    c = Ctx(category, merchant, trigger, customer, store.now)
    hi_default = c.cust_hi if role == "customer" else c.hi
    hi = detect_hi(msg, hi_default)
    kind = classify(msg)

    def end(why):
        conv["closed"] = True
        return {"action": "end", "rationale": why}

    def send(text, cta, why):
        text = text.strip()
        if text in conv["bodies"]:
            text = text + (" (Just say the word and it's done.)" if not hi else " (Bas bol dijiye, ho jayega.)")
        conv["bodies"].append(text)
        conv["bot_turns"] += 1
        return {"action": "send", "body": text, "cta": cta, "rationale": why}

    # --- 1. opt-out / hostile
    if kind == "stop":
        store.opt_out(mid)
        return end("Explicit opt-out / frustration — closing and suppressing this merchant for future ticks.")

    # --- 2. auto-reply (count identical canned text per merchant across conversations)
    key = _norm(msg)
    seen = mstate["auto_counts"].get(key, 0)
    is_auto = kind == "auto" or (seen >= 1 and len(key) > 25)
    if is_auto:
        mstate["auto_counts"][key] = seen + 1
        n = seen + 1
        if n == 1:
            return send(("Looks like an auto-reply 🙂 When the owner sees this, a one-word YES is all I need to go ahead."
                         if not hi else "Lagta hai yeh auto-reply hai 🙂 Owner dekhein toh bas YES bhej dein, main aage kar dungi."),
                        "binary_yes_no", "Detected WhatsApp Business auto-reply; one short owner-directed prompt, no repeat pitch.")
        if n == 2:
            return {"action": "wait", "wait_seconds": 86400,
                    "rationale": "Same auto-reply twice → owner not at phone; backing off 24h instead of burning turns."}
        return end("Auto-reply 3+ times with no human reply — closing to avoid spamming.")

    if conv["bot_turns"] >= MAX_BOT_TURNS:
        return end("Reached the turn budget for this conversation; closing cleanly.")

    # --- 3. not interested
    if kind == "not_interested":
        conv["closed"] = True
        return end("Merchant declined — graceful exit, no further nudges on this thread.")

    # --- 4. off-topic / abuse
    if kind in ("offtopic", "offtopic_abuse", "abuse"):
        sorry = ("Sorry if my messages felt like too much. " if not hi else "Maaf kijiye agar messages zyada lage. ") if kind != "offtopic" else ""
        if kind == "abuse":
            text = sorry + ("I'll keep it to what's useful for your listing — or reply STOP and I won't message again."
                            if not hi else "Main sirf aapke listing ke kaam ki baat karungi — ya STOP bhej dein, phir message nahi karungi.")
            return send(text, "binary_yes_no", "Abusive reply: brief apology + clear opt-out path, no argument.")
        bound = ("That one's best handled by your CA — it's outside what I can do. " if re.search(r"gst|tax|itr|ca\b", msg, re.I)
                 else "That's outside what I can help with, sorry. ")
        if hi:
            bound = ("Woh aapke CA hi best karenge — mere scope ke bahar hai. " if re.search(r"gst|tax|itr|ca\b", msg, re.I)
                     else "Yeh mere scope ke bahar hai, maaf kijiye. ")
        back = (f"Happy to still {KIND_OFFER.get(conv.get('kind')) or 'handle your listing, offers and customer messages'}. "
                + ("Reply YES and it's done." if not hi else "YES bolein aur ho jayega."))
        return send(sorry + bound + back, "binary_yes_no", "Off-topic ask declined politely; redirected to the open action without losing the thread.")

    # --- 5. later
    if kind == "later":
        secs = 86400 if re.search(r"tomorrow|kal|next week", msg, re.I) else 3600
        return {"action": "wait", "wait_seconds": secs, "rationale": f"Merchant asked for time; backing off {secs // 3600}h."}

    # --- 6. commitment → action mode
    if kind == "yes" or (conv.get("kind") == "curious_ask_due" and not conv.get("delivered") and kind in ("neutral", "question")):
        if role == "customer":
            return send(_customer_confirm(c, msg, hi), "none", "Customer confirmed — booking acknowledged, no further ask.")
        if conv.get("delivered"):
            conv["closed_after_send"] = True
            return send(("Done ✅ It's live. I'll share how it performs in 7 days — nothing more needed from you."
                         if not hi else "Ho gaya ✅ Live hai. 7 din mein results share karungi — aapko kuch aur nahi karna."),
                        "none", "Second commitment = confirmation; executed and closed the loop.")
        text, cta, why = deliver(c, conv.get("kind") or "_history", hi, msg)
        conv["delivered"] = True
        return send(text, cta, "Intent transition: " + why)

    # --- 7. question
    if kind == "question":
        return send(_answer(c, conv, msg, hi), "binary_yes_no", "Answered the merchant's question from context, then restated the single open action.")

    # --- 8. neutral / acknowledgement
    if kind == "empty":
        return {"action": "wait", "wait_seconds": 1800, "rationale": "Empty message; waiting."}
    if R_THANKS.search(msg) and conv.get("delivered"):
        conv["closed"] = True
        return {"action": "end", "rationale": "Merchant thanked after delivery; nothing left to ask — closing."}
    text = (("Noted. " if not hi else "Theek hai. ") + _cta_line(conv, hi))
    return send(text, "binary_yes_no", "Neutral reply: acknowledged and restated the one open action.")


def _answer(c: Ctx, conv: dict, msg: str, hi: bool) -> str:
    if R_TIME.search(msg):
        ans = ("About 5 minutes of your time — I draft, you approve with one reply, it goes live the same day."
               if not hi else "Aapke 5 minute — main draft karti hoon, aap ek reply se approve karte hain, usi din live.")
        return ans + " " + _cta_line(conv, hi)
    if R_PRICE.search(msg):
        amt = c.p.get("renewal_amount")
        if amt:
            ans = f"Renewal for the {c.p.get('plan', c.sub.get('plan', ''))} plan is ₹{num(amt)}."
        elif c.active_offers:
            ans = f"Your live offer is {c.active_offers[0]} — setting this up costs you nothing extra."
        else:
            ans = "There's no extra charge for me to set this up."
    elif re.search(r"how|kaise", msg, re.I):
        ans = "I draft everything, you approve with one reply, and I publish it — about 5 minutes of your time."
    elif re.search(r"why|kyun", msg, re.I):
        ans = conv.get("why_line") or "It's the highest-impact move I can see in your numbers this week."
    elif re.search(r"source|where|kahan", msg, re.I):
        item = c.digest_item(c.p.get("top_item_id") or c.p.get("digest_item_id"))
        ans = f"Source: {item.get('source')}." if item else "It's from your own profile numbers on magicpin."
    else:
        ans = conv.get("why_line") or "Short version: it's the quickest win in your numbers right now."
    if hi:
        ans = ans.replace("There's no extra charge for me to set this up.", "Setup ka koi extra charge nahi hai.")
    return ans + " " + _cta_line(conv, hi)


def _customer_confirm(c: Ctx, msg: str, hi: bool) -> str:
    slots = [x.get("label") for x in (c.p.get("available_slots") or c.p.get("next_session_options") or []) if x.get("label")]
    pick = None
    mm = re.match(r"\s*([12])\b", msg)
    if mm and slots:
        i = int(mm.group(1)) - 1
        pick = slots[i] if i < len(slots) else None
    if mm and mm.group(1) == "2" and not slots:
        return ("No problem — reply with a day and time that suits you and we'll move it." if not hi
                else "Koi baat nahi — apna din aur time bata dijiye, hum shift kar denge.")
    if pick:
        return (f"Booked ✅ {pick} at {c.biz}. We'll send a reminder the day before." if not hi
                else f"Booked ✅ {pick}, {c.biz} mein. Ek din pehle reminder bhej denge.")
    return (f"Confirmed ✅ Thank you — {c.biz} will see you soon." if not hi
            else f"Confirmed ✅ Shukriya — {c.biz} mein milte hain.")
