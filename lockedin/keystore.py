"""Encrypted storage for users' own API keys ("bring your own key"): AI providers and job sources.

How a saved key is protected:

* It is encrypted with AES-256-GCM before it touches the database. The
  ciphertext is bound to its user and provider (authenticated data), so a row
  copied onto another user or provider fails to decrypt.
* The encryption key (the "master key") is never stored next to the database.
  It comes from the LOCKEDIN_MASTER_KEY environment variable when set (for a
  hosted service, inject it from a secrets manager), otherwise from the macOS
  Keychain. A copy of data/ on its own reveals no API key. If neither is
  available, saving a key is refused rather than storing it weakly.
* The plaintext key never goes back to the browser: the API only ever returns
  the provider, the last four characters and dates.
* Keys are checked with the provider before they are saved.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import db

log = logging.getLogger("lockedin.keystore")

# Until LockedIn has accounts, everything belongs to the single local user.
LOCAL_USER = "local"

KEYCHAIN_SERVICE = "LockedIn"
KEYCHAIN_ACCOUNT = "api-key-encryption"
_FORMAT_VERSION = b"\x01"

# Providers users can bring a key for. Add more here as they're supported.
PROVIDERS: dict[str, dict] = {
    "anthropic": {
        "name": "Anthropic (Claude)",
        "pattern": re.compile(r"^sk-ant-[A-Za-z0-9_\-]{20,300}$"),
        "hint": "Starts with sk-ant-",
        "get_key_url": "https://console.anthropic.com/settings/keys",
        "kind": "ai",
    },
    # Saved as "app_id:app_key". Free keys from Adzuna's developer site.
    "adzuna": {
        "name": "Adzuna",
        "pattern": re.compile(r"^[A-Za-z0-9]{4,40}:[A-Za-z0-9]{16,80}$"),
        "hint": "Copy both from your Adzuna dashboard",
        "get_key_url": "https://developer.adzuna.com/signup",
        "kind": "source",
    },
}


class KeyStoreError(Exception):
    """A problem that's safe to show to the user (never contains the key)."""


# --------------------------------------------------------------------------- entitlement

def allowed(settings: dict | None = None) -> bool:
    """Bring-your-own-key is a paid feature. Admins always have it."""
    s = settings or db.get_settings()
    return bool(s.get("admin")) or s.get("plan") == "paid"


# --------------------------------------------------------------------------- master key

_master: bytes | None = None


def _master_key() -> bytes:
    global _master
    if _master is not None:
        return _master
    env = os.environ.get("LOCKEDIN_MASTER_KEY")
    if env:
        key = _decode_master(env)
    else:
        try:
            import keyring
            stored = keyring.get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
            if stored:
                key = _decode_master(stored)
            else:
                key = secrets.token_bytes(32)
                keyring.set_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, base64.urlsafe_b64encode(key).decode())
        except KeyStoreError:
            raise
        except Exception as e:  # no usable keychain on this machine
            log.warning("Keychain unavailable: %s", type(e).__name__)
            raise KeyStoreError("No secure place to keep the encryption key on this computer. "
                                "Set LOCKEDIN_MASTER_KEY to a 32-byte base64 value, then restart.") from None
    _master = key
    return key


def _decode_master(value: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode(value.strip())
    except Exception:
        key = b""
    if len(key) != 32:
        raise KeyStoreError("LOCKEDIN_MASTER_KEY must be 32 random bytes, base64-encoded.")
    return key


def master_key_location() -> str:
    return "the LOCKEDIN_MASTER_KEY environment variable" if os.environ.get("LOCKEDIN_MASTER_KEY") else "your macOS Keychain"


# --------------------------------------------------------------------------- encryption

def _aad(user_id: str, provider: str) -> bytes:
    return f"lockedin:{user_id}:{provider}".encode()


def _encrypt(plaintext: str, user_id: str, provider: str) -> bytes:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_master_key()).encrypt(nonce, plaintext.encode(), _aad(user_id, provider))
    return _FORMAT_VERSION + nonce + ct


def _decrypt(blob: bytes, user_id: str, provider: str) -> str:
    if not blob or blob[:1] != _FORMAT_VERSION:
        raise KeyStoreError("Saved key is in an unknown format. Save it again.")
    try:
        return AESGCM(_master_key()).decrypt(blob[1:13], blob[13:], _aad(user_id, provider)).decode()
    except KeyStoreError:
        raise
    except Exception:
        raise KeyStoreError("Saved key can't be decrypted (the encryption key changed). Save it again.") from None


# --------------------------------------------------------------------------- public API

def normalise(provider: str, key: str) -> str:
    if provider not in PROVIDERS:
        raise KeyStoreError("Unknown provider.")
    key = (key or "").strip()
    if not PROVIDERS[provider]["pattern"].match(key):
        raise KeyStoreError(f"That doesn't look like a valid {PROVIDERS[provider]['name']} {'key pair' if provider == 'adzuna' else 'API key'}. {PROVIDERS[provider]['hint']}.")
    return key


def save(provider: str, key: str, user_id: str = LOCAL_USER) -> dict:
    """Encrypt and store an already-verified key. Returns its public description."""
    key = normalise(provider, key)
    blob = _encrypt(key, user_id, provider)
    with db.connect() as c:
        c.execute(
            "INSERT INTO api_keys(user_id, provider, ciphertext, last4, verified_at) VALUES (?,?,?,?, datetime('now')) "
            "ON CONFLICT(user_id, provider) DO UPDATE SET ciphertext = excluded.ciphertext, last4 = excluded.last4, "
            "created_at = datetime('now'), verified_at = datetime('now')",
            (user_id, provider, blob, key[-4:]),
        )
    return public(user_id).get(provider)


def get(provider: str, user_id: str = LOCAL_USER) -> str | None:
    """The plaintext key, for server-side use only. Never return this from the API."""
    with db.connect() as c:
        row = c.execute("SELECT ciphertext FROM api_keys WHERE user_id = ? AND provider = ?", (user_id, provider)).fetchone()
    return _decrypt(row["ciphertext"], user_id, provider) if row else None


def public(user_id: str = LOCAL_USER) -> dict[str, dict]:
    with db.connect() as c:
        rows = c.execute("SELECT provider, last4, created_at, verified_at FROM api_keys WHERE user_id = ?", (user_id,)).fetchall()
    return {r["provider"]: {"provider": r["provider"], "name": PROVIDERS.get(r["provider"], {}).get("name", r["provider"]),
                            "last4": r["last4"], "saved_at": r["created_at"], "verified_at": r["verified_at"]} for r in rows}


def mark_verified(provider: str, user_id: str = LOCAL_USER) -> None:
    with db.connect() as c:
        c.execute("UPDATE api_keys SET verified_at = datetime('now') WHERE user_id = ? AND provider = ?", (user_id, provider))


def delete(provider: str, user_id: str = LOCAL_USER) -> bool:
    with db.connect() as c:
        return c.execute("DELETE FROM api_keys WHERE user_id = ? AND provider = ?", (user_id, provider)).rowcount > 0
