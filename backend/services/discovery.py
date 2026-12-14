"""One bounded, user-initiated discovery job. No scheduler or recurring calls."""
import asyncio
import hashlib
import logging
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from uuid import uuid4

from pydantic import ValidationError

from backend.models import Event, SearchRequest
from .agent_instructions import AGENT_INSTRUCTIONS
from .cache import Cache, now
from .extraction import BLOCKED, DYNAMIC, deduplicate, exclusion, extract, structured_event, identity
from .provider import Provider, failure
from .sources import for_request, source_for, Source, intent, listing
from .provider import valid_url
from .tinyfish import open_tinyfish


@dataclass
class Coverage:
    source: str
    status: str = "waiting"
    candidates: int = 0
    extracted: int = 0
    listings: int = 0
    pages: int = 0
    cached_pages: int = 0
    discovered: int = 0
    failure_reason: str | None = None
    issues: list[str] = field(default_factory=list)
    excluded: dict[str, int] = field(default_factory=dict)
    undated: list[str] = field(default_factory=list)

    def skip(self, reason):
        self.excluded[reason] = self.excluded.get(reason, 0) + 1

    def fail(self, message):
        self.status = "failed"
        self.failure_reason = message


def classify_request(request: SearchRequest) -> str:
    if request.event_url:
        return "event_url"
    if request.query:
        q = request.query.casefold()
        broad = re.search(
            r"\b(?:hackathons|workshops|competitions|conferences|meetups|events|buildathons|in|near|around|across|online|offline|hybrid|free|upcoming|next month|this month|students?|college|team of)\b",
            q,
        )
        if not broad and len(re.findall(r"\w+", q)) <= 10:
            return "exact_event"
        return "natural_language"
    return "general"


class SearchJob:
    def __init__(self, request: SearchRequest, cache: Cache, *, timeout=None, agent_limit=None):
        self.id = uuid4().hex
        if request.query and "end_date" not in request.model_fields_set:
            first, last = intent(request)[1:]
            if last >= first and (last-request.start_date).days <= 366:
                request = request.model_copy(update={"end_date":last})
        self.request = request
        self.request_kind = classify_request(request)
        if self.request_kind == "exact_event" and "end_date" not in request.model_fields_set:
            request = request.model_copy(update={"end_date": request.start_date + timedelta(days=366)})
            self.request = request
        self.cache = cache
        normalized = request.model_dump(mode="json", exclude={"force_refresh"})
        self.key = hashlib.sha256(("v3:" + str(normalized)).encode()).hexdigest()
        self.timeout = timeout if timeout is not None else float(os.getenv("RADAR_SOURCE_SECONDS", "135"))
        limit = agent_limit if agent_limit is not None else int(os.getenv("RADAR_AGENT_LIMIT", "1" if (request.query or request.event_url) else "0"))
        self.agent_limit = max(0, min(2, limit))
        default_search, default_fetch = {
            "event_url": (0, 4),
            "exact_event": (3, 8),
            "natural_language": (4, 12),
            "general": (36, 60),
        }[self.request_kind]
        self.search_budget = int(os.getenv("RADAR_SEARCH_BUDGET", str(default_search)))
        self.fetch_url_budget = int(os.getenv("RADAR_FETCH_URL_BUDGET", str(default_fetch)))
        self.searched_keys = set()
        self.targets = for_request(request)
        self.sources = {s.name: Coverage(s.name) for s in self.targets}
        self.events: list[Event] = []
        self.excluded: list[Event] = []
        self.local: list[Event] = []
        self.known_ids = set()
        self.inspected = set()
        self.directories = set()
        self.fresh_urls = set()
        self.status = "waiting"
        self.cancelled = False
        self.started_at = now()
        self.completed_at = None
        self.provider = None
        self.cached = False
        self.error = None
        self.slots = asyncio.Semaphore(5)
        self.stage = "Understanding request"
        self.stages = []
        self.planned_queries = []
        self.discovered_domains = set()
        self.mark("Understanding request", f"{self.request_kind}: {request.query or request.event_url or request.institution}")

    def mark(self, stage: str, detail: str = ""):
        self.stage = stage
        entry = {"stage": stage, "detail": detail[:140]}
        if not self.stages or self.stages[-1] != entry:
            self.stages.append(entry)

    def cancel(self, reason: str = "Cancelled by user"):
        if self.cancelled or self.status in {"completed", "partial", "failed", "cancelled"}:
            return
        self.cancelled = True
        self.status = "cancelled"
        self.error = reason
        self.completed_at = now()
        self.mark("Cancelled", reason)
        for row in self.sources.values():
            if row.status in {"waiting", "searching", "extracting"}:
                row.status = "cancelled"
                row.failure_reason = reason

    def preview(self):
        candidates = []
        for item in self.cache.recent_events():
            try:
                event = Event.model_validate(item)
            except ValidationError:
                continue
            self.known_ids.add(event.id)
            if re.search(r"(^|\.)hackathonradar\.com/",event.event_url.split("//")[-1]):
                continue
            event.id = identity(re.split(r"\s+-\s+CompeteHub\b",event.name,flags=re.I)[0],event.start_date)
            if matches_query(self.request, event) and exclusion(event, self.request) not in {
                    "outside_window", "event_type", "fee"}:
                candidates.append(event.model_copy(update={"cached":True}))
        self.local = deduplicate(candidates)

    def results(self):
        fresh = self.events + self.excluded
        urls = self.fresh_urls | {url for e in fresh for url in e.source_urls}
        return deduplicate(fresh + [e for e in self.local if not urls.intersection(e.source_urls)])

    def restore(self):
        hit = None if self.request.force_refresh else self.cache.get("request", self.key)
        if not hit:
            return False
        try:
            _, data = hit
            if data.get("status") == "cancelled":
                return False
            events = [Event.model_validate({**item, "cached": True}) for item in data["events"]]
            self.excluded = [Event.model_validate({**item, "cached": True}) for item in data.get("excluded", [])]
            sources = {s.name: Coverage(**data["sources"][s.name]) for s in self.targets}
            completed = datetime.fromisoformat(data["completed_at"])
        except (ValueError, TypeError, KeyError):
            return False
        self.events, self.sources = events, sources
        self.cached, self.completed_at, self.status = True, completed, data["status"]
        for row in self.sources.values():
            row.cached_pages = row.pages
        return True

    def summary(self):
        counts = self.provider.calls if self.provider else dict(search=0, fetch=0, fetch_urls=0, agent=0)
        hits = self.provider.hits if self.provider else ({"request": 1} if self.cached else {})
        origin = "unavailable"
        rows = self.results()
        if self.cached or (rows and all(e.cached for e in rows)):
            origin = "cache"
        elif rows:
            origin = "mixed" if any(e.cached for e in rows) else "provider"
        live = {e.id for e in self.events + self.excluded if not e.cached}
        elapsed = round(((self.completed_at or now()) - self.started_at).total_seconds(), 1)
        distinct_count = len(deduplicate(self.events))
        return {
            "local_matches": len(self.local), "live_matches": len(live),
            "new_events": len(live - self.known_ids) if self.request.query or self.request.event_url else None,
            "id": self.id, "status": self.status, "stage": self.stage,
            "request_kind": self.request_kind,
            "stages": self.stages[-12:], "planned_queries": self.planned_queries[:12],
            "discovered_domains": sorted(self.discovered_domains)[:20],
            "decision_mode": AGENT_INSTRUCTIONS.decision_mode,
            "elapsed_seconds": elapsed,
            "started_at": self.started_at,
            "completed_at": self.completed_at, "request": self.request,
            "cached": self.cached, "cache_hits": dict(hits), "calls": dict(counts),
            "budgets": {"search_remaining": self.search_budget, "fetch_urls_remaining": self.fetch_url_budget, "agent_remaining": self.agent_limit},
            "cost": None, "error": self.error, "data_origin": origin,
            "discovered": distinct_count, "distinct": distinct_count,
            "sources": {name: asdict(c) for name, c in self.sources.items()},
        }

    async def run(self):
        self.status = "running"
        old = self.cache.get("request", self.key)
        try:
            async with open_tinyfish() as service:
                self.provider = Provider(service, self.cache, self.request.force_refresh)
                await asyncio.gather(*(self.scan(s) for s in self.targets))
        except asyncio.CancelledError:
            self.cancel(self.error or "Cancelled by user")
        except Exception as exc:
            self.error = failure(exc)
            for row in self.sources.values():
                if row.status not in ("completed", "failed", "cancelled"):
                    row.fail(self.error)
        finally:
            if self.provider:
                # Completed jobs keep counters, never the authenticated SDK client.
                self.provider.service = None
            self.completed_at = self.completed_at or now()
            if self.cancelled:
                self.status = "cancelled"
            else:
                failed = sum(c.status == "failed" for c in self.sources.values())
                self.status = "failed" if failed == len(self.sources) and not self.events else (
                    "partial" if failed else "completed")
                if self.status == "failed":
                    self.mark("Search failed", self.error or "No sources succeeded")
                else:
                    self.mark("Ranking results", f"{len(deduplicate(self.events))} verified events")
                    self.mark("Completed", f"{len(deduplicate(self.events))} events ready")
        if old and self.provider:
            # Keep last-known-good pages only for failed reads. New evidence wins.
            for item in old[1].get("events", []):
                row = self.sources.get(item["source"])
                if row and (row.failure_reason or any(
                    url in problem for problem in row.issues for url in item["source_urls"])):
                    prior = Event.model_validate({**item, "cached":True})
                    if not any(set(e.source_urls) & set(prior.source_urls) or e.id == prior.id
                               for e in self.events + self.excluded):
                        self.events.append(prior)
                        self.provider.oldest = min(self.provider.oldest, prior.retrieved_at)
        reasons = Counter()
        for row in self.sources.values():
            reasons.update(row.excluded)
            missing = row.candidates - row.listings - row.discovered - sum(row.excluded.values())
            if missing > 0:
                reasons["unreadable_or_incomplete"] += missing
        logging.getLogger("uvicorn.error").info(
            "Discovery %s candidates=%d listings=%d extracted=%d rejected=%d reasons=%s distinct=%d",
            self.id[:8], sum(r.candidates for r in self.sources.values()),
            sum(r.listings for r in self.sources.values()), sum(r.extracted for r in self.sources.values()),
            sum(reasons.values()), dict(reasons), len(deduplicate(self.events)))
        if self.request.query:
            stats = self.summary()
            logging.getLogger("uvicorn.error").info(
                "Research completed: local=%d live=%d new=%d calls=%s",
                stats["local_matches"],stats["live_matches"],stats["new_events"],stats["calls"])
        if not self.cancelled and (self.events or self.excluded) and self.provider:
            try:
                self.cache.put("request", self.key, {
                    "sources": {k: asdict(c) for k, c in self.sources.items()},
                    "events": [e.model_dump(mode="json") for e in self.events],
                    "excluded": [e.model_dump(mode="json") for e in self.excluded],
                    "status": self.status, "completed_at": self.completed_at.isoformat(),
                }, self.provider.oldest)
            except Exception as exc:
                self.error = "Request cache write failed (" + type(exc).__name__ + ")"

    async def scan(self, source: Source):
        row = self.sources[source.name]
        seen = set()
        async with self.slots:
            try:
                async with asyncio.timeout(self.timeout):
                    if self.request.event_url:
                        row.candidates = 1
                        row.status = "extracting"
                        await self.details(source, [self.request.event_url], row)
                    searches = [] if self.request.event_url else list(source.searches(self.request))
                    if searches:
                        self.mark("Planning searches", f"{len(searches)} dynamic queries for {source.name}")
                        for _, q, _ in searches:
                            if q not in self.planned_queries:
                                self.planned_queries.append(q)
                    for index, (scope, query, page) in enumerate(searches):
                        if self.cancelled:
                            return
                        if self.request.query and (len(seen)>=12 or row.discovered or self.excluded):
                            break
                        if not self.request.query and len(deduplicate(self.events)) >= 25:
                            break
                        if index == 1 and row.discovered >= 5 and not self.request.broaden:
                            continue
                        skey = (scope.domains, query.casefold(), page)
                        if skey in self.searched_keys or self.search_budget <= 0:
                            continue
                        self.searched_keys.add(skey)
                        self.search_budget -= 1
                        if index > 0 and self.request.query:
                            self.mark("Refining searches", query)
                        else:
                            self.mark("Searching the internet", query)
                        row.status = "searching"
                        try:
                            results = await self.provider.search(scope, query, page)
                        except Exception as exc:
                            row.issues.append(failure(exc))
                            if getattr(exc, 'status_code', 0) in (401, 402, 403, 429):
                                raise
                            continue
                        if self.cancelled:
                            return
                        urls = [u for u in scope.candidates(results) if u not in seen
                                and u not in self.inspected]
                        from urllib.parse import urlsplit
                        self.discovered_domains.update(urlsplit(u).hostname for u in urls if urlsplit(u).hostname)
                        if urls:
                            self.mark("Discovering websites", f"{len(self.discovered_domains)} domain(s) discovered")
                        self.directories.update(r.url for r in results if r.url in urls and listing(r.url,r.title))
                        if index == 2 and source.name == "VIT":
                            urls = [u for u in urls if "gdg.community.dev" not in u or
                                    "vellore" in u.lower()]
                        if self.request.query:
                            urls.sort(key=lambda u: (bool(re.search(r"competehub|hackathonlist|allevents|knowafest", u)),
                                not bool(re.search(r"devfolio\.co|unstop\.com|\.edu/|\.ac\.in/|\.devpost\.com|/register|gdg\.community|luma\.com", u))))
                        cap = 8 if self.request_kind == "exact_event" else (12 - len(seen) if self.request.query else (8 if index else 10))
                        cap = min(cap, max(0, self.fetch_url_budget))
                        urls = urls[:cap]
                        self.fetch_url_budget -= len(urls)
                        if self.cancelled:
                            return
                        if not urls:
                            row.issues.append("No new detail links for " + ", ".join(scope.domains))
                            continue
                        row.candidates += len(urls)
                        seen.update(urls)
                        self.inspected.update(urls)
                        row.status = "extracting"
                        self.mark("Inspecting pages", f"{len(urls)} URLs from {source.name}")
                        try:
                            batches = await asyncio.gather(*(self.details(scope,urls[n:n+10],row)
                                for n in range(0,len(urls),10)),return_exceptions=True)
                            row.issues.extend(failure(exc) for exc in batches if isinstance(exc,Exception))
                        except Exception as exc:
                            row.issues.append(failure(exc))
                    if not row.candidates:
                        row.fail("No supported event links returned")
                    elif not row.pages:
                        row.fail("No readable detail pages")
                    else:
                        row.status = "completed"
            except Exception as exc:
                row.fail(failure(exc))

    async def explore(self, page, row, depth):
        """Follow public detail links and one listing pagination link, never forms."""
        from urllib.parse import urlsplit
        host = urlsplit(page.url).hostname
        wanted = []
        next_page = None
        for link in page.links:
            if link in self.inspected or not valid_url(link,()):
                continue
            dest = urlsplit(link)
            if depth==0 and dest.hostname==host and re.search(r"[?&]page=2\b|/page/2/?$",link):
                next_page = link
            elif (not listing(link) and not re.search(r"login|signin|signup|logout|\.pdf|/blog/",link,re.I)
                  and (re.search(r"/(?:e|events?|hackathons?|workshops?|competitions?|challenges?|conferences?|meetups?|20\d\d)/[\w-]+",dest.path,re.I)
                       or dest.hostname.endswith((".devfolio.co",".devpost.com")))):
                wanted.append(link)
        words = intent(self.request)[0].split()
        wanted.sort(key=lambda u:-sum(w in u.lower() for w in words))
        follow = list(dict.fromkeys(wanted))[:8 if not depth else 4]
        if next_page and not row.discovered:
            follow.append(next_page)
        follow = follow[:max(0,32-len(self.inspected))] if self.request.query else follow[:max(0,24-row.candidates)]
        self.inspected.update(follow)
        if follow:
            row.listings += 1
            row.candidates += len(follow)
            await self.details(Source(row.source, (), "event"),follow,row,depth+1)
        return bool(follow)

    async def details(self, source, urls, row, depth=0):
        if self.cancelled:
            return
        metadata = {}
        if source.name in ("Luma", "Eventbrite"):
            # A calendar may contain several unrelated events. Only accept a
            # single schema.org Event associated with the requested page.
            async for page, stamp, hit in self.provider.pages(source, urls, row.issues, html=True):
                metadata[page.url] = (structured_event(page.text), stamp, hit, page.final_url)
        async for page, stamp, hit in self.provider.pages(source, urls, row.issues):
            if self.cancelled:
                return
            raw = page.text or ""
            if BLOCKED.search(raw[:800]):
                row.issues.append("Access restricted: " + page.url)
                continue
            row.pages += 1
            row.cached_pages += int(hit)
            directory = page.url in self.directories or listing(page.url, page.title)
            if directory and depth < 2 and self.request_kind != "exact_event":
                if await self.explore(page,row,depth):
                    continue
            meta = None
            if page.url in metadata:
                fields, date_stamp, date_hit, final = metadata[page.url]
                if fields and (final or page.url) == (page.final_url or page.url):
                    meta = fields
                    stamp, hit = min(stamp, date_stamp), hit or date_hit
            if not raw.strip():
                row.issues.append("Empty content: " + page.url)
                continue
            origin = source if source.domains else source_for(page.url, source.name)
            try:
                event = None if directory else extract(origin, page, stamp, hit, meta)
                if event is None and not directory and page.url not in metadata and (
                        self.request.event_url or origin.name in ("Luma","Eventbrite","Devpost")):
                    async for html, when, cached in self.provider.pages(origin, [page.url], row.issues, html=True):
                        event = extract(origin, page, min(when, stamp), cached or hit, structured_event(html.text))
                if event is None and (self.request.query or self.request.event_url or DYNAMIC.search(raw)):
                    event = await self.fallback(origin, page, row)
            except (ValidationError, ValueError, TypeError):
                row.skip("invalid_data")
                continue
            if event:
                row.extracted += 1
            if event and not event.cached:
                self.fresh_urls.update(event.source_urls)
            if event is None:
                row.skip("insufficient_page_evidence")
                row.undated.append(page.url)
            elif self.request.query and (reason := query_rejection(self.request, event)):
                row.skip(reason)
            else:
                self.mark("Verifying registration", event.name)
                if self.request.query and not event.cached and event.verification_status=="page evidence" and event.event_url == (page.final_url or page.url):
                    from .verification import combine, inspect_page
                    state = combine(event,{event.event_url: inspect_page(page)})
                    self.cache.put("verification",event.event_url,state.model_dump(mode="json"),state.checked_at or now())
                reason = None if self.request_kind == "exact_event" else exclusion(event,self.request,raw)
                if reason in (None, "mode", "no_requested_topic_evidence", "fee_unknown"):
                    self.events.append(event)
                    row.discovered += 1
                else:
                    if reason in {"registration_closed", "team_size"}:
                        self.excluded.append(event)
                    row.skip(reason)


    async def fallback(self, source, page, row):
        from urllib.parse import urlsplit
        base = page.final_url or page.url
        host = urlsplit(base).hostname
        links = [u for u in page.links if valid_url(u, ()) and u != base and not urlsplit(u).query
                 and (urlsplit(u).hostname == host or valid_url(u, ("unstop.com","devfolio.co","luma.com","devpost.com")))]
        directory = page.url in self.directories or listing(base, page.title)
        reg = None if directory else next((u for u in links if re.search(r"/(register|apply|registration)/?$",u,re.I)),None)
        org = None if directory else next((u for u in links if urlsplit(u).hostname == host and
                    re.search(r"/(organizer|about-event|event-details|overview)/?$",u,re.I)),None)
        visited = [base]
        for link in dict.fromkeys(filter(None,[reg,org])):
            visited.append(link)
            related = source_for(link,source.name)
            async for sub, when, hit in self.provider.pages(related,[link],row.issues):
                if BLOCKED.search((sub.text or "")[:800]):
                    row.issues.append("Access restricted: "+link)
                    return None
                event = extract(related,sub,when,hit)
                if event:
                    event.source_urls = list(dict.fromkeys([base,*event.source_urls]))
                    if link == reg:
                        event.registration_url = link
                    return event
        needs_agent = (
            DYNAMIC.search(page.text or "")
            or directory
            or (self.request.query and len((page.text or "").strip()) < 900
                and bool(re.search(r"hackathon|workshop|competition|buildathon|register|devfolio|unstop|luma",
                                   (page.title or "") + " " + (page.text or ""), re.I)))
        )
        if self.cancelled or not needs_agent or len(visited)>=3:
            return None
        if self.agent_limit <= 0:
            row.issues.append("JavaScript required, agent budget disabled or used: "+base)
            return None
        self.agent_limit -= 1
        self.mark("Navigating dynamic websites", base)
        try:
            query = self.request.query or page.title or source.topic
            result = await self.provider.call("agent", self.provider.service.read_dynamic,base,query,3-len(visited))
            if not result or not result.success or not result.event_name or not result.start_date:
                row.issues.append("Agent unavailable or insufficient evidence: "+base)
                return None
            urls = list(dict.fromkeys(result.source_urls or []))
            if (base not in urls or result.event_url not in urls or len(urls)>3-len(visited)
                    or any(not valid_url(u,()) or (u!=base and u!=reg and urlsplit(u).hostname!=host) for u in urls)
                    or result.registration_url and result.registration_url not in urls+links):
                row.issues.append("Agent returned unverifiable links: "+base)
                return None
            fields = result.model_dump(include={"organizer","event_type","start_date","end_date",
                "registration_deadline","registration_status","mode","venue","region","event_url","registration_url"})
            fields.update(name=result.event_name,eligibility=result.eligibility_text,min_team_size=result.team_size_min,
                max_team_size=result.team_size_max,prize_pool=result.prize,themes=result.themes or [],
                registration_fee=(f"{result.fee:g} {result.currency or ''}".strip() if result.fee is not None else None))
            return Event(**fields,id=identity(result.event_name,result.start_date),source=source.name,
                source_urls=urls,retrieved_at=now(),cached=False,verification_status="agent evidence",
                evidence={k:str(v)[:500] for k,v in fields.items() if v is not None})
        except Exception as exc:
            row.issues.append("Agent unavailable: "+failure(exc))
            return None


def words(text):
    return set(re.findall(r"\w+", (text or "").casefold()))


def location_matches(place, event):
    """Use published geographic fields first. Never infer a venue from a sponsor."""
    country = event.evidence.get("addressCountry", "")
    explicit = " ".join(filter(None, (event.venue, event.region, event.evidence.get("addressRegion"),country)))
    geo = words(explicit)
    place_words = words(place)
    if not geo or geo <= {"online","virtual","remote","tbd"} or place_words & {"vit","iitm"}:
        geo |= words(event.organizer) | words(event.name)
        if not place_words <= geo:
            geo |= words(event.description)
    if country.casefold() in {"in","ind","india"}:
        geo.add("india")
    if "india" in place_words and "india" not in geo:
        if country or event.evidence.get("country_reference"):
            return False
        # Supplement incomplete country labels only with a published locality.
        if geo.intersection({"vellore","chennai","bengaluru","bangalore","mumbai","delhi",
                             "pune","patiala","hyderabad","goa","kolkata","nagpur","jaipur"}):
            geo.add("india")
    for a, b in (("bangalore","bengaluru"), ("vit","vellore"), ("chennai","madras"), ("mumbai","bombay")):
        if geo & {a, b}:
            geo.update((a, b))
    if {"new", "delhi"} <= geo or "delhi" in geo:
        geo.update(("delhi", "new"))
    return place_words <= geo


def query_rejection(request, event):
    if request.event_url:
        return None if request.event_url in [event.event_url,*event.source_urls] else "url_mismatch"
    if classify_request(request) == "exact_event":
        core = words(request.query) - {"hackathon","workshop","competition","conference","buildathon","event","events","2025","2026","2027"}
        target = words(event.name) | words(event.event_url) | words(event.organizer)
        if not core or (core & target):
            return None
        return "name_mismatch"
    query, first, last = intent(request)
    if event.start_date > min(last,request.end_date) or (event.end_date or event.start_date) < max(first,request.start_date):
        return "outside_window"
    raw = (request.query or "").casefold()
    # Capture location phrases before intent() removes the prepositions.
    places = re.findall(r"\b(?:in|near|around|across|at)\s+([\w -]+?)(?=\s+(?:in|on|for|with|at|next|this|during|from|happening|starting|scheduled|online|offline|hybrid|and|that|which|where|hackathons?|workshops?|events?)\b|[,.?!]|$)", raw)
    terms = words(query)
    if "india" in terms:
        places.append("india")
    for place in places:
        value = words(place) & terms
        if not value or value <= {"ai","ml","coding","web","development","tech","person","online","offline","hybrid"}:
            continue
        if not any(location_matches(" ".join(words(option) & value), event)
                   for option in place.split(" or ") if words(option) & value):
            return "location_mismatch"
        terms -= value
    modes = terms & {"online","offline","hybrid"}
    if re.search(r"\bin[ -]person\b",raw):
        modes.add("offline")
        terms.discard("person")
    if modes and event.mode not in modes and not (event.mode=="hybrid" and "online" in modes):
        return "mode_mismatch"
    if "free" in terms and (event.registration_fee or "").lower() not in ("free","0","0 inr","nada."):
        return "fee_mismatch"
    kinds = terms & {"hackathon","workshop","competition","conference","meetup","buildathon"}
    title = words(event.name)
    if kinds and not (kinds & (title | words(event.event_type)) or
                      ("hackathon" in kinds and "buildathon" in title)):
        return "event_type_mismatch"
    topics = terms - modes - kinds - {"free","or","around","during","student","students","college",
        "interesting","good","best","popular","beginner","friendly","great","exciting","technical","tech",
        "team","members","solo","find","near","upcoming"} - {w for w in terms if w.isdigit()}
    if not topics:
        return None
    primary = title | words(" ".join(event.themes + event.technologies)) | words(event.organizer)
    evidence = primary | words(event.description) | words(event.venue) | words(event.region)
    if event.technologies or "Web Development" in event.themes or evidence & {"programming","code"}:
        evidence.add("coding")
    if {"artificial","intelligence"} <= evidence:
        evidence.add("ai")
    # A strong title/theme signal or partial supporting evidence is enough.
    if topics & primary or len(topics & evidence) * 2 >= len(topics):
        if classify_request(request) == "exact_event":
            core = topics - {"hackathon","workshop","competition","conference","buildathon","event","events","2025","2026","2027"}
            if core and not (core & (title | words(event.event_url))):
                return "name_mismatch"
        return None
    return "low_relevance"


def matches_query(request, event):
    return query_rejection(request,event) is None
