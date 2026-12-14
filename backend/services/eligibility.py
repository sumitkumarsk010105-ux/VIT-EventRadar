"""Conservative, evidence-first rules. No inference of degree, age or travel ability."""
import re

YEAR = r"(?:first|second|third|fourth|fifth|sixth|[1-6](?:st|nd|rd|th)?)"
ORDINALS = ["first", "second", "third", "fourth", "fifth", "sixth"]


def restrictions(event, cache):
    evidence = [event.eligibility] if event.eligibility else []
    for url in event.source_urls:
        saved = cache.get("page", url)
        if not saved:
            continue
        for line in (saved[1].get("text") or "").splitlines():
            line = line.strip(" *#\t")
            if 4 < len(line) < 420 and re.search(
                r"open (?:exclusively )?to |students? only|only (?:students|open)|must (?:be available|attend|provide valid)|"
                r"student id card is mandatory|(?:first|second|third|fourth|\d(?:st|nd|rd|th))[- ]year students|"
                r"participants? must be |not eligible|minimum age", line, re.I
            ) and line not in evidence:
                evidence.append(line)
        break
    return evidence[:10]


def year_number(token):
    return int(token[0]) if token[0].isdigit() else ORDINALS.index(token) + 1


def assess(event, profile, evidence):
    text = "\n".join(evidence).lower().replace("**", "")
    reasons, gaps, conditions = [], [], []
    lo, hi = event.min_team_size, event.max_team_size
    if m := re.search(r"teams? of (\d+)\s*[-–—]\s*(\d+)", text):
        lo, hi = lo or int(m[1]), hi or int(m[2])
    if re.search(r"solo only|individual participation only|individuals only", text):
        lo = hi = 1
    size = profile.team_size
    if size and ((lo and size < lo) or (hi and size > hi)):
        return "Not Eligible", f"Team of {size} is outside the published limits ({lo or 'unspecified'} to {hi or 'unspecified'})."
    if size and lo and hi:
        reasons.append(f"Team of {size} fits {lo}–{hi}.")
    else:
        gaps.append("Team compatibility is not fully documented.")

    institution = profile.institution.lower().strip()
    aliases = {institution}
    if institution in {"vit vellore", "vellore institute of technology vellore"}:
        aliases.update({"vit", "vellore institute of technology", "vit vellore"})
    campus = re.search(r"(?:only (?:for |open to )?|exclusive(?:ly)? (?:for|to) |restricted to |open to )"
                       r"(?:students (?:from|of) )?((?:vit|iit|nit|iiit|bits)(?: [a-z]+)?|[a-z ]+? (?:college|university))"
                       r"(?: students)?(?: only)?(?:[.,;\n]|$)", text)
    if not campus:
        campus = re.search(r"\b((?:vit|iit|nit|iiit|bits)(?: [a-z]+)?) students only\b", text)
    if campus and not re.search("any |all |enrolled |other ", campus[1]):
        named = campus[1].strip().removesuffix(" students")
        if named not in aliases:
            if any(named.startswith(a + " ") for a in aliases if len(a) > 3):
                conditions.append("Confirm the named campus restriction.")
            else:
                return "Not Eligible", f"Institution restriction names {named.upper()}, not {profile.institution}."
        else:
            reasons.append(f"{profile.institution} matches the institution rule.")
    elif re.search(r"(?:any|all) (?:college|university)|across india|any student|open to all|^all$", text):
        reasons.append("Published rule allows students across institutions.")
    elif re.search(r"same (?:college|university)|host institution|our (?:college|university)|restricted to|only for", text):
        conditions.append("Institution restriction needs confirmation.")
    else:
        gaps.append("Institution coverage is unstated.")

    years = re.search(rf"\b({YEAR}(?:\s*(?:,|and|or|&|to|[-–])\s*{YEAR})*)[- ]years?\b", text)
    if years:
        allowed = [year_number(x) for x in re.findall(YEAR, years[1])]
        if len(allowed) == 2 and re.search(r"to|[-–]", years[1]):
            allowed = list(range(allowed[0], allowed[1]+1))
        excluded = bool(re.search(r"not eligible|not allowed|excluding|except", text[max(0, years.start()-15):years.end()+32]))
        if profile.year is None:
            conditions.append("Student year required.")
        elif (profile.year in allowed) == excluded:
            return "Not Eligible", f"Year {profile.year} conflicts with the published year restriction ({years[0]})."
        else:
            reasons.append(f"Year {profile.year} matches.")
    elif re.search(r"all (?:academic )?years|academic years, and disciplines|all learners|^all$", text):
        reasons.append("No year restriction in the stated inclusive rule.")
    elif "final year" in text or "final-year" in text:
        conditions.append("Final-year status requires degree length.")
    else:
        gaps.append("No explicit study-year rule.")

    if re.search(r"\baged\b|age limit|minimum age|\b18\+|mandatory|must attend|must be (?:able|available)|must provide|subject to|women only|female only|not eligible|postgraduate only", text):
        conditions.append("Confirm additional attendance, age, identity or entry conditions in the cited rules.")
    if not text:
        conditions.append("No published eligibility evidence found.")
    elif not re.search(r"student|undergraduate|postgraduate|college|university|open to all|^all$|learners", text):
        conditions.append("The stated audience does not confirm student access.")
    if conditions:
        status = "Unclear"
    elif gaps or re.search(r"\bundergraduate\b", text) and "postgraduate" not in text:
        status = "Likely Eligible"
        if "undergraduate" in text and "postgraduate" not in text:
            gaps.append("Confirm undergraduate status.")
    else:
        status = "Eligible"
    return status, " ".join(reasons + conditions + gaps)
