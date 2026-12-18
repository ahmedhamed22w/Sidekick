"""Accounts for the website: sign up, log in, log out.

Passwords are stored only as salted PBKDF2-SHA256 hashes. A log-in returns a random
session token; the server keeps only its SHA-256, so a leaked database cannot be used
to sign in. If SIDEKICK_ACCESS_CODE is set, creating an account needs that code
(so only your team can use the server's Groq and GitHub keys); logging in does not.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time

from .db import get_db

USERNAME = re.compile(r"^[a-z0-9_.-]{3,30}$")
ITERATIONS = 200_000
SESSION_DAYS = 30
_DUMMY = "pbkdf2$%d$%s$%s" % (ITERATIONS, "00" * 16, "00" * 32)


class AuthError(Exception):
    """Wrong or missing credentials (HTTP 401)."""


def hash_password(password, salt=None, iterations=ITERATIONS):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2${iterations}${salt.hex()}${digest.hex()}"


def check_password(password, stored):
    try:
        _, iterations, salt, digest = stored.split("$")
        again = hash_password(password, bytes.fromhex(salt), int(iterations))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(again.split("$")[3], digest)


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _new_session(user):
    token = secrets.token_urlsafe(32)
    get_db().add_session(_token_hash(token), user["id"], time.time() + SESSION_DAYS * 86400)
    return {"token": token, "user": user}


def signup(username, name, password, access_code=""):
    from .service import UserError
    code = os.environ.get("SIDEKICK_ACCESS_CODE", "")
    if code and not hmac.compare_digest(str(access_code or ""), code):
        raise UserError("That team access code is not right. Ask whoever runs this Sidekick for it.")
    username = str(username or "").strip().lower()
    name = str(name or "").strip()[:40] or username
    password = str(password or "")
    if not USERNAME.match(username):
        raise UserError("Pick a username of 3 to 30 characters: letters, numbers, dot, dash or underscore.")
    if len(password) < 8 or len(password) > 200:
        raise UserError("Use a password of at least 8 characters.")
    db = get_db()
    if db.user_by_name(username):
        raise UserError("That username is taken.")
    try:
        user = db.create_user(username, name, hash_password(password))
    except Exception:
        raise UserError("That username is taken.")
    return _new_session(user)


def login(username, password):
    user = get_db().user_by_name(str(username or "").strip().lower())
    ok = check_password(str(password or ""), user["pw"] if user else _DUMMY)   # same work either way
    if not user or not ok:
        raise AuthError("Wrong username or password.")
    return _new_session({k: user[k] for k in ("id", "ts", "username", "name")})


def current_user(headers):
    """The signed-in user for a request (Authorization: Bearer <token>), or None."""
    value = headers.get("authorization", "")
    if not value.lower().startswith("bearer "):
        return None
    token = value[7:].strip()
    return get_db().session_user(_token_hash(token)) if token else None


def logout(headers):
    value = headers.get("authorization", "")
    if value.lower().startswith("bearer "):
        get_db().drop_session(_token_hash(value[7:].strip()))
