from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator

IST = timezone(timedelta(hours=5, minutes=30), "IST")
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=90,
                                       pattern=r"^[^\x00-\x1f\x7f]+$")]
Interest = Literal["AI/ML", "Web Development", "Cybersecurity", "Robotics", "Web3",
                   "Data Science", "Cloud Computing", "Design", "Open Source"]
Kind = Literal["hackathon", "workshop", "competition", "conference", "technical event"]
Mode = Literal["online", "offline", "hybrid"]


def today() -> date:
    return datetime.now(IST).date()


def original_url(value: str) -> str:
    parsed = HttpUrl(value)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        raise ValueError("A public HTTPS URL is required.")
    return value  # Retain the provider's exact spelling, including trailing slashes.


SourceURL = Annotated[str, AfterValidator(original_url)]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400,
                                              pattern=r"^[^\x00-\x1f\x7f]+$")] | None = None
    event_url: SourceURL | None = None
    broaden: bool = False
    institution: Text = "VIT Vellore"
    year: int | None = Field(None, strict=True, ge=1, le=6)
    team_size: int | None = Field(None, strict=True, ge=1, le=100)
    interests: list[Interest] = Field(default_factory=list, max_length=9)
    custom_interests: list[Text] = Field(default_factory=list, max_length=5)
    event_types: list[Kind] = Field(default_factory=list, max_length=5)
    mode: Mode | Literal["all"] = "all"
    preferred_location: Text | None = None
    start_date: date = Field(default_factory=today, le=date.max - timedelta(days=60))
    end_date: date = Field(default_factory=lambda data: data["start_date"] + timedelta(days=60))
    fee_preference: Literal["free", "paid", "any"] = "any"
    force_refresh: bool = Field(False, strict=True)

    @model_validator(mode="after")
    def valid_window(self) -> Self:
        if self.event_url:
            from .services.provider import valid_url
            if not valid_url(self.event_url, ()) or self.query:
                raise ValueError("Use either an event name or one public HTTPS event URL.")
        if self.start_date < today() or self.end_date < self.start_date:
            raise ValueError("Use an upcoming date range in IST, with end on or after start.")
        if (self.end_date - self.start_date).days > 366:
            raise ValueError("Search at most one year at a time.")
        return self


class Event(BaseModel):
    id: str
    name: str = Field(min_length=3, max_length=240)
    organizer: str | None = None
    event_type: Kind | None = None
    description: str | None = None
    start_date: date
    end_date: date | None = None
    registration_deadline: date | None = None
    mode: Mode | None = None
    venue: str | None = None
    region: str | None = None
    eligibility: str | None = None
    min_team_size: int | None = Field(None, ge=1)
    max_team_size: int | None = Field(None, ge=1)
    registration_fee: str | None = None
    prize_pool: str | None = None
    themes: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    event_url: SourceURL
    registration_url: SourceURL | None = None
    source: str
    source_urls: list[SourceURL] = Field(min_length=1)
    retrieved_at: AwareDatetime
    registration_status: Literal["open", "closed", "not started", "waitlist", "cancelled", "unverified"] | None = None
    verification_status: Literal["page evidence", "agent evidence"]
    evidence: dict[str, str]
    cached: bool

    @model_validator(mode="after")
    def validate_details(self) -> Self:
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("Invalid event date range")
        if self.min_team_size and self.max_team_size and self.min_team_size > self.max_team_size:
            raise ValueError("Invalid team size range")
        if self.event_url not in self.source_urls or not {"name", "start_date"} <= self.evidence.keys():
            raise ValueError("Missing page evidence")
        return self


Eligibility = Literal["Eligible", "Likely Eligible", "Not Eligible", "Unclear"]
Registration = Literal["open", "closed", "cancelled", "unverified"]


class Verification(BaseModel):
    status: Registration
    reason: str
    checked_at: AwareDatetime | None = None
    origin: Literal["live", "cache", "date", "discovery", "unchecked"] = "unchecked"
    pages: dict[str, str] = Field(default_factory=dict)
    days_remaining: int | None = None


class RankedEvent(Event):
    ongoing: bool = False
    eligibility_status: Eligibility
    eligibility_reason: str
    eligibility_evidence: list[str]
    registration: Verification
    score: int = Field(ge=0, le=100)
    points: dict[str, int]
    explanation: dict[str, str]
    recommended: bool


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: Literal["recommended", "excluded", "all"] = "recommended"
    event_type: Kind | None = None
    interests: list[str] = Field(default_factory=list)
    eligibility: Eligibility | None = None
    registration: Registration | None = None
    mode: Mode | None = None
    location: Text | None = None
    fee: Literal["free", "paid"] | None = None
    start_date: date | None = None
    end_date: date | None = None


class VerifyRequest(BaseModel):
    event_ids: list[str] = Field(min_length=1, max_length=8)
    force_refresh: bool = False
