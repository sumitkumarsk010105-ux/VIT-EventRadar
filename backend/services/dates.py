"""Recognise explicit calendar dates. Never infer a year from the search window."""
import calendar
import re
from datetime import date, datetime

from backend.models import IST

MONTHS = {m[:3].lower(): i for i, m in enumerate(calendar.month_name) if i}
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
SEP = r"\s*(?:[-–—&]|to|and)\s*"
YEAR = r"[\s,.'’\-]+(20\d\d)\b"
DMY = re.compile(rf"\b{DAY}(?:{SEP}{DAY})?[\s\-]+({MONTH})\.?{YEAR}", re.I)
MDY = re.compile(rf"\b({MONTH})\.?\s+{DAY}(?:{SEP}{DAY})?{YEAR}", re.I)
CROSS = re.compile(rf"\b({MONTH})\s+{DAY}{SEP}({MONTH})\s+{DAY}{YEAR}", re.I)
CROSS_DMY = re.compile(rf"\b{DAY}\s+({MONTH}){SEP}{DAY}\s+({MONTH}){YEAR}", re.I)


def iso_day(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        return (dt.astimezone(IST) if dt.tzinfo else dt).date()
    except ValueError:
        return None


def parse_range(line):
    year = re.sub(r"([A-Za-z])['’](\d\d)\b", r"\g<1> 20\2", line)
    try:
        if match := re.search(r"\b(20\d\d-\d\d-\d\d)\b(?:"+SEP+r"(20\d\d-\d\d-\d\d))?", year):
            return date.fromisoformat(match[1]), date.fromisoformat(match[2]) if match[2] else None
        pair = re.split(r"(?<=\d)\s*(?:to|[–—])\s*(?=[A-Za-z0-9])|(?<=\d)\s+-\s+(?=[A-Za-z0-9])", year, maxsplit=1)
        if len(pair) == 2 and all(re.search(r"\b20\d\d\b", part) for part in pair):
            a, b = [parse_range(part)[0] for part in pair]
            if a and b and b >= a:
                return a, b
        if match := CROSS.search(year):
            month, start, last, end, y = match.groups()
        elif match := CROSS_DMY.search(year):
            start, month, end, last, y = match.groups()
        elif match := DMY.search(year):
            start, end, month, y = match.groups()
            last = month
        elif match := MDY.search(year):
            month, start, end, y = match.groups()
            last = month
        else:
            return None, None
        start_year = int(y) - int(month.lower().startswith("dec") and last.lower().startswith("jan"))
        first = date(start_year, MONTHS[month[:3].lower()], int(start))
        second = date(int(y), MONTHS[last[:3].lower()], int(end)) if end else None
        if second and second < first:
            return None, None
        return first, second
    except (ValueError, KeyError):
        return None, None


def schedule(lines):
    """Use schedule labels in preference to dates in descriptive prose."""
    choices = []
    finish = None
    deadlines = {}
    def expand_year(text):
        return re.sub(rf"\b({MONTH})\s+(\d\d)(?=, \d{{1,2}}:)", r"\1 20\2", text, flags=re.I)

    for i, text in enumerate(lines):
        prev = lines[i-1] if i else ""
        after = lines[i+1] if i + 1 < len(lines) else ""
        start, end = parse_range(expand_year(text))
        if not start:
            continue
        context = text
        if re.fullmatch(r"(?:when|runs from|starts? on|ends? on|(?:event |conference |start |end |hackathon )?dates?|(?:registration|application|submission) deadline|register by):?", prev, re.I):
            context = prev + " " + text
        if re.fullmatch("Registration Deadline", after, re.I):
            context += " " + after
        if re.search(r"registration deadline|last date to register|registrations? close|register by|application deadline", context, re.I):
            deadlines[start] = context
            continue
        if re.search(r"^(?:ends? on|end date)", context, re.I):
            finish = start, context
            continue
        if re.search(r"deadline|submission|shortlist|announc|evaluation|updated on|round 1|registration|apply by|published|copyright", context, re.I):
            continue
        if re.search(r"^(?:runs from|starts?\s+(?:on\b|(?=[a-z]{3}\s+\d))|hackathon kick-?off|start date|when\b|event dates?|conference dates?|hackathon dates?)", context, re.I):
            rank = 0
        elif re.search(r"(?:scheduled (?:for|on)|held (?:on|from)|takes? place|hackathon dates?|grand finale (?:dates?|on)|hours of .+ from \d)", context, re.I):
            rank = 1
        elif re.search(r"^(?:dates?|event starts|workshop dates?|event period|date and time|date & time|hackathon period|duration)\s*[:\-]", context, re.I):
            rank = 2
        elif re.fullmatch(r".{0,3}" + DAY + SEP + DAY + r"\s+" + MONTH + YEAR, context, re.I):
            rank = 3
        elif re.fullmatch(r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), .{8,28}", context, re.I):
            rank = 3
        elif i < 22 and end and len(text) < 75 and not re.search(r"round|results|phase|voting|judging|evaluation", context, re.I):
            rank = 4
        else:
            continue
        choices.append((rank, i, start, end, context))
    evidence = {}
    if not choices:
        return {}, evidence
    rank, _, start, end, context = min(choices)
    if any(r == rank and s != start for r, _, s, _, _ in choices):
        return {}, evidence
    fields = {"start_date": start}
    evidence["start_date"] = context[:500]
    if end:
        fields["end_date"] = end
        evidence["end_date"] = context[:500]
    elif finish and finish[0] >= start:
        fields["end_date"], evidence["end_date"] = finish
    if len(deadlines) == 1:
        fields["registration_deadline"], evidence["registration_deadline"] = next(iter(deadlines.items()))
    elif deadlines:
        evidence["conflicting_deadlines"] = " | ".join(deadlines.values())[:420]
    return fields, evidence
