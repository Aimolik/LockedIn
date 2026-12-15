"""Resume file handling: text extraction and keyword/title profiling."""
from __future__ import annotations

import io
import logging
import re
from collections import Counter

from . import ai, skills
from .text import STOPWORDS, contains_term, normalise, words

log = logging.getLogger("lockedin.resumes")

ALLOWED = {".pdf", ".docx", ".txt", ".md"}


def extract_text(filename: str, data: bytes) -> str:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    elif ext == ".docx":
        import docx
        doc = docx.Document(io.BytesIO(data))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    elif ext in (".txt", ".md"):
        text = data.decode("utf-8", errors="replace")
    else:
        raise ValueError(f"Unsupported file type {ext or '(none)'}. Use PDF, DOCX or TXT.")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) < 50:
        raise ValueError("Couldn't read any text from that file. If it's a scanned PDF, export it as a text PDF or DOCX.")
    return text


def keyword_profile(text: str) -> tuple[list[str], list[str]]:
    """Vocabulary-based keywords plus a guess at target titles (no AI)."""
    norm = normalise(text)
    found: list[tuple[str, int]] = []
    for term in skills.ALL:
        if term in skills.CASE_SENSITIVE:
            hits = len(re.findall(rf"(?<![A-Za-z0-9]){re.escape(skills.CASE_SENSITIVE[term])}(?![A-Za-z0-9])", text))
        elif contains_term(norm, term):
            hits = max(1, len(re.findall(re.escape(normalise(term).strip()), norm)))
        else:
            hits = 0
        if hits:
            weight = hits * (0.5 if term in skills.SOFT_SET else 1.0)
            found.append((term, weight))
    found.sort(key=lambda kv: -kv[1])
    keywords = [t for t, _ in found][:35]

    titles = guess_titles(text)
    return keywords, titles


TITLE_HINTS = re.compile(
    r"\b((?:senior |junior |lead |staff |principal |associate |assistant )?"
    r"(?:[A-Z][a-zA-Z&/+\-]+ ){0,3}"
    r"(?:Engineer|Developer|Analyst|Scientist|Designer|Manager|Coordinator|Specialist|Consultant|"
    r"Teacher|Instructor|Tutor|Administrator|Architect|Associate|Assistant|Representative|Director|"
    r"Researcher|Technician|Strategist|Writer|Editor|Accountant|Recruiter|Nurse|Advisor|Intern))\b"
)


def guess_titles(text: str) -> list[str]:
    def tidy(t: str) -> str:
        t = re.sub(r"(?i)^(senior|junior|lead|staff|principal|associate|assistant)\s+(?=\w+\s+\w)", "", t.strip())
        return re.sub(r"(?i)\s+intern$", "", t)
    counts = Counter(tidy(m.group(1)) for m in TITLE_HINTS.finditer(text[:6000]))
    titles = [t for t, _ in counts.most_common(8) if 1 < len(t.split()) <= 5 and t.split()[0].lower() not in STOPWORDS]
    return titles[:5]


def build_profile(text: str) -> tuple[list[str], list[str], str]:
    """Returns (keywords, target_titles, method)."""
    if ai.available():
        try:
            prof = ai.profile_resume(text)
            if prof and prof.keywords:
                return _dedupe(prof.keywords)[:40], _dedupe(prof.target_titles)[:6], "ai"
        except Exception as e:  # network or API trouble: fall back quietly
            log.warning("AI resume profiling failed, using keywords: %s", e)
    kw, titles = keyword_profile(text)
    return kw, titles, "keywords"


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for it in items:
        k = it.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(it.strip())
    return out


def title_words(titles: list[str]) -> set[str]:
    out: set[str] = set()
    for t in titles:
        out |= words(t)
    return out
