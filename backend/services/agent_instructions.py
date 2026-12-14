"""Reusable agent instruction configuration for VIT EventRadar.

All tool names and parameters are validated against the installed `tinyfish`
Python SDK (`AsyncTinyFish`) and account permissions.
"""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    sdk_method: str
    parameters: tuple[str, ...]
    purpose: str
    when_to_use: str


@dataclass(frozen=True)
class AgentInstructions:
    identity: str
    mission: str
    decision_mode: str
    workflow_stages: tuple[str, ...]
    tools: tuple[ToolSpec, ...]
    tool_selection_rules: tuple[str, ...]
    verification_rules: tuple[str, ...]
    error_recovery_rules: tuple[str, ...]
    caching_rules: tuple[str, ...]
    limits: dict[str, int | float | str]

    def to_dict(self) -> dict:
        return asdict(self)


AGENT_INSTRUCTIONS = AgentInstructions(
    identity="VIT EventRadar Autonomous Event Research Agent (Team No Coding)",
    mission=(
        "Independently discover, inspect, verify, and rank upcoming hackathons, "
        "workshops, competitions, and technical events across the open internet "
        "from a single natural-language student request."
    ),
    decision_mode="adaptive-rule-based (no external LLM API key configured)",
    workflow_stages=(
        "Understanding request",
        "Planning searches",
        "Searching the internet",
        "Discovering websites",
        "Inspecting pages",
        "Navigating dynamic websites",
        "Refining searches",
        "Verifying registration",
        "Ranking results",
        "Completed",
    ),
    tools=(
        ToolSpec(
            name="SQLite Cache",
            sdk_method="Cache.get / Cache.put / Cache.recent_events",
            parameters=("kind", "key", "value", "oldest"),
            purpose="Immediate local preview of previously verified events and bounded response caching.",
            when_to_use="At job start for instant local matches, before external API calls, and to persist newly verified discoveries.",
        ),
        ToolSpec(
            name="TinySearch",
            sdk_method="AsyncTinyFish.search.query",
            parameters=("query", "location='IN'", "language='en'", "include_domains", "page"),
            purpose="Discover relevant event pages and directories across the open internet.",
            when_to_use="When planning initial queries or refining searches after insufficient or empty results.",
        ),
        ToolSpec(
            name="TinyFetch",
            sdk_method="AsyncTinyFish.fetch.get_contents",
            parameters=("urls (1-10)", "format='markdown'|'html'", "links=True", "include_html_head=True", "ttl=0", "per_url_timeout_ms=15000|18000"),
            purpose="Fast extraction of page markdown, outbound links, and JSON-LD schema.org metadata.",
            when_to_use="First choice for inspecting discovered URLs, listing directories, pagination, and registration pages.",
        ),
        ToolSpec(
            name="TinyAgent",
            sdk_method="AsyncTinyFish.agent.run",
            parameters=("url", "goal", "output_schema", "agent_config=AgentConfig(max_duration_seconds=25)"),
            purpose="Autonomous browser navigation for JavaScript-rendered SPAs, dynamic listings, and hidden registration details.",
            when_to_use="Only when TinyFetch cannot extract dated event evidence on a dynamic/JS-heavy page and wallet/step budgets allow.",
        ),
    ),
    tool_selection_rules=(
        "1. Preview SQLite cache immediately so the student sees known matches without waiting.",
        "2. Generate dynamic open-web queries from parsed intent (event type, dates, location, mode, topics).",
        "3. Prefer TinySearch + TinyFetch first for speed and cost efficiency.",
        "4. Follow relevant listing and pagination links (depth < 2) before falling back to TinyAgent.",
        "5. Invoke TinyAgent only when TinyFetch yields no dated event on a dynamic/JS-heavy or unextracted page, within RADAR_AGENT_LIMIT and wallet balance.",
        "6. If a search yields zero valid results, automatically refine keywords or try paginated results until results are found or budget is reached.",
    ),
    verification_rules=(
        "Never fabricate missing dates, fees, prizes, venues, or registration status.",
        "Require published start_date and event_url in source_urls with supporting page evidence.",
        "Exclude completed events (end_date or start_date < today in IST) from upcoming recommendations.",
        "Mark inaccessible, login-gated, or ambiguous registration pages as 'unverified'.",
    ),
    error_recovery_rules=(
        "Empty search results -> reformulate query with broader keywords or alternative event synonyms.",
        "Failed extraction -> inspect secondary links (/register, /overview) or invoke TinyAgent on dynamic pages.",
        "Transient API/timeout error (502/503/504) -> bounded retry once after 1s; preserve other sources.",
        "Auth/permission/rate error (401/402/403/429) -> halt billing calls safely and report reason.",
        "Duplicate events -> merge by normalized name + start_date while retaining all source_urls.",
    ),
    caching_rules=(
        "Search and page caches default to 6 hours; registration verification caches expire after at most 1 hour.",
        "Live natural-language queries preview local cache immediately while forcing fresh web discovery.",
    ),
    limits={
        "source_timeout_seconds": 135,
        "tinyfish_client_timeout_seconds": 30,
        "agent_max_duration_seconds": 25,
        "default_agent_limit_per_query": 1,
        "max_agent_limit_per_query": 2,
        "search_rate_limit_per_minute": 28,
        "fetch_url_rate_limit_per_minute": 140,
    },
)
