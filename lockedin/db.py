"""SQLite storage for resumes, jobs, daily batches and settings."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RESUME_DIR = DATA_DIR / "resumes"
DB_PATH = DATA_DIR / "lockedin.db"

_lock = threading.Lock()

DEFAULT_SETTINGS = {
    "daily_limit": 10,             # postings per batch; the automatic daily run delivers one batch
    # Admin: "Find jobs now" always delivers another full batch, as often as you like.
    # Turn off to cap each day at daily_limit in total (e.g. a limit for a paid plan).
    "admin": True,
    # "free" or "paid". Paid plans can use their own AI provider key (admins always can).
    "plan": "free",
    "max_age_days": 7,             # ignore postings older than this
    "max_postings": 0,             # only the newest N postings that pass the filters (0 = all)
    "min_score": 40,               # never deliver anything scoring below this
    "locations": "",               # comma list; a posting must mention one (blank = anywhere)
    "remote_only": False,
    "exclude_title_words": "",     # comma list, e.g. "senior, principal, director"
    "run_time": "07:00",           # local time for the automatic daily run
    "auto_run": True,
    "use_ai": True,                # legacy; ai_provider decides now
    "ai_provider": "ollama",       # "ollama" (local, free), "anthropic" (Claude, your key) or "off"
    "ollama_model": "gemma4:12b",
    "ai_max_reads": 100,          # the AI reads best-first until the batch is full, at most this many new postings
    "max_years_gap": 3,            # hide postings asking for more than this many years beyond yours
    "needs_sponsorship": False,    # hide postings that say they don't sponsor visas
    "has_clearance": False,        # don't penalise postings that need a security clearance
    "sources": {
        "remotive": True,
        "jobicy": True,
        "arbeitnow": False,
        "greenhouse": True,
        "lever": True,
        "ashby": True,
        "smartrecruiters": True,
        "workable": True,
        "adzuna": True,            # used once you save your free Adzuna keys
    },
    "adzuna_pages": 2,             # pages of 50 per search; free keys allow ~250 calls a day
    # Company job boards. These link straight to the company's own application form.
    "company_list": True,          # LockedIn's built-in list of companies (companies.py)
    "greenhouse_boards": "",       # your own extra boards (ATS slugs), comma-separated
    "lever_boards": "",
    "ashby_boards": "",
    "smartrecruiters_boards": "",
    "workable_boards": "",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS resumes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    text TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '[]',
    target_titles TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT,
    remote INTEGER,
    url TEXT NOT NULL,
    apply_url TEXT NOT NULL,
    description TEXT NOT NULL,
    posted_at TEXT,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe_key);
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    resume_id INTEGER NOT NULL REFERENCES resumes(id) ON DELETE CASCADE,
    batch_date TEXT NOT NULL,
    score INTEGER NOT NULL,
    method TEXT NOT NULL,
    summary TEXT NOT NULL,
    matched TEXT NOT NULL DEFAULT '[]',
    missing TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    status_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(job_id)
);
CREATE INDEX IF NOT EXISTS matches_date ON matches(batch_date);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    message TEXT,
    kind TEXT NOT NULL DEFAULT 'auto'  -- 'auto' (scheduler) or 'manual' (Find jobs now)
);
-- AI scores, cached so later batches don't re-read the same posting with the same model.
CREATE TABLE IF NOT EXISTS ai_scores (
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    resume_id INTEGER NOT NULL REFERENCES resumes(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (job_id, resume_id, model)
);
-- Users' own AI provider keys, AES-GCM encrypted (see keystore.py). Never store plaintext here.
CREATE TABLE IF NOT EXISTS api_keys (
    user_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    ciphertext BLOB NOT NULL,
    last4 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    verified_at TEXT,
    PRIMARY KEY (user_id, provider)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def init() -> None:
    RESUME_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(runs)")}
        if "kind" not in cols:  # databases made before runs had a kind
            c.execute("ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'auto'")
        mcols = {r[1] for r in c.execute("PRAGMA table_info(matches)")}
        if "flags" not in mcols:  # requirement flags shown on each card
            c.execute("ALTER TABLE matches ADD COLUMN flags TEXT NOT NULL DEFAULT '[]'")


@contextmanager
def connect():
    with _lock:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA secure_delete = ON")  # overwrite deleted rows (e.g. a removed API key)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def get_settings() -> dict:
    with connect() as c:
        rows = c.execute("SELECT key, value FROM settings").fetchall()
    stored = {r["key"]: json.loads(r["value"]) for r in rows}
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    for k, v in stored.items():
        if k == "sources" and isinstance(v, dict):
            merged["sources"].update({s: on for s, on in v.items() if s in merged["sources"]})
        elif k in merged:
            merged[k] = v
    return merged


def save_settings(values: dict) -> dict:
    current = get_settings()
    with connect() as c:
        for k, v in values.items():
            if k not in DEFAULT_SETTINGS:
                continue
            if k == "sources" and isinstance(v, dict):
                v = {**current["sources"], **v}
            c.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, json.dumps(v)),
            )
    return get_settings()


# Facts the app records about itself (last fetch, AI speed). Stored beside the settings,
# under keys starting with "_", which get_settings and save_settings never touch.
def get_meta(key: str, default=None):
    with connect() as c:
        row = c.execute("SELECT value FROM settings WHERE key = ?", ("_" + key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_meta(key: str, value) -> None:
    with connect() as c:
        c.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("_" + key, json.dumps(value)))


def row_to_resume(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["keywords"] = json.loads(d["keywords"])
    d["target_titles"] = json.loads(d["target_titles"])
    d["active"] = bool(d["active"])
    return d
