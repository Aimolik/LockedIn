"""Read a posting's hard requirements and a resume's facts, without AI.

From a posting: years of experience (required vs preferred), degree, seniority,
security clearance, citizenship, visa sponsorship, salary, and which part of
the text is the requirements section.

From a resume: total years of experience (from its date ranges, overlaps
merged, education excluded) and the highest degree.

compare() turns the two into a score adjustment, plain-English reasons and
short flags for the job card.
"""
from __future__ import annotations

import re
from datetime import date

# --------------------------------------------------------------------------- shared

_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20}
_NUM = r"(\d{1,2}(?:\.\d)?|" + "|".join(_WORD_NUM) + r")"

DEGREE_LEVEL = {"high school": 1, "associate": 2, "bachelor": 3, "master": 4, "phd": 5}
DEGREE_LABEL = {"high school": "High school diploma", "associate": "Associate degree", "bachelor": "Bachelor's",
                "master": "Master's", "phd": "PhD"}

_PREFERRED_CUE = re.compile(r"\b(preferred|nice[ -]to[ -]have|bonus|a plus|is a plus|plus if|ideally|desired|desirable|"
                            r"would be great|advantageous|not required)\b", re.I)


def _num(s: str) -> float:
    s = s.lower()
    return float(_WORD_NUM.get(s, s))


def _sentences(text: str) -> list[str]:
    parts = re.split(r"\n+|(?<=[.;!?])\s+(?=[A-Z(])|\s+[•·▪●]\s+", text)
    return [p.strip(" -*•\t") for p in parts if p and p.strip(" -*•\t")]


# --------------------------------------------------------------------------- sections

_REQ_HEAD = re.compile(r"^(minimum |basic |required |key |core )?(requirements?|qualifications?|must[- ]haves?|"
                       r"what (you'll|you will|you) (need|bring|have)|who you are|you (have|bring|are)|"
                       r"about you|skills( and| &) (experience|qualifications)|experience( and| &) skills|what we('re| are) looking for)\b", re.I)
_PREF_HEAD = re.compile(r"^((preferred|desired|bonus|additional|nice[- ]to[- ]have)( qualifications| skills| points)?|"
                        r"nice[- ]to[- ]haves?|bonus points|pluses|it would be great if|extra credit)\b", re.I)
_OTHER_HEAD = re.compile(r"^(responsibilities|what you('ll| will) do|about (us|the (role|team|company))|benefits|"
                         r"perks|compensation|our (mission|values)|why join|the role|the team|equal opportunity|"
                         r"what we offer|in this role)\b", re.I)


def split_sections(description: str) -> dict[str, list[str]]:
    """Lines of the posting grouped as required / preferred / other."""
    out = {"required": [], "preferred": [], "other": []}
    current = "other"
    for raw in description.split("\n"):
        line = raw.strip(" -*•\t:")
        if not line:
            continue
        if len(line) <= 70:
            if _PREF_HEAD.match(line):
                current = "preferred"; continue
            if _REQ_HEAD.match(line):
                current = "required"; continue
            if _OTHER_HEAD.match(line):
                current = "other"; continue
        out[current].append(line)
    return out


# --------------------------------------------------------------------------- posting

_YEARS = re.compile(
    r"(?:at least|minimum(?: of)?|min\.?|over|more than|\+)?\s*" + _NUM +
    r"\s*(?:\(\d+\)\s*)?\+?\s*(?:(?:-|–|to|or)\s*" + _NUM + r"\s*\+?\s*)?(?:or more\s+)?(?:years?|yrs?)\b", re.I)
_EXPERIENCE = re.compile(r"experience|exp\b|background in|track record|working (in|with|as)|professional", re.I)
_NOT_EXPERIENCE = re.compile(r"years? old|\bfounded|in business|anniversary|company history|been around|for (over|more than) \d+ years|"
                             r"warranty|retention|vesting|\bage\b|years of age|\bago\b", re.I)

_DEGREES = [
    ("phd", re.compile(r"\b(ph\.?\s?d|doctorate|doctoral degree|doctor of philosophy)\b", re.I)),
    ("master", re.compile(r"\b(master'?s|masters|master of|m\.s\.|m\.a\.|mba|ms degree|ms in|ms/phd|m\.?eng)\b", re.I)),
    ("bachelor", re.compile(r"\b(bachelor'?s|bachelors|bachelor of|bachelor|bs/ba|ba/bs|b\.?s\.?c\.?|degree in (computer|a related|related|engineering|a technical|a quantitative|business|mathematics|math|statistics|economics|information|data|finance|marketing|education)|technical degree|relevant degree|stem degree|b\.s\.|b\.a\.|bs degree|ba degree|bs in|ba in|bs/ms|bs or ms|"
                            r"undergraduate degree|4[- ]year degree|four[- ]year degree|college degree|university degree)\b", re.I)),
    ("associate", re.compile(r"\b(associate'?s degree|associate degree|2[- ]year degree)\b", re.I)),
    ("high school", re.compile(r"\b(high school diploma|high school degree|ged)\b", re.I)),
]
_EQUIVALENT = re.compile(r"equivalent (practical |work |professional )?experience|or equivalent|in lieu of|or relevant experience", re.I)

_CLEARANCE = re.compile(r"\b(security clearance|secret clearance|top secret|ts/sci|ts-sci|active clearance|clearance required|"
                        r"public trust|dod clearance|obtain (and maintain )?a clearance|clearable)\b", re.I)
_NO_CLEARANCE = re.compile(r"\bno (security )?clearance (is )?(required|needed)\b", re.I)
_CITIZEN = re.compile(r"\b(u\.?s\.? citizen(ship)?|us citizen(ship)?|united states citizen(ship)?|must be a citizen|"
                      r"citizenship (is )?required)\b", re.I)
_NO_SPONSOR = re.compile(r"\b((not|unable to|cannot|can't|won't|will not|do not|does not|don't|doesn't|are not able to|is not able to)"
                         r"\s+(currently\s+)?(provide|offer|support|sponsor)\w*\s*(\w+\s+){0,3}?(visa\s+|work\s+)?(sponsor\w*)?|"
                         r"without (the need for |requiring )?(current or future )?(visa |employment |work )?sponsorship|"
                         r"no (visa )?sponsorship|sponsorship is not available|not eligible for (visa )?sponsorship)", re.I)
_SPONSOR_WORD = re.compile(r"sponsor", re.I)

_MONEY = r"\$\s?\d{1,3}(?:,\d{3})*(?:\.\d+)?\s?[kK]?"
_SALARY = re.compile(_MONEY + r"(?:\s*(?:-|–|—|to)\s*" + _MONEY + r")?(?:\s*(?:/|per|an|a)\s*(?:hour|hr|year|yr|annum|annually))?", re.I)
_BIG_UNIT = re.compile(r"^\s*(million|billion|mm|bn|m\b|b\b|in (funding|revenue|series))", re.I)

_SENIORITY = [
    ("intern", re.compile(r"\b(intern|internship|co-?op|apprentice)\b", re.I)),
    ("executive", re.compile(r"\b(director|vice president|vp|head of|chief|cto|ceo|cfo)\b", re.I)),
    ("staff", re.compile(r"\b(staff|principal|distinguished|architect)\b", re.I)),
    ("lead", re.compile(r"\b(lead|tech lead|team lead)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|iii|iv)\b", re.I)),
    ("entry", re.compile(r"\b(junior|jr\.?|entry[- ]level|new grad|graduate|early career|associate|apprentice|i)\b(?!\s*/)", re.I)),
    ("mid", re.compile(r"\b(mid[- ]level|intermediate|ii)\b", re.I)),
]
_SENIOR_YEARS = {"senior": 4, "lead": 5, "staff": 7, "executive": 8}


def parse_posting(title: str, description: str) -> dict:
    sections = split_sections(description)
    pref_lines = set(sections["preferred"])
    years_req: list[float] = []
    years_pref: list[float] = []
    degree_req: list[str] = []
    degree_pref: list[str] = []
    degree_equiv = False
    for s in _sentences(description):
        is_pref = s in pref_lines or bool(_PREFERRED_CUE.search(s))
        # years of experience
        if _EXPERIENCE.search(s) and not _NOT_EXPERIENCE.search(s):
            for m in _YEARS.finditer(s):
                try:
                    lo = _num(m.group(1))
                except ValueError:
                    continue
                if 0 < lo <= 20:
                    (years_pref if is_pref else years_req).append(lo)
        # degree
        for level, rx in _DEGREES:
            if rx.search(s):
                if _EQUIVALENT.search(s):
                    degree_equiv = True
                (degree_pref if is_pref else degree_req).append(level)
                break

    text = f"{title}\n{description}"
    salary = None
    for m in _SALARY.finditer(description):
        if _BIG_UNIT.match(description[m.end():m.end() + 25]):
            continue
        if _plausible_pay(m.group(0), description[max(0, m.start() - 120):m.start()]):
            salary = _tidy_salary(m.group(0))
            break

    seniority = None
    for level, rx in _SENIORITY:
        if rx.search(title):
            seniority = level
            break

    no_sponsor = bool(_NO_SPONSOR.search(text)) and bool(_SPONSOR_WORD.search(text))
    return {
        "years_min": max(years_req) if years_req else None,
        "years_pref": max(years_pref) if years_pref else None,
        "degree": min(degree_req, key=DEGREE_LEVEL.get) if degree_req else None,
        "degree_pref": max(degree_pref, key=DEGREE_LEVEL.get) if degree_pref else None,
        "degree_equiv": degree_equiv,
        "seniority": seniority,
        "clearance": bool(_CLEARANCE.search(text)) and not _NO_CLEARANCE.search(text),
        "citizenship": bool(_CITIZEN.search(text)),
        "no_sponsorship": no_sponsor,
        "salary": salary,
        "has_sections": bool(sections["required"] or sections["preferred"]),
    }


_PAY_CONTEXT = re.compile(r"salary|compensation|pay\b|base|range|ote\b|wage|rate|earn|per year|annual", re.I)
_PERK_CONTEXT = re.compile(r"stipend|budget|allowance|bonus|reimburse|credit|401|equity|grant|gift|referral|match", re.I)


def _plausible_pay(s: str, before: str) -> bool:
    """Real pay, not a perk: a range, an hourly rate, or a big number near a salary word."""
    values = [v for v in (_money_value(x) for x in re.findall(_MONEY, s)) if v]
    if not values or _PERK_CONTEXT.search(before[-60:]):
        return False
    hourly = re.search(r"hour|hr", s, re.I)
    if hourly:
        return all(10 <= v <= 400 for v in values)
    if len(values) == 2 and all(v >= 20000 for v in values):
        return True
    return values[0] >= 30000 and bool(_PAY_CONTEXT.search(before))


def _money_value(s: str) -> float | None:
    m = re.search(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d+)?)\s?([kK])?", s)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return v * 1000 if m.group(2) else v


def _tidy_salary(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*(?:-|–|—|to)\s*", "–", s, count=1)
    s = re.sub(r"(?i)\s*(?:/|per|an|a)\s*(hour|hr)\b", "/hr", s)
    s = re.sub(r"(?i)\s*(?:/|per|an|a)\s*(year|yr|annum|annually)\b", "/yr", s)
    # $120,000 -> $120k
    s = re.sub(r"\$\s?(\d{1,3}),000(?:\.00)?\b", r"$\1k", s)
    s = re.sub(r"\$\s?(\d{1,3}),(\d)\d{2}(?:\.00)?\b", r"$\1.\2k", s)
    return s


# --------------------------------------------------------------------------- resume

_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_POINT = rf"(?:{_MON}\s+(\d{{4}})|(\d{{1,2}})/(\d{{4}})|(\d{{4}}))"
_RANGE = re.compile(rf"{_POINT}\s*(?:-|–|—|to|until)\s*(?:{_POINT}|(present|current|now|today|ongoing))", re.I)
_EDU_HEAD = re.compile(r"^\s*(education|academic|certifications?|courses?|coursework)\b", re.I)
_ANY_HEAD = re.compile(r"^\s*[A-Z][A-Z &/]{3,40}\s*$")
_IN_PROGRESS = re.compile(r"\b(expected|anticipated|candidate|in progress|pursuing|current(ly)? enrolled)\b", re.I)


def _point(groups: tuple, today: date) -> tuple[int, int] | None:
    mon, y1, mm, y2, y3 = groups
    if y1:
        return int(y1), _MONTHS[mon[:3].lower()]
    if y2:
        return int(y2), max(1, min(12, int(mm)))
    if y3:
        return int(y3), 6
    return None


def parse_resume(text: str, today: date | None = None) -> dict:
    today = today or date.today()
    now = today.year * 12 + today.month
    lines = text.split("\n")
    intervals: list[tuple[int, int]] = []
    in_edu = False
    for line in lines:
        if _EDU_HEAD.match(line):
            in_edu = True
            continue
        if _ANY_HEAD.match(line) and not _EDU_HEAD.match(line):
            in_edu = False
        if in_edu:
            continue
        for m in _RANGE.finditer(line):
            g = m.groups()
            start = _point(g[0:5], today)
            end = None if g[10] else _point(g[5:10], today)
            if not start:
                continue
            s = start[0] * 12 + start[1]
            e = now if end is None else end[0] * 12 + end[1]
            if 1950 * 12 < s <= e <= now + 1:
                intervals.append((s, min(e, now)))
    months = 0
    for s, e in _merge(intervals):
        months += e - s + 1
    years = round(months / 12, 1) if intervals else None

    degree, in_progress = None, False
    for level, rx in _DEGREES:
        m = rx.search(text)
        if m:
            degree = level
            window = text[max(0, m.start() - 120): m.end() + 120]
            in_progress = bool(_IN_PROGRESS.search(window))
            years_near = [int(y) for y in re.findall(r"\b(20\d{2})\b", window)]
            if years_near and max(years_near) > today.year:
                in_progress = True
            break
    return {"years": years, "degree": degree, "degree_in_progress": in_progress}


def _merge(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


# --------------------------------------------------------------------------- compare

def compare(req: dict, facts: dict, settings: dict) -> dict:
    """Score adjustment (negative = worse fit), reasons and card flags. 'hide' means filter it out."""
    adj = 0.0
    reasons: list[str] = []
    flags: list[dict] = []  # {"text", "kind": "ok"|"warn"|"bad"|"info"}
    hide = None
    you = facts.get("years")

    need = req.get("years_min")
    if need is not None:
        if you is None:
            flags.append({"text": f"{_yrs(need)}+ yrs required", "kind": "info"})
        else:
            gap = need - you
            if gap > 0.25:
                adj -= min(30.0, 7.0 * gap)
                flags.append({"text": f"{_yrs(need)}+ yrs required · you ~{_yrs(you)}", "kind": "bad" if gap >= 2 else "warn"})
                reasons.append(f"It asks for {_yrs(need)}+ years of experience; your resume shows about {_yrs(you)}.")
                stretch = settings.get("max_years_gap")
                if stretch is not None and gap > float(stretch):
                    hide = "asked for far more experience than you have"
            else:
                flags.append({"text": f"{_yrs(need)}+ yrs required ✓", "kind": "ok"})
    pref = req.get("years_pref")
    if pref is not None and you is not None and (need is None or pref > need) and pref - you > 0.25:
        adj -= min(8.0, 3.0 * (pref - you))
        flags.append({"text": f"{_yrs(pref)}+ yrs preferred", "kind": "info"})

    deg = req.get("degree")
    if deg:
        have = DEGREE_LEVEL.get(facts.get("degree") or "", 0)
        needlvl = DEGREE_LEVEL[deg]
        if have >= needlvl and not facts.get("degree_in_progress"):
            flags.append({"text": f"{DEGREE_LABEL[deg]} ✓", "kind": "ok"})
        elif have >= needlvl:
            flags.append({"text": f"{DEGREE_LABEL[deg]} required · in progress", "kind": "warn"})
            adj -= 3
        elif req.get("degree_equiv"):
            flags.append({"text": f"{DEGREE_LABEL[deg]} or equivalent", "kind": "info"})
            adj -= 3
        else:
            flags.append({"text": f"{DEGREE_LABEL[deg]} required", "kind": "bad"})
            reasons.append(f"It requires a {DEGREE_LABEL[deg].lower()} degree, which your resume doesn't show.")
            adj -= 12

    sen = req.get("seniority")
    if sen in _SENIOR_YEARS and you is not None and need is None and you < _SENIOR_YEARS[sen] - 1:
        adj -= 12 if sen == "senior" else 18
        flags.append({"text": f"{sen.capitalize()}-level role", "kind": "warn"})
        reasons.append(f"It's a {sen}-level role, usually {_SENIOR_YEARS[sen]}+ years; your resume shows about {_yrs(you)}.")
    if sen == "intern" and (facts.get("degree") and not facts.get("degree_in_progress")):
        adj -= 10
        flags.append({"text": "Internship (often students only)", "kind": "warn"})

    if req.get("clearance") and not settings.get("has_clearance"):
        adj -= 25
        flags.append({"text": "Security clearance", "kind": "bad"})
        reasons.append("It requires a security clearance.")
    if req.get("citizenship"):
        flags.append({"text": "US citizenship required", "kind": "info"})
    if req.get("no_sponsorship"):
        if settings.get("needs_sponsorship"):
            hide = "don't sponsor visas"
        flags.append({"text": "No visa sponsorship", "kind": "info"})
    if req.get("salary"):
        flags.append({"text": req["salary"], "kind": "money"})
    return {"adjust": round(adj, 1), "reasons": reasons, "flags": flags, "hide": hide}


def _yrs(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}".rstrip("0").rstrip(".")
