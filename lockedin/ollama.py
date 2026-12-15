"""Local AI through Ollama (free, private: nothing leaves this Mac).

LockedIn talks to Ollama's local server (127.0.0.1:11434). If Ollama is
installed but not running, LockedIn starts it. Models are downloaded through
Ollama on request (Settings → AI scoring).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

log = logging.getLogger("lockedin.ollama")

DEFAULT_MODEL = "gemma4:12b"
RECOMMENDED = [
    {"name": "gemma4:12b", "size": "7.7 GB", "note": "Recommended: reads whole postings well, fits in 16 GB+ of memory"},
]
MODEL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._\-/]{0,80}(:[a-z0-9._\-]{1,40})?$")


def _base() -> str:
    host = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434").strip()
    if not host.startswith("http"):
        host = "http://" + host
    return host.rstrip("/").replace("0.0.0.0", "127.0.0.1")


def binary() -> str | None:
    for p in (shutil.which("ollama"), "/opt/homebrew/bin/ollama", "/usr/local/bin/ollama",
              "/Applications/Ollama.app/Contents/Resources/ollama"):
        if p and Path(p).exists():
            return p
    return None


# --------------------------------------------------------------------------- server

_start_lock = threading.Lock()
_last_start_attempt = 0.0


def running() -> bool:
    try:
        return httpx.get(f"{_base()}/api/version", timeout=1.5).status_code == 200
    except httpx.HTTPError:
        return False


def ensure_running(wait: float = 20.0) -> bool:
    """Start `ollama serve` if it's installed but not running. True once it answers."""
    global _last_start_attempt
    if running():
        return True
    exe = binary()
    if not exe:
        return False
    with _start_lock:
        if running():
            return True
        if time.time() - _last_start_attempt > 30:
            _last_start_attempt = time.time()
            log.info("Starting Ollama (%s serve)", exe)
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        deadline = time.time() + wait
        while time.time() < deadline:
            if running():
                return True
            time.sleep(0.5)
    return False


# --------------------------------------------------------------------------- models

_models_cache: tuple[float, list[dict]] = (0.0, [])
_caps_cache: dict[str, list[str]] = {}


def models(fresh: bool = False) -> list[dict]:
    global _models_cache
    if not fresh and time.time() - _models_cache[0] < 10:
        return _models_cache[1]
    try:
        r = httpx.get(f"{_base()}/api/tags", timeout=3)
        r.raise_for_status()
        out = [{"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1)} for m in r.json().get("models", [])]
    except httpx.HTTPError:
        out = []
    _models_cache = (time.time(), out)
    return out


def has_model(name: str) -> bool:
    names = {m["name"] for m in models()}
    return name in names or (":" not in name and f"{name}:latest" in names)


def capabilities(name: str) -> list[str]:
    if name not in _caps_cache:
        try:
            r = httpx.post(f"{_base()}/api/show", json={"model": name}, timeout=5)
            _caps_cache[name] = r.json().get("capabilities", []) if r.status_code == 200 else []
        except httpx.HTTPError:
            return []
    return _caps_cache[name]


def status(model: str) -> dict:
    if not binary() and not running():
        return {"available": False, "running": False, "installed": False,
                "reason": "Ollama isn't installed. Get it from ollama.com, then pick a model here."}
    up = running()
    if not up:
        # LockedIn starts it when needed; we can't list models until then.
        return {"available": True, "running": False, "installed": None, "model": model,
                "reason": None, "note": "Ollama starts automatically when a batch runs."}
    if not has_model(model):
        return {"available": False, "running": True, "installed": False, "model": model,
                "reason": f"The model {model} isn't downloaded yet. Download it in Settings."}
    return {"available": True, "running": True, "installed": True, "model": model, "reason": None}


# --------------------------------------------------------------------------- downloads

pull_progress: dict = {}
_pull_lock = threading.Lock()


def start_pull(name: str) -> bool:
    if not MODEL_NAME_RE.match(name):
        raise ValueError("That isn't a valid model name.")
    with _pull_lock:
        if pull_progress.get("active"):
            return False
        pull_progress.clear()
        pull_progress.update(active=True, model=name, status="starting", completed=0, total=0, error=None)
    threading.Thread(target=_pull, args=(name,), daemon=True).start()
    return True


def _pull(name: str) -> None:
    try:
        if not ensure_running():
            raise RuntimeError("Couldn't start Ollama.")
        with httpx.stream("POST", f"{_base()}/api/pull", json={"model": name, "stream": True}, timeout=None) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get("error"):
                    raise RuntimeError(msg["error"])
                pull_progress.update(status=msg.get("status", ""), completed=msg.get("completed", pull_progress["completed"]),
                                     total=msg.get("total", pull_progress["total"]))
        pull_progress.update(status="done")
        models(fresh=True)
    except Exception as e:
        pull_progress.update(status="error", error=str(e)[:200])
        log.warning("Model download failed: %s", e)
    finally:
        pull_progress["active"] = False


# --------------------------------------------------------------------------- generation

class OllamaError(Exception):
    pass


def chat_json(model: str, system: str, user: str, schema: type[BaseModel], num_ctx: int = 16384,
              timeout: float = 300.0) -> BaseModel | None:
    """One structured answer from a local model, or None if it didn't produce valid output."""
    if not ensure_running():
        raise OllamaError("Ollama isn't running and couldn't be started.")
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "format": schema.model_json_schema(),
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0.2, "num_ctx": num_ctx},
    }
    if "thinking" in capabilities(model):
        body["think"] = False  # faster; the schema keeps answers structured
    try:
        r = httpx.post(f"{_base()}/api/chat", json=body, timeout=timeout)
    except httpx.HTTPError as e:
        raise OllamaError(f"Couldn't reach Ollama: {type(e).__name__}") from None
    if r.status_code != 200:
        try:
            detail = r.json().get("error", "")
        except ValueError:
            detail = r.text[:200]
        raise OllamaError(f"Ollama error {r.status_code}: {detail[:200]}")
    content = r.json().get("message", {}).get("content", "")
    try:
        return schema.model_validate_json(content)
    except ValidationError:
        log.warning("Local model returned output that didn't fit the schema")
        return None
