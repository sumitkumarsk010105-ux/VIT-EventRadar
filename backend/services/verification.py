"""Explicit checks of public registration pages. No forms, sign-ins or agent retries."""
import asyncio
import re
from datetime import timedelta
from urllib.parse import urlsplit

from backend.models import Event, Verification, today
from .cache import now
from .extraction import BLOCKED, DYNAMIC
from .provider import Provider, valid_url, failure
from .sources import SOURCES
from .tinyfish import open_tinyfish

DOMAINS = tuple(d for s in SOURCES for d in s.domains) + ("acmvit.in", "ieeevit.org")
FRESH_FOR = timedelta(hours=1)


def evaluate(event: Event, result=None):
    status = result or Verification(status="unverified", reason="No recent registration check.")
    deadline = event.registration_deadline
    remaining = (deadline - today()).days if deadline else None
    status = status.model_copy(update={"days_remaining": max(0, remaining) if remaining is not None else None})
    if status.status == "cancelled" or event.registration_status == "cancelled":
        if status.status != "cancelled":
            status = status.model_copy(update={"status":"cancelled", "origin":"discovery",
                                               "reason":"Cancellation reported on event page."})
        return status
    if (event.end_date or event.start_date) < today() or (remaining is not None and remaining < 0):
        return status.model_copy(update={"status":"closed", "origin":"date",
            "reason":"Event has ended." if (event.end_date or event.start_date) < today()
                     else "Registration deadline has passed."})
    if not result and event.registration_status == "closed":
        return status.model_copy(update={"status":"closed", "origin":"discovery",
                                         "reason":"Registration closed on the discovery page."})
    if status.status == "open" and (remaining == 0 or "conflicting_deadlines" in event.evidence):
        return status.model_copy(update={"status":"unverified",
            "reason":"Deadline is today without a confirmed cutoff time, or published deadlines disagree."})
    return status


def previous(event, cache):
    saved = cache.get("verification", event.event_url)
    if saved and saved[0] >= event.retrieved_at and now() - saved[0] < FRESH_FOR:
        try:
            return Verification.model_validate({**saved[1], "origin":"cache"})
        except (TypeError, ValueError):
            pass
    return None


def inspect_page(page):
    raw = page.text or ""
    final = page.final_url or page.url
    if (not valid_url(final, ()) or urlsplit(final).hostname != urlsplit(page.url).hostname
            or re.search(r"/(?:login|signin|sign-in|auth)(?:/|\?|$)", final, re.I)
            or not raw.strip() or BLOCKED.search(raw[:1500]) or DYNAMIC.search(raw[:500])):
        return "unverified", "Restricted, redirected or unreadable page"
    text = re.sub(r"[*#]", "", raw)
    for status, pattern in (
        ("cancelled", r"\b(?:event|hackathon|workshop|conference|competition) (?:is |has been )?cancel(?:l)?ed\b|^cancelled$"),
        ("closed", r"\b(?:registrations?|applications?) (?:are |is |have |has )?(?:closed|ended|over)\b|^sold out$|^event ended$"),
        ("unverified", r"join (?:the )?waitlist|applications open in|(?:log ?in|sign in) to register|registration opens (?:on|in)"),
        ("open", r"registrations? (?:is |are )?(?:now )?open\b|applications close in\s*\d+d:\d+h|please register below|^(?:register(?: now)?|get tickets|apply now)\s*$"),
    ):
        if m := re.search(pattern, text, re.M | re.I):
            return status, " ".join(m[0].split())[:100]
    return "unverified", "No explicit registration signal"


def combine(event, checks):
    urls = list(dict.fromkeys(filter(None, [event.event_url, event.registration_url])))
    signals = [checks.get(u, ("unverified", "Page unavailable")) for u in urls]
    states = [s[0] for s in signals]
    if "cancelled" in states:
        status, reason = "cancelled", "Cancellation on a checked page."
    elif "closed" in states:
        status, reason = "closed", "A checked page reports registration closed."
    elif states[-1] == "open" and (len(states) == 1 or states[0] == "open"):
        status, reason = "open", "Public registration signal on each checked page. No form submitted."
    else:
        status, reason = "unverified", "Could not confirm registration on every required page."
    return evaluate(event, Verification(status=status, reason=reason, origin="live", checked_at=now(),
        pages={u: sig[1] for u, sig in zip(urls, signals)}))


async def verify(events, cache, force=False):
    results, pending = {}, []
    calls = dict(search=0, fetch=0, fetch_urls=0, agent=0)
    for event in events:
        prior = None if force else previous(event, cache)
        state = evaluate(event, prior)
        if prior or state.origin == "date":
            results[event.id] = state
        else:
            pending.append(event)
    if not pending:
        return results, calls
    urls = list(dict.fromkeys(u for e in pending for u in (e.event_url, e.registration_url)
                              if u and valid_url(u, ()) and (u == e.event_url or
                                  valid_url(u, DOMAINS) or urlsplit(u).hostname == urlsplit(e.event_url).hostname)))
    checks = {}
    try:
        async with open_tinyfish() as service:
            provider = Provider(service, cache, True)
            calls = provider.calls
            for offset in range(0, len(urls), 10):
                batch = urls[offset:offset + 10]
                try:
                    async with asyncio.timeout(36):
                        response = await provider.call("fetch", service.fetch, batch)
                    for page in response.results:
                        if page.url in batch:
                            checks[page.url] = inspect_page(page)
                    for error in response.errors:
                        if error.url in batch:
                            checks[error.url] = ("unverified", "TinyFetch could not retrieve this page")
                except Exception as exc:
                    for url in batch:
                        checks[url] = ("unverified", failure(exc))
    except Exception as exc:
        for url in urls:
            checks[url] = ("unverified", failure(exc))
    for event in pending:
        state = combine(event, checks)
        if not calls["fetch"]:
            state.origin = "unchecked"
            state.checked_at = None
        else:
            cache.put("verification", event.event_url, state.model_dump(mode="json"), state.checked_at)
        results[event.id] = state
    return results, dict(calls)
