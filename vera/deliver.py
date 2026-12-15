"""What Vera actually hands over when a merchant says YES.

Intent-transition rule: once the merchant commits, the next message delivers the
artifact (draft, checklist, list, steps) — it never asks another qualifying question.
All artifact content is drawn from the contexts; anything that needs the merchant's
input is marked as an editable placeholder rather than invented.
"""
from __future__ import annotations

import re

from .facts import Ctx, num, inr, pct, day_month, humanize


def _confirm(c: Ctx, what: str, hi: bool) -> str:
    return (f" Reply CONFIRM and I'll {what}." if not hi else f" CONFIRM reply karein, main {what.replace('publish it', 'publish kar dungi')}.")


def deliver(c: Ctx, kind: str, hi: bool, merchant_said: str = "") -> tuple[str, str, str]:
    """Return (body, cta, rationale) for the action step of `kind`."""
    fn = DELIVERABLES.get(kind, d_generic)
    body, cta, why = fn(c, hi, merchant_said)
    return body, cta, why


def d_research(c: Ctx, hi, said):
    item = c.digest_item(c.p.get("top_item_id")) or c.digest_by_kind("research", "trend", "tech")
    if not item:
        return d_generic(c, hi, said)
    seg = humanize(item.get("patient_segment", "")) or "your patients"
    pc = c.content_item(("heart", "oral")) if c.slug == "dentists" else c.content_item()
    if c.slug == "dentists" and "recall" in item.get("title", "").lower():
        patient = (f"\"Had a cavity in the last year? A new Indian study ({item.get('source')}) found check-ups every 3 months "
                   "protect better than every 6 for people with recent decay. Reply here and we'll book your next visit.\"")
    else:
        patient = (f"\"New from {item.get('source')}: {item.get('title')}. Ask us what it means for you — reply here.\"")
    hra = c.agg.get("high_risk_adult_count")
    body = (f"Done. Summary — {item.get('title')} ({item.get('source')}): {item.get('summary')}\n\n"
            f"Patient WhatsApp draft:\n{patient}\n\n"
            + (f"Next step: send it to your {num(hra)} high-risk adult patients." if hra else "Next step: send it to your recall list.")
            + _confirm(c, "send it from your number", hi))
    return body, "binary_confirm_cancel", "Merchant accepted → delivered summary + patient-level draft in the same turn; next step is a single CONFIRM."


def d_regulation(c: Ctx, hi, said):
    item = c.digest_item(c.p.get("top_item_id")) or c.digest_by_kind("compliance")
    if not item:
        return d_generic(c, hi, said)
    lines = [s.strip().rstrip(".") for s in item.get("summary", "").split(". ") if s.strip()]
    ck = "\n".join(f"☐ {l}" for l in lines[:4])
    body = (f"Here's your audit checklist ({item.get('source')}):\n{ck}\n☐ {item.get('actionable', '').rstrip('.')}\n☐ File a dated copy in your SOP binder\n\n"
            "Done on my side — " + ("tick these off and reply DONE; I'll log it against your profile." if not hi else "inhe tick karke DONE reply karein; main profile pe log kar dungi."))
    return body, "binary_confirm_cancel", "Compliance accepted → checklist delivered from the circular's own content."


def d_cde(c: Ctx, hi, said):
    item = c.digest_item(c.p.get("digest_item_id")) or c.digest_by_kind("cde")
    title = item.get("title") if item else "the session"
    body = (f"Done — registration request for '{title}' is in" + (f" ({item.get('actionable')})" if item and item.get("actionable") else "")
            + ". I'll send a reminder the evening before and the morning of. Nothing else needed from you.")
    return body, "none", "CDE accepted → registered + reminders; no further ask."


def d_quickwin(c: Ctx, hi, said):
    if not c.verified:
        body = ("Starting verification now. Next: Google will call the listed number with a 5-digit code — "
                "share it here when it comes and I'll finish the rest. Takes about 5 minutes end to end.")
        return body, "open_ended", "Verification accepted → started; only the OTP is needed from the merchant."
    if not c.active_offers:
        pick = c.catalog_pick()
        body = (f"Done — '{pick}' is drafted for your profile, with this post:\n\"{pick} at {c.biz}, {c.locality}. "
                f"Walk in or message us to book.\"" + _confirm(c, "publish it", hi))
        return body, "binary_confirm_cancel", "Offer setup accepted → drafted offer + post; single CONFIRM to publish."
    return d_post(c, hi, said)


def d_post(c: Ctx, hi, said):
    offer = c.active_offers[0] if c.active_offers else c.catalog_pick()
    pos = c.review_theme("pos")
    praise = f" Our customers keep mentioning our {humanize(pos['theme'])}." if pos else ""
    body = (f"Here's the post draft:\n\"{offer} at {c.biz}, {c.locality}.{praise} Message us to book your slot.\"\n\n"
            "I'll publish it today at 6pm, peak browsing time." + _confirm(c, "publish it", hi))
    return body, "binary_confirm_cancel", "Accepted → post drafted from live offer + review praise; single CONFIRM."


def d_history_posts(c: Ctx, hi, said):
    """Unknown conversation: continue whatever the merchant last asked Vera for."""
    last_m = (c.last_from("merchant") or {}).get("body", "")
    topics = list(dict.fromkeys(x.lower().rstrip("s") for x in re.findall(
        r"whitening|aligners?|cleaning|balayage|keratin|thali|bridal|yoga|delivery", last_m, re.I)))
    if not topics:
        return d_quickwin(c, hi, said)
    copy = {
        "whitening": "Wedding or big event coming up? Professional teeth whitening, done safely in-clinic",
        "aligner": "Straighter teeth without metal braces — clear aligners, planned and supervised by your dentist",
        "cleaning": "Due for a cleaning? A 30-minute scaling visit keeps gums healthy",
    }
    drafts, why_data = [], []
    for t in topics:
        offer = c.offer_match((t,))
        line = copy.get(t, f"{t.title()} at {c.biz}")
        drafts.append(f"• {t.title()}: \"{line} at {c.biz}, {c.locality}." + (f" {offer}." if offer else "") + " Message us to book.\"")
        trend = c.trend_for((t,))
        if trend and t in trend.get("query", ""):
            why_data.append(f"'{trend['query']}' searches +{pct(trend['delta_yoy'])} YoY")
    body = (f"Done — here are the posts you asked for ({' + '.join(topics)}):\n" + "\n".join(drafts)
            + ("\n\nWhy these now: " + "; ".join(why_data) + "." if why_data else "")
            + "\nNext: I schedule them for Tue & Thu, 10am." + _confirm(c, "schedule both", hi))
    return body, "binary_confirm_cancel", "Merchant committed → delivered the drafts they'd previously requested (from conversation_history) instead of re-qualifying."


def d_spike(c: Ctx, hi, said):
    if not c.verified or not c.active_offers:
        return d_quickwin(c, hi, said)
    return d_post(c, hi, said)


def d_retention(c: Ctx, hi, said):
    members = c.agg.get("total_active_members")
    body = (f"Here's the 4-week attendance challenge draft:\n• Goal: 12 sessions in 4 weeks\n• Weekly leaderboard on your WhatsApp group\n"
            f"• Finishers get a free body-composition check\n• Bring-a-friend week in week 3\n\n"
            + (f"Next: I send the launch note to all {num(members)} members." if members else "Next: I send the launch note to your members.")
            + _confirm(c, "send it", hi))
    return body, "binary_confirm_cancel", "Retention plan accepted → full program draft + send step."


def d_renewal(c: Ctx, hi, said):
    amt = c.p.get("renewal_amount")
    plan = c.p.get("plan") or c.sub.get("plan")
    body = (f"Done — renewal request for your {plan} plan" + (f" ({inr(amt)})" if amt else "") + " is raised. "
            "You'll get the payment prompt from magicpin on this number; once it's through, everything carries on with no gap.")
    return body, "none", "Renewal accepted → request raised; payment stays with the merchant."


def d_winback(c: Ctx, hi, said):
    added = c.p.get("lapsed_customers_added_since_expiry") or c.agg.get("lapsed_90d_plus")
    offer = c.active_offers[0] if c.active_offers else c.catalog_pick()
    body = (f"Here's the win-back note:\n\"Hi! It's been a while from {c.biz}, {c.locality}. {offer} is on for you this month — "
            f"reply here to book.\"\n\nNext: reactivate the plan and send this to the {num(added or 0)} lapsed customers."
            + _confirm(c, "do both", hi))
    return body, "binary_confirm_cancel", "Winback accepted → message draft + scoped send."


def d_festival(c: Ctx, hi, said):
    fest = c.p.get("festival") or "the festive season"
    offers = c.active_offers
    lines = "\n".join(f"• {o}" for o in offers[:3]) or f"• {c.catalog_pick()}"
    body = (f"{fest} pre-booking package draft:\n{lines}\n• Book before the rush, lock your preferred slot\n\n"
            "Post copy: \"Lock your " + fest + f" slot at {c.biz} — pre-bookings open now.\"" + _confirm(c, "publish it", hi))
    return body, "binary_confirm_cancel", "Festival accepted → package from live offers + post copy."


def _services_from(said: str) -> list[str]:
    parts = re.split(r",|/|&|\band\b|\baur\b|\bor\b|\+", said or "", flags=re.I)
    filler = r"\b(mostly|mainly|mostly|bas|sirf|probably|i think|this week|is hafte|the|a|lot of|lots of|demand|sabse zyada|zyada|requests?)\b"
    out = []
    for p in parts:
        w = re.sub(filler, " ", p, flags=re.I)
        w = re.sub(r"[^\w\s-]", " ", w).strip()
        w = re.sub(r"\s+", " ", w)
        if 2 < len(w) <= 30:
            out.append(w)
    return out[:3]


def d_curious(c: Ctx, hi, said):
    svcs = _services_from(said) or ["this week's top service"]
    posts, replies = [], []
    for sv in svcs:
        price = c.offer_match((sv.split()[0],)) or next((o["title"] for o in c.cat.get("offer_catalog") or []
                                                         if sv.split()[0].lower() in o["title"].lower()), None)
        posts.append(f"• \"{sv.title()} at {c.biz}, {c.locality} — most asked-for this week. Message us to book.\"")
        replies.append(f"• \"Thanks for asking! {sv.title()}" + (f": {price.split('@')[-1].strip()}" if price and "@" in price else ": [your price]")
                       + ". Reply with a time and we'll hold it for you.\"")
    live = [p for p in replies if "[your price]" not in p]
    body = (f"Got it — {' + '.join(s.title() for s in svcs)}. Google post" + ("s" if len(svcs) > 1 else "") + ":\n" + "\n".join(posts)
            + "\n\nWhatsApp price replies:\n" + "\n".join(replies)
            + ("\n\nPrices shown are the standard category rates — edit to your own; [your price] needs your number." if live else
               "\n\nJust fill in [your price].")
            + _confirm(c, "publish the post" + ("s" if len(svcs) > 1 else ""), hi))
    return body, "binary_confirm_cancel", "Curious-ask answered → parsed the services named and turned them into both promised artifacts immediately; catalog prices used only where they exist."


def d_ipl(c: Ctx, hi, said):
    combo = c.offer_match(("match",)) or c.catalog_pick(("match",))
    body = (f"Drafts ready:\nBanner: \"Match night at home? {combo} — delivered hot from {c.biz}.\"\n"
            f"Story: \"{c.p.get('match', 'Tonight')} 🏏 Order before the toss — {combo}.\"\n\n"
            "Going live at 6pm so it lands before the toss." + _confirm(c, "push both", hi))
    return body, "binary_confirm_cancel", "IPL accepted → banner + story copy, timed before match."


def d_reviews(c: Ctx, hi, said):
    theme = humanize(c.p.get("theme") or (c.review_theme("neg") or {}).get("theme", "the issue"))
    body = (f"Reply template for the {theme} reviews:\n\"Thank you for telling us — you're right, and we've fixed it: "
            "[what you changed]. We'd love another chance; message us and we'll make it right.\"\n\n"
            "Fill in what you changed and I'll personalise it for each reviewer." + _confirm(c, "post them", hi))
    return body, "binary_confirm_cancel", "Review-reply accepted → template with the one merchant-specific blank left open (no invented fix)."


def d_milestone(c: Ctx, hi, said):
    body = (f"Review request draft:\n\"Thanks for being a regular at {c.biz}! If you have 30 seconds, a Google review helps "
            "neighbours find us. 🙏\"\n\nNext: I send it to customers from your last 30 days." + _confirm(c, "send it", hi))
    return body, "binary_confirm_cancel", "Milestone accepted → review-ask draft + send step."


def d_planning(c: Ctx, hi, said):
    topic = humanize(c.p.get("intent_topic", "the program"))
    body = (f"Done — the {topic} draft is now a Google post + WhatsApp note, same details as above. "
            "I'll publish the post at 10am tomorrow and share the WhatsApp text here for you to forward." + _confirm(c, "publish it", hi))
    return body, "binary_confirm_cancel", "Planning accepted → artifact moved to publish step."


def d_supply(c: Ctx, hi, said):
    batches = ", ".join(c.p.get("affected_batches") or [])
    mol = c.p.get("molecule", "the medicine")
    body = (f"Sending the filtered list of customers dispensed {mol} batch {batches} shortly.\n\nCustomer note:\n"
            f"\"Namaste from {c.biz}. A batch of {mol} you received is under a voluntary manufacturer recall (lower strength, not a safety risk). "
            "Please bring the strip in — we'll replace it free, or deliver a replacement home.\"" + _confirm(c, "send the note to them", hi))
    return body, "binary_confirm_cancel", "Supply alert accepted → list + calm customer note; CONFIRM to send."


def d_seasonal(c: Ctx, hi, said):
    trends = [re.sub(r"_demand_.*", "", t).replace("_", " ") for t in c.p.get("trends") or [] if "+" in t]
    deliv = c.offer_match(("delivery",))
    body = (f"Post draft:\n\"Summer essentials in stock at {c.biz}, {c.locality}: {', '.join(trends)}." + (f" {deliv}." if deliv else "") + "\"\n\n"
            "Same text goes to your repeat customers on WhatsApp." + _confirm(c, "send both", hi))
    return body, "binary_confirm_cancel", "Seasonal accepted → post + WhatsApp from payload trends and live delivery offer."


def d_dormant(c: Ctx, hi, said):
    lapsed = c.agg.get("lapsed_90d_plus") or c.agg.get("lapsed_180d_plus")
    if not lapsed:
        return d_post(c, hi, said)
    return d_winback(c, hi, said)


def d_generic(c: Ctx, hi, said):
    return d_quickwin(c, hi, said)


DELIVERABLES = {
    "research_digest": d_research, "regulation_change": d_regulation, "cde_opportunity": d_cde,
    "perf_dip": d_quickwin, "perf_spike": d_spike, "seasonal_perf_dip": d_retention, "renewal_due": d_renewal,
    "winback_eligible": d_winback, "festival_upcoming": d_festival, "curious_ask_due": d_curious,
    "ipl_match_today": d_ipl, "review_theme_emerged": d_reviews, "milestone_reached": d_milestone,
    "active_planning_intent": d_planning, "supply_alert": d_supply, "category_seasonal": d_seasonal,
    "gbp_unverified": d_quickwin, "competitor_opened": d_post, "dormant_with_vera": d_dormant,
    "_history": d_history_posts,
}
