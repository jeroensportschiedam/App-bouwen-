"""Inloggen: scrypt-wachtwoorden, sessiecookies en eenmalige wachtwoordlinks."""
import hashlib
import hmac
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from fastapi import Depends, HTTPException, Request

from . import models as m
from .clock import utcnow
from .database import get_db

COOKIE = "ledenbeheer_sessie"
LOGIN_DAYS = 30
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
_attempts: dict = defaultdict(list)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT).hex()}"


_DUMMY = hash_password("dummy")


def verify_password(password: str, stored: str | None) -> bool:
    salt, digest = (stored or _DUMMY).split("$")
    ok = hmac.compare_digest(hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT).hex(), digest)
    return ok and bool(stored)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(db, user, kind: str, valid: timedelta) -> str:
    token = secrets.token_urlsafe(32)
    db.query(m.AuthToken).filter(m.AuthToken.expires_at < utcnow()).delete()
    if kind == "PASSWORD":
        db.query(m.AuthToken).filter_by(user_id=user.id, kind="PASSWORD").delete()
    db.add(m.AuthToken(token_hash=_hash(token), kind=kind, user_id=user.id, expires_at=utcnow() + valid))
    db.commit()
    return token


def find_token(db, token: str | None, kind: str):
    row = db.query(m.AuthToken).filter_by(token_hash=_hash(token), kind=kind).first() if token else None
    return row if row and row.expires_at > utcnow() and row.user.active else None


def throttle(key: str, limit: int, seconds: int):
    now = time.monotonic()
    if len(_attempts) > 10_000:
        _attempts.clear()
    recent = [t for t in _attempts[key] if now - t < seconds]
    if len(recent) >= limit:
        raise HTTPException(429, "Te veel pogingen. Wacht een paar minuten en probeer het opnieuw.")
    _attempts[key] = recent + [now]


def clear_throttle(key: str):
    _attempts.pop(key, None)


def optional_user(request: Request, db=Depends(get_db)):
    row = find_token(db, request.cookies.get(COOKIE), "LOGIN")
    return row.user if row else None


def current_user(user=Depends(optional_user)):
    if user is None:
        raise HTTPException(401, "Log eerst in.")
    return user


def staff(user=Depends(current_user)):
    if user.role not in ("OWNER", "TRAINER"):
        raise HTTPException(403, "Hiervoor heb je geen rechten.")
    return user


def owner(user=Depends(current_user)):
    if user.role != "OWNER":
        raise HTTPException(403, "Alleen de eigenaar kan dit.")
    return user


def member(user=Depends(current_user)):
    if user.role != "MEMBER" or not user.customer_id:
        raise HTTPException(403, "Dit is alleen voor leden.")
    return user.customer
