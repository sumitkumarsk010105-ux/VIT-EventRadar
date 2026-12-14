import asyncio
from collections import Counter
from urllib.parse import urlsplit

from tinyfish import APIConnectionError, APIStatusError, FetchResult, SearchQueryResponse

from .cache import Cache, now
from .tinyfish import TinyFishService


def valid_url(url: str, domains: tuple[str, ...]) -> bool:
    try:
        p = urlsplit(url)
        return (len(url) <= 1500 and not any(c.isspace() or c == "\\" for c in url)
                and p.scheme == "https" and not p.username and not p.password
                and p.port in (None, 443) and bool(p.hostname)
                and any(p.hostname == d or p.hostname.endswith("." + d) for d in domains))
    except (TypeError, ValueError):
        return False


def failure(exc):
    if isinstance(exc, APIStatusError):
        return f"TinyFish HTTP {exc.status_code}"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "Source timed out"
    if isinstance(exc, APIConnectionError):
        return "TinyFish connection failed"
    return "Provider or data error (" + type(exc).__name__ + ")"


class Provider:
    def __init__(self, service: TinyFishService, cache: Cache, force=False):
        self.service = service
        self.cache = cache
        self.force = force
        self.calls = Counter(search=0, fetch=0, fetch_urls=0, agent=0)
        self.hits = Counter()
        self.limit = asyncio.Semaphore(3)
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
                async with self.limit:
                    self.calls[capability] += 1
                    if capability == "fetch":
                        self.calls["fetch_urls"] += len(args[0])
                    return await method(*args, **kwargs)
            except (APIConnectionError, APIStatusError) as error:
                if (attempt or capability == "agent" or
                        getattr(error, "status_code", 503) not in {502, 503, 504}):
                    raise
                await asyncio.sleep(1)

    async def search(self, source, query):
        key = "|".join((*source.domains, query))
        hit = self.cached("search", key)
        if hit:
            self.hits["search"] += 1
            return SearchQueryResponse.model_validate(hit[1]).results
        result = await self.call("search", self.service.search, query, domains=source.domains)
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
