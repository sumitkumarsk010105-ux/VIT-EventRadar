import re

from backend.models import RankedEvent, today
from .eligibility import assess, restrictions
from .verification import evaluate, previous


def fee(event):
    value = (event.registration_fee or "").lower().strip()
    if value in ("free", "nada.", "0", "0 inr", "₹0", "no fee"):
        return "free"
    if re.search("[1-9]", value) or value == "paid":
        return "paid"
    return None


def rank(event, profile, cache):
    evidence = restrictions(event, cache)
    eligibility, reason = assess(event, profile, evidence)
    reg = evaluate(event, previous(event, cache))
    points, explanation = {}, {}

    def add(key, amount, why):
        points[key] = amount
        explanation[key] = why

    wanted = set(profile.interests + profile.custom_interests)
    available = set(event.themes + event.technologies + [k[7:] for k in event.evidence if k.startswith("custom:")])
    matched = sorted(w for w in wanted if w.lower() in {v.lower() for v in available})
    add("interests", round(40 * len(matched) / max(1, len(wanted))),
        f"{len(matched)} of {len(wanted)} interests matched. " + ", ".join(matched))
    add("eligibility", {"Eligible":25, "Likely Eligible":17}.get(eligibility, 0), reason)
    days = reg.days_remaining
    urgency = 0
    if reg.status == "open" and days is not None:
        urgency = 15 if days <= 3 else 12 if days <= 7 else 9 if days <= 14 else 6 if days <= 30 else 3
    add("urgency", urgency, f"{days} days until registration closes." if urgency else
        "No confirmed open registration with a known future deadline.")
    location = (profile.preferred_location or "").lower()
    mode = profile.mode
    exact = event.mode and (mode == "all" or event.mode == mode)
    mode_points = 6 if exact else 3 if event.mode == "hybrid" else 0
    place = " ".join(filter(None, (event.venue, event.region))).lower()
    place_points = 4 if event.mode == "online" or (place and location in place) else 0
    add("access", mode_points + place_points, f"Mode {mode_points}/6 for {event.mode or 'unknown'} against {mode}. "
        f"Location {place_points}/4 for {event.region or event.venue or 'no stated venue'}.")
    prize = 5 if event.prize_pool else 0
    cost = 3 if fee(event) == "free" else 0
    effort = 2 if event.mode == "online" else 0
    add("prize_effort", prize + cost + effort, f"Published prize {prize}/5, free entry {cost}/3, remote participation {effort}/2.")
    ongoing = event.start_date < today() <= (event.end_date or event.start_date)
    recommended = (eligibility != "Not Eligible" and reg.status not in ("closed", "cancelled")
                   and (not ongoing or reg.status == "open"))
    return RankedEvent(**event.model_dump(exclude={"registration_status"}), registration_status=reg.status,
        eligibility_status=eligibility, eligibility_reason=reason, eligibility_evidence=evidence,
        registration=reg, points=points, explanation=explanation, score=sum(points.values()),
        recommended=recommended, ongoing=ongoing)


def matches(e, f):
    if f.view != "all" and (f.view == "recommended") != e.recommended:
        return False
    return (all(not v or v == actual for v, actual in (
            (f.event_type, e.event_type), (f.eligibility, e.eligibility_status),
            (f.registration, e.registration_status), (f.mode, e.mode), (f.fee, fee(e))))
        and (not f.interests or bool(set(f.interests) & set(e.themes)))
        and (not f.location or f.location.lower() in f"{e.venue or ''} {e.region or ''}".lower())
        and (not f.start_date or (e.end_date or e.start_date) >= f.start_date)
        and (not f.end_date or e.start_date <= f.end_date))
