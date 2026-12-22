"""A run: fetch postings, filter, score against every resume, deliver the best N as one batch."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from . import ai, db, matcher, requirements, semantic, sources

log = logging.getLogger("lockedin.pipeline")

_run_lock = threading.Lock()
progress = {"running": False, "stage": "idle", "detail": "", "last": None}


def _set(stage: str, detail: str = ""):
    progress.update(stage=stage, detail=detail)
    log.info("%s %s", stage, detail)


def dedupe_key(company: str, title: str) -> str:
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return f"{norm(company)}|{norm(title)}"


def delivered_on(day: str) -> int:
    with db.connect() as c:
        return c.execute("SELECT COUNT(*) FROM matches WHERE batch_date = ?", (day,)).fetchone()[0]


def start_background(force_ai: bool | None = None, kind: str = "manual") -> bool:
    """Kick off a run in a thread. Returns False if one is already running."""
    if progress["running"]:
        return False
    threading.Thread(target=run, kwargs={"force_ai": force_ai, "kind": kind}, daemon=True).start()
    return True


def run(force_ai: bool | None = None, kind: str = "auto") -> dict:
    if not _run_lock.acquire(blocking=False):
        return {"ok": False, "message": "A run is already in progress."}
    progress.update(running=True, stage="starting", detail="")
    today = date.today().isoformat()
    with db.connect() as c:
        run_id = c.execute("INSERT INTO runs(run_date, kind) VALUES (?, ?)", (today, kind)).lastrowid
    try:
        result = _run(today, force_ai)
        status = "ok"
    except Exception as e:  # report, don't crash the server
        log.exception("Run failed")
        result = {"ok": False, "message": f"Run failed: {e}"}
        status = "error"
    with db.connect() as c:
        c.execute("UPDATE runs SET finished_at = datetime('now'), status = ?, message = ? WHERE id = ?",
                  (status, json.dumps(result), run_id))
    progress.update(running=False, stage="idle", detail="", last=result)
    _run_lock.release()
    return result


MAX_SEARCHES = 30


def search_queries(resumes: list[dict]) -> list[str]:
    """Every target title of every resume, once each ("Full-Stack" and "Full Stack" count as one)."""
    seen, out = set(), []
    for r in resumes:
        for q in r["target_titles"] or r["keywords"][:2]:
            key = re.sub(r"\(.*?\)", "", q.lower())
            key = re.sub(r"[^a-z0-9+#]+", "", key)
            if key and key not in seen:
                seen.add(key)
                out.append(re.sub(r"\s*\(.*?\)\s*", " ", q).strip())
    return out[:MAX_SEARCHES]


def _run(today: str, force_ai: bool | None) -> dict:
    settings = db.get_settings()
    with db.connect() as c:
        resumes = [db.row_to_resume(r) for r in c.execute("SELECT * FROM resumes WHERE active = 1")]
    if not resumes:
        return {"ok": False, "message": "Upload at least one resume first."}

    # Admins get a full batch every run. Otherwise the batch size is a daily cap.
    remaining = int(settings["daily_limit"])
    if not settings["admin"]:
        remaining -= delivered_on(today)
        if remaining <= 0:
            return {"ok": True, "added": 0, "message": f"Today's limit of {settings['daily_limit']} is already filled."}

    # 1. Fetch ---------------------------------------------------------------
    queries = search_queries(resumes)
    _set("fetching", f"{len(queries)} searches across {sum(settings['sources'].values())} sources")
    jobs, report = sources.fetch_all(settings, queries)
    fetched = len(jobs)
    db.set_meta("last_fetch", {"days": int(settings["max_age_days"]), "at": datetime.now(timezone.utc).isoformat()})

    # 2. Store and filter ----------------------------------------------------
    _set("filtering", f"{len(jobs)} postings fetched")
    jobs = _store(jobs)
    jobs = _drop_adzuna_copies(_filter(jobs, settings))
    fresh = len(jobs)
    jobs = _newest(jobs, int(settings["max_postings"]))

    # 3. Score every posting against every resume, free and fast:
    #    keywords + meaning-based titles/synonyms + hard requirements (years, degree, clearance...)
    _set("scoring", f"{len(jobs)} new postings to compare with {len(resumes)} resume(s)")
    indexes = [matcher.ResumeIndex.build(r) for r in resumes]
    by_id = {r["id"]: r for r in resumes}
    facts = {r["id"]: requirements.parse_resume(r["text"]) for r in resumes}
    rvecs, title_vecs = {}, None
    if semantic.available() and jobs:
        _set("scoring", f"Matching {len(jobs)} job titles by meaning")
        rvecs = {r["id"]: semantic.ResumeVectors(r) for r in resumes}
        title_vecs = semantic.title_vectors([j["title"] for j in jobs])
    hidden: Counter = Counter()
    best: dict[str, dict] = {}
    for n, job in enumerate(jobs):
        reqs = requirements.parse_posting(job["title"], job["description"])
        terms = matcher.job_terms(job["title"], job["description"])
        scored = []
        for ix in indexes:
            rv = rvecs.get(ix.id)
            ks = matcher.score(ix, job, terms,
                               title_sem=rv.title_similarity(title_vecs[n]) if rv else None,
                               rescue=rv.rescue if rv else None)
            cmp = requirements.compare(reqs, facts[ix.id], settings)
            scored.append((max(0, min(100, round(ks.score + cmp["adjust"]))), ks, cmp, ix))
        final, ks, cmp, ix = max(scored, key=lambda p: p[0])
        if cmp["hide"]:
            hidden[cmp["hide"]] += 1
            continue
        summary = ks.summary + ("".join(" " + r for r in cmp["reasons"]))
        cand = {"job": job, "resume_id": ix.id, "score": final, "summary": summary, "reqs": reqs,
                "flags": cmp["flags"], "matched": ks.matched, "missing": ks.missing, "method": "keywords",
                "alts": sorted(((sc, i.id) for sc, _, _, i in scored if i.id != ix.id), reverse=True)}
        prev = best.get(job["dedupe_key"])
        if prev is None or cand["score"] > prev["score"]:
            best[job["dedupe_key"]] = cand
    ranked = sorted(best.values(), key=lambda c: (c["score"], c["job"]["posted_at"] or ""), reverse=True)

    # 4. The AI reads the whole posting for the best candidates -------------------
    ai_status = ai.status(settings)
    ai_note = None
    if force_ai is False or ai_status["provider"] == "off":
        pass
    elif ai_status["available"] and ranked:
        shortlist = ranked[: remaining * max(1, int(settings["ai_candidates_multiplier"]))]
        ai_note = _ai_rescore(shortlist, by_id, facts, settings, ai_status)
        for c in ranked:
            if c.get("hide"):
                hidden[c["hide"]] += 1
        ranked = [c for c in ranked if not c.get("hide")]
    else:
        ai_note = ai_status.get("reason")

    # 5. Deliver the top N ---------------------------------------------------
    # AI scores and pre-scores aren't on the same scale, so anything the AI read
    # ranks first; pre-scored postings just fill leftover slots.
    min_score = int(settings["min_score"])
    order = lambda c: (c["method"] in ("ai", "local"), c["score"], c["job"]["posted_at"] or "")
    picks = sorted((c for c in ranked if c["score"] >= min_score), key=order, reverse=True)[:remaining]
    with db.connect() as c:
        for p in picks:
            if p["job"]["source"] == "adzuna":  # only a short summary was available to score
                p["flags"] = p["flags"] + [{"text": "Summary only", "kind": "info"}]
            c.execute(
                "INSERT OR IGNORE INTO matches(job_id, resume_id, batch_date, score, method, summary, matched, missing, flags) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (p["job"]["id"], p["resume_id"], today, p["score"], p["method"], p["summary"],
                 json.dumps(p["matched"]), json.dumps(p["missing"]), json.dumps(p["flags"])),
            )

    msg = f"Added {len(picks)} posting(s). {fetched} fetched, {fresh} new, recent and matching your filters."
    if len(jobs) < fresh:
        msg += f" Went through the newest {len(jobs)}."
    if hidden:
        msg += " Hidden: " + ", ".join(f"{n} {why}" for why, n in hidden.most_common()) + "."
    if len(picks) < remaining:
        msg += f" Only {len(picks)} scored {min_score}% or higher; lower the minimum score or add searches/boards for more."
    return {"ok": True, "added": len(picks), "fetched": fetched, "fresh": fresh,
            "sources": report, "ai": ai_note, "message": msg}


def _store(jobs: list[dict]) -> list[dict]:
    """Insert new postings; return them with database ids."""
    with db.connect() as c:
        for j in jobs:
            j["dedupe_key"] = dedupe_key(j["company"], j["title"])
            c.execute(
                "INSERT INTO jobs(source, external_id, dedupe_key, title, company, location, remote, url, apply_url, description, posted_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source, external_id) DO UPDATE SET "
                "title=excluded.title, description=excluded.description, apply_url=excluded.apply_url, location=excluded.location",
                (j["source"], j["external_id"], j["dedupe_key"], j["title"], j["company"], j["location"],
                 None if j["remote"] is None else int(j["remote"]), j["url"], j["apply_url"], j["description"], j["posted_at"]),
            )
            j["id"] = c.execute("SELECT id FROM jobs WHERE source = ? AND external_id = ?",
                                (j["source"], j["external_id"])).fetchone()[0]
    return jobs


def _terms(value: str) -> list[str]:
    return [t.strip().lower() for t in (value or "").split(",") if t.strip()]


def _filter(jobs: list[dict], settings: dict) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(settings["max_age_days"]))
    locs = _terms(settings["locations"])
    excl = _terms(settings["exclude_title_words"])
    with db.connect() as c:
        seen_ids = {r[0] for r in c.execute("SELECT job_id FROM matches")}
        seen_keys = {r[0] for r in c.execute("SELECT j.dedupe_key FROM matches m JOIN jobs j ON j.id = m.job_id")}
    out = []
    for j in jobs:
        if j["id"] in seen_ids or j["dedupe_key"] in seen_keys:
            continue  # already delivered on an earlier day
        if not j["posted_at"] or datetime.fromisoformat(j["posted_at"]) < cutoff:
            continue
        loc = (j["location"] or "").lower()
        is_remote = bool(j["remote"]) or "remote" in loc
        if settings["remote_only"] and not is_remote:
            continue
        if locs and not any(t in loc or (t == "remote" and is_remote) for t in locs):
            continue
        title = j["title"].lower()
        if excl and any(re.search(rf"\b{re.escape(w)}\b", title) for w in excl):
            continue
        out.append(j)
    return out


def _drop_adzuna_copies(jobs: list[dict]) -> list[dict]:
    """Adzuna often lists a posting a company board also has. Keep the board's copy: it has the full text."""
    full = {j["dedupe_key"] for j in jobs if j["source"] != "adzuna"}
    return [j for j in jobs if j["source"] != "adzuna" or j["dedupe_key"] not in full]


def _newest(jobs: list[dict], limit: int) -> list[dict]:
    if limit <= 0 or len(jobs) <= limit:
        return jobs
    return sorted(jobs, key=lambda j: j["posted_at"] or "", reverse=True)[:limit]


DEFAULT_AI_SECONDS = {"ollama": 30.0, "anthropic": 1.5}  # per posting, until a run measures it


def preview(settings: dict) -> dict:
    """What a batch with these settings would go through, counted from the postings already saved."""
    with db.connect() as c:
        rows = c.execute("SELECT id, source, dedupe_key, title, location, remote, posted_at FROM jobs "
                         "WHERE posted_at IS NOT NULL").fetchall()
    jobs = _drop_adzuna_copies(_filter([dict(r) for r in rows], settings))
    pool = len({j["dedupe_key"] for j in jobs})
    limit = int(settings["max_postings"])
    considered = min(pool, limit) if limit > 0 else pool

    last = db.get_meta("last_fetch") or {"days": int(db.get_settings()["max_age_days"]), "at": None}
    batch = int(settings["daily_limit"])
    st = ai.status(settings)
    reads, minutes = 0, None
    if st["provider"] != "off" and st["available"]:
        reads = min(considered, batch * max(1, int(settings["ai_candidates_multiplier"])))
        key = f"{st['provider']}:{st.get('model', '')}"
        pace = (db.get_meta("ai_pace") or {}).get(key) or DEFAULT_AI_SECONDS.get(st["provider"], 5.0)
        minutes = max(1, round(reads * pace / 60)) if reads else 0
    return {
        "pool": pool, "considered": considered, "batch": batch,
        "at_least": int(settings["max_age_days"]) > int(last["days"]),
        "fetched_days": last["days"], "fetched_at": last["at"],
        "ai": st.get("short") if reads else None, "ai_reads": reads, "ai_minutes": minutes,
    }


def _ai_rescore(shortlist: list[dict], resumes: dict[int, dict], facts: dict[int, dict],
                settings: dict, ai_status: dict) -> str | None:
    """Replace pre-scores with the AI's reading of the whole posting. If the runner-up
    resume was close, the AI judges it too. Results are cached per posting, resume and model."""
    local = ai_status["provider"] == "ollama"
    name = ai_status.get("short") or "AI"
    model_key = f"{ai_status['provider']}:{ai_status.get('model', '')}"
    done, errors, started = [0], [], time.time()
    read_new = [0]  # postings the model actually had to read (not cached), for the speed estimate

    def cached(job_id, rid):
        with db.connect() as c:
            row = c.execute("SELECT result FROM ai_scores WHERE job_id = ? AND resume_id = ? AND model = ?",
                            (job_id, rid, model_key)).fetchone()
        return ai.JobScore.model_validate_json(row["result"]) if row else None

    def work(cand):
        # Also judge the runner-up resume when it's close (tighter for a slow local model).
        close = 3 if local else 8
        ids = [cand["resume_id"]] + [rid for sc, rid in cand["alts"][:1] if cand["score"] - sc <= close]
        results, counted = [], False
        for rid in ids:
            res = cached(cand["job"]["id"], rid)
            if res is None:
                if not counted:
                    read_new[0] += 1
                    counted = True
                try:
                    res = ai.score_job(resumes[rid]["text"], cand["job"], facts[rid])
                except Exception as e:
                    errors.append(f"{type(e).__name__}: {e}")
                    res = None
                if res is not None:
                    with db.connect() as c:
                        c.execute("INSERT OR REPLACE INTO ai_scores(job_id, resume_id, model, result) VALUES (?,?,?,?)",
                                  (cand["job"]["id"], rid, model_key, res.model_dump_json()))
            if res:
                results.append((res, rid))
        if results:
            res, rid = max(results, key=lambda p: p[0].score)
            reqs = dict(cand["reqs"])
            # The AI read the whole posting: fill in what the pattern reader missed.
            if reqs.get("years_min") is None and res.years_required:
                reqs["years_min"] = float(res.years_required)
            if not reqs.get("degree") and res.degree_required and res.degree_required != "none":
                reqs["degree"] = res.degree_required
            cmp = requirements.compare(reqs, facts[rid], settings)
            cand.update(score=res.score, summary=res.summary, matched=res.matched[:8], missing=res.missing[:5],
                        method="local" if local else "ai", resume_id=rid, flags=cmp["flags"], hide=cmp["hide"])
        done[0] += 1
        left = len(shortlist) - done[0]
        eta = ""
        if local and left:
            per = (time.time() - started) / done[0]
            eta = f" · about {max(1, round(per * left / 60))} min left"
        _set("ai", f"{name} read {done[0]} of {len(shortlist)} postings{eta}")

    _set("ai", f"{name} is reading {len(shortlist)} postings")
    with ThreadPoolExecutor(max_workers=1 if local else 4) as pool:  # a local model is fastest one at a time
        list(pool.map(work, shortlist))
    if read_new[0] >= 3 and not errors:
        pace = db.get_meta("ai_pace") or {}
        pace[model_key] = round((time.time() - started) / read_new[0], 1)
        db.set_meta("ai_pace", pace)
    if errors:
        return f"{name} couldn't score {len(errors)} posting(s); those kept their pre-scores. First error: {errors[0][:160]}"
    return None
