"""Explicit, one-query smoke test. Never runs at app startup."""

import asyncio
from time import perf_counter
from urllib.parse import urlsplit

from backend.config import ConfigurationError
from backend.services.tinyfish import DiscoveryError, open_tinyfish

QUERY = "upcoming hackathons for college students India December 2026 January 2027"
DOMAINS = ("devfolio.co", "unstop.com")


async def check() -> int:
    start = perf_counter()
    try:
        async with open_tinyfish() as service:
            response = await service.search(QUERY, domains=DOMAINS)
        print(f"TinySearch returned {len(response.results)} results in {perf_counter()-start:.2f}s.")
        sources = set()
        for result in response.results:
            url = urlsplit(result.url)
            for domain in DOMAINS:
                if url.scheme == "https" and (
                    url.hostname == domain or (url.hostname or "").endswith("." + domain)
                ):
                    sources.add(domain)
        if not sources:
            print("Authenticated response, but no matching HTTPS sources.")
            return 2
        print("Matching domains:", ", ".join(sorted(sources)))
        print("Search leads only. Event dates and eligibility are unverified.")
        return 0
    except (ConfigurationError, DiscoveryError) as error:
        print(str(error))
    except Exception as error:
        # Never dump exception bodies, request headers or raw external content.
        print(f"Unexpected failure ({type(error).__name__}).")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
