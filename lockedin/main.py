"""LockedIn web server: API + static UI + daily scheduler."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db
from .db import ROOT


def _load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)\s*$", line)
            if m and not line.lstrip().startswith("#"):
                os.environ.setdefault(m.group(1), m.group(2).strip().strip('"').strip("'"))


_load_env()
from . import ai, companies, keystore, ollama, pipeline, requirements, resumes, sources  # noqa: E402  (after .env so the SDK sees the key)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("lockedin")

db.init()
# No /docs, /redoc or /openapi.json: those built-in pages are light-themed and the app is dark-only.
app = FastAPI(title="LockedIn", docs_url=None, redoc_url=None, openapi_url=None)


# --------------------------------------------------------------------------- request security
#
# The server only listens on 127.0.0.1, but any website open in your browser can
# still send requests to localhost. These checks stop that:
#  * Host must be localhost (blocks DNS-rebinding, where evil.com is made to point at 127.0.0.1).
#  * Changes (POST/PUT/PATCH/DELETE) need the X-LockedIn header, which other sites can't
#    send without a CORS preflight this server never approves, and a same-site Origin if any.
#  * Pages can't be framed (no clickjacking), and the CSP only runs this app's own script.

ALLOWED_HOSTS = {"localhost", "127.0.0.1"} | {h.strip() for h in os.environ.get("LOCKEDIN_ALLOWED_HOSTS", "").split(",") if h.strip()}
CSRF_HEADER = "x-lockedin"
_INLINE_STYLE = "'sha256-0XMR7HaoRtS+iZL+CYX5jYia5AiKChUEfqL6zAUL3Rw='"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' " + _INLINE_STYLE + "; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")


def _host_of(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"^[a-z]+://", "", value).split("/")[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


@app.middleware("http")
async def security(request, call_next):
    from fastapi.responses import JSONResponse
    if _host_of(request.headers.get("host", "")) not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "Unknown host."}, status_code=400)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and _host_of(origin) not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "Cross-site request blocked."}, status_code=403)
        if request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": "Missing request header."}, status_code=403)
    response = await call_next(request)
    h = response.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Content-Security-Policy"] = CSP
    if request.url.path.startswith("/api/"):
        h["Cache-Control"] = "no-store"
    else:
        # Re-check the page, styles and script on every load, so an old cached copy
        # (such as the removed light theme) can never come back.
        h["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(Exception)
async def _unhandled(request, exc):
    # Don't let a stack trace (which could include request data) reach the browser.
    from fastapi.responses import JSONResponse
    log.error("Unhandled error on %s %s: %s", request.method, request.url.path, type(exc).__name__)
    return JSONResponse({"detail": "Something went wrong on the server."}, status_code=500)


from fastapi.exceptions import RequestValidationError  # noqa: E402


@app.exception_handler(RequestValidationError)
async def _invalid(request, exc):
    # FastAPI's default reply echoes the submitted values back, which for /api/keys
    # would include the API key. Report where the problem is, never what was sent.
    from fastapi.responses import JSONResponse
    where = "; ".join(".".join(str(p) for p in e.get("loc", [])) + ": " + e.get("msg", "") for e in exc.errors())
    return JSONResponse({"detail": f"Invalid request ({where})."}, status_code=422)


# --------------------------------------------------------------------------- status & settings

@app.get("/api/status")
def status():
    s = db.get_settings()
    today = date.today().isoformat()
    with db.connect() as c:
        last_run = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        n_resumes = c.execute("SELECT COUNT(*) FROM resumes WHERE active = 1").fetchone()[0]
        applied_total = c.execute("SELECT COUNT(*) FROM matches WHERE status = 'applied'").fetchone()[0]
        applied_today = c.execute("SELECT COUNT(*) FROM matches WHERE status = 'applied' AND date(status_at, 'localtime') = ?", (today,)).fetchone()[0]
    return {
        "ai": ai.status(),
        "progress": pipeline.progress,
        "today": today,
        "delivered_today": pipeline.delivered_on(today),
        "daily_limit": s["daily_limit"],
        "admin": s["admin"],
        "active_resumes": n_resumes,
        "applied_total": applied_total,
        "applied_today": applied_today,
        "next_run": _next_run(s),
        "last_run": dict(last_run) | {"message": json.loads(last_run["message"]) if last_run["message"] else None} if last_run else None,
        "sources": sources.SOURCE_INFO,
        "company_count": sum(len(getattr(companies, a)) for a in ("GREENHOUSE", "LEVER", "ASHBY", "SMARTRECRUITERS", "WORKABLE")),
    }


@app.get("/api/settings")
def get_settings():
    return db.get_settings()


# Plan and admin status decide what a user is entitled to, so the browser can't change them.
SERVER_ONLY_SETTINGS = {"admin", "plan"}


@app.put("/api/settings")
def put_settings(values: dict):
    for k in SERVER_ONLY_SETTINGS & values.keys():
        raise HTTPException(403, f"'{k}' can't be changed from the app.")
    return db.save_settings(_clean_settings(values))


@app.post("/api/preview")
def preview(values: dict):
    """How many postings a batch would go through with these (unsaved) settings."""
    values = {k: v for k, v in values.items() if k not in SERVER_ONLY_SETTINGS and k in db.DEFAULT_SETTINGS}
    return pipeline.preview({**db.get_settings(), **_clean_settings(values)})


def _clean_settings(values: dict) -> dict:
    if "max_postings" in values:
        values["max_postings"] = max(0, min(100000, int(values["max_postings"] or 0)))
    if "daily_limit" in values:
        values["daily_limit"] = max(1, min(500, int(values["daily_limit"])))
    if "max_age_days" in values:
        values["max_age_days"] = max(1, min(60, int(values["max_age_days"])))
    if "min_score" in values:
        values["min_score"] = max(0, min(100, int(values["min_score"])))
    if "ai_candidates_multiplier" in values:
        values["ai_candidates_multiplier"] = max(1, min(10, int(values["ai_candidates_multiplier"])))
    if "run_time" in values and not re.fullmatch(r"\d{2}:\d{2}", str(values["run_time"])):
        raise HTTPException(400, "run_time must look like 07:00")
    if "ai_provider" in values and values["ai_provider"] not in ai.PROVIDER_LABELS:
        raise HTTPException(400, "Unknown AI provider.")
    if "ollama_model" in values and not ollama.MODEL_NAME_RE.match(str(values["ollama_model"])):
        raise HTTPException(400, "That isn't a valid model name.")
    if "adzuna_pages" in values:
        values["adzuna_pages"] = max(1, min(5, int(values["adzuna_pages"])))
    for k in ("greenhouse_boards", "lever_boards", "ashby_boards", "smartrecruiters_boards", "workable_boards"):
        if k in values and not re.fullmatch(r"[A-Za-z0-9_\-,\s]*", str(values[k])):
            raise HTTPException(400, "Board names may only use letters, numbers, dashes and commas.")
    if "max_years_gap" in values:
        values["max_years_gap"] = max(0, min(30, int(values["max_years_gap"])))
    for flag in ("needs_sponsorship", "has_clearance", "remote_only", "auto_run", "company_list"):
        if flag in values:
            values[flag] = bool(values[flag])
    return values


# --------------------------------------------------------------------------- AI provider (local models)

@app.get("/api/ai")
def ai_info():
    s = db.get_settings()
    installed = ollama.models() if ollama.running() else []
    return {
        "status": ai.status(s),
        "providers": [{"id": k, "name": v} for k, v in ai.PROVIDER_LABELS.items()],
        "ollama": {
            "installed": bool(ollama.binary()) or ollama.running(),
            "running": ollama.running(),
            "models": installed,
            "recommended": ollama.RECOMMENDED,
            "pull": ollama.pull_progress,
        },
    }


class PullIn(BaseModel):
    model: str


@app.post("/api/ai/ollama/pull")
def ollama_pull(body: PullIn):
    try:
        started = ollama.start_pull(body.model)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not started:
        raise HTTPException(409, "A download is already running.")
    return {"ok": True}


@app.post("/api/ai/ollama/start")
def ollama_start():
    if not ollama.ensure_running():
        raise HTTPException(400, "Couldn't start Ollama. Is it installed?")
    return {"ok": True, "models": ollama.models(fresh=True)}


# --------------------------------------------------------------------------- your own AI key

class KeyIn(BaseModel):
    key: str


def _require_byok():
    if not keystore.allowed():
        raise HTTPException(403, "Using your own API key is part of the paid plan.")


def _provider(provider: str):
    if provider not in keystore.PROVIDERS:
        raise HTTPException(404, "Unknown provider.")


def _verify(provider: str, key: str) -> None:
    if provider == "adzuna":
        sources.verify_adzuna(key)
    else:
        ai.verify_key(key)


@app.get("/api/keys")
def list_keys():
    """What's saved, never the key itself: provider, last 4 characters, dates."""
    return {
        "allowed": keystore.allowed(),
        "providers": [{"id": k, "name": p["name"], "hint": p["hint"], "get_key_url": p["get_key_url"], "kind": p["kind"]}
                      for k, p in keystore.PROVIDERS.items()],
        "keys": keystore.public(),
        "stored_in": keystore.master_key_location(),
    }


@app.put("/api/keys/{provider}")
def save_key(provider: str, body: KeyIn):
    _require_byok()
    _provider(provider)
    try:
        key = keystore.normalise(provider, body.key)
        _verify(provider, key)        # check with the provider before saving anything
        saved = keystore.save(provider, key)
    except keystore.KeyStoreError as e:
        raise HTTPException(400, str(e))
    finally:
        body.key = ""                 # drop our reference to the plaintext promptly
    ai.reset()
    log.info("Saved %s API key ending %s", provider, saved["last4"])
    return saved


@app.post("/api/keys/{provider}/check")
def check_key(provider: str):
    _require_byok()
    _provider(provider)
    try:
        key = keystore.get(provider)
        if not key:
            raise HTTPException(404, "No key saved.")
        _verify(provider, key)
    except keystore.KeyStoreError as e:
        raise HTTPException(400, str(e))
    keystore.mark_verified(provider)
    ai.reset()
    return keystore.public().get(provider)


@app.delete("/api/keys/{provider}")
def delete_key(provider: str):
    _provider(provider)
    removed = keystore.delete(provider)
    ai.reset()
    if removed:
        log.info("Removed saved %s API key", provider)
    return {"ok": True, "removed": removed}


# --------------------------------------------------------------------------- resumes

def _safe_name(label: str, ext: str) -> str:
    base = re.sub(r"[^A-Za-z0-9 _\-]+", "", label).strip().replace(" ", "_") or "resume"
    name, n = f"{base}{ext}", 2
    while (db.RESUME_DIR / name).exists():
        name, n = f"{base}_{n}{ext}", n + 1
    return name


@app.get("/api/resumes")
def list_resumes():
    with db.connect() as c:
        rows = c.execute("SELECT * FROM resumes ORDER BY active DESC, id").fetchall()
        counts = {r[0]: (r[1], r[2]) for r in c.execute(
            "SELECT resume_id, COUNT(*), SUM(status = 'applied') FROM matches GROUP BY resume_id")}
    out = []
    for r in rows:
        d = db.row_to_resume(r)
        d["path"] = str(db.RESUME_DIR / d["stored_path"])
        d["matches"], d["applied"] = counts.get(d["id"], (0, 0))
        text = d.pop("text")
        d["facts"] = requirements.parse_resume(text)
        d["preview"] = text[:600]
        out.append(d)
    return out


@app.post("/api/resumes")
async def upload_resume(file: UploadFile = File(...), label: str = Form("")):
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "File is over 10 MB.")
    filename = file.filename or "resume.pdf"
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in resumes.ALLOWED:
        raise HTTPException(400, "Use a PDF, DOCX or TXT file.")
    try:
        text = resumes.extract_text(filename, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    label = label.strip() or filename.rsplit(".", 1)[0]
    stored = _safe_name(label, ext)
    (db.RESUME_DIR / stored).write_bytes(data)
    keywords, titles, method = resumes.build_profile(text)
    with db.connect() as c:
        rid = c.execute(
            "INSERT INTO resumes(label, filename, stored_path, text, keywords, target_titles) VALUES (?,?,?,?,?,?)",
            (label, filename, stored, text, json.dumps(keywords), json.dumps(titles)),
        ).lastrowid
    return {"id": rid, "label": label, "keywords": keywords, "target_titles": titles, "profiled_with": method}


class ResumePatch(BaseModel):
    label: str | None = None
    keywords: list[str] | None = None
    target_titles: list[str] | None = None
    active: bool | None = None


@app.patch("/api/resumes/{rid}")
def patch_resume(rid: int, body: ResumePatch):
    sets, vals = [], []
    if body.label is not None:
        sets.append("label = ?"); vals.append(body.label.strip() or "Untitled")
    if body.keywords is not None:
        sets.append("keywords = ?"); vals.append(json.dumps(resumes._dedupe(body.keywords)))
    if body.target_titles is not None:
        sets.append("target_titles = ?"); vals.append(json.dumps(resumes._dedupe(body.target_titles)))
    if body.active is not None:
        sets.append("active = ?"); vals.append(int(body.active))
    if not sets:
        return {"ok": True}
    with db.connect() as c:
        if c.execute(f"UPDATE resumes SET {', '.join(sets)} WHERE id = ?", (*vals, rid)).rowcount == 0:
            raise HTTPException(404, "No such resume")
    return {"ok": True}


@app.post("/api/resumes/{rid}/reprofile")
def reprofile(rid: int):
    with db.connect() as c:
        r = c.execute("SELECT text FROM resumes WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, "No such resume")
    keywords, titles, method = resumes.build_profile(r["text"])
    with db.connect() as c:
        c.execute("UPDATE resumes SET keywords = ?, target_titles = ? WHERE id = ?",
                  (json.dumps(keywords), json.dumps(titles), rid))
    return {"keywords": keywords, "target_titles": titles, "profiled_with": method}


@app.delete("/api/resumes/{rid}")
def delete_resume(rid: int):
    with db.connect() as c:
        r = c.execute("SELECT stored_path FROM resumes WHERE id = ?", (rid,)).fetchone()
        if not r:
            raise HTTPException(404, "No such resume")
        c.execute("DELETE FROM resumes WHERE id = ?", (rid,))
    (db.RESUME_DIR / r["stored_path"]).unlink(missing_ok=True)
    return {"ok": True}


@app.get("/api/resumes/{rid}/file")
def resume_file(rid: int):
    with db.connect() as c:
        r = c.execute("SELECT stored_path FROM resumes WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, "No such resume")
    return FileResponse(db.RESUME_DIR / r["stored_path"], filename=r["stored_path"])


# --------------------------------------------------------------------------- runs & matches

@app.post("/api/run")
def run_now():
    if not pipeline.start_background(kind="manual"):
        raise HTTPException(409, "A run is already in progress.")
    return {"ok": True}


@app.get("/api/dates")
def batch_dates():
    with db.connect() as c:
        rows = c.execute(
            "SELECT batch_date, COUNT(*) AS total, SUM(status = 'applied') AS applied, SUM(status = 'skipped') AS skipped "
            "FROM matches GROUP BY batch_date ORDER BY batch_date DESC LIMIT 60").fetchall()
    return [dict(r) for r in rows]


@app.get("/api/batch")
def batch(day: str | None = None):
    day = day or date.today().isoformat()
    with db.connect() as c:
        rows = c.execute(
            "SELECT m.*, j.title, j.company, j.location, j.url, j.apply_url, j.source, j.posted_at, j.remote, "
            "r.label AS resume_label, r.stored_path AS resume_file "
            "FROM matches m JOIN jobs j ON j.id = m.job_id JOIN resumes r ON r.id = m.resume_id "
            "WHERE m.batch_date = ? ORDER BY r.id, m.score DESC", (day,)).fetchall()
    groups: dict[int, dict] = {}
    for r in rows:
        d = dict(r)
        d["matched"] = json.loads(d["matched"])
        d["missing"] = json.loads(d["missing"])
        d["flags"] = json.loads(d.get("flags") or "[]")
        g = groups.setdefault(d["resume_id"], {
            "resume_id": d["resume_id"], "label": d["resume_label"],
            "path": str(db.RESUME_DIR / d["resume_file"]), "jobs": []})
        g["jobs"].append(d)
    return {"day": day, "groups": list(groups.values())}


@app.get("/api/jobs/{match_id}")
def job_detail(match_id: int):
    with db.connect() as c:
        r = c.execute("SELECT j.description FROM matches m JOIN jobs j ON j.id = m.job_id WHERE m.id = ?",
                      (match_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Not found")
    return {"description": r["description"]}


class StatusPatch(BaseModel):
    status: str


@app.patch("/api/matches/{mid}")
def set_status(mid: int, body: StatusPatch):
    if body.status not in ("new", "opened", "applied", "skipped"):
        raise HTTPException(400, "Bad status")
    with db.connect() as c:
        if c.execute("UPDATE matches SET status = ?, status_at = datetime('now') WHERE id = ?",
                     (body.status, mid)).rowcount == 0:
            raise HTTPException(404, "Not found")
    return {"ok": True}


# --------------------------------------------------------------------------- scheduler

def _next_run(s: dict) -> str | None:
    if not s["auto_run"]:
        return None
    hh, mm = map(int, s["run_time"].split(":"))
    now = datetime.now()
    t = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if _ran_today():
        t += timedelta(days=1)
    elif now >= t:
        t = now  # due now: the scheduler picks it up within a minute
    return t.isoformat(timespec="minutes")


def _ran_today() -> bool:
    """True once today's automatic run has succeeded, or one failed in the last 30 minutes
    (so we don't hammer on errors). Manual runs don't count: they're extra batches."""
    with db.connect() as c:
        ok = c.execute("SELECT 1 FROM runs WHERE run_date = ? AND status = 'ok' AND kind = 'auto' LIMIT 1",
                       (date.today().isoformat(),)).fetchone()
        recent_fail = c.execute("SELECT 1 FROM runs WHERE status = 'error' AND kind = 'auto' AND started_at > datetime('now', '-30 minutes') LIMIT 1").fetchone()
    return ok is not None or recent_fail is not None


UPLOAD_SETTLE_MINUTES = 10


def _scheduler():
    """Runs once a day at run_time, or as soon as the app starts if today's run was missed."""
    time.sleep(5)
    while True:
        try:
            s = db.get_settings()
            if s["auto_run"] and not pipeline.progress["running"] and not _ran_today():
                hh, mm = map(int, s["run_time"].split(":"))
                if datetime.now().time() >= datetime.now().replace(hour=hh, minute=mm).time():
                    with db.connect() as c:
                        has_resume = c.execute("SELECT 1 FROM resumes WHERE active = 1").fetchone()
                        # Wait until uploads settle, so the run doesn't start after the
                        # first of several resumes and give it the whole batch.
                        uploading = c.execute(
                            "SELECT 1 FROM resumes WHERE created_at > datetime('now', ?) LIMIT 1",
                            (f"-{UPLOAD_SETTLE_MINUTES} minutes",)).fetchone()
                    if has_resume and not uploading:
                        log.info("Scheduled daily run starting")
                        pipeline.run(kind="auto")
        except Exception:
            log.exception("Scheduler error")
        time.sleep(60)


threading.Thread(target=_scheduler, daemon=True).start()

app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
