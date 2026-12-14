from dataclasses import dataclass
from urllib.parse import urlsplit
import re
import calendar
from datetime import date

from .provider import valid_url

from backend.models import SearchRequest


def intent(request):
    """Keep names and topics intact while separating calendar and conversational words."""
    text = (request.query or "").casefold()
    first, last = request.start_date, request.end_date
    if "next month" in text or "this month" in text:
        month = first.month + int("next month" in text)
        start = date(first.year + (month>12), (month-1)%12+1, 1)
        first, last = max(first,start), start.replace(day=calendar.monthrange(start.year,start.month)[1])
    for m in range(1,13):
        pattern = rf"\b(?:{calendar.month_name[m]}|{calendar.month_abbr[m]})\b(?:\s+(20\d\d))?"
        match = re.search(pattern,text,re.I)
        if match:
            year = int(match[1] or first.year + int(m<first.month))
            start = date(year,m,1)
            first, last = max(first,start), start.replace(day=calendar.monthrange(year,m)[1])
            text = re.sub(pattern," ",text,flags=re.I)
            break
    text = re.sub(r"\b(?:can you|i am|i'm|would like|looking for|next month|this month|i can|tell me about|are there|which are|please|search|find|show|me|some|any|list|give|upcoming|happening|taking place|join|attend|participate|register|events?|the|in|near|at|for|on|this|next|to|a|an|i|want|that|are|available|with|and|of|from|about|across|held|scheduled|us)\b"," ",text)
    text = re.sub(r"\b(hackathon|workshop|buildathon|conference|competition|meetup)s\b",r"\1",text)
    text = re.sub(r"\b(?:virtual|remote)\b","online",text)
    return " ".join(re.findall(r"[\w+#.-]+",text)).strip(". "), first, last


def listing(url, title=""):
    """Recognise directories by path or by a list heading, including dated indexes."""
    path = urlsplit(url).path.lower().rstrip("/")
    return bool(re.search(
        r"/(?:hackathons|events|allhacks|workshops|competitions|challenges|conferences|meetups|calendar|discover|all-events|upcoming-events)(?:/page/\d+|/\d{4}|/[a-z]+-\d{4})?$",
        path) or re.search(r"\b(?:upcoming|all|browse|best|top \d+)\s+(?:\w+\s+){0,2}(?:hackathons|events|workshops|competitions|conferences)\b|^hackathons in\b",
                           title or "",re.I))


@dataclass(frozen=True)
class Source:
    name: str
    domains: tuple[str, ...]
    topic: str

    def candidates(self, results):
        seen = set()
        for result in results:
            url = result.url
            if not valid_url(url, self.domains):
                continue
            parsed = urlsplit(url)
            host = parsed.hostname
            path = parsed.path.lower().rstrip("/")
            if host.removeprefix("www.") in ("scribd.com","hackathonradar.com"):
                continue
            if (host.startswith("blogs.") or "/press-releases" in path or "/course_pages/" in path
                    or path in {"/ds", "/schoolconnect", "/open-calls"}):
                continue
            if any(x in path for x in ("login", "sign-in", "signup", "/blog/",
                                       "/map", ".pdf", "/registration.", "/privacy", "/terms")):
                continue
            if not self.domains and host.split(".")[-2] in {
                    "youtube", "facebook", "instagram", "linkedin", "reddit", "pinterest", "x", "twitter"}:
                continue
            if listing(url, result.title):
                key = host + path
            elif self.name == "Devfolio":
                if host in {"devfolio.co", "www.devfolio.co", "api.devfolio.co"}:
                    continue
                key = host
            elif self.name == "GDG":
                if not path.startswith("/events/details/"):
                    continue
                key = path
            elif self.name == "Unstop":
                if host not in {"unstop.com", "www.unstop.com"} or not path.startswith((
                        "/hackathons/", "/competitions/", "/workshops-webinars/", "/quizzes/",
                        "/conferences/", "/college-fests/")):
                    continue
                key = path.removesuffix("/amp")
            else:
                if (not path and not (host.endswith(".devpost.com") or not self.domains)) or path in {
                    "/events", "/conference", "/workshops", "/hackathons", "/challenges", "/hackathon"}:
                    continue
                if self.name == "Devpost" and not host.endswith(".devpost.com"):
                    continue
                if self.name == "Eventbrite" and "/e/" not in path:
                    continue
                if self.name == "Luma" and host not in self.domains:
                    continue
                key = path if self.name == "Luma" else host + path
            if key not in seen:
                seen.add(key)
                yield url

    def query(self, request: SearchRequest) -> str:
        months = list(dict.fromkeys(d.strftime("%B %Y") for d in
                                    (request.start_date, request.end_date - (request.end_date - request.start_date) // 2,
                                     request.end_date)))
        interests = " ".join(request.interests + request.custom_interests) or "technology"
        mode = "" if request.mode == "all" else request.mode
        location = request.preferred_location or "India"
        types = " ".join(request.event_types) or self.topic
        return " ".join(f"{types} {location} {interests} {mode} {' '.join(months)}".split())[:450]

    def focused_query(self, request: SearchRequest) -> str:
        midpoint = request.start_date + (request.end_date - request.start_date) // 2
        topic = {
            "VIT": "Vellore club technical workshop events",
            "GDG": "GDG on campus developers meetup AI",
            "IIT Madras": "IIT Madras computer science AI training workshop",
            "Luma": "AI builders developers meetup Bengaluru",
            "Devfolio": "hackathon runs from",
            "Unstop": "student programming hackathon",
        }.get(self.name, self.topic)
        return f'{topic} {request.preferred_location or "India"} "{midpoint:%B %Y}"'

    def searches(self, request):
        first, last = request.start_date, request.end_date
        middle = first + (last-first)//2
        place = request.preferred_location or "India"
        terms = " ".join(request.event_types) or self.topic
        if request.query:
            from .discovery import classify_request
            kind = classify_request(request)
            keywords, start, end = intent(request)
            keywords = keywords or request.query
            if kind == "exact_event":
                clean = request.query.strip()
                yield self, clean, 0
                yield self, f'{clean} hackathon event', 0
                yield self, clean, 1
                return
            stamp = " ".join(dict.fromkeys([start.strftime("%B %Y"),end.strftime("%B %Y")]))
            primary = f'{keywords} {stamp} official registration'
            yield self, primary, 0
            alternate = re.sub(r"\bhackathon\b", "hackathon buildathon", keywords)
            alternate = re.sub(r"\bworkshop\b", "hands-on workshop training", alternate)
            yield self, f'{alternate} "{start + (end-start)//2:%B %Y}" apply participants', 0
            yield self, keywords, 1
            return
        if self.name == "Open web":
            yield self, f'{terms} VIT Vellore Chennai Tamil Nadu {first:%B %Y} {middle:%B %Y}', 0
            yield self, f'AI competition buildathon Bengaluru online {place} {middle:%B %Y} registration', 0
            yield self, f'ideathon coding competition online {place} students {last:%B %Y}', 0
            return
        query = self.query(request) if self.name in ORIGINAL else f'{terms} {place} {middle:%B %Y}'
        if request.broaden:
            query = f'{self.topic} {place} online {last:%B %Y}'
        yield self, query, 0
        yield self, self.focused_query(request) if self.name in ORIGINAL else f'{self.topic} register {last:%B %Y}', 0
        if self.name in {"Devfolio","Unstop","GDG","Luma"}:
            yield self, self.focused_query(request) if self.name == "Devfolio" else query, 1
        if self.name == "VIT":
            clubs = Source("VIT", ("acmvit.in", "ieeevit.org", "gdg.community.dev"), self.topic)
            yield clubs, f'{request.institution} student chapter club workshop hackathon {request.start_date:%Y} {request.end_date:%Y}', 0


ORIGINAL = {"Devfolio","Unstop","Luma","VIT","GDG","IIT Madras"}
SOURCES = (
    Source("Devfolio", ("devfolio.co",), "student hackathons apply"),
    Source("Unstop", ("unstop.com",), "college hackathons coding competitions"),
    Source("Luma", ("luma.com", "lu.ma"), "tech workshops hackathons Bangalore"),
    Source("VIT", ("vit.ac.in", "vitvellore.ac.in"), "VIT Vellore workshops conferences"),
    Source("GDG", ("gdg.community.dev",), "developer events workshops DevFest"),
    Source("IIT Madras", ("iitm.ac.in",), "IIT Madras workshops conferences"),
    Source("Devpost", ("devpost.com",), "online hackathon projects open students"),
    Source("HackerEarth", ("hackerearth.com",), "hackathon coding challenges"),
    Source("MLH", ("mlh.io",), "Major League Hacking hackathon digital"),
    Source("Eventbrite", ("eventbrite.com","eventbrite.in"), "hackathon AI tech workshop Bengaluru"),
    Source("Colleges", ("iitb.ac.in","iitk.ac.in","iitd.ac.in","iith.ac.in","nitt.edu","nitk.ac.in",
                        "nitw.ac.in","srmuniv.ac.in","srmist.edu.in","annauniv.edu","amrita.edu"),
           "IIT NIT student hackathon technical competition"),
    Source("Open web", (), "student hackathons buildathons"),
)


def for_request(request):
    if request.event_url:
        return (source_for(request.event_url, "Direct link"),)
    if request.query:
        return (Source("Name search", (), "event"),)
    return SOURCES


def source_for(url, fallback):
    for s in SOURCES:
        if s.domains and valid_url(url, s.domains):
            return s
    return Source(fallback, (), "event")
