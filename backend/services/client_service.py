"""Client service: pairing logic, token management, scope validation.

Security design
~~~~~~~~~~~~~~~
- Token: 256-bit random, stored as SHA-256(token), constant-time compare.
- Pairing code: HMAC-SHA256 with ephemeral key (invalidates on restart).
- Scopes: projects:read, projects:write, sources:write, jobs:write,
  results:read, models:admin, admin.
"""

import hashlib
import hmac as _hmac
import json
import secrets
import time

# ─── Ephemeral HMAC key (regenerated on every process start) ────────────────
_EPHEMERAL_KEY: bytes = secrets.token_bytes(32)

# ─── Scope constants ─────────────────────────────────────────────────────────
VALID_SCOPES = frozenset({
    "projects:read",
    "projects:write",
    "sources:write",
    "jobs:write",
    "results:read",
    "models:admin",
    "admin",
})

# ─── Rate limiter (in-memory, per source) ────────────────────────────────────
RATE_LIMIT_WINDOW: int = 60   # seconds
RATE_LIMIT_MAX: int = 5       # max pairing codes per window
_rate_limit_store: dict = {}  # source -> [timestamps]


def reset_rate_limits():
    """Clear the in-memory rate-limit store (test helper)."""
    _rate_limit_store.clear()


# ─── Token helpers ───────────────────────────────────────────────────────────

def generate_token() -> str:
    """Return a 256-bit random bearer token (URL-safe base64, 43 chars)."""
    return secrets.token_urlsafe(32)


def compute_token_hash(token: str) -> str:
    """SHA-256 hex digest of the raw token (for storage)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_token(raw_token: str, stored_hash: str) -> bool:
    """Constant-time comparison of raw token against stored hash."""
    computed = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    return _hmac.compare_digest(computed, stored_hash)


# ─── Pairing-code helpers ────────────────────────────────────────────────────

def generate_pairing_code() -> str:
    """Return a random pairing code (192-bit, URL-safe base64, 32 chars)."""
    return secrets.token_urlsafe(24)


def compute_code_hash(code: str) -> str:
    """HMAC-SHA256 of the code with the ephemeral key."""
    return _hmac.new(_EPHEMERAL_KEY, code.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_pairing_code(raw_code: str, stored_hash: str) -> bool:
    """Constant-time verify of a pairing code against its stored HMAC hash."""
    computed = _hmac.new(_EPHEMERAL_KEY, raw_code.encode("utf-8"), hashlib.sha256).hexdigest()
    return _hmac.compare_digest(computed, stored_hash)


# ─── Scope validation ────────────────────────────────────────────────────────

def validate_scopes(required: str, granted: list) -> bool:
    """Return True if *required* is in *granted*, or if 'admin' is granted."""
    if "admin" in granted:
        return True
    return required in granted


# ─── Rate limiting ───────────────────────────────────────────────────────────

def check_rate_limit(source: str) -> bool:
    """Return True if the source is within the rate limit, False otherwise."""
    now = time.time()
    timestamps = _rate_limit_store.get(source, [])
    timestamps = [t for t in timestamps if now - t < RATE_LIMIT_WINDOW]
    if len(timestamps) >= RATE_LIMIT_MAX:
        return False
    timestamps.append(now)
    _rate_limit_store[source] = timestamps
    return True


# ─── Idempotency body hash ──────────────────────────────────────────────────

def compute_body_hash(body_dict: dict) -> str:
    """SHA-256 of a canonically-serialised JSON body (sorted keys)."""
    stable = json.dumps(body_dict, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()
