"""One bounded, user-initiated discovery job. No scheduler or recurring calls."""
import asyncio
import hashlib
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from uuid import uuid4

from pydantic import ValidationError

from backend.models import Event, SearchRequest
from .cache import Cache, now
from .extraction import BLOCKED, DYNAMIC, deduplicate, exclusion, extract, structured_event
from .provider import Provider, failure
from .sources import SOURCES, Source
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

    def skip(self, reason):
        self.excluded[reason] = self.excluded.get(reason, 0) + 1

    def fail(self, message):
        self.status = "failed"
        self.failure_reason = message


class SearchJob:
    def __init__(self, request: SearchRequest, cache: Cache, *, timeout=None, agent_limit=None):
        self.id = uuid4().hex
        self.request = request
        self.cache = cache
        normalized = request.model_dump(mode="json", exclude={"force_refresh"})
        self.key = hashlib.sha256(("v2:" + str(normalized)).encode()).hexdigest()
        self.timeout = timeout if timeout is not None else float(os.getenv("RADAR_SOURCE_SECONDS", "105"))
        limit = agent_limit if agent_limit is not None else int(os.getenv("RADAR_AGENT_LIMIT", "0"))
        self.agent_limit = max(0, min(2, limit))
        self.sources = {s.name: Coverage(s.name) for s in SOURCES}
        self.events: list[Event] = []
        self.excluded: list[Event] = []
        self.status = "waiting"
        self.started_at = now()
        self.completed_at = None
        self.provider = None
        self.cached = False
        self.error = None
        self.slots = asyncio.Semaphore(3)

    def restore(self):
        hit = None if self.request.force_refresh else self.cache.get("request", self.key)
        if not hit:
            return False
        try:
            _, data = hit
            events = [Event.model_validate({**item, "cached": True}) for item in data["events"]]
            self.excluded = [Event.model_validate({**item, "cached": True}) for item in data.get("excluded", [])]
            sources = {s.name: Coverage(**data["sources"][s.name]) for s in SOURCES}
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
        if self.cached or (self.events and all(e.cached for e in self.events)):
            origin = "cache"
        elif self.events:
            origin = "mixed" if any(e.cached for e in self.events) else "provider"
        return {
            "id": self.id, "status": self.status, "started_at": self.started_at,
            "completed_at": self.completed_at, "request": self.request,
            "cached": self.cached, "cache_hits": dict(hits), "calls": dict(counts),
            "cost": None, "error": self.error, "data_origin": origin,
            "discovered": len(self.events), "distinct": len(deduplicate(self.events)),
            "sources": {name: asdict(c) for name, c in self.sources.items()},
        }

    async def run(self):
        self.status = "running"
        try:
            async with open_tinyfish() as service:
                self.provider = Provider(service, self.cache, self.request.force_refresh)
                await asyncio.gather(*(self.scan(s) for s in SOURCES))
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
        if not failed and self.provider:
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
                    for index, (scope, query) in enumerate(source.searches(self.request)):
                        if index == 1 and row.discovered >= 4:
                            continue
                        row.status = "searching"
                        results = await self.provider.search(scope, query)
                        urls = [u for u in scope.candidates(results) if u not in seen]
                        if index == 2:
                            urls = [u for u in urls if "gdg.community.dev" not in u or
                                    "vellore" in u.lower()]
                        urls = urls[:7 if index else 10]
                        if not urls:
                            row.issues.append("No new detail links for " + ", ".join(scope.domains))
                            continue
                        row.candidates += len(urls)
                        seen.update(urls)
                        row.status = "extracting"
                        await self.details(scope, urls, row)
                    if not row.candidates:
                        row.fail("No supported event links returned")
                    elif not row.pages:
                        row.fail("No readable detail pages")
                    else:
                        row.status = "completed"
            except Exception as exc:
                row.fail(failure(exc))

    async def details(self, source, urls, row):
        metadata = {}
        if source.name == "Luma":
            # A calendar may contain several unrelated events. Only accept a
            # single schema.org Event associated with the requested page.
            async for page, stamp, hit in self.provider.pages(source, urls, row.issues, html=True):
                metadata[page.url] = (structured_event(page.text), stamp, hit, page.final_url)
        async for page, stamp, hit in self.provider.pages(source, urls, row.issues):
            raw = page.text or ""
            if BLOCKED.search(raw[:800]):
                row.issues.append("Access restricted: " + page.url)
                continue
            agent = False
            meta = None
            if page.url in metadata:
                fields, date_stamp, date_hit, final = metadata[page.url]
                if fields and (final or page.url) == (page.final_url or page.url):
                    meta = fields
                    stamp, hit = min(stamp, date_stamp), hit or date_hit
            if len(raw) < 500 and DYNAMIC.search(raw) and not meta:
                saved = self.provider.cached("agent", page.url)
                if saved:
                    stamp, raw = saved
                    hit = True
                    self.provider.hits["agent"] += 1
                elif self.provider.calls["agent"] < self.agent_limit:
                    # At most three active source workers share three call slots.
                    raw = await self.provider.call("agent", self.provider.service.read_dynamic, page.url)
                    if raw:
                        stamp = self.cache.put("agent", page.url, raw)
                        hit = False
                else:
                    row.issues.append("JavaScript required, agent budget disabled or used: " + page.url)
                    continue
                if not raw or BLOCKED.search(raw[:800]):
                    row.issues.append("Agent found no accessible details: " + page.url)
                    continue
                page = page.model_copy(update={"text": raw})
                agent = True
            if not raw.strip():
                row.issues.append("Empty content: " + page.url)
                continue
            row.pages += 1
            row.cached_pages += int(hit)
            try:
                event = extract(source, page, stamp, hit, meta, agent)
            except (ValidationError, ValueError, TypeError):
                row.skip("invalid_data")
                continue
            if event is None:
                row.skip("insufficient_page_evidence")
            elif reason := exclusion(event, self.request, raw):
                if reason == "mode":
                    self.events.append(event)
                    row.discovered += 1
                else:
                    if reason in {"registration_closed", "team_size"}:
                        self.excluded.append(event)
                    row.skip(reason)
            else:
                self.events.append(event)
                row.discovered += 1
