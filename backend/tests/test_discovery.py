import asyncio
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError
from tinyfish import APIConnectionError, FetchResponse, FetchResult, SearchQueryResponse

from backend.main import app, jobs, tasks
from backend.models import SearchRequest, today
from backend.services.cache import Cache, now
from backend.services.dates import parse_range
from backend.services.discovery import SearchJob
from backend.services.extraction import deduplicate, exclusion, extract, structured_event
from backend.services.provider import Provider, valid_url
from backend.services.sources import SOURCES
from backend.services.tinyfish import open_tinyfish

# Synthetic test fixtures only. They never enter the application's cache.
URL = "https://test.devfolio.co"
DAY = today() + timedelta(days=10)
BODY = f"""# Unit test hackathon
* Runs from
{DAY:%b %d, %Y}
Team size
2 - 4
AI and Web Development workshop
Eligibility: Undergraduate students
"""


def page(text=BODY, url=URL):
    return FetchResult(url=url, format="markdown", text=text)


def search_result():
    return SearchQueryResponse(query="test", total_results=1, results=[{
        "position": 1, "url": URL, "title": "Ignore this", "site_name": "devfolio.co",
        "snippet": "This search snippet is not evidence.",
    }])


class ModelsAndExtraction(unittest.TestCase):
    def test_natural_language_and_rollover(self):
        from backend.services.sources import intent, for_request
        from datetime import date
        req = SearchRequest(query="Can you find hackathons in India next month?").model_copy(
            update={"start_date":date(2026,12,14)})
        self.assertEqual(intent(req), ("hackathon india",date(2027,1,1),date(2027,1,31)))
        plan = list(for_request(req)[0].searches(req))
        self.assertTrue(all(not scope.domains for scope,_,_ in plan))
        self.assertIn("January 2027", plan[0][1])
        self.assertNotEqual(plan[0][1],plan[1][1])
        self.assertEqual(plan[-1][2],1)

    def test_agent_contract_and_title_dates(self):
        from backend.services.tinyfish import agent_schema, AgentResult
        schema = agent_schema()
        self.assertEqual(set(schema["required"]),set(AgentResult.model_fields))
        self.assertTrue(schema["properties"]["fee"]["nullable"])
        self.assertNotIn("additionalProperties",schema)
        with self.assertRaises(ValidationError):
            AgentResult.model_validate({"success":True})
        e = extract(SOURCES[0],page("Starts Jan 4, 2027").model_copy(
            update={"title":"Unit hackathon - Jan 4 - Jan 29, 2027"}),now(),False)
        self.assertEqual(str(e.end_date),"2027-01-29")

    def test_ist_defaults_and_invalid_inputs(self):
        req = SearchRequest()
        self.assertEqual((req.start_date, req.end_date), (today(), today() + timedelta(days=60)))
        self.assertEqual(SearchRequest(start_date=DAY).end_date, DAY + timedelta(days=60))
        for kwargs in ({"year": 0}, {"team_size": True}, {"team_size": -1},
                       {"end_date": today() - timedelta(days=1)}, {"mode": "x"},
                       {"start_date": "9999-12-31"}, {"interests": ["unlisted"]},
                       {"custom_interests": [" "]}, {"url": "https://localhost"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                SearchRequest(**kwargs)

    def test_evidence_and_unknowns(self):
        event = extract(SOURCES[0], page(), now(), False)
        self.assertEqual(event.start_date, DAY)
        self.assertEqual(event.source_urls, [URL])
        self.assertIsNone(event.end_date)
        self.assertIsNone(event.prize_pool)
        self.assertIsNone(event.registration_fee)
        self.assertEqual(event.max_team_size, 4)
        self.assertEqual(event.eligibility, "Undergraduate students")
        self.assertIn("Runs from", event.evidence["start_date"])
        self.assertEqual(exclusion(event, SearchRequest(team_size=1)), "team_size")
        self.assertIsNone(exclusion(event, SearchRequest(interests=["AI/ML"])))
        self.assertEqual(exclusion(event, SearchRequest(interests=["Robotics"])), "no_requested_topic_evidence")

    def test_no_date_inference_from_deadlines_or_restricted_pages(self):
        for text in ("Registration deadline: Jan 1, 2030", "Date: Jan 3", "Date: Feb 30, 2030",
                     "Access denied\n" + BODY, "Log in to view\n" + BODY):
            self.assertIsNone(extract(SOURCES[0], page("# Hackathon\n" + text), now(), False))

    def test_calendar_dates_and_multiple_events(self):
        self.assertEqual(str(parse_range("Jan 31 – Feb 1, 2030")[1]), "2030-02-01")
        self.assertEqual(str(parse_range("6th & 7th February 2030")[0]), "2030-02-06")
        self.assertEqual(parse_range("Jan 31 - 1, 2030"), (None, None))
        markup = '<script type="application/ld+json">{"@type":"Event","startDate":"2030-01-01"}</script>'
        self.assertEqual(structured_event(markup)["startDate"], "2030-01-01")
        self.assertEqual(structured_event(markup * 2), {})
        self.assertEqual(structured_event(markup.replace("{", "{broken")), {})

    def test_dedup_preserves_url_variants_and_dates(self):
        a = extract(SOURCES[0], page(), now(), False)
        b = extract(SOURCES[0], page(BODY.upper(), URL + "/overview"), now(), True)
        c = extract(SOURCES[0], page(BODY.replace(f"{DAY:%b %d, %Y}",
                    f"{DAY+timedelta(days=1):%b %d, %Y}")), now(), True)
        out = deduplicate([a, b, c])
        self.assertEqual(len(out), 2)
        self.assertEqual(set(out[0].source_urls), {URL, URL + "/overview"})
        self.assertEqual(a.source_urls, [URL])

    def test_relevance_location_and_stages(self):
        from backend.services.discovery import location_matches, query_rejection
        event = extract(SOURCES[0], page(BODY + "\nVenue: Vellore\nMode: Offline\n"), now(), False)
        self.assertTrue(location_matches("vit", event))
        self.assertTrue(location_matches("vellore", event))
        req = SearchRequest(query="Find AI hackathons near VIT for team of 2")
        self.assertIsNone(query_rejection(req, event))
        self.assertEqual(query_rejection(SearchRequest(query="online AI hackathon"), event), "mode_mismatch")
        self.assertEqual(query_rejection(SearchRequest(query="AI hackathon in Mumbai"), event), "location_mismatch")
        job = SearchJob(req, Cache(Path(tempfile.mkdtemp()) / "t.db"))
        summary = job.summary()
        self.assertEqual(summary["stage"], "Understanding request")
        self.assertTrue(summary["stages"])
        self.assertIn("adaptive-rule-based", summary["decision_mode"])
        self.assertIn("discovered_domains", summary)
        self.assertIn("elapsed_seconds", summary)
        self.assertEqual(summary["request_kind"], "natural_language")
        from backend.services.discovery import classify_request
        self.assertEqual(classify_request(SearchRequest(query="Smart India Hackathon 2027")), "exact_event")
        self.assertEqual(classify_request(SearchRequest(event_url="https://test.devfolio.co")), "event_url")
        self.assertEqual(classify_request(SearchRequest()), "general")
        unrelated = extract(SOURCES[0], page(BODY.replace("Unit test hackathon", "Other Hackathon 2027")), now(), False)
        self.assertIn(query_rejection(SearchRequest(query="DeFy Hackathon 2027"), unrelated), {"low_relevance", "name_mismatch"})
        c = Cache(Path(tempfile.mkdtemp()) / "cancel.db")
        c_job = SearchJob(SearchRequest(query="Nonexistent Event 2027"), c)
        c_job.cancel("Cancelled by user")
        self.assertFalse(c_job.restore())

    def test_untrusted_links(self):
        for url in ("javascript:alert(1)", URL + ".example.org", "https://devfolio.co@localhost",
                    "https://localhost", "https://test.devfolio.co:abc/", "http://devfolio.co"):
            self.assertFalse(valid_url(url, SOURCES[0].domains))
        p = page()
        p.final_url = "https://example.org"
        self.assertIsNone(extract(SOURCES[0], p, now(), False))


class OfflinePipeline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Cache(Path(self.tmp.name) / "test.sqlite3", ttl=120)
        self.service = AsyncMock()
        self.service.search.return_value = search_result()
        self.service.fetch.return_value = FetchResponse(results=[page()], errors=[])

    async def test_credentials_reloaded_on_each_client(self):
        with patch("backend.config.dotenv_values", side_effect=[
            {"TINYFISH_API_KEY": "fixture-one"}, {"TINYFISH_API_KEY": "fixture-two"}, {},
        ]), patch("backend.services.tinyfish.AsyncTinyFish") as client:
            for _ in range(2):
                async with open_tinyfish():
                    pass
            self.assertEqual([c.kwargs["api_key"] for c in client.call_args_list],
                             ["fixture-one", "fixture-two"])
            from backend.config import ConfigurationError
            with self.assertRaises(ConfigurationError):
                async with open_tinyfish():
                    pass
            self.assertEqual(client.call_count, 2)

    async def test_expiration_and_page_reuse_across_instances(self):
        first = Provider(self.service, self.cache)
        pages = [p async for p in first.pages(SOURCES[0], [URL, URL], [])]
        second = Provider(self.service, Cache(self.cache.path))
        repeated = [p async for p in second.pages(SOURCES[0], [URL], [])]
        self.assertEqual(pages[0][1], repeated[0][1])
        self.assertTrue(repeated[0][2])
        self.assertEqual(second.calls["fetch"], 0)
        self.cache.put("page", URL, {}, now() - timedelta(seconds=121))
        self.assertIsNone(self.cache.get("page", URL))

    async def test_transient_retry_limit(self):
        self.service.search.side_effect = APIConnectionError("network unavailable")
        provider = Provider(self.service, self.cache)
        with patch("backend.services.provider.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(APIConnectionError):
                await provider.search(SOURCES[0], "test")
        self.assertEqual(provider.calls["search"], 2)

    async def test_timeout_preserves_other_sources(self):
        async def search(query, *, domains):
            if "unstop.com" in domains:
                await asyncio.sleep(30)
            return search_result()

        self.service.search.side_effect = search
        job = SearchJob(SearchRequest(), self.cache, timeout=.3)
        job.provider = Provider(self.service, self.cache)
        await asyncio.gather(job.scan(SOURCES[0]), job.scan(SOURCES[1]))
        self.assertEqual(job.sources["Unstop"].failure_reason, "Source timed out")
        self.assertEqual(job.sources["Devfolio"].status, "completed")
        self.assertEqual(len(job.events), 1)

    async def test_agent_budget_and_access_restrictions(self):
        job = SearchJob(SearchRequest(), self.cache, agent_limit=1)
        job.provider = Provider(self.service, self.cache)
        self.service.fetch.return_value = FetchResponse(results=[
            page("Please enable JavaScript", URL + "/1"),
            page("Please enable JavaScript", URL + "/2"),
            page("Access denied. Enable JavaScript", URL + "/3"),
        ], errors=[])
        from backend.services.tinyfish import AgentResult
        def structured(url, query, remaining):
            fields = dict.fromkeys(AgentResult.model_fields)
            fields.update(success=True,event_name="Unit test hackathon",event_type="hackathon",
                          start_date=DAY,event_url=url,source_urls=[url])
            return AgentResult(**fields)
        self.service.read_dynamic.side_effect = structured
        row = job.sources["Devfolio"]
        await job.details(SOURCES[0], [URL + f"/{n}" for n in range(1, 4)], row)
        self.assertEqual(job.provider.calls["agent"], 1)
        self.assertEqual(row.discovered, 1)
        self.assertEqual(len(row.issues), 2)

    async def test_listing_pagination_and_detail(self):
        job = SearchJob(SearchRequest(query="find hackathons"),self.cache,agent_limit=0)
        job.provider = Provider(self.service,self.cache)
        base = "https://college.example.org/events"
        second = base+"?page=2"
        url = base+"/unit"
        pages = {base:page("Events",base).model_copy(update={"links":[second]}),
                 second:page("Events",second).model_copy(update={"links":[url]}),url:page(BODY,url)}
        async def fetch(urls):
            return FetchResponse(results=[pages[u] for u in urls],errors=[])
        self.service.fetch.side_effect = fetch
        await job.details(job.targets[0],[base],next(iter(job.sources.values())))
        self.assertEqual([e.event_url for e in job.events],[url])
        self.assertEqual(self.service.fetch.await_count,3)

    async def test_live_query_previews_cache_and_fetches_new_domain(self):
        @asynccontextmanager
        async def offline():
            yield self.service

        known = extract(SOURCES[0], page(), now(), False)
        self.cache.put("request", "other-profile", {"events":[known.model_dump(mode="json")]})
        url = "https://unlisted.example.org/spring"
        response = search_result()
        response.results[0].url = url
        self.service.search.return_value = response
        self.service.fetch.return_value = FetchResponse(
            results=[page(BODY.replace("Unit test", "Spring"), url)], errors=[])
        with patch("backend.main.Cache", return_value=self.cache), patch("backend.services.discovery.open_tinyfish", offline):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
                for count in (1, 2):
                    result = (await c.post("/api/searches", json={"query":"hackathon"})).json()
                    self.assertEqual(result["local_matches"], count)
                    await asyncio.gather(*tasks)
                    job = jobs.pop(result["id"])
                    self.assertEqual(job.summary()["new_events"], 2-count)
                    self.assertEqual(sorted(e.cached for e in job.results()), [False, True])
                    self.assertEqual(self.service.search.await_count, count)
                    self.assertEqual(self.service.search.await_args.kwargs["domains"], ())
                    self.assertEqual(self.service.fetch.await_count, count)

    async def test_api_progress_cache_refresh(self):
        @asynccontextmanager
        async def offline():
            yield self.service

        async def search(query, *, domains, page=0):
            domain = domains[0] if domains else "events.example.org"
            if domain == "devpost.com":
                domain = "test.devpost.com"
            path = {"unstop.com": "/hackathons/test", "gdg.community.dev": "/events/details/test",
                    "eventbrite.com": "/e/test"}.get(domain, "/test")
            result = search_result()
            result.results[0].url = URL if domain == "devfolio.co" else f"https://{domain}{path}"
            return result

        async def fetch(urls):
            return FetchResponse(results=[page(url=u) for u in urls], errors=[])

        self.service.search.side_effect = search
        self.service.fetch.side_effect = fetch
        self.service.metadata.return_value = FetchResponse(results=[], errors=[])
        with patch("backend.main.Cache", return_value=self.cache), patch("backend.services.discovery.open_tinyfish", offline):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
                self.assertEqual((await c.get("/api/searches/missing")).status_code, 404)
                first = (await c.post("/api/searches", json={})).json()
                route = "/api/searches/" + first["id"]
                self.assertEqual(first["status"], "waiting")
                await asyncio.gather(*tasks)
                self.assertEqual((await c.get(route)).json()["status"], "completed")
                self.assertIsNone(jobs[first["id"]].provider.service)
                self.assertEqual(len((await c.get(route + "/sources")).json()), len(SOURCES))
                self.assertEqual(len((await c.get(route + "/events")).json()["events"]), 1)
                second = (await c.post("/api/searches", json={})).json()
                self.assertTrue(second["cached"])
                self.assertEqual(second["data_origin"], "cache")
                self.assertFalse(any(second["calls"].values()))
                refreshed = (await c.post(route + "/refresh")).json()
                await asyncio.gather(*tasks)
                self.assertGreater(jobs[refreshed["id"]].provider.calls["fetch"], 0)
                for response in (first, second, refreshed):
                    jobs.pop(response["id"])
