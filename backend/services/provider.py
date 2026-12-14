import asyncio
import logging
import re
from time import monotonic
from collections import deque
from collections import Counter
from urllib.parse import urlsplit

from tinyfish import APIConnectionError, APIStatusError, FetchResult, SearchQueryResponse

from .cache import Cache, now
from .tinyfish import TinyFishService


def valid_url(url: str, domains: tuple[str, ...]) -> bool:
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        if (not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}", host)
                or host.endswith((".local", ".internal", ".localhost", ".test", ".arpa"))
                or p.netloc.count("@") or re.search(r"(?i)(?:token|password|secret|api_key|signature)=", p.query)):
            return False
        return (len(url) <= 1500 and not any(c.isspace() or c == "\\" for c in url)
                and p.scheme == "https" and not p.username and not p.password
                and p.port in (None, 443) and bool(p.hostname)
                and (not domains or any(host == d or host.endswith("." + d) for d in domains)))
    except (TypeError, ValueError):
        return False


def failure(exc):
    if isinstance(exc, APIStatusError):
        if exc.status_code == 403 and "max_steps" in str(exc).lower():
            return "TinyFish HTTP 403: account lacks max_steps beta access. Agent skipped to keep the step cap."
        return f"TinyFish HTTP {exc.status_code}"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "Source timed out"
    if isinstance(exc, APIConnectionError):
        return "TinyFish connection failed"
    return "Provider or data error (" + type(exc).__name__ + ")"


# Sliding windows shared by consecutive jobs in the single-worker app.
WINDOWS = {"search": deque(), "fetch": deque()}


async def pace(capability, units):
    if capability not in WINDOWS:
        return
    history = WINDOWS[capability]
    limit = 20 if capability == "search" else 40
    while True:
        clock = monotonic()
        while history and history[0] <= clock - 60:
            history.popleft()
        if len(history) + units <= limit:
            history.extend([clock] * units)
            return
        await asyncio.sleep(history[0] + 60.05 - clock)


class Provider:
    def __init__(self, service: TinyFishService, cache: Cache, force=False):
        self.service = service
        self.cache = cache
        self.force = force
        self.calls = Counter(search=0, fetch=0, fetch_urls=0, agent=0)
        self.hits = Counter()
        self.limit = asyncio.Semaphore(2)
        self.oldest = now()

    def cached(self, kind, key):
        if self.force:
            return None
        hit = self.cache.get(kind, key)
        if hit:
            self.oldest = min(self.oldest, hit[0])
        return hit

    async def call(self, capability, method, *args, **kwargs):
        for attempt in range(2):
            try:
                if isinstance(self.service, TinyFishService):
                    await pace(capability, len(args[0]) if capability == "fetch" else 1)
                async with self.limit:
                    self.calls[capability] += 1
                    if capability == "fetch":
                        self.calls["fetch_urls"] += len(args[0])
                    label = {"search":"TinySearch", "fetch":"TinyFetch"}.get(capability, "TinyAgent")
                    log = logging.getLogger("uvicorn.error")
                    log.info("%s request started (attempt %d)", label, attempt + 1)
                    result = await method(*args, **kwargs)
                    log.info("%s response received (%d results)", label, len(getattr(result, "results", []) or []))
                    return result
            except (APIConnectionError, APIStatusError) as error:
                logging.getLogger("uvicorn.error").warning("%s request failed: %s",capability,failure(error))
                if (attempt or capability == "agent" or
                        getattr(error, "status_code", 503) not in {429, 502, 503, 504}):
                    raise
                await asyncio.sleep(3 if getattr(error, "status_code", 0) == 429 else 1)

    async def search(self, source, query, page=0):
        key = "|".join((*source.domains, query))
        if page:
            key += f"|page={page}"
        hit = self.cached("search", key)
        if hit:
            self.hits["search"] += 1
            return SearchQueryResponse.model_validate(hit[1]).results
        logging.getLogger("uvicorn.error").info("TinySearch scope=%s page=%d", "restricted" if source.domains else "open-web", page)
        result = await self.call("search", self.service.search, query, domains=source.domains,
                                 **({"page": page} if page else {}))
        self.cache.put("search", key, result.model_dump(mode="json"))
        return result.results

    async def pages(self, source, urls, issues, *, html=False):
        kind = "html" if html else "page"
        pending = []
        for url in dict.fromkeys(urls):
            if not valid_url(url, source.domains):
                continue
            hit = self.cached(kind, url)
            if hit:
                self.hits[kind] += 1
                yield FetchResult.model_validate(hit[1]), hit[0], True
                continue
            missed = self.cached("missing:" + kind, url)
            if missed:
                issues.append(missed[1])
                self.hits["unavailable"] += 1
                continue
            pending.append(url)
        for i in range(0, len(pending), 10):
            batch = pending[i:i + 10]
            method = self.service.metadata if html else self.service.fetch
            response = await self.call("fetch", method, batch)
            found = set()
            for item in response.results:
                if item.url not in batch or item.url in found:
                    continue
                found.add(item.url)
                if not valid_url(item.final_url or item.url, source.domains):
                    issues.append(f"Out-of-scope redirect: {item.url}")
                    continue
                item.text = (item.text or "")[:180000]
                item.links = item.links[:1200]
                stamp = self.cache.put(kind, item.url, item.model_dump(mode="json"))
                yield item, stamp, False
            for url in set(batch) - found:
                msg = next((e.error.lower() for e in response.errors if e.url == url), "")
                reason = next((x for x in ("timeout", "403", "404", "429", "blocked", "denied",
                                           "robots", "captcha", "login") if x in msg), "unavailable")
                issues.append(f"TinyFetch {reason}: {url}")
                self.cache.put("missing:" + kind, url, issues[-1])
