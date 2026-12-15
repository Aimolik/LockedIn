"""Job sources. Every fetcher returns a list of normalised job dicts:

    source, external_id, title, company, location, remote, url, apply_url,
    description (plain text), posted_at (ISO 8601, UTC)

All sources are free, official APIs (Adzuna needs your own free keys). Keep the
"via <source>" link the UI shows: several boards ask for it.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import httpx

from . import companies
from .text import clean_html

log = logging.getLogger("lockedin.sources")

HEADERS = {"User-Agent": "LockedIn/1.0 (personal job search tool)", "Accept": "application/json"}
TIMEOUT = httpx.Timeout(30.0, connect=10.0)

SOURCE_INFO = {
    "remotive": {"name": "Remotive", "home": "https://remotive.com", "kind": "search"},
    "himalayas": {"name": "Himalayas", "home": "https://himalayas.app", "kind": "search"},
    "jobicy": {"name": "Jobicy", "home": "https://jobicy.com", "kind": "search"},
    "remoteok": {"name": "Remote OK", "home": "https://remoteok.com", "kind": "feed"},
    "arbeitnow": {"name": "Arbeitnow", "home": "https://www.arbeitnow.com", "kind": "feed"},
    "greenhouse": {"name": "Greenhouse", "home": "https://www.greenhouse.com", "kind": "boards"},
    "lever": {"name": "Lever", "home": "https://www.lever.co", "kind": "boards"},
    "ashby": {"name": "Ashby", "home": "https://www.ashbyhq.com", "kind": "boards"},
    "smartrecruiters": {"name": "SmartRecruiters", "home": "https://www.smartrecruiters.com", "kind": "boards"},
    "workable": {"name": "Workable", "home": "https://www.workable.com", "kind": "boards"},
    "adzuna": {"name": "Adzuna", "home": "https://www.adzuna.com", "kind": "search", "needs_key": True},
}


def _get(client: httpx.Client, url: str):
    r = client.get(url)
    r.raise_for_status()
    return r.json()


def _each(items, fn, workers: int = 8) -> list[dict]:
    """Run fn per query/board, a few at a time; one failure doesn't sink the rest.
    Raises only if all fail."""
    out, errors = [], []
    items = list(items)

    def safe(it):
        try:
            return fn(it), None
        except Exception as e:
            log.warning("  %s failed: %s", it, e)
            return [], f"{it[0] if isinstance(it, tuple) else it}: {e}"

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        for got, err in pool.map(safe, items):
            out.extend(got)
            if err:
                errors.append(err)
    if errors and not out:
        raise RuntimeError("; ".join(dict.fromkeys(e.split(": ", 1)[-1] for e in errors))[:300])
    getattr(_tls, "errors", []).extend(errors)
    return out


_tls = threading.local()


def _iso(value) -> str | None:
    """Epoch seconds/ms or an ISO string -> ISO UTC string."""
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)):
            if value > 1e12:
                value = value / 1000
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
        s = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def _job(**kw) -> dict:
    kw["title"] = re.sub(r"\s+", " ", (kw.get("title") or "")).strip()
    kw["company"] = re.sub(r"\s+", " ", (kw.get("company") or "")).strip() or "Unknown company"
    kw["external_id"] = str(kw["external_id"])
    kw["apply_url"] = kw.get("apply_url") or kw["url"]
    kw.setdefault("location", "")
    kw.setdefault("remote", None)
    return kw


# --------------------------------------------------------------------------- search sources

def remotive(client, queries, **_):
    def one(q):
        out = []
        data = _get(client, f"https://remotive.com/api/remote-jobs?search={quote_plus(q)}&limit=100")
        for j in data.get("jobs", []):
            out.append(_job(source="remotive", external_id=j["id"], title=j.get("title"),
                            company=j.get("company_name"), location=j.get("candidate_required_location") or "Remote",
                            remote=True, url=j["url"], description=clean_html(j.get("description")),
                            posted_at=_iso(j.get("publication_date"))))
        return out
    return _each(queries, one, workers=3)


def himalayas(client, queries, **_):
    def one(q):
        out = []
        for page in (1, 2):
            data = _get(client, f"https://himalayas.app/jobs/api/search?q={quote_plus(q)}&page={page}")
            jobs = data.get("jobs", [])
            for j in jobs:
                link = j.get("applicationLink") or j.get("guid")
                if not link:
                    continue
                locs = j.get("locationRestrictions") or []
                out.append(_job(source="himalayas", external_id=j.get("guid") or link, title=j.get("title"),
                                company=j.get("companyName"),
                                location=("Remote - " + ", ".join(locs)) if locs else "Remote (anywhere)",
                                remote=True, url=link, description=clean_html(j.get("description") or j.get("excerpt")),
                                posted_at=_iso(j.get("pubDate"))))
            if len(jobs) < 20:
                break
        return out
    return _each(queries, one, workers=3)


def jobicy(client, queries, **_):
    def one(q):
        out = []
        data = _get(client, f"https://jobicy.com/api/jobs?count=50&tag={quote_plus(q)}")
        for j in data.get("jobs", []):
            out.append(_job(source="jobicy", external_id=j["id"], title=j.get("jobTitle"),
                            company=j.get("companyName"), location="Remote - " + (j.get("jobGeo") or "anywhere"),
                            remote=True, url=j["url"], description=clean_html(j.get("jobDescription") or j.get("jobExcerpt")),
                            posted_at=_iso(j.get("pubDate"))))
        return out
    return _each(queries, one, workers=3)


# --------------------------------------------------------------------------- whole-feed sources

def remoteok(client, queries=None, **_):
    data = _get(client, "https://remoteok.com/api")
    out = []
    for j in data:
        if not isinstance(j, dict) or "id" not in j or not j.get("position"):
            continue
        out.append(_job(source="remoteok", external_id=j["id"], title=j.get("position"), company=j.get("company"),
                        location=("Remote - " + j["location"]) if j.get("location") else "Remote",
                        remote=True, url=j.get("url"), apply_url=j.get("apply_url") or j.get("url"),
                        description=clean_html(j.get("description")), posted_at=_iso(j.get("date") or j.get("epoch"))))
    return out


def arbeitnow(client, queries=None, **_):
    out = []
    for page in (1, 2):
        data = _get(client, f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        for j in data.get("data", []):
            out.append(_job(source="arbeitnow", external_id=j["slug"], title=j.get("title"),
                            company=j.get("company_name"),
                            location=(j.get("location") or "") + (" (remote)" if j.get("remote") else ""),
                            remote=bool(j.get("remote")), url=j["url"], description=clean_html(j.get("description")),
                            posted_at=_iso(j.get("created_at"))))
    return out


# --------------------------------------------------------------------------- company ATS boards
# LockedIn's own list (companies.py) plus any boards added in Settings. Postings older than
# the age limit are skipped before their descriptions are processed: big boards list thousands.

def _boards(value: str) -> list[str]:
    return [b.strip() for b in (value or "").replace("\n", ",").split(",") if b.strip()]


def _board_list(settings: dict, ats: str) -> dict[str, str]:
    """slug -> company name. The built-in list (if on) plus the user's own extras."""
    built_in = getattr(companies, ats.upper()) if settings.get("company_list", True) else {}
    out = dict(built_in)
    known = {k.lower(): k for k in out}
    for b in _boards(settings.get(f"{ats}_boards", "")):
        if b.lower() not in known:
            out[b if ats == "smartrecruiters" else b.lower()] = ""
    return out


def _fresh(posted_at: str | None, settings: dict) -> bool:
    cutoff = settings.get("_cutoff")
    if not cutoff:
        return True
    return bool(posted_at) and datetime.fromisoformat(posted_at) >= cutoff


def greenhouse(client, queries=None, settings=None, **_):
    boards = _board_list(settings, "greenhouse")

    def one(board):
        out = []
        data = _get(client, f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
        for j in data.get("jobs", []):
            posted = _iso(j.get("first_published") or j.get("updated_at"))
            if not _fresh(posted, settings):
                continue
            loc = (j.get("location") or {}).get("name") or ""
            out.append(_job(source="greenhouse", external_id=j["id"], title=j.get("title"),
                            company=boards[board] or j.get("company_name") or board.title(), location=loc,
                            remote="remote" in loc.lower(), url=j["absolute_url"],
                            description=clean_html(j.get("content")), posted_at=posted))
        return out
    return _each(list(boards), one)


def lever(client, queries=None, settings=None, **_):
    boards = _board_list(settings, "lever")

    def one(board):
        out = []
        data = _get(client, f"https://api.lever.co/v0/postings/{board}?mode=json")
        for j in data:
            posted = _iso(j.get("createdAt"))
            if not _fresh(posted, settings):
                continue
            cats = j.get("categories") or {}
            parts = [j.get("descriptionPlain") or ""]
            for lst in j.get("lists") or []:
                parts.append(lst.get("text", "") + "\n" + clean_html(lst.get("content")))
            parts.append(j.get("additionalPlain") or "")
            out.append(_job(source="lever", external_id=j["id"], title=j.get("text"), company=boards[board] or board.title(),
                            location=cats.get("location") or ", ".join(cats.get("allLocations") or []),
                            remote=(j.get("workplaceType") == "remote"), url=j["hostedUrl"],
                            apply_url=j.get("applyUrl"), description="\n\n".join(p for p in parts if p).strip(),
                            posted_at=posted))
        return out
    return _each(list(boards), one)


def ashby(client, queries=None, settings=None, **_):
    boards = _board_list(settings, "ashby")

    def one(board):
        out = []
        data = _get(client, f"https://api.ashbyhq.com/posting-api/job-board/{board}")
        for j in data.get("jobs", []):
            posted = _iso(j.get("publishedAt"))
            if j.get("isListed") is False or not _fresh(posted, settings):
                continue
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            out.append(_job(source="ashby", external_id=j["id"], title=j.get("title"), company=boards[board] or board.title(),
                            location=" / ".join(l for l in locs if l), remote=bool(j.get("isRemote")),
                            url=j["jobUrl"], apply_url=j.get("applyUrl"),
                            description=j.get("descriptionPlain") or clean_html(j.get("descriptionHtml")),
                            posted_at=posted))
        return out
    return _each(list(boards), one)


def smartrecruiters(client, queries=None, settings=None, **_):
    """US postings only. The list has no descriptions, so fetch each recent posting's details."""
    boards = _board_list(settings, "smartrecruiters")

    def one(board):
        fresh, offset = [], 0
        while offset < 1000:
            data = _get(client, f"https://api.smartrecruiters.com/v1/companies/{board}/postings"
                                f"?country=us&limit=100&offset={offset}")
            page = data.get("content", [])
            fresh += [p for p in page if _fresh(_iso(p.get("releasedDate")), settings)]
            offset += len(page)
            if not page or offset >= data.get("totalFound", 0):
                break
        out = []
        for p in fresh:
            d = _get(client, f"https://api.smartrecruiters.com/v1/companies/{board}/postings/{p['id']}")
            sections = (d.get("jobAd") or {}).get("sections") or {}
            text = "\n\n".join(f"{s.get('title', '')}\n{clean_html(s.get('text'))}"
                               for key in ("jobDescription", "qualifications", "additionalInformation", "companyDescription")
                               if (s := sections.get(key)) and s.get("text"))
            loc = d.get("location") or {}
            remote = bool(loc.get("remote"))
            out.append(_job(source="smartrecruiters", external_id=d["id"], title=d.get("name"),
                            company=(d.get("company") or {}).get("name") or boards[board] or board,
                            location=(loc.get("fullLocation") or "") + (" (remote)" if remote else ""),
                            remote=remote, url=d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{board}/{d['id']}",
                            apply_url=d.get("applyUrl"), description=text, posted_at=_iso(d.get("releasedDate"))))
        return out
    return _each(list(boards), one)


def workable(client, queries=None, settings=None, **_):
    boards = _board_list(settings, "workable")

    def one(board):
        out = []
        data = _get(client, f"https://apply.workable.com/api/v1/widget/accounts/{board}?details=true")
        for j in data.get("jobs", []):
            posted = _iso(j.get("published_on") or j.get("created_at"))
            if not _fresh(posted, settings):
                continue
            remote = str(j.get("telecommuting")).lower() == "true"
            loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
            out.append(_job(source="workable", external_id=j["shortcode"], title=j.get("title"),
                            company=boards[board] or data.get("name") or board.title(),
                            location=loc + (" (remote)" if remote else ""), remote=remote,
                            url=j.get("url") or j.get("shortlink"), apply_url=j.get("application_url"),
                            description=clean_html(j.get("description")), posted_at=posted))
        return out
    return _each(list(boards), one)


# --------------------------------------------------------------------------- Adzuna (needs your free keys)
# Adzuna gathers postings from across the web, local on-site jobs included. Its API returns a
# short summary of each posting, not the full text. Its terms ask that every Adzuna posting shown
# carries an "Adzuna" link to adzuna.com (the job card does), and that links go through its
# redirect_url. Free keys are for personal use; a paid service needs a licence from Adzuna.

ADZUNA_COUNTRY = "us"


class AdzunaKeyError(Exception):
    pass


def _adzuna_keys() -> tuple[str, str] | None:
    from . import keystore  # late import: keystore needs the database
    saved = keystore.get("adzuna")
    if not saved:
        return None
    app_id, _, app_key = saved.partition(":")
    return app_id, app_key


_adzuna_lock = threading.Lock()
_adzuna_last = [0.0]
ADZUNA_GAP = 2.6  # seconds between calls: free keys allow about 25 a minute


def _adzuna_page(client, app_id, app_key, page, **params):
    with _adzuna_lock:  # pace calls across threads
        wait = _adzuna_last[0] + ADZUNA_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _adzuna_last[0] = time.monotonic()
    r = client.get(f"https://api.adzuna.com/v1/api/jobs/{ADZUNA_COUNTRY}/search/{page}",
                   params={"app_id": app_id, "app_key": app_key, "content-type": "application/json", **params})
    if r.status_code in (401, 403):
        raise AdzunaKeyError("Adzuna rejected these keys.")
    if r.status_code == 429:
        raise AdzunaKeyError("Adzuna's call limit for your keys is used up for now.")
    r.raise_for_status()
    return r.json()


def verify_adzuna(combined: str) -> None:
    """Raise KeyStoreError unless Adzuna accepts these keys (one tiny search)."""
    from .keystore import KeyStoreError
    app_id, _, app_key = combined.partition(":")
    try:
        with httpx.Client(headers=HEADERS, timeout=TIMEOUT) as client:
            _adzuna_page(client, app_id, app_key, 1, results_per_page=1, what="engineer")
    except AdzunaKeyError as e:
        raise KeyStoreError(str(e)) from None
    except httpx.HTTPError:
        raise KeyStoreError("Couldn't reach Adzuna to check the keys. Try again.") from None


def adzuna(client, queries=None, settings=None, **_):
    keys = _adzuna_keys()
    if not keys:
        raise RuntimeError("Add your Adzuna keys in Settings to use it.")
    app_id, app_key = keys
    pages = max(1, min(5, int(settings.get("adzuna_pages", 2))))
    days = max(1, int(settings.get("max_age_days", 7)))
    # Up to 3 of your locations, plus one nationwide search if you list none or include "remote".
    locs = _boards(settings.get("locations", ""))
    places = [t for t in locs if t.lower() != "remote"][:3]
    if not places or any(t.lower() == "remote" for t in locs):
        places = [None] + places
    stop = threading.Event()

    def one(task):
        q, where = task
        out = []
        for page in range(1, pages + 1):
            if stop.is_set():
                break
            params = {"what": q, "results_per_page": 50, "sort_by": "date", "max_days_old": days}
            if where:
                params["where"] = where
            try:
                data = _adzuna_page(client, app_id, app_key, page, **params)
            except AdzunaKeyError:
                stop.set()  # no point making more calls this run
                raise
            results = data.get("results", [])
            for j in results:
                desc = clean_html(j.get("description"))
                lo, hi = j.get("salary_min"), j.get("salary_max")
                if lo and str(j.get("salary_is_predicted")) != "1":  # Adzuna's own estimates aren't the employer's
                    desc += f"\n\nSalary: ${int(lo):,}" + (f" - ${int(hi):,}" if hi and hi != lo else "") + " a year"
                loc = (j.get("location") or {}).get("display_name") or ""
                text = f"{j.get('title', '')} {loc} {desc}".lower()
                out.append(_job(source="adzuna", external_id=j["id"], title=clean_html(j.get("title")),
                                company=(j.get("company") or {}).get("display_name"), location=loc,
                                remote=("remote" in text) or None, url=j["redirect_url"],
                                description=desc, posted_at=_iso(j.get("created"))))
            if len(results) < 50:
                break
        return out
    return _each([(q, w) for q in queries for w in places], one, workers=2)


FETCHERS = {
    "remotive": remotive, "himalayas": himalayas, "jobicy": jobicy, "remoteok": remoteok,
    "arbeitnow": arbeitnow, "greenhouse": greenhouse, "lever": lever, "ashby": ashby,
    "smartrecruiters": smartrecruiters, "workable": workable, "adzuna": adzuna,
}


def fetch_all(settings: dict, queries: list[str]) -> tuple[list[dict], dict]:
    """Run every enabled source in parallel. Returns (jobs, per-source report)."""
    settings = {**settings, "_cutoff": datetime.now(timezone.utc) - timedelta(days=int(settings["max_age_days"]))}
    enabled = [s for s, on in settings["sources"].items() if on and s in FETCHERS]
    report: dict[str, dict] = {}
    jobs: list[dict] = []
    with httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True,
                      limits=httpx.Limits(max_connections=40, max_keepalive_connections=20)) as client:
        with ThreadPoolExecutor(max_workers=len(enabled) or 1) as pool:
            def run(name):
                _tls.errors = []
                got = FETCHERS[name](client, queries=queries, settings=settings)
                return got, list(_tls.errors)

            if "adzuna" in enabled and not _adzuna_keys():
                enabled.remove("adzuna")
                report["adzuna"] = {"ok": True, "count": 0, "error": "add your free keys in Settings"}
            futures = {pool.submit(run, s): s for s in enabled}
            for fut in as_completed(futures):
                name = futures[fut]
                try:
                    got, partial = fut.result()
                    got = [j for j in got if j.get("title") and j.get("url")]
                    jobs.extend(got)
                    report[name] = {"ok": True, "count": len(got)}
                    if partial:
                        report[name]["error"] = _short_errors(partial)
                except Exception as e:
                    log.warning("Source %s failed: %s", name, e)
                    report[name] = {"ok": False, "count": 0, "error": str(e)[:200]}
    return jobs, report


def _short_errors(errors: list[str]) -> str:
    """One line for the run summary, e.g. '3 boards failed: foo, bar, baz'."""
    if len(errors) <= 2:
        return "; ".join(errors)[:300]
    names = ", ".join(e.split(":", 1)[0] for e in errors[:6])
    return f"{len(errors)} failed: {names}{'…' if len(errors) > 6 else ''}"
