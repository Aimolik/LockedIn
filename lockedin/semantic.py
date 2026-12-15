"""Meaning-based matching with a small local embedding model (free, runs on this Mac).

Keyword matching only sees exact words. Embeddings turn text into numbers so
that things meaning the same land close together. Measured on real postings,
this small model is sharp for short phrases ("Software Developer" ~ "Software
Engineer": 0.89, "data analysis" ~ "data analytics": 0.88, unrelated ~0.50)
but too blunt to judge whole requirement lists (it scored engineering and sales
postings almost the same against a software resume), so it's used for:

  * title similarity: is the posting's title close to one of the resume's target titles?
  * skill rescue: a "missing" skill counts as shown if the resume has a near-synonym.

The deep read of the whole posting is the AI provider's job (ai.py).
The model (BAAI/bge-small-en-v1.5, ~130 MB) downloads once into data/models.
"""
from __future__ import annotations

import logging
import threading

import numpy as np

from . import db

log = logging.getLogger("lockedin.semantic")

MODEL_NAME = "BAAI/bge-small-en-v1.5"
MODEL_DIR = db.DATA_DIR / "models"
DIM = 384

_model = None
_model_lock = threading.Lock()
_load_error: str | None = None
_cache: dict[str, np.ndarray] = {}
_cache_lock = threading.Lock()

# Raw cosine similarity: ~0.50 unrelated, ~0.85+ same meaning.
LOW, HIGH = 0.60, 0.86


def status() -> dict:
    if _load_error:
        return {"available": False, "reason": _load_error}
    return {"available": True, "model": MODEL_NAME}


def _get_model():
    global _model, _load_error
    if _model is not None or _load_error:
        return _model
    with _model_lock:
        if _model is None and not _load_error:
            try:
                from fastembed import TextEmbedding
                MODEL_DIR.mkdir(parents=True, exist_ok=True)
                _model = TextEmbedding(MODEL_NAME, cache_dir=str(MODEL_DIR))
                log.info("Loaded embedding model %s", MODEL_NAME)
            except Exception as e:  # e.g. offline on the very first run
                _load_error = f"Meaning-based matching is off: couldn't load the embedding model ({type(e).__name__})."
                log.warning("%s %s", _load_error, e)
    return _model


def available() -> bool:
    return _get_model() is not None


def embed(texts: list[str]) -> np.ndarray:
    """Unit-length vectors for short texts, cached in memory."""
    if not texts:
        return np.zeros((0, DIM), dtype=np.float32)
    model = _get_model()
    if model is None:
        return np.zeros((len(texts), DIM), dtype=np.float32)
    keys = [t.strip().lower() for t in texts]
    with _cache_lock:
        todo = list(dict.fromkeys(k for k in keys if k not in _cache))
    if todo:
        vecs = np.array(list(model.embed(todo, batch_size=128)), dtype=np.float32)
        vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)
        with _cache_lock:
            for k, v in zip(todo, vecs):
                _cache[k] = v
            if len(_cache) > 50000:  # keep memory bounded
                for k in list(_cache)[:10000]:
                    _cache.pop(k, None)
    with _cache_lock:
        return np.array([_cache[k] for k in keys])


def scaled(sim: float) -> float:
    """Raw cosine similarity -> 0..1 (unrelated .. same meaning)."""
    return float(np.clip((sim - LOW) / (HIGH - LOW), 0.0, 1.0))


class ResumeVectors:
    def __init__(self, resume: dict):
        self.id = resume["id"]
        self.titles = [t for t in resume.get("target_titles", []) if t][:8]
        self.title_vecs = embed(self.titles)
        self.keywords = [k for k in resume.get("keywords", []) if k][:40]
        self.kw_vecs = embed(self.keywords)

    def title_similarity(self, job_title_vec: np.ndarray) -> tuple[float, str | None]:
        if not len(self.titles):
            return 0.0, None
        sims = self.title_vecs @ job_title_vec
        i = int(np.argmax(sims))
        return scaled(float(sims[i])), self.titles[i]

    def rescue(self, missing: list[str], threshold: float = 0.84) -> dict[str, str]:
        """{missing_skill: resume_keyword} where the resume shows a near-synonym."""
        if not missing or not len(self.keywords):
            return {}
        sims = embed(missing) @ self.kw_vecs.T
        out = {}
        for i, term in enumerate(missing):
            j = int(np.argmax(sims[i]))
            if sims[i, j] >= threshold and self.keywords[j].lower() != term.lower():
                out[term] = self.keywords[j]
        return out


def title_vectors(titles: list[str]) -> np.ndarray:
    return embed(titles)
