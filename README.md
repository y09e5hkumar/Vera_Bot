# Vera message engine — magicpin AI Challenge

A deterministic `compose(category, merchant, trigger, customer?)` and the 5-endpoint bot the judge harness talks to. Pure Python 3.9+ standard library: no LLM at runtime, no API keys, no dependencies.

## Run it

```bash
python server.py                       # bot on http://localhost:8080/v1/*
python tests/smoke_test.py             # contract + behaviour checks (bot must be running)
python tests/conversation_demo.py      # full multi-turn conversations, printed
python tests/check_all.py              # composes all 100 triggers: determinism, URLs, taboos, number provenance
python scripts/run_pairs.py            # writes submission.jsonl for the 30 canonical test pairs
```

The 30 test pairs live in `expanded/`, which the official generator produces: `cd magicpin-ai-challenge/dataset && python generate_dataset.py --out ../../expanded`. A copy is already included.

**Official judge:** in `magicpin-ai-challenge/judge_simulator.py`, set `LLM_PROVIDER` and `LLM_API_KEY` (and keep `BOT_URL = "http://localhost:8080"`). Then run `python magicpin-ai-challenge/judge_simulator.py`. Restart the bot between judge runs, because re-pushing the same context version correctly returns `409 stale_version`. To submit, expose port 8080 publicly (any host, or `ngrok http 8080`).

## Approach

**1. Facts layer (`vera/facts.py`).** Every number in a message is read or computed from the pushed contexts:
- the merchant measured against category peer stats (CTR, calls, views)
- 7-day deltas
- live offers, with the offer catalog as fallback
- digest items and source citations
- the seasonal beat for the month of `now`
- trend signals, excluding other cities' queries
- review themes and conversation history

`tests/check_all.py` flags any body number that isn't in the input. The only ones it flags are explicit derivations: tier prices, churn × members, uplift × views, peer ratios.

**2. One composer per trigger kind (`vera/compose.py`)**, all 26 kinds, merchant-facing and customer-facing. Each one decides first, then writes:
- **IPL match on a Sunday:** the digest shows Saturday matches cut covers 12%, so it recommends delivery. It also notices the merchant's BOGO offer is Tue–Thu only and won't apply.
- **Diwali 188 days out:** it says pre-bookings, not discounts.
- **perf_dip trigger when the numbers are actually up:** it says so, and flags the expired plan as the real risk.
- **Competitor trigger with no details:** no competitor gets invented; the message rests on the merchant's own peer position.

75 of the 100 triggers carry placeholder payloads, so each composer has a grounded fallback for them.

**3. Voice.**
- Dentists are addressed as "Dr. {name}" in a clinical register; the other categories each get their own voice.
- Merchants whose languages include `hi` get Hindi-English code-mix. Customers get their `language_pref`.
- Every message ends with a single CTA. URLs and category taboo words are scrubbed.

**4. Tick planner (`vera/store.py`).**
- At most one message per recipient per tick, choosing the highest urgency × impact trigger. The rationale names the triggers it deferred.
- Suppression keys are never re-sent, opted-out merchants are skipped, and the 20-action cap is respected.
- A customer trigger that arrives without its CustomerContext becomes a merchant approval request rather than a guessed customer message.

**5. Replies (`vera/reply.py`, `vera/deliver.py`).**
- **Opt-out or hostility:** end, and suppress the merchant.
- **Auto-replies:** counted per merchant across conversations. The first gets one nudge to the owner, the second a 24h wait, the third ends the conversation.
- **Commitment** ("let's do it", "haan kar do"): goes straight to the artifact (post drafts, checklist, recall note) with a single CONFIRM. There are no further qualifying questions.
- **Off-topic asks** (GST and similar): a polite boundary, then back to the open action.
- **Other cases:** answers to "how long" and "how much" come from context, and "later" or "busy" gets a wait. Language is detected on each turn.

## Tradeoffs

Rules over an LLM give determinism, sub-50 ms ticks and zero hallucination risk. The cost is that phrasing varies less than an LLM's would. Adding an LLM rewrite step limited to the selected facts would be the next step.

## What would help most

- Real booking slots and appointment times in placeholder triggers.
- Each merchant's own service prices; today only the category catalog has prices.
- Review counts and ratings for every merchant.
