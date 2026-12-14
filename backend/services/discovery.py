"""One bounded, user-initiated discovery job. No scheduler or recurring calls."""
import asyncio
import hashlib
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from uuid import uuid4

from pydantic import ValidationError

from backend.models import Event, SearchRequest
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


class SearchJob:
    def __init__(self, request: SearchRequest, cache: Cache, *, timeout=None, agent_limit=None):
        self.id = uuid4().hex
        if request.query and "end_date" not in request.model_fields_set:
            first, last = intent(request)[1:]
            if last >= first and (last-request.start_date).days <= 366:
                request = request.model_copy(update={"end_date":last})
        self.request = request
        self.cache = cache
        normalized = request.model_dump(mode="json", exclude={"force_refresh"})
        self.key = hashlib.sha256(("v3:" + str(normalized)).encode()).hexdigest()
        self.timeout = timeout if timeout is not None else float(os.getenv("RADAR_SOURCE_SECONDS", "135"))
        limit = agent_limit if agent_limit is not None else int(os.getenv("RADAR_AGENT_LIMIT", "1" if request.query else "0"))
        self.agent_limit = max(0, min(2, limit))
        self.targets = for_request(request)
        self.sources = {s.name: Coverage(s.name) for s in self.targets}
        self.events: list[Event] = []
        self.excluded: list[Event] = []
        self.local: list[Event] = []
        self.known_ids = set()
        self.inspected = set()
        self.fresh_urls = set()
        self.status = "waiting"
        self.started_at = now()
        self.completed_at = None
        self.provider = None
        self.cached = False
        self.error = None
        self.slots = asyncio.Semaphore(5)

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
        return {
            "local_matches": len(self.local), "live_matches": len(live),
            "new_events": len(live - self.known_ids) if self.request.query or self.request.event_url else None,
            "id": self.id, "status": self.status, "started_at": self.started_at,
            "completed_at": self.completed_at, "request": self.request,
            "cached": self.cached, "cache_hits": dict(hits), "calls": dict(counts),
            "cost": None, "error": self.error, "data_origin": origin,
            "discovered": len(self.events), "distinct": len(deduplicate(self.events)),
            "sources": {name: asdict(c) for name, c in self.sources.items()},
        }

    async def run(self):
        self.status = "running"
        old = self.cache.get("request", self.key)
        try:
            async with open_tinyfish() as service:
                self.provider = Provider(service, self.cache, self.request.force_refresh)
                await asyncio.gather(*(self.scan(s) for s in self.targets))
        except Exception as exc:
            self.error = failure(exc)
            for row in self.sources.values():
                if row.status not in ("completed", "failed"):
                    row.fail(self.error)
        finally:
            if self.provider:
                # Completed jobs keep counters, never the authenticated SDK client.
                self.provider.service = None
            self.completed_at = now()
            failed = sum(c.status == "failed" for c in self.sources.values())
            self.status = "failed" if failed == len(self.sources) and not self.events else (
                "partial" if failed else "completed")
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
        if self.request.query:
            stats = self.summary()
            logging.getLogger("uvicorn.error").info(
                "Research completed: local=%d live=%d new=%d calls=%s",
                stats["local_matches"],stats["live_matches"],stats["new_events"],stats["calls"])
        if (self.events or self.excluded) and self.provider:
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
                    searches = [] if self.request.event_url else source.searches(self.request)
                    for index, (scope, query, page) in enumerate(searches):
                        if self.request.query and (len(seen)>=20 or row.discovered or self.excluded):
                            break
                        if index == 1 and row.discovered >= 5 and not self.request.broaden:
                            continue
                        row.status = "searching"
                        try:
                            results = await self.provider.search(scope, query, page)
                        except Exception as exc:
                            row.issues.append(failure(exc))
                            if getattr(exc, 'status_code', 0) in (401, 402, 403, 429):
                                raise
                            continue
                        urls = [u for u in scope.candidates(results) if u not in seen]
                        if self.request.query:
                            directories = [r.url for r in results if listing(r.url) and valid_url(r.url,())
                                           and r.url not in seen and r.url not in urls][:2]
                            urls = directories + urls
                        if index == 2 and source.name == "VIT":
                            urls = [u for u in urls if "gdg.community.dev" not in u or
                                    "vellore" in u.lower()]
                        if self.request.query:
                            urls.sort(key=lambda u: (bool(re.search(r"competehub|hackathonlist|allevents|knowafest", u)),
                                not bool(re.search(r"devfolio\.co|unstop\.com|\.edu/|\.ac\.in/|\.devpost\.com|/register|gdg\.community|luma\.com", u))))
                        urls = urls[:20-len(seen) if self.request.query else 8 if index else 10]
                        if not urls:
                            row.issues.append("No new detail links for " + ", ".join(scope.domains))
                            continue
                        row.candidates += len(urls)
                        seen.update(urls)
                        self.inspected.update(urls)
                        row.status = "extracting"
                        try:
                            batches = await asyncio.gather(*(self.details(scope,urls[n:n+5],row)
                                for n in range(0,len(urls),5)),return_exceptions=True)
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
                  and (re.search(r"/(?:e|events?|hackathons?|workshops?|competitions?|challenges?)/[\w-]+",dest.path,re.I)
                       or dest.hostname.endswith((".devfolio.co",".devpost.com")))):
                wanted.append(link)
        words = intent(self.request)[0].split()
        wanted.sort(key=lambda u:-sum(w in u.lower() for w in words))
        follow = list(dict.fromkeys(wanted))[:4 if not depth else 2]
        if next_page and not row.discovered:
            follow.append(next_page)
        follow = follow[:max(0,26-len(self.inspected))]
        self.inspected.update(follow)
        if follow:
            row.candidates += len(follow)
            await self.details(self.targets[0],follow,row,depth+1)
        return bool(follow)

    async def details(self, source, urls, row, depth=0):
        metadata = {}
        if source.name in ("Luma", "Eventbrite"):
            # A calendar may contain several unrelated events. Only accept a
            # single schema.org Event associated with the requested page.
            async for page, stamp, hit in self.provider.pages(source, urls, row.issues, html=True):
                metadata[page.url] = (structured_event(page.text), stamp, hit, page.final_url)
        async for page, stamp, hit in self.provider.pages(source, urls, row.issues):
            raw = page.text or ""
            if BLOCKED.search(raw[:800]):
                row.issues.append("Access restricted: " + page.url)
                continue
            row.pages += 1
            row.cached_pages += int(hit)
            if self.request.query and depth < 2 and (listing(page.url) or re.search(r"[?&]page=2\b|/page/2/?$",page.url)):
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
                event = None if listing(page.url) else extract(origin, page, stamp, hit, meta)
                if event is None and page.url not in metadata and (
                        self.request.event_url or origin.name in ("Luma","Eventbrite","Devpost")):
                    async for html, when, cached in self.provider.pages(origin, [page.url], row.issues, html=True):
                        event = extract(origin, page, min(when, stamp), cached or hit, structured_event(html.text))
                if event is None and (self.request.query or self.request.event_url or DYNAMIC.search(raw)):
                    event = await self.fallback(origin, page, row)
            except (ValidationError, ValueError, TypeError):
                row.skip("invalid_data")
                continue
            if event and not event.cached:
                self.fresh_urls.update(event.source_urls)
            if event is None:
                row.skip("insufficient_page_evidence")
                row.undated.append(page.url)
            elif self.request.query and not matches_query(self.request, event):
                row.skip("name_mismatch")
            else:
                if self.request.query and not event.cached and event.verification_status=="page evidence" and event.event_url == (page.final_url or page.url):
                    from .verification import combine, inspect_page
                    state = combine(event,{event.event_url: inspect_page(page)})
                    self.cache.put("verification",event.event_url,state.model_dump(mode="json"),state.checked_at or now())
                reason = exclusion(event,self.request,raw)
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
        reg = None if listing(base) else next((u for u in links if re.search(r"/(register|apply|registration)/?$",u,re.I)),None)
        org = None if listing(base) else next((u for u in links if urlsplit(u).hostname == host and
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
        if not (DYNAMIC.search(page.text or "") or listing(base)) or len(visited)>=3:
            return None
        if self.agent_limit <= 0:
            row.issues.append("JavaScript required, agent budget disabled or used: "+base)
            return None
        self.agent_limit -= 1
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


def matches_query(request, event):
    if request.event_url:
        return request.event_url in [event.event_url, *event.source_urls]
    def compact(s):
        return re.sub(r"[\W_]+", "", s.casefold())
    target = " ".join(compact(v) for v in (event.name, event.event_url, event.event_type,
        event.organizer, event.description, event.region, event.venue, event.mode,
        *event.themes, *event.technologies) if v)
    query, first, last = intent(request)
    if event.start_date>last or (event.end_date or event.start_date)<first:
        return False
    if " or " in query:
        return any(matches_query(request.model_copy(update={"query":part}),event)
                   for part in query.split(" or ") if part)
    terms = re.findall(r"[\w]+", query.casefold())
    ignore = {"upcoming","in","the","at","near","for","on","event","events","this","next"}
    def match(term):
        if term in ignore:
            return True
        if term=="india":
            return bool(re.search(r"india\b|\.ac\.in/|vellore|chennai|bengaluru|bangalore|mumbai|delhi|pune|patiala|hyderabad|goa\b", " ".join([event.event_url,event.description or "",*event.evidence.values()]), re.I))
        if term=="online":
            return event.mode in ("online","hybrid") or (not event.mode and "online" in target)
        if term=="ai":
            return "AI/ML" in event.themes or bool(re.search(r"\bai\b",event.name,re.I))
        if term=="free":
            return (event.registration_fee or "").lower() in ("free","0","0 inr","nada.")
        if term=="coding":
            return bool(event.technologies or "Web Development" in event.themes or re.search("coding|programming|code",target))
        if len(term)<=3:
            return bool(re.search(r"\b"+re.escape(term)+r"\b"," ".join([event.name,event.event_url,event.description or "",event.venue or "",event.organizer or "",*event.themes]),re.I))
        return compact(term) in target
    return all(map(match,terms))
