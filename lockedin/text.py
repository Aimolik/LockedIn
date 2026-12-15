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
