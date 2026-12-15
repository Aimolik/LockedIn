"""Keyword match scoring, sharpened with meaning-based title and skill matching (always available, free)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import skills
from .text import STOPWORDS, contains_term, normalise, words

_BOUND_L = r"(?<![a-z0-9+#])"
_BOUND_R = r"(?![a-z0-9+#])"

_plain_terms = sorted((t for t in skills.ALL if t not in skills.CASE_SENSITIVE), key=len, reverse=True)
_PLAIN_RE = re.compile(_BOUND_L + "(" + "|".join(re.escape(normalise(t).strip()) for t in _plain_terms) + ")" + _BOUND_R)
_CASED_RE = re.compile(r"(?<![A-Za-z0-9&])(" + "|".join(re.escape(v) for v in skills.CASE_SENSITIVE.values()) + r")(?![A-Za-z0-9&'])")
_CASED_BACK = {v: k for k, v in skills.CASE_SENSITIVE.items()}
_NORM_TO_TERM = {normalise(t).strip(): t for t in _plain_terms}


def job_terms(title: str, description: str) -> set[str]:
    """Vocabulary skills a posting mentions."""
    raw = f"{title}\n{description}"
    norm = normalise(raw)
    found = {_NORM_TO_TERM.get(m.group(1), m.group(1)) for m in _PLAIN_RE.finditer(norm)}
    found |= {_CASED_BACK[m.group(1)] for m in _CASED_RE.finditer(raw)}
    return found


@dataclass
class ResumeIndex:
    id: int
    label: str
    norm_text: str
    keywords: list[str]
    title_sets: list[tuple[str, set[str]]] = field(default_factory=list)

    @classmethod
    def build(cls, resume: dict) -> "ResumeIndex":
        text = resume["text"] + "\n" + " ".join(resume["keywords"])
        titles = [(t, words(t)) for t in resume["target_titles"] if words(t)]
        return cls(resume["id"], resume["label"], normalise(text), resume["keywords"], titles)

    def has(self, term: str) -> bool:
        return any(contains_term(self.norm_text, t) for t in skills.SYNONYMS.get(term, {term}))


@dataclass
class KeywordScore:
    score: int
    summary: str
    matched: list[str]
    missing: list[str]


def score(resume: ResumeIndex, job: dict, terms: set[str] | None = None,
          title_sem: tuple[float, str | None] | None = None, rescue=None) -> KeywordScore:
    """title_sem: meaning-based title similarity (0..1, closest target title).
    rescue: callable(missing_terms) -> {term: resume_synonym} for near-synonyms the resume shows."""
    terms = terms if terms is not None else job_terms(job["title"], job["description"])
    job_norm = normalise(job["title"] + "\n" + job["description"])

    # 1. How many of the skills the posting asks for does the resume show?
    req = {t for t in terms}
    req |= {k for k in resume.keywords if contains_term(job_norm, k)}
    weight = lambda t: 0.3 if t in skills.SOFT_SET else 1.0
    covered = [t for t in req if resume.has(t)]
    if rescue:
        uncovered = [t for t in req if t not in covered and t not in skills.SOFT_SET]
        covered += list(rescue(uncovered))
    total_w = sum(weight(t) for t in req)
    cov_w = sum(weight(t) for t in covered)
    req_cov = cov_w / max(total_w, 5.0)  # few detectable requirements -> less confidence

    # 2. Does the job title look like one of the resume's target titles?
    job_title_words = words(job["title"]) - STOPWORDS
    title_sim, best_title = 0.0, None
    for t, tw in resume.title_sets:
        sim = len(tw & job_title_words) / len(tw) if tw else 0.0
        if sim > title_sim:
            title_sim, best_title = sim, t
    if title_sem and title_sem[0] > title_sim:  # e.g. "Software Developer" vs target "Software Engineer"
        title_sim, best_title = title_sem
    if title_sim < 0.5 and any(contains_term(normalise(job["title"]), k) for k in resume.keywords[:10]):
        title_sim = max(title_sim, 0.5)

    # 3. How many of the resume's most important keywords show up in the posting?
    top = resume.keywords[:15]
    rel = (sum(1 for k in top if contains_term(job_norm, k)) / len(top)) if top else 0.0

    raw = 0.40 * req_cov + 0.35 * title_sim + 0.25 * min(1.0, rel * 1.5)
    pct = int(round(100 * min(1.0, raw)))

    # Rank by how often the posting repeats a term: requirements recur, company boilerplate doesn't.
    freq = lambda t: len(re.findall(_BOUND_L + re.escape(normalise(t).strip()) + _BOUND_R, job_norm))
    hard_cov = sorted((t for t in covered if t not in skills.SOFT_SET), key=lambda t: (-freq(t), -len(t)))
    missing = sorted((t for t in req if t not in covered and t not in skills.SOFT_SET), key=lambda t: (-freq(t), -len(t)))
    return KeywordScore(pct, _summary(title_sim, best_title, len(covered), len(req), missing), hard_cov[:8], missing[:5])


def _summary(title_sim, best_title, n_cov, n_req, missing) -> str:
    if title_sim >= 0.75:
        t = f"The title closely matches your target role \"{best_title}\"."
    elif title_sim >= 0.4:
        t = f"The title partly matches your target roles{f' (\"{best_title}\")' if best_title else ''}."
    else:
        t = "The title is outside your listed target roles."
    if n_req:
        s = f" Your resume shows {n_cov} of the {n_req} skills the posting mentions"
        s += f"; it doesn't show {', '.join(missing[:3])}." if missing else "."
    else:
        s = " The posting lists few specific skills, so this score leans on the title."
    return t + s
