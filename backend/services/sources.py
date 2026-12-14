from dataclasses import dataclass
from urllib.parse import urlsplit

from .provider import valid_url

from backend.models import SearchRequest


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
            if (host.startswith("blogs.") or "/press-releases" in path or "/course_pages/" in path
                    or path in {"/ds", "/schoolconnect", "/open-calls"}):
                continue
            if any(x in path for x in ("login", "sign-in", "signup", "/blog/", "/discover/",
                                       "/map", ".pdf", "/registration.", "/privacy", "/terms")):
                continue
            if self.name == "Devfolio":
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
                if not path or path in {"/events", "/conference", "/workshops"}:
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
        }[self.name]
        return f'{topic} {request.preferred_location or "India"} "{midpoint:%B %Y}"'

    def searches(self, request):
        yield self, self.query(request)
        yield self, self.focused_query(request)
        if self.name == "VIT":
            clubs = Source("VIT", ("acmvit.in", "ieeevit.org", "gdg.community.dev"), self.topic)
            yield clubs, f'{request.institution} student chapter club workshop hackathon {request.start_date:%Y} {request.end_date:%Y}'


SOURCES = (
    Source("Devfolio", ("devfolio.co",), "student hackathons apply"),
    Source("Unstop", ("unstop.com",), "college hackathons coding competitions"),
    Source("Luma", ("luma.com", "lu.ma"), "tech workshops hackathons Bangalore"),
    Source("VIT", ("vit.ac.in", "vitvellore.ac.in"), "VIT Vellore workshops conferences"),
    Source("GDG", ("gdg.community.dev",), "developer events workshops DevFest"),
    Source("IIT Madras", ("iitm.ac.in",), "IIT Madras workshops conferences"),
)
