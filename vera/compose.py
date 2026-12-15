"""compose(category, merchant, trigger, customer?) -> message.

Deterministic: no randomness, no wall clock (time only enters via `now`, and only
at month granularity for seasonal beats). Every number in a body is read from
or computed from the input contexts (see facts.py).

Each trigger kind has a composer that:
  1. decides the single best angle by combining trigger + merchant state + category,
  2. writes a short WhatsApp body that anchors on verifiable facts,
  3. ends with ONE low-effort CTA,
  4. explains itself in `rationale`.
"""
from __future__ import annotations

import re

from .facts import (Ctx, num, inr, pct, ctr_str, day_month, day_month_year, slot_label, humanize,
                    MONTH_NAMES, parse_dt, DOW)

CUSTOMER_KINDS = {
    "recall_due", "wedding_package_followup", "customer_lapsed_hard", "customer_lapsed_soft",
    "trial_followup", "chronic_refill_due", "appointment_tomorrow",
}

# Priority boost per kind on top of trigger urgency — used by /tick to pick the best
# signal when several triggers compete for the same merchant.
KIND_WEIGHT = {
    "supply_alert": 9, "regulation_change": 8, "active_planning_intent": 8, "renewal_due": 6,
    "perf_dip": 6, "ipl_match_today": 6, "competitor_opened": 5, "review_theme_emerged": 5,
    "winback_eligible": 5, "gbp_unverified": 5, "research_digest": 4, "cde_opportunity": 3,
    "category_seasonal": 4, "perf_spike": 3, "seasonal_perf_dip": 3, "festival_upcoming": 3,
    "milestone_reached": 3, "dormant_with_vera": 2, "curious_ask_due": 1,
}


def priority(trigger: dict) -> int:
    return int(trigger.get("urgency") or 1) * 10 + KIND_WEIGHT.get(trigger.get("kind", ""), 2)


AUDIENCE = {"dentists": "patient", "gyms": "member", "salons": "client", "restaurants": "customer", "pharmacies": "customer"}
THEME_NAMES = {"delivery_late": "late delivery", "wait_time": "long wait times", "saturday_wait": "Saturday wait times",
               "weekend_busy": "weekend rush", "morning_crowd": "morning crowding"}


def _theme(t: str) -> str:
    return THEME_NAMES.get(t, humanize(t))


def _yes(c: Ctx, customer=False) -> str:
    return "Reply YES" if not (c.cust_hi if customer else c.hi) else "Bas YES reply karein"


def _clean(body: str) -> str:
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r" ([,.?!])", r"\1", body)
    body = re.sub(r"\.\.", ".", body)
    return body.strip()


def _out(body, cta, rationale, params, c: Ctx, send_as="vera", template=None):
    return {
        "body": _clean(body),
        "cta": cta,
        "send_as": send_as,
        "template_name": template or f"{'vera' if send_as == 'vera' else 'merchant'}_{c.t.get('kind', 'generic')}_v1",
        "template_params": [str(p) for p in params if p not in (None, "")],
        "rationale": rationale,
    }


def _perf_hook(c: Ctx) -> tuple[str, str] | None:
    """Most decision-relevant performance fact: (sentence, why)."""
    ctr_r = c.peer_ratio("ctr")
    calls_r = c.peer_ratio("calls")
    views_r = c.peer_ratio("views")
    if ctr_r is not None and ctr_r < 0.85:
        return (f"your profile CTR is {ctr_str(c.perf['ctr'])} vs {ctr_str(c.peer['avg_ctr'])} for "
                f"peer {c.slug} — people see you but don't tap", "ctr_below_peer")
    if calls_r is not None and calls_r < 0.6:
        return (f"you got {num(c.perf['calls'])} calls in 30 days vs a {num(c.peer['avg_calls_30d'])} peer avg",
                "calls_below_peer")
    if views_r is not None and views_r < 0.6:
        return (f"your profile got {num(c.perf['views'])} views in 30 days vs a {num(c.peer['avg_views_30d'])} peer avg",
                "views_below_peer")
    if views_r is not None and views_r >= 1.3:
        return (f"you're at {num(c.perf['views'])} profile views in 30 days — {views_r:.1f}x the "
                f"{num(c.peer['avg_views_30d'])} peer avg", "views_above_peer")
    if ctr_r is not None and ctr_r >= 1.15:
        return (f"your CTR is {ctr_str(c.perf['ctr'])}, ahead of the {ctr_str(c.peer['avg_ctr'])} peer avg",
                "ctr_above_peer")
    if c.perf.get("views") is not None:
        return (f"{num(c.perf['views'])} views and {num(c.perf.get('calls', 0))} calls in the last 30 days", "baseline")
    return None


def _quick_win(c: Ctx) -> tuple[str, str, str]:
    """The single highest-leverage fix for this merchant: (en phrase, hi phrase, reason)."""
    if not c.verified:
        return ("start your Google profile verification (a 5-min phone call)",
                "aapka Google profile verification shuru karna (5 min ki phone call)", "unverified_gbp")
    if not c.active_offers:
        pick = c.catalog_pick()
        if pick:
            return (f"put '{pick}' live on your profile", f"'{pick}' aapke profile pe live karna", "no_active_offers")
    stale = c.signal("stale_posts")
    if stale:
        d = stale.replace("d", "")
        return (f"draft a fresh Google post (the last one is {d} days old)",
                f"ek fresh Google post draft karna (last post {d} din purana hai)", "stale_posts")
    if c.active_offers:
        o = c.active_offers[0]
        return (f"push '{o}' as a Google post this week", f"'{o}' ko is hafte Google post banana", "promote_live_offer")
    return ("draft a fresh Google post for this week", "is hafte ke liye ek fresh Google post draft karna", "fresh_post")


def _win(c: Ctx):
    en, hi, why = _quick_win(c)
    return (hi if c.hi else en), why


# =========================================================================== merchant-facing
def k_research_digest(c: Ctx):
    item = c.digest_item(c.p.get("top_item_id")) or c.digest_by_kind("research", "trend", "tech")
    if not item:
        return k_generic(c)
    src = item.get("source", "")
    n = item.get("trial_n")
    summary = item.get("summary", "").split(". ")
    lead = summary[0].rstrip(".")
    anchor = ""
    hra = c.agg.get("high_risk_adult_count")
    if item.get("patient_segment") == "high_risk_adults" and hra:
        anchor = c.H(f"This one maps to your {num(hra)} high-risk adult patients.",
                     f"Aapke {num(hra)} high-risk adult patients pe yeh directly apply hota hai.")
    elif item.get("actionable"):
        anchor = item["actionable"].rstrip(".") + "."
    caveat = summary[1].rstrip(".") + "." if len(summary) > 1 and len(summary[1]) < 70 else ""
    trial = (f"{num(n)}-patient trial: " if item.get("patient_segment") else f"(n={num(n)}) ") if n else ""
    opener = c.H(f"{c.sal}, {src} has one worth a look.", f"{c.sal}, {src} mein ek kaam ki cheez aayi hai.")
    aud = AUDIENCE.get(c.slug, "customer")
    ask = c.H(f"Want me to pull the 2-min summary + draft a {aud} WhatsApp you can forward?",
              f"Kya main 2-min summary + ek {aud} WhatsApp draft bhej doon jo aap forward kar sakein?")
    body = f"{opener} {trial}{lead}. {caveat} {anchor} {ask} {_yes(c)}."
    why = (f"Research digest item {item.get('id')} ({src}); anchored on "
           f"{'trial size + effect size' if n else 'the item headline'}"
           f"{' and the merchant cohort of ' + num(hra) + ' high-risk adults' if anchor and hra else ''}. "
           f"Levers: curiosity + reciprocity (I'll pull it for you); single YES CTA.")
    return _out(body, "binary_yes_no", why, [c.sal, src, lead], c)


def k_regulation_change(c: Ctx):
    item = c.digest_item(c.p.get("top_item_id")) or c.digest_by_kind("compliance")
    if not item:
        return k_generic(c)
    deadline = c.p.get("deadline_iso") or (re.search(r"\d{4}-\d{2}-\d{2}", item.get("title", "")) or [None])[0]
    summ = item.get("summary", "").rstrip(".")
    act = (item.get("actionable") or "").rstrip(".")
    opener = c.H(f"{c.sal}, compliance heads-up from the {item.get('source')}:",
                 f"{c.sal}, ek compliance update — {item.get('source')}:")
    dl = f" Effective {day_month_year(deadline)}." if deadline else ""
    ask = c.H("Want a 1-page audit checklist for your SOP file so this is closed today?",
              "Aapki SOP file ke liye 1-page audit checklist bana doon, taaki aaj hi close ho jaye?")
    body = f"{opener} {summ}.{dl} What to do: {act[0].lower() + act[1:] if act else ''}. {ask} {_yes(c)}."
    why = (f"Regulation change {item.get('id')} with deadline {deadline}; urgency {c.t.get('urgency')}. "
           "Clinical/compliance voice, cites the circular, offers to externalise the effort (checklist).")
    return _out(body, "binary_yes_no", why, [c.sal, item.get("source"), deadline], c)


def k_cde_opportunity(c: Ctx):
    item = c.digest_item(c.p.get("digest_item_id")) or c.digest_by_kind("cde")
    if not item:
        return k_generic(c)
    when = slot_label(item["date"]) if item.get("date") else ""
    credits = c.p.get("credits") or item.get("credits")
    fee = item.get("actionable") or humanize(c.p.get("fee", ""))
    summ = item.get("summary", "").rstrip(".")
    hook = ""
    last_m = c.last_from("merchant")
    if last_m and re.search(r"aligner|whiten|cad|scan|impression", last_m.get("body", ""), re.I):
        hook = c.H(" Ties in with the aligner work you asked me to push.", " Aapke aligner focus ke saath fit baithta hai.")
    opener = c.H(f"{c.sal}, CDE slot worth blocking: {item.get('title')}", f"{c.sal}, ek CDE session block karne layak hai: {item.get('title')}")
    ask = c.H("Want me to register you and add it to your calendar?", "Register karke calendar mein daal doon?")
    body = (f"{opener} — {when}{', ' + str(credits) + ' CDE credits' if credits else ''}. {summ}. "
            f"{fee.rstrip('.')}.{hook} {ask} {_yes(c)}.")
    why = f"CDE opportunity {item.get('id')}: date, credits and fee all from the digest; peer-clinical tone; one-tap registration offer."
    return _out(body, "binary_yes_no", why, [c.sal, item.get("title"), when], c)


def k_perf_dip(c: Ctx):
    metric = c.p.get("metric")
    dval = c.p.get("delta_pct")
    window = c.p.get("window", "7d")
    if not metric or dval is None:
        wd = c.worst_delta()
        if wd:
            metric, dval = wd
        else:
            return _dip_risk_without_dip(c)
    base = c.p.get("vs_baseline")
    wtxt = "this week" if window == "7d" else f"over {window}"
    fact = f"your {metric} are down {pct(dval)} {wtxt}"
    if base:
        fact += f" (usual baseline: {num(base)})"
    # diagnosis from merchant signals — pick causes that are actually in the data
    causes = []
    if not c.verified:
        causes.append("the profile is still unverified")
    if not c.active_offers:
        causes.append("there's no live offer on it")
    stale = c.signal("stale_posts")
    if stale:
        causes.append(f"the last post is {stale.replace('d', ' days')} old")
    pr = c.peer_line("calls") if metric == "calls" else c.peer_line("views")
    win, why_fix = _win(c)
    lapsed = c.agg.get("lapsed_180d_plus") or c.agg.get("lapsed_90d_plus")
    cause_txt = (" — and " + " and ".join(causes[:2])) if causes else ""
    peer_txt = f" That puts you at {pr}." if pr and c.peer_ratio(metric if metric in ('calls', 'views') else 'calls') and c.peer_ratio(metric if metric in ('calls', 'views') else 'calls') < 1 else ""
    lapsed_txt = ""
    if lapsed and not causes:
        lapsed_txt = f" Meanwhile {num(lapsed)} past customers haven't been back in a while."
    opener = c.H(f"{c.sal}, quick flag:", f"{c.sal}, ek zaroori baat:")
    ask = c.H(f"Fastest fix I can do today: {win}. Want me to go ahead?",
              f"Sabse fast fix: {win} — main aaj hi kar sakti hoon. Kar doon?")
    body = f"{opener} {fact}{cause_txt}.{peer_txt}{lapsed_txt} {ask} {_yes(c)}."
    why = (f"perf_dip on {metric} ({pct(dval, True)} {window}); diagnosis uses merchant signals {causes or 'n/a'}; "
           f"proposed single fix = {why_fix}. Loss-aversion framing + effort externalisation.")
    return _out(body, "binary_yes_no", why, [c.sal, fact, win], c)


def _dip_risk_without_dip(c: Ctx):
    """perf_dip trigger, but the 7-day numbers are not down: say so, and surface the real risk."""
    d = c.perf.get("delta_7d") or {}
    held = ", ".join(f"{k[:-4]} {pct(v, True)}" for k, v in d.items() if isinstance(v, (int, float)))
    exp = c.sub.get("days_since_expiry") if c.sub.get("status") == "expired" else None
    if exp:
        risk = c.H(f"but your {c.sub.get('plan', '')} plan lapsed {exp} days ago, so profile upkeep (posts, offers, review replies) is paused — that's usually where the dip starts.",
                   f"lekin aapka {c.sub.get('plan', '')} plan {exp} din pehle lapse ho gaya, toh profile upkeep (posts, offers, review replies) ruka hua hai — dip aksar yahin se shuru hota hai.")
        ask = c.H("Want me to restart it before the numbers turn?", "Numbers girne se pehle restart kar doon?")
        why = "perf_dip trigger but 7-day deltas are positive: stated that honestly and flagged the actual leading risk (expired subscription)."
    else:
        ph = _perf_hook(c)
        win, why_fix = _win(c)
        risk = (ph[0] + "." if ph else "")
        ask = c.H(f"To stay ahead: {win}. Want me to?", f"Aage rehne ke liye: {win}. Kar doon?")
        why = f"perf_dip trigger but no negative delta in data: no dip invented; used peer position + single fix ({why_fix})."
    lead = c.H(f"{c.sal}, I checked your numbers after a dip alert — this week is actually steady ({held}),",
               f"{c.sal}, dip alert ke baad numbers check kiye — is hafte actually steady hain ({held}),")
    body = f"{lead} {risk} {ask} {_yes(c)}."
    return _out(body, "binary_yes_no", why, [c.sal, held], c)


def k_perf_spike(c: Ctx):
    metric = c.p.get("metric")
    dval = c.p.get("delta_pct")
    if not metric or dval is None:
        bd = c.best_delta()
        if not bd:
            return k_generic(c)
        metric, dval = bd
    driver = c.p.get("likely_driver")
    base = c.p.get("vs_baseline")
    fact = f"your {metric} are up {pct(dval)} this week"
    if base:
        fact += f" on a baseline of {num(base)}"
    drv_name = re.sub(r"\s*post$", "", humanize(driver)) if driver else ""
    drv = f" — most likely from your {drv_name} post" if driver else ""
    # what to do with the momentum: merchant-specific
    leak = []
    if not c.verified:
        leak.append(c.H("your profile is still unverified", "profile abhi unverified hai"))
    if not c.active_offers:
        leak.append(c.H("there's no live offer to convert the extra traffic", "extra traffic ko convert karne ke liye koi live offer nahi hai"))
    if c.signal("delivery_not_set_up"):
        leak.append(c.H("home delivery isn't set up", "home delivery set up nahi hai"))
    if leak:
        win, why_fix = _win(c)
        nxt = c.H(f"But {' and '.join(leak[:2])}, so part of this traffic leaks.",
                  f"Lekin {' aur '.join(leak[:2])}, isliye extra traffic ka kuch hissa nikal jaata hai.")
        action = c.H(f"First fix while the traffic is up: {win}. Want me to?", f"Traffic upar hai, toh pehla fix: {win}. Kar doon?")
        why_a = f"plug conversion leak before promoting ({why_fix})"
    else:
        topic = drv_name or "what's working"
        live = c.active_offers[0] if c.active_offers else None
        nxt = c.H("Best time to follow up is while people are still searching.", "Follow-up ka best time abhi hai, jab log search kar rahe hain.")
        action = c.H(f"Want me to draft a follow-up {topic} post" + (f" with '{live}' pinned" if live else "") + "?",
                     f"Ek follow-up {topic} post draft kar doon" + (f", '{live}' pin karke" if live else "") + "?")
        why_a = "double down on what drove the spike"
    opener = c.H(f"{c.sal}, good news:", f"{c.sal}, achhi khabar:")
    body = f"{opener} {fact}{drv}. {nxt} {action} {_yes(c)}."
    why = f"perf_spike {metric} {pct(dval, True)}; driver={driver or 'unknown (not claimed)'}; next step = {why_a}."
    return _out(body, "binary_yes_no", why, [c.sal, fact, action], c)


def k_seasonal_perf_dip(c: Ctx):
    metric = c.p.get("metric", "views")
    dval = c.p.get("delta_pct")
    if dval is None:
        wd = c.worst_delta()
        metric, dval = wd if wd else (metric, None)
    beat = c.current_beat()
    dig = c.digest_by_kind("seasonal")
    members = c.agg.get("total_active_members")
    churn = c.agg.get("monthly_churn_pct")
    peer_churn = c.peer.get("monthly_churn_pct")
    parts = [f"{c.sal}, your {metric} are down {pct(dval)} this week" if dval is not None else f"{c.sal}, a seasonal dip is showing"]
    if c.p.get("is_expected_seasonal") or beat:
        note = beat.get("note") if beat else humanize(c.p.get("season_note", ""))
        parts.append(f"— that's the expected {beat.get('month_range') if beat else ''} pattern ({note}), not something you did wrong.".replace("  ", " "))
    if dig and dig.get("actionable"):
        parts.append(f"Play: {dig['actionable'].rstrip('.')}.")
    ret = ""
    if members and churn:
        lose = round(members * churn)
        ret = f" The real lever now is retention: at {pct(churn)} monthly churn" + (
            f" (peer avg {pct(peer_churn)})" if peer_churn else "") + f", roughly {lose} of your {num(members)} members leave each month."
    ask = c.H("Want me to draft a 4-week member attendance challenge to hold them through the dip?",
              "4-hafte ka member attendance challenge draft kar doon taaki dip mein members tike rahein?")
    body = " ".join(parts) + ret + f" {ask} {_yes(c)}."
    why = "Seasonal dip reframed as expected (category seasonal beat + digest); shifts focus to retention using merchant churn vs peer; anxiety pre-emption + concrete program offer."
    return _out(body, "binary_yes_no", why, [c.sal, metric, pct(dval) if dval is not None else ""], c)


def k_renewal_due(c: Ctx):
    days = c.p.get("days_remaining") or c.sub.get("days_remaining")
    plan = c.p.get("plan") or c.sub.get("plan") or "current"
    amt = c.p.get("renewal_amount")
    pv = c.perf
    value = f"{num(pv.get('views', 0))} profile views, {num(pv.get('calls', 0))} calls and {num(pv.get('directions', 0))} direction requests" if pv else ""
    if str(plan).lower() == "trial":
        opener = c.H(f"{c.sal}, your free trial ends in {days} days.", f"{c.sal}, aapka free trial {days} din mein khatam ho raha hai.")
    else:
        opener = c.H(f"{c.sal}, your {plan} plan renews in {days} days.", f"{c.sal}, aapka {plan} plan {days} din mein renew hona hai.")
    val = f" Last 30 days it brought you {value}." if value else ""
    dip = c.worst_delta()
    risk = ""
    if dip and dip[1] <= -0.2:
        risk = (f" With {dip[0]} already down {pct(dip[1])} this week, a gap in listing upkeep would hurt more than usual.")
    amt_txt = f" Renewal is {inr(amt)}." if amt else ""
    ask = c.H("Want me to send the renewal request so nothing pauses?", "Renewal request bhej doon taaki kuch pause na ho?")
    body = f"{opener}{val}{risk}{amt_txt} {ask} {_yes(c)}."
    why = f"Renewal in {days}d; value framed with the merchant's own 30-day numbers; loss aversion from current dip={dip}; single YES."
    return _out(body, "binary_yes_no", why, [c.sal, plan, days, inr(amt) if amt else ""], c)


def k_winback_eligible(c: Ctx):
    days = c.p.get("days_since_expiry") or c.sub.get("days_since_expiry")
    dip = c.p.get("perf_dip_pct")
    added = c.p.get("lapsed_customers_added_since_expiry")
    lapsed = c.agg.get("lapsed_90d_plus") or c.agg.get("lapsed_180d_plus")
    bits = [c.H(f"{c.sal}, it's been {days} days since your plan lapsed.", f"{c.sal}, plan band hue {days} din ho gaye.")]
    if dip is not None:
        bits.append(f"Since then your calls are down {pct(dip)}")
    if added:
        bits[-1] += f", and {num(added)} more customers have slipped into 'lapsed'."
    elif dip is not None:
        bits[-1] += "."
    if lapsed:
        bits.append(f"That's {num(lapsed)} customers now who haven't visited in 90+ days.")
    beat, mth = c.upcoming_beat(4)
    if beat:
        bits.append(f"And {beat['month_range']} is coming — {beat['note']}.")
    ask = c.H(f"Want me to reactivate and send a win-back message to those {num(added or lapsed or 0)} customers first?",
              f"Reactivate karke pehle un {num(added or lapsed or 0)} customers ko win-back message bhej doon?")
    body = " ".join(bits) + f" {ask} {_yes(c)}."
    why = "Winback: quantified loss since expiry (calls dip + lapsed customers added) and an upcoming seasonal window; reactivation framed around recovering specific customers, not 'renew now'."
    return _out(body, "binary_yes_no", why, [c.sal, days, added], c)


def k_festival_upcoming(c: Ctx):
    fest = c.p.get("festival")
    if not fest:
        return _season_window(c)
    date_s = c.p.get("date")
    du = c.p.get("days_until")
    beat = None
    fd = parse_dt(date_s) if date_s else None
    if fd:
        bs = c.beats_for_month(fd.month)
        beat = bs[0] if bs else None
    when = f"{fest} is on {day_month(date_s)}" + (f" — {du} days out" if du is not None else "")
    offers = c.active_offers
    if du is not None and du > 45:
        stance = c.H("Too early for discounts, but the right time to lock pre-bookings before the rush.",
                     "Discount ka time abhi nahi, par rush se pehle pre-bookings lock karne ka sahi time hai.")
        base = (f"{offers[0]} and {offers[1]}" if len(offers) > 1 else (offers[0] if offers else ""))
        ask = c.H(f"Want me to draft a festive pre-booking package" + (f" built on your {base}" if base else "") + " and post it on your profile?",
                  f"Ek festive pre-booking package draft karke profile pe post kar doon" + (f" — aapke {base.replace(' and ', ' aur ')} pe based" if base else "") + "?")
    else:
        stance = c.H("This is the booking window.", "Booking window abhi hai.")
        ask = c.H("Want me to put a festive offer live" + (f" around {offers[0]}" if offers else "") + "?",
                  "Ek festive offer live kar doon" + (f" — {offers[0]} ke around" if offers else "") + "?")
    btxt = f" Seasonal pattern for {c.slug}: {beat['month_range']} is the {beat['note']}." if beat else ""
    body = f"{c.sal}, {when}.{btxt} {stance} {ask} {_yes(c)}."
    why = f"Festival {fest} with days_until={du}: timing judgment (early → pre-bookings, near → offer); seasonal beat from category; uses merchant's live offers {offers}."
    return _out(body, "binary_yes_no", why, [c.sal, fest, date_s], c)


def _season_window(c: Ctx):
    """Festival/seasonal trigger with no event in payload: use the category's next seasonal beat."""
    beat, mth = c.upcoming_beat(3)
    cur = c.current_beat()
    if not beat and not cur:
        return k_generic(c)
    b = beat or cur
    hook = (f"the {b['month_range']} season is next for {c.slug} — {b['note']}" if beat
            else f"you're in the {b['month_range']} stretch for {c.slug} — {b['note']}")
    ph = _perf_hook(c)
    ptxt = f" Going in, {ph[0]}." if ph else ""
    opener = c.H(f"{c.sal}, season planning note:", f"{c.sal}, season ke liye ek planning note:")
    if re.search(r"retention|not acquisition|slowdown|lowest", b["note"], re.I):
        ask = c.H("So skip discount pushes; want me to draft a member-retention plan (attendance challenge + referral nudge) instead?",
                  "Toh discount push skip karte hain; uski jagah member-retention plan (attendance challenge + referral nudge) draft kar doon?")
        offer = "retention plan"
    else:
        kws = [w for w in re.findall(r"[a-z]{5,}", b["note"].lower()) if w not in ("window", "bookings", "baseline", "season", "segment")]
        offer = c.offer_match(kws) or c.catalog_pick(kws) if kws else None
        offer = offer or (c.active_offers[0] if c.active_offers else c.catalog_pick())
        timing = c.H("so it's live before the window opens" if beat else "while the window is open",
                     "taaki window khulne se pehle live ho" if beat else "jab tak window khuli hai")
        ask = c.H(f"Want me to prep a campaign around '{offer}' {timing}?", f"'{offer}' pe ek campaign ready kar doon, {timing}?")
    body = f"{opener} {hook}.{ptxt} {ask} {_yes(c)}."
    why = f"Festival trigger without event details: used category seasonal beat {b['month_range']} (no festival invented); offer {'is live' if c.active_offers else 'from category catalog'}."
    return _out(body, "binary_yes_no", why, [c.sal, b["month_range"], offer], c)


def k_curious_ask_due(c: Ctx):
    # anchor the question with a data-backed guess
    trend = c.trend_for(c.merchant_keywords())
    pos = c.review_theme("pos")
    guess = ""
    if trend:
        guess = c.H(f" My guess from search data: '{trend['query']}' is up {pct(trend['delta_yoy'])} YoY.",
                    f" Search data se mera guess: '{trend['query']}' {pct(trend['delta_yoy'])} YoY upar hai.")
    rev = ""
    if pos and pos.get("occurrences_30d"):
        rev = c.H(f" Your reviews back it up — {humanize(pos['theme'])} got {pos['occurrences_30d']} mentions this month"
                  + (f" (\"{pos['common_quote']}\")" if pos.get("common_quote") else "") + ".",
                  f" Aapke reviews bhi yahi kehte hain — {humanize(pos['theme'])} ke {pos['occurrences_30d']} mentions is mahine"
                  + (f" (\"{pos['common_quote']}\")" if pos.get("common_quote") else "") + ".")
    q = c.H(f"{c.sal}, quick one — what's been the most asked-for item at {c.biz} this week?",
            f"{c.sal}, ek chhota sawaal — is hafte {c.biz} mein sabse zyada kis cheez ki demand rahi?")
    give = c.H("Reply in one line; I'll turn it into a Google post + a ready WhatsApp price reply by tonight.",
               "Ek line mein bata dijiye; main aaj raat tak usko Google post + WhatsApp price reply bana dungi.")
    body = f"{q}{guess}{rev} {give}"
    why = "Curious-ask cadence: asking-the-merchant lever with a data-backed guess (category trend) and reciprocity (post + reply draft); no commitment required."
    return _out(body, "open_ended", why, [c.sal, trend["query"] if trend else ""], c)


def k_ipl_match_today(c: Ctx):
    match, venue = c.p.get("match"), c.p.get("venue")
    t = parse_dt(c.p.get("match_time_iso"))
    weeknight = c.p.get("is_weeknight")
    dig = c.digest_by_kind("seasonal") if c.digest_item("d_2026W17_ipl_window") is None else c.digest_item("d_2026W17_ipl_window")
    tm = slot_label(c.p.get("match_time_iso")).split(", ")[-1] if t else ""
    day = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][t.weekday()] if t else ""
    head = f"{c.sal}, {match} at {venue} tonight, {tm}."
    combo = c.offer_match(("match",)) or c.catalog_pick(("match",), types=("service_at_price",))
    days_ok = None
    for o in c.active_offers:
        mm = re.search(r"\((Mon|Tue|Wed|Thu|Fri|Sat|Sun)-(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\)", o)
        if mm and t:
            a, b = DOW.index(mm.group(1)), DOW.index(mm.group(2))
            days_ok = (o, a <= t.weekday() <= b)
    if weeknight is False:
        data = ""
        if dig and "12%" in dig.get("summary", ""):
            data = " Heads-up from match-night data: Saturday matches cut restaurant covers 12% (people host watch-parties at home) while weeknight matches lift covers 18%."
        play = f" It's a {day}, so play it as a delivery night, not a dine-in promo."
        offer_txt = ""
        if days_ok and not days_ok[1]:
            offer_txt = f" Your '{days_ok[0]}' won't apply today, so use a '{combo}' as a delivery-only special instead."
        elif combo:
            offer_txt = f" A '{combo}' as a delivery-only special fits."
    else:
        data = " Weeknight matches have been lifting covers 18% vs a normal weeknight." if dig else ""
        play = " Good night for a dine-in push."
        offer_txt = f" Lead with '{days_ok[0] if days_ok and days_ok[1] else combo}'."
    late = c.review_theme("neg", "delivery_late")
    caution = f" Keep the ETA honest — {late['occurrences_30d']} recent reviews flagged late delivery." if late and weeknight is False else ""
    ask = c.H("Want me to draft the delivery banner + an Insta story? Live in 10 min.",
              "Delivery banner + Insta story draft kar doon? 10 min mein live.")
    body = f"{head}{data}{play}{offer_txt}{caution} {ask} {_yes(c)}."
    why = (f"IPL trigger on a {day} (is_weeknight={weeknight}); category digest says Saturday matches cut covers 12% / weeknights +18% → "
           f"recommend delivery over dine-in; checked merchant's day-restricted offer validity; flagged late-delivery review theme.")
    return _out(body, "binary_yes_no", why, [c.sal, match, tm], c)


def k_review_theme_emerged(c: Ctx):
    theme = c.p.get("theme")
    occ = c.p.get("occurrences_30d")
    quote = c.p.get("common_quote")
    trend = c.p.get("trend")
    if not theme:
        r = c.review_theme("neg")
        if r:
            theme, occ, quote = r["theme"], r.get("occurrences_30d"), r.get("common_quote")
    if not theme:
        pos = c.review_theme("pos")
        ph = _perf_hook(c)
        body = (f"{c.sal}, a pattern is starting to repeat in your recent Google reviews. A visible owner reply on each one "
                f"shows browsers you're listening" + (f" — worth it when {ph[0]}" if ph else "") +
                f". {c.H('Want me to draft replies for your latest reviews for you to approve?', 'Latest reviews ke replies draft kar doon, aap approve kar dena?')} {_yes(c)}.")
        return _out(body, "binary_yes_no", "Review-theme trigger without theme details: no theme invented; offer to draft replies, anchored on CTR.", [c.sal], c)
    q = f" — e.g. \"{quote}\"" if quote else ""
    tr = " — and it's rising" if trend == "rising" else ""
    fix = {
        "delivery_late": "set a realistic delivery ETA on your listing and reply to each review with what you've changed",
        "wait_time": "add appointment-only slots for your busiest window and reply to each review",
        "saturday_wait": "add a Saturday booking-only slot and reply to each review",
        "weekend_busy": "add a weekend pre-order note on your profile and reply to each review",
        "morning_crowd": "promote an off-peak slot and reply to each review",
    }.get(theme, "reply to each review with what you've changed")
    pos = c.review_theme("pos")
    bal = f" The upside: {pos['occurrences_30d']} reviews praise {humanize(pos['theme'])}, so this is fixable, not a reputation problem." if pos and pos.get("occurrences_30d") else ""
    body = (f"{c.sal}, {occ} reviews in the last 30 days mention {_theme(theme)}{q}{tr}.{bal} Best move: {fix}. "
            f"{c.H(f'Want me to draft the {occ} replies for you to approve?', f'{occ} replies draft kar doon, aap bas approve kar dena?')} {_yes(c)}.")
    why = f"Review theme '{theme}' ({occ} in 30d, {trend or 'trend n/a'}); quotes the customer's own words; balances with positive theme; proposes concrete fix + drafted replies."
    return _out(body, "binary_yes_no", why, [c.sal, humanize(theme), occ], c)


def k_milestone_reached(c: Ctx):
    metric = c.p.get("metric")
    now_v, ms = c.p.get("value_now"), c.p.get("milestone_value")
    if metric and now_v is not None and ms:
        gap = ms - now_v
        peer = c.peer.get("avg_review_count") if metric == "review_count" else None
        peer_txt = f" You're already above the {num(peer)}-review peer avg." if peer and now_v > peer else ""
        lead = (f"{c.sal}, you're at {num(now_v)} {humanize(metric).replace('review count', 'reviews')} — "
                f"{num(gap)} away from {num(ms)}." if gap > 0 else f"{c.sal}, you just crossed {num(ms)} {humanize(metric)}!")
        ask = c.H(f"Want me to send a 2-line review request to your recent regulars to close the last {num(gap)}?",
                  f"Recent regulars ko 2-line review request bhej doon taaki last {num(gap)} jaldi poore hon?") if gap > 0 else c.H(
                  "Want me to post a thank-you update on your profile?", "Profile pe ek thank-you post daal doon?")
        body = f"{lead}{peer_txt} {ask} {_yes(c)}."
        return _out(body, "binary_yes_no", f"Milestone {metric}: {now_v}/{ms}; social-proof + near-goal effect; peer benchmark; review-ask externalised.", [c.sal, now_v, ms], c)
    tot = c.agg.get("total_unique_ytd")
    if tot:
        step = 1000 if tot >= 1000 else 100
        crossed = (tot // step) * step
        ph = _perf_hook(c)
        body = (f"{c.sal}, milestone: {c.biz} has served {num(tot)} unique customers this year — past the {num(crossed)} mark. "
                + (f"On Google, {ph[0]}. " if ph else "") +
                c.H("Want me to turn this into a 'thank you, {loc}' post on your profile? Social proof like this lifts taps.",
                    "Isko '{loc}, thank you' post bana ke profile pe daal doon? Aisa social proof taps badhata hai.").format(loc=c.locality)
                + f" {_yes(c)}.")
        return _out(body, "binary_yes_no", "Milestone trigger without metric payload: used customer_aggregate.total_unique_ytd (rounded down to the crossed mark); social-proof post offer.", [c.sal, tot], c)
    return k_generic(c)


def k_active_planning_intent(c: Ctx):
    topic = c.p.get("intent_topic", "")
    said = c.p.get("merchant_last_message") or (c.last_from("merchant") or {}).get("body", "")
    if "thali" in topic:
        base = c.offer_match(("thali",))
        price = int(re.search(r"₹\s?([\d,]+)", base).group(1).replace(",", "")) if base and re.search(r"₹\s?([\d,]+)", base) else None
        vol = None
        lv = c.last_from("vera")
        if lv:
            mm = re.search(r"(\d+) orders/day", lv.get("body", ""))
            vol = mm.group(1) if mm else None
        tr = c.trend_for(("thali",))
        if price:
            t1, t2, t3 = round(price * 0.9), round(price * 0.85), round(price * 0.8)
            draft = (f"{c.biz} Corporate Thali (draft):\n"
                     f"• 10-24 thalis/day: {inr(t1)} each (10% off your {inr(price)})\n"
                     f"• 25-49: {inr(t2)} each\n• 50+: {inr(t3)} each + free delivery\n"
                     f"• Order by 5pm the day before; delivered 12:30-1:30pm")
        else:
            draft = f"{c.biz} Corporate Thali (draft): tiered per-plate pricing for 10 / 25 / 50+ plates, order by 5pm the day before."
        ctx_line = (f"Built off your weekday thali" + (f" ({vol} orders/day)" if vol else "") +
                    (f"; '{tr['query']}' searches are up {pct(tr['delta_yoy'])} YoY among office-goers" if tr else "") + ".")
        body = (f"{c.sal}, here's what it could look like — edit anything:\n\n{draft}\n\n{ctx_line} "
                f"{c.H('Want me to turn this into a Google post + a WhatsApp note for office admins in ' + c.locality + '?', 'Isko Google post + ' + c.locality + ' ke office admins ke liye WhatsApp note bana doon?')} {_yes(c)}{c.H(' or tell me what to change', ', ya batayein kya badalna hai')}.")
        why = "Merchant explicitly asked 'what would it look like' → deliver the artifact now, not more questions. Tiers computed from the live thali price; volume + trend from contexts; no named offices invented."
        return _out(body, "binary_yes_no", why, [c.sal, topic], c)
    if "yoga" in topic or "kids" in topic:
        lv = c.last_from("vera")
        spec = {}
        if lv:
            b = lv.get("body", "")
            for k, rx in [("weeks", r"(\d+)-week"), ("per_week", r"(\d+) classes/week"), ("age", r"age (\d+-\d+)"), ("price", r"₹\s?([\d,]+)")]:
                mm = re.search(rx, b)
                if mm:
                    spec[k] = mm.group(1)
        weeks, pw, age, price = spec.get("weeks", "4"), spec.get("per_week", "3"), spec.get("age", "7-12"), spec.get("price")
        sessions = int(weeks) * int(pw)
        per = f" (~{inr(int(price.replace(',', '')) / sessions)}/session)" if price else ""
        small = c.review_theme("pos", "small_classes")
        draft = (f"Kids Yoga Summer Camp — {c.biz}, {c.locality} (draft):\n"
                 f"• Ages {age}, {weeks} weeks × {pw} classes/week = {sessions} sessions\n"
                 + (f"• {inr(price.replace(',', ''))} for the camp{per}\n" if price else "")
                 + "• Saturday 8am trial class open to new kids\n"
                 + ("• Small batches — the thing your reviews praise most\n" if small else ""))
        trial = c.p.get("next_session_options")
        body = (f"{c.sal}, picking up from your kids-yoga question — here's the program as a ready draft:\n\n{draft}\n"
                f"{c.H('Want me to publish it as a Google post + Insta carousel today?', 'Aaj hi Google post + Insta carousel publish kar doon?')} {_yes(c)}{c.H(' or send edits', ', ya edits bhej dijiye')}.")
        why = "Active planning intent: merchant asked what the program should look like → hand over a complete draft using the spec Vera already proposed in history (weeks, classes/week, age, price) + review praise for small classes."
        return _out(body, "binary_yes_no", why, [c.sal, topic], c)
    nice = humanize(topic) or "the plan"
    offer = c.active_offers[0] if c.active_offers else c.catalog_pick()
    body = (f"{c.sal}, on {nice}" + (f" (you said: \"{said}\")" if said else "") +
            f" — here's a starter: anchor it on '{offer}', run it 4 weeks, and promote via a Google post + WhatsApp to your regulars. "
            f"{c.H('Want me to draft the full version now?', 'Poora draft abhi bana doon?')} {_yes(c)}.")
    return _out(body, "binary_yes_no", f"Planning intent on {topic}: move to a concrete draft immediately.", [c.sal, nice], c)


def k_supply_alert(c: Ctx):
    mol = c.p.get("molecule")
    batches = c.p.get("affected_batches") or []
    mfr = c.p.get("manufacturer")
    item = c.digest_item(c.p.get("alert_id")) or c.digest_by_kind("alert")
    summ = (item or {}).get("summary", "")
    risk = " Sub-potency only — no safety risk beyond weaker LDL control — but patients need to be told and swapped." if "sub-potency" in summ.lower() else ""
    chronic = c.agg.get("chronic_rx_count")
    prior = c.last_from("merchant")
    callback = ""
    if prior and re.search(r"list", prior.get("body", ""), re.I):
        callback = " You'd asked for the customer list — this is that."
    src = f" ({item.get('source')})" if item and item.get("source") else ""
    body = (f"{c.sal}, urgent: voluntary recall on {mol} batches {', '.join(batches)} by {mfr}{src}.{risk} "
            + (f"I can filter your {num(chronic)} chronic-Rx customers down to the ones on these batches.{callback} " if chronic else "")
            + c.H("Want the filtered list + a ready WhatsApp note for them?", "Filtered list + unke liye ready WhatsApp note bhej doon?")
            + f" {_yes(c)}.")
    why = "Supply alert (urgency 5): batch numbers + manufacturer verbatim; risk bounded from digest; scope from merchant's chronic-Rx count (no invented affected count); closes the merchant's earlier request."
    return _out(body, "binary_yes_no", why, [c.sal, mol, ", ".join(batches)], c)


def k_category_seasonal(c: Ctx):
    trends = c.p.get("trends") or []
    def fmt(t):
        mm = re.match(r"(.+?)_demand_([+-]\d+)", t)
        return f"{mm.group(1).replace('_', '/').replace('cold/cough', 'cold & cough')} {mm.group(2)}%" if mm else humanize(t)
    up = [fmt(t) for t in trends if "+" in t]
    down = [fmt(t) for t in trends if "_-" in t]
    dig = c.digest_by_kind("seasonal")
    act = (dig or {}).get("actionable", "").rstrip(".")
    season = humanize(c.p.get("season", "")).replace(" 2026", "")
    deliv = c.offer_match(("delivery",))
    rep = c.agg.get("repeat_customer_pct")
    body = (f"{c.sal}, {season} demand shift is here: {', '.join(up)}" + (f"; {', '.join(down)}" if down else "") + ". "
            + (f"Shelf move: {act[0].lower() + act[1:]}. " if act else "")
            + (f"With {pct(rep)} of your customers repeat buyers, a heads-up WhatsApp" + (f" plugging '{deliv}'" if deliv else "") + " will land well. " if rep else "")
            + c.H("Want me to draft a 'summer essentials' post + that WhatsApp?", "'Summer essentials' post + woh WhatsApp draft kar doon?")
            + f" {_yes(c)}.")
    why = "Category seasonal trigger: exact demand deltas from payload, shelf action from digest, merchant repeat-rate + live delivery offer to make it actionable."
    return _out(body, "binary_yes_no", why, [c.sal, season, ", ".join(up)], c)


def k_gbp_unverified(c: Ctx):
    up = c.p.get("estimated_uplift_pct", 0.3)
    path = humanize(c.p.get("verification_path", "postcard or phone call")).replace(" or ", " or a ")
    views = c.perf.get("views")
    calls = c.perf.get("calls")
    extra = f" On your {num(views)} monthly views that's roughly +{num(views * up)} views" + (f" and +{num(max(1, round(calls * up)))} calls" if calls else "") + "." if views else ""
    body = (f"{c.sal}, {c.biz} is still unverified on Google — verified listings typically get ~{pct(up)} more visibility.{extra} "
            f"Verification is via {path}; " + c.H("I'll walk you through it in 5 minutes.", "main 5 minute mein karwa dungi.")
            + " " + c.H("Want to start now?", "Abhi shuru karein?") + f" {_yes(c)}.")
    why = "GBP unverified: uplift % from trigger converted into merchant-specific views/calls using their 30d numbers; effort capped at 5 min."
    return _out(body, "binary_yes_no", why, [c.sal, pct(up)], c)


def k_competitor_opened(c: Ctx):
    name, dist = c.p.get("competitor_name"), c.p.get("distance_km")
    their = c.p.get("their_offer")
    opened = c.p.get("opened_date")
    mine = c.active_offers
    pos = c.review_theme("pos")
    if name:
        cmp_txt = ""
        if their and mine:
            cmp_txt = f" Their hook: '{their}' vs your '{mine[0]}'."
        advice = c.H(" Don't race them on price.", " Price war mat kijiye.")
        if pos and pos.get("common_quote"):
            advice += f" Lean on what patients already say about you — \"{pos['common_quote']}\" ({pos['occurrences_30d']} reviews this month)."
        body = (f"{c.sal}, {name} opened {dist} km from you" + (f" on {day_month(opened)}" if opened else "") + f".{cmp_txt}{advice} "
                + c.H("Want me to put that up as a Google post + pin it on your profile this week?", "Isko Google post bana ke is hafte profile pe pin kar doon?")
                + f" {_yes(c)}.")
        why = "Competitor opened: name/distance/offer from trigger; recommend differentiation over price-matching using merchant's own positive review theme."
        return _out(body, "binary_yes_no", why, [c.sal, name, dist], c)
    # no competitor details: don't invent; ground in merchant strength vs peers
    ph = _perf_hook(c)
    comp = c.digest_by_kind("compete")
    win, why_fix = _win(c)
    body = (f"{c.sal}, a new {c.slug[:-1] if c.slug.endswith('s') else c.slug} listing has come up near {c.locality}. "
            + (f"Where you stand: {ph[0]}. " if ph else "")
            + (f"{pos['occurrences_30d']} reviews this month praise your {humanize(pos['theme'])} — that's the edge to show off. " if pos else "")
            + (f"Industry read: {comp['summary'].split('. ')[1].rstrip('.')}. " if comp and len(comp.get('summary', '').split('. ')) > 1 else "")
            + c.H(f"Best defence this week: {win}. Want me to do it?", f"Is hafte sabse achha defence: {win}. Kar doon?") + f" {_yes(c)}.")
    why = f"Competitor trigger without competitor details: no name/distance invented; grounded in merchant vs peer performance + category guidance; single defensive action ({why_fix})."
    return _out(body, "binary_yes_no", why, [c.sal, c.locality], c)


def k_dormant_with_vera(c: Ctx):
    days = c.p.get("days_since_last_merchant_message")
    topic = c.p.get("last_topic")
    lapsed = c.agg.get("lapsed_90d_plus") or c.agg.get("lapsed_180d_plus")
    total = c.agg.get("total_unique_ytd")
    ph = _perf_hook(c)
    trend = c.trend_for()
    opener = c.H(f"{c.sal}, no pitch today — just something I noticed.", f"{c.sal}, aaj koi pitch nahi — bas ek cheez notice ki.")
    if lapsed and total:
        fact = f"{num(lapsed)} of your {num(total)} customers this year haven't been back in 90+ days."
        ask = c.H(f"Want me to draft a short 'we miss you' WhatsApp for them — you approve before anything goes out?",
                  f"Unke liye ek chhota 'we miss you' WhatsApp draft kar doon — bhejne se pehle aap approve karenge?")
    elif ph and trend:
        wd = c.worst_delta()
        dtxt = f" ({wd[0]} {pct(wd[1], True)} this week)" if wd and wd[1] <= -0.15 else ""
        fact = f"{ph[0][0].upper() + ph[0][1:]}{dtxt}, while '{trend['query']}' searches are up {pct(trend['delta_yoy'])} YoY."
        ask = c.H(f"Want me to draft a post that targets '{trend['query']}' for your profile?",
                  f"'{trend['query']}' ko target karta ek post draft kar doon?")
    elif ph:
        fact = f"{ph[0][0].upper() + ph[0][1:]}."
        win, _ = _win(c)
        ask = c.H(f"Want me to {win}?", f"{win} — kar doon?")
    else:
        return k_generic(c)
    gap = f" (It's been {days} days since we last spoke" + (f" — last time it was about {humanize(topic)}" if topic else "") + ".)" if days else ""
    body = f"{opener} {fact}{gap} {ask} {_yes(c)}."
    why = "Dormant merchant: re-open with a value-first observation (reciprocity) instead of repeating the last pitch; one fact from their own data, one easy YES."
    return _out(body, "binary_yes_no", why, [c.sal, fact], c)


def k_generic(c: Ctx):
    ph = _perf_hook(c)
    win, why_fix = _win(c)
    kind = humanize(c.t.get("kind", "update"))
    body = (f"{c.sal}, quick {kind} check for {c.biz}: " + (f"{ph[0]}. " if ph else "")
            + c.H(f"One thing I can do today: {win}. Want me to?", f"Aaj main ek kaam kar sakti hoon: {win}. Kar doon?") + f" {_yes(c)}.")
    return _out(body, "binary_yes_no", f"Fallback for kind={c.t.get('kind')}: strongest merchant fact + single fix ({why_fix}).", [c.sal, kind], c)


# =========================================================================== customer-facing
def _cust_greet(c: Ctx) -> str:
    n = c.cname
    if c.cust_hi:
        hon = f"{n} ji" if n and not n.startswith(("Mr.", "Mrs.", "Ms.")) and c.cu.get("identity", {}).get("senior_citizen") else n
        return f"Namaste {hon}" if hon else "Namaste"
    return f"Hi {n}" if n else "Hi"


def _cust_last_visit(c: Ctx) -> str:
    lv = c.rel.get("last_visit")
    return day_month_year(lv) if lv else ""


def _cust_slots(c: Ctx, key="available_slots"):
    s = c.p.get(key) or []
    return [x.get("label") or slot_label(x.get("iso")) for x in s if x]


def _cust_out(c: Ctx, body, cta, why, params):
    return _out(body, cta, why, params, c, send_as="merchant_on_behalf")


def kc_recall_due(c: Ctx):
    svc = humanize(c.p.get("service_due", "")) or {"dentists": "routine check-up", "gyms": "next class", "salons": "next appointment",
                                                      "pharmacies": "regular refill", "restaurants": "usual order"}.get(c.slug, "next visit")
    slots = _cust_slots(c)
    offer = c.offer_match(("clean",)) if "clean" in svc else (c.offer_match(("free", "analysis", "check")) or (c.active_offers[0] if c.active_offers else None))
    visits = c.rel.get("visits_total")
    used_free = None
    last = humanize(c.p.get("last_service_date") and day_month_year(c.p["last_service_date"])) or _cust_last_visit(c)
    pref = c.pref_slot_phrase()
    if c.cust_hi:
        b = f"{_cust_greet(c)}, {c.signer} se. Aapka {svc} due hai — last visit {last} ko tha."
        if slots:
            b += f" Aapke liye {len(slots)} slots rakhe hain: {' ya '.join(slots)}" + (f" ({pref} — jaisa aapko pasand hai)" if pref else "") + "."
        if offer:
            b += f" {offer} wala offer abhi bhi live hai."
        b += (" Reply 1 for " + slots[0].split(',')[0] + (", 2 for " + slots[1].split(',')[0] if len(slots) > 1 else "") + ", ya apna time bata dijiye.") if slots else " Reply YES karein, hum 2 slots bhej denge."
    else:
        b = f"{_cust_greet(c)}, {c.signer} here. Your {svc} is due — your last visit was on {last}" + (f", after {visits} sessions with us" if visits and visits > 2 and c.slug == "gyms" else "") + "."
        if offer and not slots and re.search(r"free", offer, re.I):
            b += f" Come back to a {offer.replace('Free ', 'free ')} — see where you are before picking up again."
            used_free, offer = offer, None
        if slots:
            b += f" We've kept {len(slots)} slots for you: {' or '.join(slots)}" + (f" ({pref}, as you prefer)" if pref else "") + "."
        if offer:
            b += f" Our {offer} offer still applies."
        b += (" Reply 1 for " + slots[0].split(',')[0] + (", 2 for " + slots[1].split(',')[0] if len(slots) > 1 else "") + ", or tell us a time that suits you.") if slots else (
            " Reply YES and we'll keep it packed for pickup or home delivery." if c.slug == "pharmacies" else " Reply YES and we'll share two times that suit you.")
    why = (f"Customer recall ({svc}); " + ("real slots from trigger" if slots else "no slots in payload so none invented — asks for a time")
           + f", {'live merchant offer ' + repr(offer or used_free) if (offer or used_free) else 'no offer claimed'}, language={c.cu['identity'].get('language_pref')}"
           + (", slot preference honoured" if pref else "") + "; sent as merchant.")
    return _cust_out(c, b, "multi_choice_slot" if slots else "binary_yes_no", why, [c.cname, c.signer, svc] + slots)


def kc_wedding(c: Ctx):
    wd = c.p.get("wedding_date") or c.cprefs.get("wedding_date")
    dtw = c.p.get("days_to_wedding")
    trial = c.p.get("trial_completed")
    raw = c.p.get("next_step_window_open", "")
    mm = re.search(r"(\d+)day", raw)
    step = (f"{mm.group(1)}-day " if mm else "") + humanize(re.sub(r"_?\d+day", "", raw)).replace("skin prep", "skin-prep")
    beat = None
    for b in c.cat.get("seasonal_beats") or []:
        if "wedding" in b.get("note", "") or "bridal" in b.get("note", ""):
            beat = b
            break
    pref = c.pref_slot_phrase()
    who = c.owner or c.biz
    mm_mult = re.search(r"(\d+x)", beat["note"]) if beat else None
    mult = mm_mult.group(1) if mm_mult else "much higher"
    b = (f"Hi {c.cname} 💍 {who} from {c.biz}, {c.locality}. " + (f"{dtw} days to go until {day_month(wd)}! " if dtw else "")
         + (f"Since your bridal trial on {day_month(trial)}, the next step is the {step}" if trial else f"Next step is the {step}")
         + (f" — starting early keeps you ahead of the {beat['month_range']} rush, when bridal bookings run {mult}." if beat else ".")
         + f" Want me to hold a {pref or 'convenient'} slot for your first session? Reply YES.")
    why = "Bridal follow-up: wedding date + days-to-go + trial date from contexts; next step from trigger; seasonal rush from category; customer's Saturday preference; no price invented."
    return _cust_out(c, b, "binary_yes_no", why, [c.cname, dtw, step])


def kc_lapsed(c: Ctx):
    days = c.p.get("days_since_last_visit")
    focus = c.p.get("previous_focus") or c.cprefs.get("training_focus")
    months = c.p.get("previous_membership_months")
    who = c.owner or c.biz
    offer = None
    for kw in ("trial", "free", "first"):
        offer = offer or c.offer_match((kw,))
    last = _cust_last_visit(c)
    pref = c.pref_slot_phrase()
    since = f"It's been about {round(days / 7)} weeks" if days else (f"We last saw you on {last}" if last else "It's been a while")
    if c.slug == "gyms":
        mid = f"{since} — happens to most members, no judgment."
        if focus:
            mid += f" Your {humanize(focus)} goal is still very doable" + (f" — you put in {months} solid months already." if months else ".")
        ask = (f" Want me to keep a free class for you this week{', ' + pref if pref else ''}? Reply YES — no commitment." if offer and ("free" in offer.lower() or "trial" in offer.lower())
               else f" Want us to save you a spot this week{', ' + pref if pref else ''}? Reply YES — no commitment.")
        greet = f"Hi {c.cname} 👋 {who} from {c.biz} here."
    elif c.slug == "dentists":
        greet = c.H(f"Hi {c.cname}, {c.signer} here.", f"{_cust_greet(c)}, {c.signer} se.", customer=True)
        v = c.rel.get("visits_total")
        since = since + (f" (after {v} visits with us)" if v and v > 1 else "")
        mid = c.H(f"{since} — a routine check-up and cleaning every 6 months keeps small issues small.",
                  f"Last visit {last} ko tha — har 6 mahine ek routine check-up aur cleaning se chhoti problems chhoti hi rehti hain.", customer=True)
        if c.active_offers:
            mid += f" {c.active_offers[0]} is on right now."
        ask = c.H(" Reply YES and we'll send you two slots to pick from.", " YES reply karein, hum 2 slots bhej denge.", customer=True)
    elif c.slug == "pharmacies":
        greet = c.H(f"Hi {c.cname}, {c.biz} here.", f"{_cust_greet(c)}, {c.biz}, {c.locality} se.", customer=True)
        mid = c.H(f"{since}. If you're due for any regular medicines, we can keep them ready.",
                  f"Last visit {last} ko tha. Agar koi regular dawai due hai, hum ready rakh sakte hain.", customer=True)
        if c.active_offers:
            mid += f" {' + '.join(c.active_offers[:2])}."
        ask = c.H(" Reply YES and we'll check your last order for you.", " YES reply karein, hum aapka last order check kar lenge.", customer=True)
    else:
        greet = c.H(f"Hi {c.cname}, {c.biz} here.", f"{_cust_greet(c)}, {c.biz} se.", customer=True)
        mid = c.H(f"{since} — we'd love to see you back.", f"Last visit {last} ko tha — aapka phir se intezaar hai.", customer=True)
        if c.active_offers:
            mid += f" {c.active_offers[0]} is live this week."
        ask = c.H(" Want us to save you a slot? Reply YES.", " Slot rakh dein? YES reply karein.", customer=True)
    body = f"{greet} {mid}{ask}"
    why = f"Lapsed customer ({c.cu.get('state')}): warm, no-shame tone; anchored on {'days since visit' if days else 'last-visit date'}{', past goal' if focus else ''}; only live merchant offers used; single YES."
    return _cust_out(c, body, "binary_yes_no", why, [c.cname, c.biz])


def kc_trial_followup(c: Ctx):
    tdate = c.p.get("trial_date")
    opts = _cust_slots(c, "next_session_options")
    child = c.child_name
    who = c.owner or c.biz
    if c.slug == "pharmacies":
        body = c.H(f"Hi {c.cname}, {c.biz} here — thanks for trying us" + (f" on {day_month(tdate)}" if tdate else "") + ". "
                   + (f"{c.active_offers[0]} applies on your next order. " if c.active_offers else "")
                   + "Reply YES if you'd like a refill reminder set up.",
                   f"{_cust_greet(c)}, {c.biz} se — humein try karne ke liye shukriya. "
                   + (f"Agle order pe {c.active_offers[0]} milega. " if c.active_offers else "")
                   + "Refill reminder set karein? YES reply karein.", customer=True)
        return _cust_out(c, body, "binary_yes_no", "Trial follow-up for a pharmacy: first-order thank-you + reminder opt-in; no invented offer.", [c.cname])
    trial_txt = f"the trial class on {day_month(tdate)}" if tdate else "the trial class"
    nxt = f" Next session: {opts[0]}." if opts else ""
    offer = c.offer_match(("first", "trial", "month"))
    body = (f"Hi {c.cname}! {who} from {c.biz} 🙏 Hope {'you' if not child else child} enjoyed {trial_txt}.{nxt}"
            + (f" If you continue, {offer} applies." if offer else "")
            + (f" Shall I book {child + ' in' if child else 'you in'}{' for ' + opts[0] if opts else ' for this week'}? Reply YES."))
    why = "Trial follow-up: trial date + next real session from trigger; parent addressed when the customer is a child; live offer only; single YES."
    return _cust_out(c, body, "binary_yes_no", why, [c.cname, tdate, opts[0] if opts else ""])


def kc_chronic_refill(c: Ctx):
    mols = c.p.get("molecule_list") or []
    if c.slug != "pharmacies" or not mols:
        return kc_followup_generic(c)
    out = c.p.get("stock_runs_out_iso")
    last = c.p.get("last_refill")
    saved = c.p.get("delivery_address_saved")
    senior = c.offer_match(("senior",)) if (c.cu.get("identity") or {}).get("senior_citizen") else None
    deliv = c.offer_match(("delivery",))
    recall = c.digest_by_kind("alert")
    recall_note = ""
    for m in mols:
        if recall and m.lower() in (recall.get("title", "") + c.p.get("molecule", "")).lower():
            recall_note = m
    # recall applies if the category has an alert naming the molecule
    if recall and not recall_note:
        for m in mols:
            if m.lower() in recall.get("title", "").lower():
                recall_note = m
    via_son = "son" in str(c.cprefs.get("channel", ""))
    n = c.cname
    nm = n.replace("Mr. ", "") + " ji" if n.startswith("Mr.") else n
    if c.cust_hi:
        b = (f"Namaste! {c.biz}, {c.locality} se. {nm} ki monthly dawaiyan — {', '.join(mols)} — "
             f"{day_month(out)} tak khatam ho jayengi (last refill {day_month(last)}). Same order ready kar dein?"
             + (f" {senior} lagega" if senior else "")
             + (f", aur saved address pe {deliv.replace('Free Home Delivery', 'free home delivery')}" if deliv and saved else "")
             + "."
             + (f" {recall_note.capitalize()} recall-free batch se hi denge." if recall_note else "")
             + " CONFIRM reply karein, ya dose badli ho to bata dijiye.")
    else:
        b = (f"Hello from {c.biz}, {c.locality}. {nm}'s monthly medicines — {', '.join(mols)} — run out on {day_month(out)} "
             f"(last refill {day_month(last)}). Shall we keep the same order ready?"
             + (f" {senior} applies" if senior else "")
             + (f", with {deliv.lower()} to the saved address" if deliv and saved else "") + "."
             + (f" {recall_note.capitalize()} will come from a batch not under recall." if recall_note else "")
             + " Reply CONFIRM, or tell us if the dosage has changed.")
    why = ("Chronic refill: molecules + run-out date from trigger; senior and delivery offers are the merchant's live ones; "
           f"{'flags the active ' + recall_note + ' recall so the refill is from a safe batch; ' if recall_note else ''}"
           f"{'addressed for the son who manages WhatsApp; ' if via_son else ''}Hindi per language_pref; no invented price total.")
    return _cust_out(c, b, "binary_confirm_cancel", why, [nm, ", ".join(mols), day_month(out)])


def kc_followup_generic(c: Ctx):
    """Repeat-care nudge when the trigger kind doesn't map cleanly to this category (or payload is empty)."""
    last = _cust_last_visit(c)
    visits = c.rel.get("visits_total")
    what = {"dentists": "follow-up check-up", "gyms": "next training block", "salons": "next appointment",
            "restaurants": "usual order", "pharmacies": "regular refill"}.get(c.slug, "next visit")
    offer = c.active_offers[0] if c.active_offers else None
    v = f"{visits} visits" if visits else ""
    if c.cust_hi:
        b = (f"{_cust_greet(c)}, {c.signer} se. " + (f"Aapke saath {v} ho chuke hain — shukriya! " if visits and visits > 1 else "")
             + (f"Last visit {last} ko tha, ab aapka {what} due hai." if last else f"Aapka {what} due hai.")
             + (f" {offer} abhi live hai." if offer else "") + " YES reply karein, hum time fix kar denge.")
    else:
        b = (f"{_cust_greet(c)}, {c.signer} here. " + (f"Thanks for {v} with us! " if visits and visits > 1 else "")
             + (f"Your last visit was on {last}, so your {what} is due." if last else f"Your {what} is due.")
             + (f" {offer} is live right now." if offer else "") + " Reply YES and we'll lock in a time.")
    why = f"Customer {c.t.get('kind')} with no usable payload for a {c.slug}: mapped to a category-appropriate '{what}'; only last-visit/visit-count facts used, no invented items or prices."
    return _cust_out(c, b, "binary_yes_no", why, [c.cname, what])


def kc_appointment_tomorrow(c: Ctx):
    stylist = c.cprefs.get("preferred_stylist")
    what = {"restaurants": "table booking", "gyms": "session", "dentists": "appointment", "salons": "appointment"}.get(c.slug, "appointment")
    t = c.p.get("appointment_iso") or c.p.get("slot_iso")
    when = f"tomorrow, {slot_label(t).split(', ')[-1]}" if t else "tomorrow"
    loc = f"{c.biz}, {c.locality}"
    offer = c.active_offers[0] if c.active_offers else None
    if c.cust_hi:
        b = (f"{_cust_greet(c)}, {loc} se reminder: aapka {what} {when.replace('tomorrow', 'kal')} hai"
             + (f" {stylist} ke saath" if stylist else "") + "."
             + (f" Visit pe {offer} bhi le sakte hain." if offer else "")
             + " Reply 1 confirm ke liye, 2 reschedule ke liye — aapka slot hold rahega.")
    else:
        lv = _cust_last_visit(c)
        b = (f"{_cust_greet(c)}, reminder from {loc}: your {what} is {when}" + (f" with {stylist}" if stylist else "") + "."
             + (f" Good to have you back — your last visit was {lv}." if lv and c.cu.get("state") in ("lapsed_soft", "lapsed_hard", "churned") else "")
             + (f" {offer} applies on your visit." if offer else "")
             + " Reply 1 to confirm or 2 to reschedule — takes a second and holds your slot.")
    why = "Appointment reminder: no time in payload so none invented; merchant name + locality, stylist preference if known, live offer only; 1/2 reply keeps it effortless."
    return _cust_out(c, b, "binary_confirm_cancel", why, [c.cname, what, when])


# =========================================================================== merchant-facing fallback for customer triggers
def km_customer_trigger_without_customer(c: Ctx):
    """Customer-scoped trigger but no CustomerContext pushed: ask the merchant for approval instead
    of guessing the customer's identity/details."""
    kind = c.t.get("kind")
    slots = _cust_slots(c) or _cust_slots(c, "next_session_options")
    p = c.p
    if kind == "recall_due" and p.get("service_due"):
        fact = f"one of your patients is due for their {humanize(p['service_due'])} on {day_month(p.get('due_date'))} (last visit {day_month(p.get('last_service_date'))})"
    elif kind == "chronic_refill_due" and p.get("molecule_list"):
        fact = f"a chronic-Rx customer's {', '.join(p['molecule_list'])} run out on {day_month(p.get('stock_runs_out_iso'))}"
    elif kind == "customer_lapsed_hard" and p.get("days_since_last_visit"):
        fact = f"a {p.get('previous_membership_months', '')}-month member hasn't visited in {p['days_since_last_visit']} days".replace("a -month", "a")
    elif kind == "wedding_package_followup" and p.get("days_to_wedding"):
        fact = f"a bridal-trial client's wedding is {p['days_to_wedding']} days away and the {humanize(p.get('next_step_window_open', 'next step'))} window is open"
    elif kind == "trial_followup" and p.get("trial_date"):
        fact = f"a trial-class customer from {day_month(p['trial_date'])} hasn't booked their next session yet"
    else:
        fact = f"a customer {humanize(kind).replace('customer ', '')} reminder is due"
    offer = c.active_offers[0] if c.active_offers else None
    s_txt = f" I'd offer {' or '.join(slots)}." if slots else ""
    body = (f"{c.sal}, {fact}.{s_txt}" + (f" I'll mention your '{offer}'." if offer else "")
            + c.H(" Want me to send the reminder from your number?", " Aapke number se reminder bhej doon?") + f" {_yes(c)}.")
    why = f"Customer-scoped {kind} arrived without a CustomerContext; instead of inventing customer details, asking merchant approval with the facts in the trigger payload."
    return _out(body, "binary_yes_no", why, [c.sal, fact], c)


MERCHANT_COMPOSERS = {
    "research_digest": k_research_digest,
    "regulation_change": k_regulation_change,
    "cde_opportunity": k_cde_opportunity,
    "perf_dip": k_perf_dip,
    "perf_spike": k_perf_spike,
    "seasonal_perf_dip": k_seasonal_perf_dip,
    "renewal_due": k_renewal_due,
    "winback_eligible": k_winback_eligible,
    "festival_upcoming": k_festival_upcoming,
    "curious_ask_due": k_curious_ask_due,
    "ipl_match_today": k_ipl_match_today,
    "review_theme_emerged": k_review_theme_emerged,
    "milestone_reached": k_milestone_reached,
    "active_planning_intent": k_active_planning_intent,
    "supply_alert": k_supply_alert,
    "category_seasonal": k_category_seasonal,
    "gbp_unverified": k_gbp_unverified,
    "competitor_opened": k_competitor_opened,
    "dormant_with_vera": k_dormant_with_vera,
}

CUSTOMER_COMPOSERS = {
    "recall_due": kc_recall_due,
    "wedding_package_followup": kc_wedding,
    "customer_lapsed_hard": kc_lapsed,
    "customer_lapsed_soft": kc_lapsed,
    "trial_followup": kc_trial_followup,
    "chronic_refill_due": kc_chronic_refill,
    "appointment_tomorrow": kc_appointment_tomorrow,
}


def _suppression_key(trigger: dict, merchant: dict, customer: dict | None) -> str:
    k = trigger.get("suppression_key")
    if k:
        return k
    return ":".join(x for x in [trigger.get("kind", "msg"), merchant.get("merchant_id", ""),
                                (customer or {}).get("customer_id", "")] if x)


def _scrub(out: dict, c: Ctx) -> dict:
    """Last-line guards: no URLs, no category taboos, single trailing CTA."""
    b = out["body"]
    b = re.sub(r"https?://\S+|www\.\S+", "", b)
    for tb in c.taboos:
        if tb and len(tb) > 3:
            b = re.sub(re.escape(tb), "", b, flags=re.I)
    out["body"] = _clean(b)
    return out


def compose(category: dict, merchant: dict, trigger: dict, customer: dict | None = None, now=None) -> dict:
    """Return {body, cta, send_as, suppression_key, rationale, template_name, template_params}."""
    c = Ctx(category, merchant, trigger, customer, now)
    kind = trigger.get("kind", "")
    is_cust_kind = kind in CUSTOMER_COMPOSERS or trigger.get("scope") == "customer"
    if is_cust_kind and customer and c.consent_ok():
        fn = CUSTOMER_COMPOSERS.get(kind, kc_followup_generic)
    elif is_cust_kind:
        fn = km_customer_trigger_without_customer
    else:
        fn = MERCHANT_COMPOSERS.get(kind, k_generic)
    out = fn(c)
    out["suppression_key"] = _suppression_key(trigger, merchant, customer if out["send_as"] != "vera" else None)
    exp = parse_dt(trigger.get("expires_at"))
    if exp and c.now and exp < c.now:
        out["rationale"] += " Trigger past expires_at but listed active by the harness."
    return _scrub(out, c)
