"""Text helpers: HTML cleanup, normalisation and keyword finding."""
from __future__ import annotations

import html
import re

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")
_NL = re.compile(r"\n\s*\n+")


def clean_html(raw: str | None) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)          # some boards double-escape their HTML
    text = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h\d)\s*/?>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", text)
    text = _TAG.sub(" ", text)
    text = html.unescape(text)
    text = _WS.sub(" ", text)
    text = _NL.sub("\n\n", text)
    return text.strip()


def normalise(text: str) -> str:
    """Lowercase, keep characters that matter in skill names (c++, c#, .net, node.js)."""
    text = text.lower()
    text = re.sub(r"[^a-z0-9+#./\- ]+", " ", text)
    return f" {_WS.sub(' ', text).strip()} "


def contains_term(norm_text: str, term: str) -> bool:
    """Whole-word match of `term` inside text already passed through normalise()."""
    t = normalise(term).strip()
    if not t:
        return False
    return re.search(rf"(?<![a-z0-9+#]){re.escape(t)}(?![a-z0-9+#])", norm_text) is not None


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]+", text.lower()) if w not in STOPWORDS and len(w) > 1}


STOPWORDS = set(
    """a an and are as at be by for from has have in is it its of on or that the to was were will with
    you your we our us they their this these those i me my he she not but if then so than too very can
    all any each more most other some such no nor only own same into over under again further once here
    there when where why how what which who whom about above below up down out off between through during
    before after ii iii iv jr sr senior junior lead staff principal remote hybrid onsite contract full
    time part intern internship""".split()
)


# ---------------------------------------------------------------------------- boilerplate trimming
# Sections that never change whether a resume fits: perks, pay, company pitch, legal notices.
# Only the text sent to the AI is trimmed (less to read, faster); the stored posting is untouched.
_SKIP_HEADING = re.compile(
    r"^(benefits?|perks?|perks (and|&) benefits|what we offer|why join us|why work (here|with us)|"
    r"compensation( (and|&) benefits)?|pay( range| transparency)?|salary( range)?|annual salary|"
    r"(our )?total rewards.*|what you can expect from us|.*paid time off.*|parental leave|benefits .*|"
    r"about us|who we are|company (description|overview)|about (?!(the|this|you|your)\b).{2,40}|"
    r"our (commitment|mission|values|culture|story|approach).*|equal (employment )?opportunity.*|eeo.*|"
    r"diversity.*|accommodations?.*|how .{2,30} uses ai.*|how we('re| are) different|what makes .* special.*|"
    r"come work with us|apply today|join us|life at .*|working at .*|privacy.*|e-verify.*|"
    r"additional information|the fine print|logistics|#?li-\w+)$", re.I)
_LEGAL_LINE = re.compile(
    r"(equal opportunity employer|without regard to|reasonable accommodation|e-verify|protected veteran|"
    r"pay transparency|applicants with arrest|fair chance|#li-\w+|^li-\w+$)", re.I)
_KEEP_LINE = re.compile(r"(sponsor|authori[sz]ed to work|clearance|citizen|itar|export control)", re.I)


_BULLET = re.compile(r"^\s*([-•·▪●]|\*\s)")


def _heading(line: str) -> str | None:
    """A short line on its own that isn't a bullet point, e.g. "Benefits" or "**What you'll do:**"."""
    if _BULLET.match(line):
        return None
    h = line.strip().strip("*#:-–— ").strip().replace("’", "'")
    if 2 <= len(h) <= 60 and not h.endswith((".", ",", ";")):
        return h
    return None


def trim_boilerplate(text: str) -> str:
    """Drop perks, pay, company-pitch and legal sections. Falls back to the original if
    too little would be left (the headings weren't what we expected)."""
    out, skipping = [], False
    for line in text.split("\n"):
        h = _heading(line)
        if h:  # a new section starts: skip it only if it's boilerplate
            skipping = bool(_SKIP_HEADING.match(h))
            if skipping:
                continue
        if skipping and not _KEEP_LINE.search(line):
            continue
        if _LEGAL_LINE.search(line) and not _KEEP_LINE.search(line):
            continue
        out.append(line)
    trimmed = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return trimmed if len(trimmed) >= min(600, len(text) * 0.3) else text
