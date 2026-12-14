"""Read untrusted page content as text and JSON data only."""
import hashlib
import html
import json
import re
from datetime import datetime
from urllib.parse import urlsplit

from tinyfish import FetchResult

from backend.models import Event, SearchRequest, today
from .dates import iso_day, schedule, parse_range
from .provider import valid_url
from .sources import Source

THEMES = {
    "AI/ML": r"\b(?:AI|ML|artificial intelligence|machine learning|genai|LLMs?|deep learning)\b",
    "Web Development": r"\b(?:web development|web dev|web apps?|frontend|backend|full.stack|react|node\.js)\b",
    "Cybersecurity": r"\b(?:cyber ?security|ctf|infosec)\b",
    "Robotics": r"\brobot(?:ics?|s)?\b", "Web3": r"\b(?:web3|blockchain)\b",
    "Data Science": r"\bdata science\b", "Cloud Computing": r"\b(?:cloud|aws|azure)\b",
    "Design": r"\b(?:design|ui/ux|ux/ui)\b", "Open Source": r"\bopen[ -]source\b",
}
TECH = r"\b(?:Python|JavaScript|TypeScript|Java|React|Node\.js|TensorFlow|CUDA|PyTorch|Gemini|Flutter|Kubernetes|Solidity|AWS|Azure|GCP|Rust|Docker|GitHub)\b"
BLOCKED = re.compile(r"verify you are human|captcha required|access denied|sign in to (?:view|access)|log ?in to view|just a moment\.\.\.|cookies are disabled", re.I)
DYNAMIC = re.compile(r"enable javascript|requires javascript|javascript is disabled|turn on javascript", re.I)


def structured_event(markup):
    events = []
    for script in re.findall(r"""<script\b[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>""",
                             markup or "", re.I | re.S):
        try:
            doc = json.loads(script)
        except (ValueError, RecursionError):
            continue
        nodes = doc if isinstance(doc, list) else [doc]
        if isinstance(doc, dict) and isinstance(doc.get("@graph"), list):
            nodes = doc["@graph"]
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") in ("Event", "EducationEvent", "Hackathon"):
                events.append(node)
    return events[0] if len(events) == 1 else {}


def clean(s):
    return " ".join(html.unescape(s).replace("**", "").strip("#* \t").split())


def identity(name, start):
    name = re.split(r":\s+\d+[- ]Hour\b",name,flags=re.I)[0]
    normalized = re.sub(r"[\W_]+", "", name.casefold())
    return hashlib.sha256(f"{normalized}:{start}".encode()).hexdigest()[:24]


def classify(name, url, body):
    for text in (name, urlsplit(url).path, body[:1400]):
        for kind, pattern in (("hackathon", r"hackathon|buildathon|hackfest|hackfiesta"),
                              ("conference", r"conference|devfest|summit"),
                              ("workshop", r"workshop|hands.on|bootcamp"),
                              ("competition", r"competition|contest|challenge|quiz|coding battle|ideathon|datathon|codefest|codeathon|programming olympiad")):
            if m := re.search(pattern, text, re.I):
                return kind, m.group()
    if m := re.search(r"meetup|seminar|technical|training program|developer|hack day|webinar|symposium", name + " " + body[:500], re.I):
        return "technical event", m.group()
    return None, None


def extract(source: Source, page: FetchResult, stamp: datetime, cached: bool, meta=None, agent=False):
    raw = page.text or ""
    if not raw.strip() or BLOCKED.search(raw[:800]):
        return None
    url = page.final_url or page.url
    if not all(valid_url(u, source.domains) for u in (page.url, url)):
        return None
    lines = [clean(s) for s in raw.splitlines() if s.strip("#* \t")]
    if not lines:
        return None
    body = "\n".join(lines)
    data, proof = schedule(lines)
    if page.title and not re.search("registration|deadline|submission",page.title,re.I):
        start, end = parse_range(page.title)
        if start and end and data.get("start_date",start)==start and not data.get("end_date"):
            data.update(start_date=start,end_date=end)
            proof.update(start_date=page.title[:500],end_date=page.title[:500])
    meta = meta or {}
    if meta and iso_day(meta.get("startDate")):
        for field, key in (("start_date", "startDate"), ("end_date", "endDate")):
            data.pop(field, None)
            proof.pop(field, None)
            if day := iso_day(meta.get(key)):
                data[field] = day
                proof[field] = f"{key}={meta[key]}"
    if not data.get("start_date"):
        return None
    heading = re.search(r"^# (.+)$", raw, re.M)
    name = clean(heading[1] if heading else page.title or "")
    if source.name in {"VIT", "IIT Madras"} and page.title:
        name = clean(page.title).removesuffix(" - Vellore Institute of Technology")
    if isinstance(meta.get("name"), str):
        name = clean(meta["name"])
    if not 3 <= len(name) <= 240 or name.lower() in {"events", "home", "news", "news & events"}:
        return None
    name = re.split(r"\s+-\s+CompeteHub\b", name, flags=re.I)[0]
    proof["name"] = name

    def put(field, value, evidence=None):
        if value is not None and value != "":
            data[field] = value
            proof[field] = str(evidence or value)[:500]

    kind, sample = classify(name, url, body)
    put("event_type", kind, sample)
    if not kind:
        return None

    organizer = meta.get("organizer")
    if isinstance(organizer, list):
        organizer = ", ".join(dict.fromkeys(o["name"] for o in organizer if isinstance(o, dict) and isinstance(o.get("name"), str)))
    if isinstance(organizer, dict):
        organizer = organizer.get("name")
    if isinstance(organizer, str) and organizer:
        put("organizer", organizer[:400])
    elif m := re.search(r"^(?:organi[sz]er\s*:|host institution\n)\s*(.{2,180})$", body, re.M | re.I):
        put("organizer", m[1], m[0])
    elif source.name == "GDG":
        if m := re.search(r"^GDG .{2,120}$", body, re.M):
            put("organizer", m[0])
    elif m := re.search(r"\b(?:organi[sz]ed|hosted) by ([^.,\n]{3,140})(?=[.,\n])", body, re.I):
        put("organizer", m[1], m[0])
    elif source.name == "Unstop" and heading:
        sub = raw[heading.end():].strip().splitlines()
        if sub and sub[0].startswith("## ") and re.search("college|university|institute", sub[0], re.I):
            put("organizer", clean(sub[0]))

    desc = meta.get("description") or page.description
    if not isinstance(desc, str) or len(desc) < 40 or "unstop - competitions" in desc.lower():
        desc = next((l for l in lines if len(l) > 90 and not l.startswith(("http", "Location"))
                     and re.search(r"hackathon|workshop|conference|developer|training|meetup|buildathon", l, re.I)), None)
    if desc:
        data["description"] = clean(desc)[:800]

    location = meta.get("location")
    if isinstance(location, dict):
        if isinstance(location.get("name"), str):
            put("venue", location["name"][:220])
        address = location.get("address")
        if isinstance(address, dict) and isinstance(address.get("addressLocality"), str):
            put("region", address["addressLocality"][:120])
        if isinstance(address, dict):
            for key in ("addressRegion", "addressCountry"):
                value = address.get(key)
                if isinstance(value, dict):
                    value = value.get("name")
                if isinstance(value, str) and value.strip():
                    proof[key] = value.strip()[:120]
        if location.get("@type") == "VirtualLocation":
            put("mode", "online", "VirtualLocation")
    if m := re.search(r"^(?:event mode|mode|format|conference mode)?[ :\-]*(Online|Offline|Hybrid|Virtual|Physical|In.person)(?:[ .]|$)", body, re.M | re.I):
        value = m[1].lower()
        if not re.match(r"(?i)(?:offline|online) (?:round|grand|final|selection|submission|phase)", body[m.start():]):
            put("mode", {"virtual":"online", "physical":"offline", "in-person":"offline",
                         "in person":"offline"}.get(value, value), m[0])
    if m := re.search(r"\b(hybrid|offline|online) (?:hackathon|workshop|conference)\b", body, re.I):
        put("mode", m[1].lower(), m[0])
    if re.search(r"\bvirtual\b.{0,35}\bhackathon\b",body,re.I) and not data.get("mode"):
        put("mode","online",re.search(r"\bvirtual\b.{0,35}\bhackathon\b",body,re.I)[0])
    if "Virtual Asynchronous" in body and "In-Person" in body:
        put("mode", "hybrid", "Virtual Asynchronous / In-Person")
    if re.search(r"online (?:round|preliminary)", body, re.I) and re.search(r"offline (?:round|grand finale)", body, re.I):
        put("mode", "hybrid", "Online preliminary or round / offline round or finale")
    if m := re.search(r"^[^\w\n]{0,3}(?:Final Review Venue|Venue|Location)[: ]*\s*(.{3,215})$", body, re.M | re.I):
        put("venue", m[1], m[0])
    if source.name == "Devfolio" and (m := re.search(r"Happening\n([^\n]+)", body)):
        if m[1].lower() != "online":
            put("region", m[1], m[0])
    if source.name == "GDG" and len(lines) > 2 and re.search(r",.*\d{5,6}$", lines[2]):
        put("venue", lines[2])
        put("region", lines[2].split(",")[-2].strip(), lines[2])
    if m := re.search(r"venue\s*:\s*TBD", body, re.I):
        data.pop("venue", None)
        proof["venue_uncertain"] = m[0]
    if m := re.search(r"\b(?:USA|United States)\b", body + "\n" + url.replace("-", " "), re.I):
        proof["country_reference"] = m[0]

    if m := re.search(r"^Team Size\s*:?\s*(\d{1,3})\s*(?:[-–—]|to)\s*(\d{1,3})", body, re.M | re.I):
        put("min_team_size", int(m[1]), m[0])
        put("max_team_size", int(m[2]), m[0])
    elif m := re.search(r"^Team Size\s*:?\s*(?:Individual|Solo)\b", body, re.M | re.I):
        for key in ("min_team_size", "max_team_size"):
            put(key, 1, m[0])
    if m := re.search(r"^(?:Eligibility|Target Audience|Who can participate\??)[ :]*\n?(.{1,380})", body, re.M | re.I):
        value = m[1]
        if source.name == "Unstop" and len(value) < 45:
            value = re.split(r"\n(?:Refer & Win|Stages|Details|All that|Dates|Rewards)", body[m.start(1):], maxsplit=1)[0][:380]
        put("eligibility", value.strip())
    elif m := re.search(r"^(?:Students from any|Open to all|Participants must be).{5,360}", body, re.M | re.I):
        put("eligibility", m[0])
    if m := re.search(r"Registration (?:Fee|costs\?)\s*[:|]?\s*((?:₹|Rs\.?|INR)\s*[\d,]+|[\d,]+ INR|Free|Nada\.)", body, re.I):
        put("registration_fee", m[1], m[0])
    elif m := re.search(r"((?:₹|Rs\.?|INR)\s*[\d,]+) Registration Fee", body, re.I):
        put("registration_fee", m[1], m[0])
    elif re.search(r"^Free\nRegister\b", body):
        put("registration_fee", "Free", "Free / Register")
    if data.get("registration_fee") and body.startswith("Free\nRegister") and data["registration_fee"] != "Free":
        proof["conflicting_fees"] = "Free / Register versus " + proof.pop("registration_fee")
        del data["registration_fee"]
    if m := re.search(r"(?:prize pool|prizes worth)[: \-]*((?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d+)?(?:\s*(?:lakhs?|crores?|K)\b)?)", body, re.I):
        put("prize_pool", m[1], m[0])
    for status, regex in [
        ("closed", r"(?:registrations?|applications?) (?:are )?closed|sold out|event ended"),
        ("not started", r"applications open in|registration opens in"),
        ("waitlist", r"join (?:the )?waitlist"),
        ("open", r"applications close in|registration (?:is )?open\b|^Register$|^Get tickets$|please register below"),
    ]:
        if m := re.search(regex, body, re.I | re.M):
            put("registration_status", status, m[0])
            break
    for link in page.links:
        if (valid_url(link, source.domains) and not urlsplit(link).query and
                re.search(r"/(?:register|apply|registration)/?$", link, re.I)):
            put("registration_url", link)
            break
    for theme, pattern in THEMES.items():
        if m := re.search(pattern, body, re.I):
            data.setdefault("themes", []).append(theme)
            proof["theme:" + theme] = m[0]
    technologies = list(dict.fromkeys(re.findall(TECH, body, re.I)))
    if technologies:
        put("technologies", technologies, ", ".join(technologies))

    return Event(id=identity(name, data["start_date"]), name=name, source=source.name,
                 event_url=url, source_urls=list(dict.fromkeys([page.url, url])),
                 retrieved_at=stamp, cached=cached, evidence=proof,
                 verification_status="agent evidence" if agent else "page evidence", **data)


def exclusion(event: Event, request: SearchRequest, body=""):
    if ((event.end_date or event.start_date) < max(today(),request.start_date)
            or event.start_date > request.end_date):
        return "outside_window"
    if event.registration_status in {"closed", "cancelled"} or (event.registration_deadline and event.registration_deadline < today()):
        return "registration_closed"
    if request.team_size and ((event.min_team_size and request.team_size < event.min_team_size)
                              or (event.max_team_size and request.team_size > event.max_team_size)):
        return "team_size"
    if request.event_types and event.event_type not in request.event_types:
        return "event_type"
    if (not request.query and not request.event_url and not request.preferred_location and "country_reference" in event.evidence
            and event.mode not in ("online", "hybrid") and (event.region or event.venue)):
        return "international_venue_without_remote_option"
    if request.interests or request.custom_interests:
        matched = set(event.themes).intersection(request.interests)
        for term in request.custom_interests:
            if m := re.search(re.escape(term), body, re.I):
                event.evidence["custom:" + term] = m[0]
                matched.add(term)
        if not matched:
            return "no_requested_topic_evidence"
    if request.mode != "all" and event.mode != request.mode:
        return "mode"
    if request.fee_preference != "any":
        if not event.registration_fee:
            return "fee_unknown"
        free = event.registration_fee.lower() in {"free", "nada.", "0 inr", "₹0"}
        if free != (request.fee_preference == "free"):
            return "fee"
    return None


def deduplicate(events):
    merged = {}
    for event in sorted(events, key=lambda e: (e.retrieved_at, not e.cached), reverse=True):
        if event.id not in merged:
            merged[event.id] = event.model_copy(deep=True)
        else:
            prior = merged[event.id]
            prior.source_urls = list(dict.fromkeys(prior.source_urls + event.source_urls))
    return sorted(merged.values(), key=lambda e:(e.start_date,e.name))
