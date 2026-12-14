"""Explicit live integration test. May consume TinyFish credits."""
import asyncio
import json
import sqlite3
from contextlib import closing

import httpx

from backend.config import tinyfish_key
from backend.main import app
from backend.services.cache import Cache
from backend.services.sources import SOURCES

PROFILE = {"institution": "VIT Vellore", "year": 2, "team_size": 2,
           "interests": ["AI/ML", "Web Development"], "mode": "all"}


def verify_links(events):
    search, pages = set(), set()
    with closing(sqlite3.connect(Cache().path)) as db:
        for kind, raw in db.execute("SELECT kind,payload FROM cache WHERE kind IN ('search','page')"):
            data = json.loads(raw)
            if kind == "search":
                search.update(x["url"] for x in data["results"])
            else:
                pages.add((data["url"], data.get("final_url") or data["url"]))
    for event in events:
        if not any(url in search and (url, event["event_url"]) in pages
                   for url in event["source_urls"]):
            raise AssertionError("A returned URL could not be matched to search and detail records")


async def main():
    key = tinyfish_key()

    def log(*args):
        text = " ".join(map(str, args)).replace(key, "[redacted]")
        print(text.encode("ascii", "replace").decode(), flush=True)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        start = await client.post("/api/searches", json=PROFILE)
        start.raise_for_status()
        route = "/api/searches/" + start.json()["id"]
        last = None
        while True:
            progress = (await client.get(route)).json()
            states = {k: v["status"] for k, v in progress["sources"].items()}
            if states != last:
                log(states, progress["calls"])
                last = states
            if progress["status"] not in ("waiting", "running"):
                break
            await asyncio.sleep(1)
        sources = (await client.get(route + "/sources")).json()
        events = (await client.get(route + "/events")).json()["events"]
        log(progress["request"], progress["status"], progress["calls"], progress["cache_hits"])
        log("source / candidates / pages / cached pages / matching records / errors")
        for name, row in sources.items():
            log(name, row["candidates"], row["pages"], row["cached_pages"], row["discovered"],
                row["failure_reason"], row["excluded"], row["issues"])
        log("raw", progress["discovered"], "distinct", len(events))
        for e in events:
            log(e["start_date"], e["source"], e["name"][:56], e["event_url"])
        verify_links(events)
        log("TinySearch + TinyFetch URL provenance verified:", len(events))
        if set(sources) != {s.name for s in SOURCES} or not events:
            raise AssertionError("Incomplete live discovery")
        if progress["status"] == "completed":
            repeat = (await client.post("/api/searches", json=PROFILE)).json()
            if not repeat["cached"] or any(repeat["calls"].values()) or repeat["distinct"] != progress["distinct"]:
                raise AssertionError("Request cache miss")
            log("Identical request served from SQLite:", repeat["calls"])


if __name__ == "__main__":
    asyncio.run(main())
