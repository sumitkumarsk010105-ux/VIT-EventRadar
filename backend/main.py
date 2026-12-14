import asyncio
import logging
from collections import OrderedDict

from typing import Annotated
from fastapi import FastAPI, HTTPException, Query

from .models import SearchRequest, Filters, VerifyRequest, today
from .services.ranking import rank, matches
from .services.verification import verify
from .services.agent_instructions import AGENT_INSTRUCTIONS
from .services.cache import Cache
from .services.discovery import SearchJob

app = FastAPI(title="VIT EventRadar", version="0.3.0")
checking = asyncio.Lock()
jobs: OrderedDict[str, SearchJob] = OrderedDict()
tasks: set[asyncio.Task] = set()
job_tasks: dict[str, asyncio.Task] = {}


@app.get("/api/health")
async def health() -> dict[str, str]:
    """Local liveness only. Never spend wallet credit on polling."""
    return {"status": "ok"}


@app.get("/api/agent/config")
async def agent_config() -> dict:
    """Return the active autonomous agent instructions and validated SDK tool specs."""
    return AGENT_INSTRUCTIONS.to_dict()


def lookup(search_id: str) -> SearchJob:
    if search_id not in jobs:
        raise HTTPException(404, "Search not found. Submit the same request to reuse cached results.")
    return jobs[search_id]


def supersede_active(reason: str, exclude_key: str | None = None, force: bool = False):
    for active in list(jobs.values()):
        if active.status in {"waiting", "running"}:
            if exclude_key and active.key == exclude_key and (not force or active.request.force_refresh):
                return active
            active.cancel(reason)
            t = job_tasks.pop(active.id, None)
            if t and not t.done():
                t.cancel()
    return None


@app.post("/api/searches", status_code=202)
async def start_search(request: SearchRequest, cache_only: bool = False):
    lookup_live = bool(request.query or request.event_url) and not cache_only
    if lookup_live:
        request = request.model_copy(update={"force_refresh": True})
    job = SearchJob(request, Cache())
    if not cache_only:
        existing = supersede_active("Superseded by a newer search", job.key, request.force_refresh)
        if existing:
            return existing.summary()
    if lookup_live:
        job.preview()
    if not job.restore():
        if cache_only:
            raise HTTPException(404, "No cached results")
        task = asyncio.create_task(job.run())
        tasks.add(task)
        job_tasks[job.id] = task
        task.add_done_callback(lambda t, jid=job.id: (tasks.discard(t), job_tasks.pop(jid, None)))
    jobs[job.id] = job
    while len(jobs) > 50:
        old_id, _ = jobs.popitem(last=False)
        job_tasks.pop(old_id, None)
    return job.summary()


@app.post("/api/searches/{search_id}/cancel")
async def cancel_search(search_id: str):
    job = lookup(search_id)
    job.cancel("Cancelled by user")
    t = job_tasks.pop(search_id, None)
    if t and not t.done():
        t.cancel()
    return job.summary()


@app.get("/api/searches/{search_id}")
async def progress(search_id: str):
    return lookup(search_id).summary()


@app.get("/api/searches/{search_id}/sources")
async def coverage(search_id: str):
    return lookup(search_id).summary()["sources"]


def ranked(job, profile, filters):
    rows = [rank(e, profile, job.cache) for e in job.results()
            if (e.end_date or e.start_date) >= today()]
    rows.sort(key=lambda e: (-e.score, e.start_date, e.name))
    visible = [e for e in rows if matches(e, filters)]
    logging.getLogger("uvicorn.error").info("Discovery %s view=%s displayed=%d filtered=%d",
        job.id[:8], filters.view, len(visible), len(rows)-len(visible))
    return {"status": job.status, "cached": job.cached, "data_origin": job.summary()["data_origin"],
            "events": visible}


@app.get("/api/searches/{search_id}/events")
async def events(search_id: str, filters: Annotated[Filters, Query()]):
    job = lookup(search_id)
    return ranked(job, job.request, filters)


@app.post("/api/searches/{search_id}/rank")
async def rerank(search_id: str, profile: SearchRequest, filters: Annotated[Filters, Query()]):
    return ranked(lookup(search_id), profile, filters)


@app.post("/api/searches/{search_id}/verify")
async def registration(search_id: str, request: VerifyRequest):
    job = lookup(search_id)
    selected = [e for e in job.results() if e.id in request.event_ids]
    if len(selected) != len(set(request.event_ids)):
        raise HTTPException(404, "Unknown event ID")
    if checking.locked():
        raise HTTPException(429, "Verification is already running")
    async with checking:
        states, calls = await verify(selected, job.cache, request.force_refresh)
        return {"results": states, "calls": calls}


@app.post("/api/searches/{search_id}/refresh", status_code=202)
async def refresh(search_id: str):
    request = lookup(search_id).request
    return await start_search(request.model_copy(update={"force_refresh": True}))
