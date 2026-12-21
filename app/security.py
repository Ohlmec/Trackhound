"""UI password (set in .env or on the Settings page) and forged-request protection."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from urllib.parse import urlsplit

ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def check_hash(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def basic_password(header: str) -> str | None:
    """The password from an HTTP basic auth header (any user name), or None."""
    scheme, _, value = (header or "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        _user, _, password = base64.b64decode(value).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    return password


class PasswordCheck:
    """Checks basic auth against the .env password or the stored hash.

    The hash is slow on purpose, so a header that already passed is remembered
    (by its own hash) until the password changes."""

    def __init__(self):
        self._ok: set[str] = set()
        self._for: tuple[str, str] | None = None

    def required(self, env_password: str, stored_hash: str | None) -> bool:
        return bool(env_password or stored_hash)

    def ok(self, header: str, env_password: str, stored_hash: str | None) -> bool:
        key = (env_password, stored_hash or "")
        if key != self._for:
            self._ok.clear()
            self._for = key
        tag = hashlib.sha256((header or "").encode()).hexdigest()
        if tag in self._ok:
            return True
        password = basic_password(header)
        if password is None:
            return False
        if env_password:
            good = hmac.compare_digest(password.encode(), env_password.encode())
        else:
            good = bool(stored_hash) and check_hash(password, stored_hash)
        if good:
            self._ok.add(tag)
        return good


UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def cross_site(method: str, host: str | None, origin: str | None, referer: str | None) -> bool:
    """True for a state-changing request that a page on another site sent.

    Browsers add Origin to cross-site POSTs (forms and fetch alike), so a page you
    happen to visit can't flip a setting on the Trackhound in your LAN. Requests with
    neither header (curl, scripts) are let through: they aren't a browser acting for you."""
    if method.upper() not in UNSAFE:
        return False
    source = origin if origin and origin != "null" else referer
    if origin == "null":
        return True  # sandboxed frames, file:// pages
    if not source:
        return False
    return urlsplit(source).netloc.lower() != (host or "").lower()
