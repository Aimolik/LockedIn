"""AI resume profiling and job scoring, through the provider chosen in Settings.

Providers:
  * "ollama":    a model running on this Mac through Ollama. Free and private.
  * "anthropic": Claude through the Anthropic API. Credentials, first match wins:
       1. the user's own key saved in Settings (encrypted, see keystore.py), on plans that allow it
       2. whatever the SDK finds itself: ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, `ant auth login`
  * "off":       keyword and meaning-based matching only.

Everything is optional: callers fall back to keyword scoring when a provider isn't available.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from . import db, keystore, ollama, text

log = logging.getLogger("lockedin.ai")

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_client: anthropic.Anthropic | None = None
_client_source: str | None = None
_disabled_reason: str | None = None
_lock = threading.Lock()


def _saved_key() -> str | None:
    if not keystore.allowed():
        return None
    try:
        return keystore.get("anthropic")
    except keystore.KeyStoreError as e:
        global _disabled_reason
        _disabled_reason = str(e)
        return None


def credential_source() -> str | None:
    """Where Claude credentials will come from, or None if there are none."""
    if _saved_key():
        return "saved"
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "env"
    if (Path.home() / ".config" / "anthropic").exists():
        return "profile"
    return None


SOURCE_LABELS = {"saved": "your saved API key", "env": "the key in .env", "profile": "your `ant auth login` sign-in"}


def _claude_status() -> dict:
    if _disabled_reason:
        return {"available": False, "reason": _disabled_reason, "source": _client_source}
    src = credential_source()
    if not src:
        return {"available": False, "reason": "No Anthropic API key yet. Add one in Settings.", "source": None}
    return {"available": True, "reason": None, "model": MODEL, "source": src, "source_label": SOURCE_LABELS[src]}


# --------------------------------------------------------------------------- provider choice

PROVIDER_LABELS = {"ollama": "Ollama on this Mac", "anthropic": "Anthropic (Claude)", "off": "Off"}


def provider(settings: dict | None = None) -> str:
    s = settings or db.get_settings()
    p = s.get("ai_provider") or "ollama"
    return p if p in PROVIDER_LABELS else "ollama"


def local_model(settings: dict | None = None) -> str:
    s = settings or db.get_settings()
    return s.get("ollama_model") or ollama.DEFAULT_MODEL


def status(settings: dict | None = None) -> dict:
    s = settings or db.get_settings()
    p = provider(s)
    base = {"provider": p, "provider_label": PROVIDER_LABELS[p]}
    if p == "off":
        return base | {"available": False, "reason": "AI scoring is off. Scores come from keyword and meaning-based matching."}
    if p == "ollama":
        st = ollama.status(local_model(s))
        label = st.get("model", local_model(s))
        return base | st | {"model": label, "short": label.split(":")[0].capitalize()}
    return base | _claude_status() | {"short": "Claude"}


def available(settings: dict | None = None) -> bool:
    return status(settings)["available"]


def reset() -> None:
    """Forget the cached client, e.g. after the saved key changes."""
    global _client, _client_source, _disabled_reason
    with _lock:
        _client, _client_source, _disabled_reason = None, None, None


def _get_client() -> anthropic.Anthropic:
    global _client, _client_source
    with _lock:
        if _client is None:
            key = _saved_key()
            if key:
                _client, _client_source = anthropic.Anthropic(api_key=key, max_retries=3, timeout=120.0), "saved"
            else:
                _client, _client_source = anthropic.Anthropic(max_retries=3, timeout=120.0), credential_source()
        return _client


def verify_key(key: str) -> None:
    """Check a key with Anthropic without spending tokens. Raises KeyStoreError with a safe message."""
    try:
        anthropic.Anthropic(api_key=key, max_retries=1, timeout=20.0).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise keystore.KeyStoreError("Anthropic rejected this key. Check that you copied all of it and that it hasn't been revoked.") from None
    except anthropic.PermissionDeniedError:
        raise keystore.KeyStoreError("Anthropic accepted the key but it doesn't have API access. Check your Anthropic account.") from None
    except anthropic.APIConnectionError:
        raise keystore.KeyStoreError("Couldn't reach Anthropic to check the key. Check your internet connection and try again.") from None
    except anthropic.APIStatusError as e:
        raise keystore.KeyStoreError(f"Anthropic couldn't check the key right now (error {e.status_code}). Try again shortly.") from None


def _parse(system: str, user: str, schema: type[BaseModel], effort: str = "low", max_tokens: int = 4000):
    """One structured-output call. Returns a parsed model, or None if Claude declined."""
    global _disabled_reason
    try:
        resp = _get_client().beta.messages.parse(
            model=MODEL,
            max_tokens=max_tokens,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
            output_config={"effort": effort},
        )
    except anthropic.AuthenticationError:
        _disabled_reason = ("Anthropic rejected your saved API key. Save a new one in Settings." if _client_source == "saved"
                            else "Anthropic credentials were rejected. Check ANTHROPIC_API_KEY.")
        raise
    except anthropic.PermissionDeniedError:
        _disabled_reason = "This API key can't use the model. Check your Anthropic account."
        raise
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        log.warning("Claude returned no structured output (stop_reason=%s)", resp.stop_reason)
        return None
    return resp.parsed_output


# --------------------------------------------------------------------------- resume profile

class ResumeProfile(BaseModel):
    keywords: list[str] = Field(description="15-35 concrete, searchable skills, tools, certifications and domains from the resume, most important first. Short phrases as an employer would write them in a posting.")
    target_titles: list[str] = Field(description="3-6 job titles this resume is best suited for, as they'd appear on job boards.")


PROFILE_SYSTEM = (
    "You read resumes and pull out what a job-matching system needs. Use only what the resume "
    "actually supports; don't invent skills. Prefer the wording employers use in job postings."
)


def profile_resume(resume_text: str) -> ResumeProfile | None:
    user = f"<resume>\n{resume_text}\n</resume>\n\nExtract the keywords and target job titles."
    if provider() == "ollama":
        return ollama.chat_json(local_model(), PROFILE_SYSTEM, user, ResumeProfile, num_ctx=8192)
    return _parse(PROFILE_SYSTEM, user, ResumeProfile, effort="low")


# --------------------------------------------------------------------------- job scoring

Degree = Literal["none", "high school", "associate", "bachelor", "master", "phd"]


class JobScore(BaseModel):
    score: int = Field(description="0-100: how well this candidate's resume fits this posting.")
    summary: str = Field(description="One or two plain sentences on why the score is what it is: the strongest overlap and the biggest gap. Address the candidate as 'you'.")
    matched: list[str] = Field(description="Up to 8 requirements from the posting the resume clearly shows. Short phrases.")
    missing: list[str] = Field(description="Up to 5 important requirements from the posting the resume doesn't show. Short phrases.")
    years_required: float | None = Field(default=None, description="Minimum years of experience the posting REQUIRES (not 'preferred'). null if it doesn't say.")
    degree_required: Degree | None = Field(default=None, description="Lowest degree the posting REQUIRES. 'none' if it says no degree is needed; null if it doesn't say.")


SCORE_SYSTEM = """You score how well a candidate's resume matches a job posting, so they can decide in seconds whether to apply with this resume.

Scoring rubric:
- 85-100: the resume covers nearly every core requirement and the seniority fits; a strong application as-is.
- 70-84: covers most core requirements; one or two gaps a recruiter might overlook.
- 50-69: partial fit; relevant background but several core requirements are missing or seniority is off.
- 30-49: weak fit; only adjacent or transferable experience.
- 0-29: different field or clearly unqualified (e.g. years-of-experience or license requirements far beyond the resume).

Read the whole posting, including the requirements, years of experience, degree, location, clearance and visa rules.
Judge on substance (skills, tools, domain, level of experience, required credentials), not on wording.
Be calibrated and honest: most postings are not strong matches. Keep the summary short and specific."""


def score_job(resume_text: str, job: dict, facts: dict | None = None) -> JobScore | None:
    description = text.trim_boilerplate(job["description"] or "")  # perks, pay, company pitch, legal
    limit = 8000 if provider() == "ollama" else 20000  # local models are slower per character
    if len(description) > limit:
        description = description[:limit] + "\n[...]"
    known = ""
    if facts:
        bits = []
        if facts.get("years") is not None:
            bits.append(f"about {facts['years']:g} years of work experience (from the dates on the resume)")
        if facts.get("degree"):
            bits.append(f"highest degree: {facts['degree']}" + (" (in progress)" if facts.get("degree_in_progress") else ""))
        if bits:
            known = "Known about the candidate: " + "; ".join(bits) + ".\n\n"
    user = (
        f"<resume>\n{resume_text}\n</resume>\n\n{known}"
        f"<posting>\nTitle: {job['title']}\nCompany: {job['company']}\n"
        f"Location: {job.get('location') or 'not stated'}\n\n{description}\n</posting>\n\n"
        "Score this resume against this posting. Answer briefly: the summary is at most 2 short sentences "
        "(under 40 words) written to the candidate as \"you\"; matched up to 6 items and missing up to 4, each 1-4 words. "
        "Also give years_required (the minimum years of experience the posting requires; null if it doesn't say) "
        "and degree_required (the lowest degree it requires; null if it doesn't say)."
    )
    if provider() == "ollama":
        result = ollama.chat_json(local_model(), SCORE_SYSTEM, user, JobScore, num_ctx=16384)
    else:
        result = _parse(SCORE_SYSTEM, user, JobScore, effort="low")
    if result is not None:
        result.score = max(0, min(100, int(result.score)))
    return result
