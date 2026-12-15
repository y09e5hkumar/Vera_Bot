"""Deterministic fact extraction over the 4 contexts.

Everything a composer says must come from here, and everything here is read
or computed from the pushed contexts — never invented. Composers pick facts;
this module guarantees provenance.
"""
from __future__ import annotations

import re
from datetime import datetime, date, timezone

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DEFAULT_NOW = datetime(2026, 4, 26, 10, 0, tzinfo=timezone.utc)  # dataset's reference date


# --------------------------------------------------------------------------- formatting
def num(n) -> str:
    """Indian digit grouping: 12400 -> 12,400 ; 125000 -> 1,25,000."""
    try:
        n = int(round(float(n)))
    except (TypeError, ValueError):
        return str(n)
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if n < 0 else "") + s


def inr(n) -> str:
    return "₹" + num(n)


def pct(x, signed=False) -> str:
    """0.18 -> '18%'; signed -> '+18%' / '-18%'. Accepts 40 as 40%."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return str(x)
    if abs(v) <= 1.5:
        v *= 100
    r = int(round(v)) if abs(v - round(v)) < 0.05 or abs(v) >= 10 else round(v, 1)
    sign = ("+" if v > 0 else "") if signed else ""
    if not signed:
        r = abs(r)
    return f"{sign}{r}%"


def ctr_str(x) -> str:
    try:
        return f"{float(x) * 100:.1f}%"
    except (TypeError, ValueError):
        return str(x)


def parse_dt(s):
    if not s or not isinstance(s, str):
        return None
    try:
        if len(s) == 10:
            return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def day_month(s) -> str:
    d = parse_dt(s) if isinstance(s, str) else s
    if not d:
        return str(s)
    return f"{d.day} {MONTH_NAMES[d.month - 1]}"


def day_month_year(s) -> str:
    d = parse_dt(s) if isinstance(s, str) else s
    if not d:
        return str(s)
    return f"{d.day} {MONTH_NAMES[d.month - 1]} {d.year}"


def slot_label(s) -> str:
    d = parse_dt(s)
    if not d:
        return str(s)
    h = d.hour % 12 or 12
    ampm = "am" if d.hour < 12 else "pm"
    mins = f":{d.minute:02d}" if d.minute else ""
    return f"{DOW[d.weekday()]} {d.day} {MONTH_NAMES[d.month - 1]}, {h}{mins}{ampm}"


def humanize(token: str) -> str:
    """'kids_yoga_summer_camp' -> 'kids yoga summer camp'; '6_month_cleaning' -> '6-month cleaning'."""
    t = str(token or "").replace("_", " ").strip()
    t = re.sub(r"^(\d+) (month|week|day)\b", r"\1-\2", t)
    return t


def month_set(rng: str) -> list[int]:
    """'Nov-Feb' -> [11,12,1,2]; 'Jan' -> [1]; 'Feb 14' -> [2]."""
    toks = [m for m in re.findall(r"[A-Za-z]{3}", rng or "") if m.lower() in MONTHS]
    if not toks:
        return []
    a = MONTHS.index(toks[0].lower()) + 1
    b = MONTHS.index(toks[-1].lower()) + 1 if "-" in rng and len(toks) > 1 else a
    out, m = [], a
    while True:
        out.append(m)
        if m == b:
            break
        m = m % 12 + 1
    return out


# --------------------------------------------------------------------------- the context view
class Ctx:
    def __init__(self, category: dict, merchant: dict, trigger: dict, customer: dict | None = None, now=None):
        self.cat = category or {}
        self.m = merchant or {}
        self.t = trigger or {}
        self.cu = customer or None
        if isinstance(now, str):
            now = parse_dt(now)
        self.now = now or DEFAULT_NOW
        self.p = self.t.get("payload") or {}
        self.placeholder = bool(self.p.get("placeholder"))

    # ---- identity
    @property
    def slug(self) -> str:
        return self.cat.get("slug") or self.m.get("category_slug") or ""

    @property
    def ident(self) -> dict:
        return self.m.get("identity") or {}

    @property
    def biz(self) -> str:
        return self.ident.get("name") or "your business"

    @property
    def owner(self) -> str:
        n = self.ident.get("owner_first_name")
        if n:
            return re.sub(r"^Dr\.?\s+", "", n).strip()
        name = self.biz
        mm = re.match(r"Dr\.?\s+(\w+)", name)
        return mm.group(1) if mm else ""

    @property
    def sal(self) -> str:
        """Merchant salutation per category voice."""
        if self.slug == "dentists" and self.owner:
            return f"Dr. {self.owner}"
        return self.owner or f"{self.biz} team"

    @property
    def signer(self) -> str:
        """How the merchant signs a customer-facing message."""
        if self.slug == "dentists" and self.owner:
            return f"Dr. {self.owner}'s clinic"
        return self.biz

    @property
    def locality(self) -> str:
        return self.ident.get("locality") or self.ident.get("city") or ""

    @property
    def city(self) -> str:
        return self.ident.get("city") or ""

    @property
    def hi(self) -> bool:
        """Merchant-facing Hindi-English code-mix?"""
        langs = [str(x).lower() for x in self.ident.get("languages") or []]
        return "hi" in langs

    @property
    def cust_hi(self) -> bool:
        if not self.cu:
            return False
        lp = str((self.cu.get("identity") or {}).get("language_pref", "")).lower()
        return lp.startswith("hi")

    def H(self, en: str, hi: str, customer: bool = False) -> str:
        use = self.cust_hi if customer else self.hi
        return hi if use else en

    # ---- performance
    @property
    def perf(self) -> dict:
        return self.m.get("performance") or {}

    @property
    def peer(self) -> dict:
        return self.cat.get("peer_stats") or {}

    def peer_ratio(self, metric: str):
        """Merchant 30d metric / peer avg. metric in views|calls|directions|ctr."""
        mine = self.perf.get(metric)
        key = "avg_ctr" if metric == "ctr" else f"avg_{metric}_30d"
        theirs = self.peer.get(key)
        if mine is None or not theirs:
            return None
        return float(mine) / float(theirs)

    def delta(self, metric: str):
        d = (self.perf.get("delta_7d") or {}).get(f"{metric}_pct")
        return d

    def worst_delta(self):
        ds = [(k[:-4], v) for k, v in (self.perf.get("delta_7d") or {}).items() if isinstance(v, (int, float))]
        ds = [x for x in ds if x[1] < 0]
        return min(ds, key=lambda x: x[1]) if ds else None

    def best_delta(self):
        ds = [(k[:-4], v) for k, v in (self.perf.get("delta_7d") or {}).items() if isinstance(v, (int, float))]
        ds = [x for x in ds if x[1] > 0]
        return max(ds, key=lambda x: (x[1], x[0] == "calls")) if ds else None

    def peer_line(self, metric: str) -> str | None:
        r = self.peer_ratio(metric)
        if r is None:
            return None
        if metric == "ctr":
            return f"CTR {ctr_str(self.perf['ctr'])} vs {ctr_str(self.peer['avg_ctr'])} peer avg"
        return f"{num(self.perf[metric])} {metric} in 30 days vs {num(self.peer[f'avg_{metric}_30d'])} peer avg"

    # ---- offers
    @property
    def active_offers(self) -> list[str]:
        return [o.get("title") for o in self.m.get("offers") or [] if o.get("status") == "active" and o.get("title")]

    @property
    def expired_offers(self) -> list[str]:
        return [o.get("title") for o in self.m.get("offers") or [] if o.get("status") in ("expired", "paused")]

    def catalog(self, types=None, audience=None) -> list[dict]:
        out = []
        for o in self.cat.get("offer_catalog") or []:
            if types and o.get("type") not in types:
                continue
            if audience and o.get("audience") != audience:
                continue
            out.append(o)
        return out

    def catalog_pick(self, keywords=(), types=("service_at_price",)) -> str | None:
        """Best catalog offer matching keywords (service+price beats discounts)."""
        for kw in keywords:
            for o in self.catalog():
                if kw.lower() in o["title"].lower():
                    return o["title"]
        cands = self.catalog(types) or self.catalog()
        return cands[0]["title"] if cands else None

    def offer_match(self, keywords) -> str | None:
        for kw in keywords:
            for t in self.active_offers:
                if kw.lower() in t.lower():
                    return t
        return None

    # ---- category knowledge
    def digest_item(self, item_id: str | None):
        for d in self.cat.get("digest") or []:
            if d.get("id") == item_id:
                return d
        return None

    def digest_by_kind(self, *kinds):
        for k in kinds:
            for d in self.cat.get("digest") or []:
                if d.get("kind") == k:
                    return d
        return None

    def beats_for_month(self, month: int):
        return [b for b in self.cat.get("seasonal_beats") or [] if month in month_set(b.get("month_range", ""))]

    def current_beat(self):
        b = self.beats_for_month(self.now.month)
        return b[0] if b else None

    def upcoming_beat(self, horizon: int = 3):
        """Next seasonal beat that *starts* within `horizon` months (excluding already-running ones)."""
        cur = self.now.month
        for step in range(1, horizon + 1):
            mth = (cur - 1 + step) % 12 + 1
            for b in self.cat.get("seasonal_beats") or []:
                ms = month_set(b.get("month_range", ""))
                if ms and ms[0] == mth:
                    return b, mth
        return None, None

    CITIES = ("delhi", "mumbai", "bangalore", "bengaluru", "hyderabad", "pune", "chennai", "jaipur",
              "lucknow", "chandigarh", "ahmedabad", "kolkata")

    def trends(self):
        city = self.city.lower()
        out = []
        for t in self.cat.get("trend_signals") or []:
            q = t.get("query", "").lower()
            if any(cn in q for cn in self.CITIES) and city not in q:
                continue  # a Delhi query says nothing about a Hyderabad merchant
            if re.search(r"match|ipl", q) and self.now.month not in (3, 4, 5):
                continue  # IPL-season query outside IPL season
            out.append(t)
        return sorted(out, key=lambda x: -float(x.get("delta_yoy", 0)))

    def trend_for(self, keywords=()):
        ts = self.trends()
        for kw in keywords:
            for t in ts:
                if len(kw) > 3 and kw.lower() in t.get("query", "").lower():
                    return t
        return ts[0] if ts else None

    def merchant_keywords(self) -> list[str]:
        """Words that describe what this merchant actually sells / is praised for."""
        words = []
        for r in self.m.get("review_themes") or []:
            if r.get("sentiment") == "pos":
                words += re.findall(r"[A-Za-z]{4,}", (r.get("common_quote") or "") + " " + r.get("theme", "").replace("_", " "))
        for o in self.active_offers:
            words += re.findall(r"[A-Za-z]{4,}", o)
        stop = {"best", "free", "with", "explains", "everything", "patiently", "quality", "skill", "stylist", "this", "month", "first"}
        return [w for w in words if w.lower() not in stop]

    def content_item(self, keywords=()):
        lib = self.cat.get("patient_content_library") or []
        for kw in keywords:
            for c in lib:
                if kw.lower() in (c.get("title", "") + c.get("id", "")).lower():
                    return c
        return lib[0] if lib else None

    @property
    def taboos(self) -> list[str]:
        return [t.split(" (")[0] for t in (self.cat.get("voice") or {}).get("vocab_taboo") or []]

    # ---- merchant state
    @property
    def signals(self) -> list[str]:
        return [str(s) for s in self.m.get("signals") or []]

    def signal(self, prefix: str):
        for s in self.signals:
            if s.startswith(prefix):
                return s.split(":", 1)[1] if ":" in s else True
        return None

    @property
    def agg(self) -> dict:
        return self.m.get("customer_aggregate") or {}

    @property
    def sub(self) -> dict:
        return self.m.get("subscription") or {}

    def review_theme(self, sentiment=None, theme=None):
        for r in self.m.get("review_themes") or []:
            if sentiment and r.get("sentiment") != sentiment:
                continue
            if theme and r.get("theme") != theme:
                continue
            return r
        return None

    @property
    def history(self) -> list[dict]:
        return self.m.get("conversation_history") or []

    def last_from(self, who: str):
        for h in reversed(self.history):
            if h.get("from") == who:
                return h
        return None

    @property
    def verified(self) -> bool:
        v = self.ident.get("verified")
        return True if v is None else bool(v)

    # ---- customer
    @property
    def cname(self) -> str:
        if not self.cu:
            return ""
        n = (self.cu.get("identity") or {}).get("name") or ""
        # "Karthik (parent: Sumitra)" -> address the parent
        mm = re.match(r"(.+?)\s*\(parent:\s*(.+?)\)", n)
        if mm:
            return mm.group(2)
        return n

    @property
    def child_name(self) -> str | None:
        if not self.cu:
            return None
        n = (self.cu.get("identity") or {}).get("name") or ""
        mm = re.match(r"(.+?)\s*\(parent:", n)
        return mm.group(1) if mm else None

    @property
    def rel(self) -> dict:
        return (self.cu or {}).get("relationship") or {}

    @property
    def cprefs(self) -> dict:
        return (self.cu or {}).get("preferences") or {}

    def pref_slot_phrase(self) -> str | None:
        s = self.cprefs.get("preferred_slots")
        if not s:
            return None
        return humanize(s).replace("weekday evening", "weekday evening").replace("saturday", "Saturday")

    def consent_ok(self) -> bool:
        if not self.cu:
            return False
        if self.cprefs.get("reminder_opt_in"):
            return True
        return bool((self.cu.get("consent") or {}).get("scope"))
