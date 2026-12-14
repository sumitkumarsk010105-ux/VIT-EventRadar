# VIT EventRadar

**Team No Coding · TinyFish × GDG VIT Buildathon · Track 3 — Hackathon Radar**

VIT EventRadar helps students discover hackathons, workshops, competitions and conferences, check registration, and decide which opportunities fit their team.

## The problem

Students have to check multiple platforms, club announcements and college websites. A promising listing may have a closed form, a team-size restriction or a deadline buried in the rules.

## How it works

EventRadar searches public websites in parallel, extracts event details and links each recommendation to its evidence. Students can inspect a score, change their profile and compare the same events again without running another search.

- **Discover** events on Devfolio, Unstop, Luma, Devpost, HackerEarth, GDG, MLH, Eventbrite, VIT, IITs, NITs and the broader web. Each source reports its progress and failures.
- **Check eligibility** against published campus, year and team rules. Each result includes a reason and the available source text.
- **Verify registration** on a single event or a shortlist. Inaccessible forms stay unverified.
- **Filter and sort** by topics, type, dates, mode, location, fee, eligibility, registration, score or deadline.
- **Plan** with bookmarks and a monthly calendar. Export filtered results as CSV, JSON or iCalendar.

## Technology

| Layer | Tools |
| --- | --- |
| Frontend | React, Vite, Tailwind CSS, custom CSS and Lucide React |
| Backend | Python, FastAPI, Pydantic and Uvicorn |
| Discovery | TinyFish Python SDK |
| Storage | SQLite for provider responses and verification, browser storage for profiles and bookmarks |

### TinyFish integration & Autonomous Agent Architecture

The [server-side service](backend/services/tinyfish.py) uses the [official Python SDK](https://pypi.org/project/tinyfish/), governed by reusable instructions in [agent_instructions.py](backend/services/agent_instructions.py) (also exposed at `GET /api/agent/config`). Decision-making uses **adaptive rule-based orchestration** (no external LLM API key is configured). When a user submits a natural-language request (for example, *"Online AI hackathons for 2nd year students"*), `SearchJob` runs an explicit 10-stage research loop:

1. **Understanding request** — A rule-based intent parser (`sources.intent`) extracts event types, date ranges, location constraints, mode, and topic keywords.
2. **Planning searches** — Generates dynamic open-web queries and reformulations (`sources.searches`) rather than restricting discovery to a fixed list of sites.
3. **Searching the internet** — Calls **TinySearch** (`client.search.query`) across the open web while immediately previewing matching SQLite cache entries.
4. **Discovering websites** — Tracks unique discovered domains across search results.
5. **Inspecting pages** — Calls **TinyFetch** (`client.fetch.get_contents`) to extract markdown, links, and JSON-LD metadata, navigating event listing pages and pagination.
6. **Navigating dynamic websites** — Selects **TinyAgent** (`client.agent.run` with `AgentConfig(max_duration_seconds=25)` and wallet balance checks) when TinyFetch cannot extract dated evidence from dynamic/JS-heavy pages.
7. **Refining searches** — Automatically tries alternative queries and pagination when initial results are insufficient.
8. **Verifying registration** — Extracts structured evidence (dates, venue, mode, team size, fee, registration status) without fabricating unknowns.
9. **Ranking results** — Scores verified events against the student profile and persists new discoveries to SQLite.
10. **Completed** — Reports final live + cached counts, discovered domains, and elapsed time.

Set `$env:RADAR_AGENT_LIMIT="0"` before starting the server to disable TinyAgent fallback. The app never submits registration forms.

The default search window starts today in India and ends 60 days later. A preliminary deduplication step combines normalized titles and start dates while preserving source links. A failed source does not discard results from the others.

## Run locally

Tested on Windows with Python 3.14, Node.js 22.14 and npm 10. Use a TinyFish API key for live discovery. The following commands use PowerShell.

### 1. Install

```powershell
git clone https://github.com/sumitkumarsk010105-ux/VIT-EventRadar.git
Set-Location VIT-EventRadar
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Set-Location frontend
npm.cmd ci
Set-Location ..
```

Open the root `.env` in a local editor and replace the placeholder with your own key. Keep it out of the frontend, screenshots, terminal output and Git. The backend reads the root file when opening each SDK client. No MCP connection is required.

### 2. Start FastAPI

From the repository root, run one local worker.

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### 3. Start Vite

In a second terminal at the repository root, run

```powershell
Set-Location frontend
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open [VIT EventRadar](http://127.0.0.1:5173/). Vite proxies API calls to the backend. [API documentation](http://127.0.0.1:8000/docs) and the [health check](http://127.0.0.1:8000/api/health) are available locally.

## Demo walkthrough

1. A fresh clone contains no event cache. Select **Scan web** to start live discovery. Open source coverage to follow progress, partial results and errors.
2. Start with VIT Vellore, year 2, team of 2, AI/ML and Web Development. Open an event to see source links, eligibility evidence and score details.
3. Select **Verify now** to recheck public registration information. On wide screens, **Verify top** checks up to five visible events.
4. In **My profile**, try year 3, team of 4, Robotics and Cybersecurity with online preferred. **Re-rank results** compares the current candidates. **Search events** starts discovery for the changed profile and may reuse cached data.
5. Filter the list, bookmark an event, switch calendar months and export the filtered results. Use **All results** or **Excluded** to review closed, cancelled or ineligible events retained during discovery.

## Ranking

| Component | Maximum | Evidence |
| --- | ---: | --- |
| Interest match | 40 | Fraction of requested topics matched |
| Eligibility | 25 | 25 for eligible, 17 for likely eligible, 0 for unclear or ineligible |
| Urgency | 15 | Verified open registration with an upcoming deadline |
| Access | 10 | 6 for mode and 4 for location |
| Prize and participation effort | 10 | 5 for a published prize, 3 for free entry, 2 for online participation |

An unknown fact does not earn points. Mode is a preference during ranking and a requirement when selected as a filter.

## Tests and build

Run the following from the project root. These checks require no live TinyFish requests.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
Set-Location frontend
npm.cmd run build
```

Optional integration commands from the root are `python -m backend.check_tinyfish` for one search and `python -m backend.check_discovery` for a multi-source check. Use the virtual environment's Python. Live requests may consume provider allowances.

## Known limitations

- Natural-language understanding uses a deterministic rule-based parser rather than an external LLM API, so highly ambiguous phrasing may require simpler keywords.
- TinyAgent runs with a duration cap (`max_duration_seconds=25`) rather than `max_steps` because the TinyFish account does not have `max_steps` beta access.
- Registration controls are public signals. Login walls, missing information and conflicting deadlines can prevent confirmation. The app never registers a student.
- Eligibility depends on published evidence. Confirm requirements such as ID, age and in-person attendance with the organizer.
- Results depend on accessible pages. Similar event names and dates can collide during deduplication. Calendar exports use all-day dates.
- SQLite search and page caches default to six hours. Registration checks expire after at most one hour. Refresh bypasses local caches but upstream cache rules may still apply.
- This local MVP has no multi-user authentication. Keep it on loopback. Search IDs are in memory, and bookmarks belong to the current browser.

## Team No Coding

- [Sumit Kumar](https://github.com/sumitkumarsk010105-ux)
- [Abhinav Polisetty](https://github.com/abhinavpolisetty2025-svg)

See [project credits](CREDITS.md) for acknowledgements.
