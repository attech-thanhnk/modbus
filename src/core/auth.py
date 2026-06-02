"""
Authentication helpers for the Smart Shelter web UI.

The project deliberately avoids an auth framework here because the edge IPC
must stay easy to deploy offline. Password verification uses PBKDF2-SHA256,
and browser sessions are compact HMAC-signed cookies.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Optional


ROLE_LEVELS = {
    "viewer": 0,
    "technician": 1,
    "admin": 2,
}

SESSION_COOKIE = "shelter_session"
CSRF_COOKIE = "shelter_csrf"
CSRF_HEADER = "x-csrf-token"
DEFAULT_SESSION_TTL_SECONDS = 12 * 60 * 60


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _auth_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    auth = cfg.get("auth", {})
    return auth if isinstance(auth, dict) else {}


def _secret(cfg: dict[str, Any]) -> str:
    auth = _auth_cfg(cfg)
    return str(
        auth.get("session_secret")
        or os.getenv("SHELTER_AUTH_SECRET")
        or "change-me-local-shelter-secret"
    )


def session_max_age(cfg: dict[str, Any]) -> int:
    auth = _auth_cfg(cfg)
    try:
        return int(auth.get("session_ttl_seconds") or DEFAULT_SESSION_TTL_SECONDS)
    except (TypeError, ValueError):
        return DEFAULT_SESSION_TTL_SECONDS


def cookie_secure(cfg: dict[str, Any]) -> bool:
    auth = _auth_cfg(cfg)
    return bool(auth.get("cookie_secure", False))


def role_allows(actual: str, required: str) -> bool:
    return ROLE_LEVELS.get(actual, -1) >= ROLE_LEVELS.get(required, 999)


def csrf_token() -> str:
    return secrets.token_urlsafe(32)


def _hash_plain_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_password(password: str, iterations: int = 180_000) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    )
    return f"pbkdf2_sha256${iterations}${salt}${_b64e(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash:
        return False
    if stored_hash.startswith("sha256:"):
        expected = stored_hash.split(":", 1)[1]
        return hmac.compare_digest(_hash_plain_sha256(password), expected)
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            _, iter_text, salt, expected = stored_hash.split("$", 3)
            iterations = int(iter_text)
            digest = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                salt.encode("utf-8"),
                iterations,
            )
            return hmac.compare_digest(_b64e(digest), expected)
        except (ValueError, TypeError):
            return False
    return False


# Backward-compatible names for older scripts/configs. Production should use
# hash_password/password_hash and keep allow_legacy_pin disabled.
hash_pin = hash_password
verify_pin = verify_password


def _normal_username(value: str) -> str:
    return str(value or "").strip().lower()


def _accounts(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    auth = _auth_cfg(cfg)
    configured = auth.get("accounts", {})
    accounts: dict[str, dict[str, Any]] = {}
    if isinstance(configured, dict):
        for username, data in configured.items():
            if not isinstance(data, dict):
                continue
            normalized = _normal_username(username)
            role = data.get("role", "viewer")
            if not normalized or role not in ROLE_LEVELS:
                continue
            account = dict(data)
            account["username"] = normalized
            account["role"] = role
            account["name"] = str(account.get("name") or normalized)
            accounts[normalized] = account
    return accounts


def _legacy_users(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    auth = _auth_cfg(cfg)
    configured = auth.get("users", {})
    users: dict[str, dict[str, Any]] = {}
    if isinstance(configured, dict):
        for role, data in configured.items():
            if role not in ROLE_LEVELS or not isinstance(data, dict):
                continue
            user = dict(data)
            user.setdefault("name", role.title())
            users[role] = user
    return users


def authenticate(
    cfg: dict[str, Any],
    username: str = "",
    password: str = "",
    role: str = "",
    pin: str = "",
) -> Optional[dict[str, str]]:
    accounts = _accounts(cfg)
    normalized = _normal_username(username)

    if normalized:
        account = accounts.get(normalized)
        if not account:
            return None
        stored_hash = str(account.get("password_hash") or account.get("pin_hash") or "")
        if not verify_password(password, stored_hash):
            return None
        return {
            "username": normalized,
            "role": str(account["role"]),
            "name": str(account.get("name") or normalized),
            "csrf_token": csrf_token(),
        }

    auth = _auth_cfg(cfg)
    if not bool(auth.get("allow_legacy_pin", False)):
        return None

    legacy_role = role if role in ROLE_LEVELS else "viewer"
    user = _legacy_users(cfg).get(legacy_role)
    if not user:
        return None

    if legacy_role == "viewer" and not pin:
        ok = True
    elif "pin_hash" in user:
        ok = verify_password(pin, str(user.get("pin_hash") or ""))
    else:
        ok = hmac.compare_digest(str(user.get("pin") or ""), pin)

    if not ok:
        return None
    return {
        "username": legacy_role,
        "role": legacy_role,
        "name": str(user.get("name") or legacy_role.title()),
        "csrf_token": csrf_token(),
    }


def create_session(user: dict[str, str], cfg: dict[str, Any]) -> str:
    now = int(time.time())
    payload = {
        "username": user.get("username") or user["role"],
        "role": user["role"],
        "name": user["name"],
        "csrf_token": user.get("csrf_token") or csrf_token(),
        "iat": now,
        "exp": now + session_max_age(cfg),
        "nonce": secrets.token_urlsafe(12),
    }
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_secret(cfg).encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64e(sig)}"


def _anonymous() -> dict[str, str]:
    return {
        "authenticated": False,
        "username": "anonymous",
        "role": "viewer",
        "name": "Viewer",
        "csrf_token": "",
    }


def read_session(token: Optional[str], cfg: dict[str, Any]) -> dict[str, str]:
    if not token or "." not in token:
        return _anonymous()
    body, sig = token.rsplit(".", 1)
    expected = hmac.new(_secret(cfg).encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(_b64e(expected), sig):
        return _anonymous()
    try:
        payload = json.loads(_b64d(body).decode("utf-8"))
    except (ValueError, TypeError):
        return _anonymous()
    if int(payload.get("exp") or 0) < int(time.time()):
        return _anonymous()
    role = payload.get("role") if payload.get("role") in ROLE_LEVELS else "viewer"
    return {
        "authenticated": True,
        "username": str(payload.get("username") or role),
        "role": role,
        "name": str(payload.get("name") or role.title()),
        "csrf_token": str(payload.get("csrf_token") or ""),
    }
