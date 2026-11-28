"""网页自己的登录会话，与 EVE-NG 账号无关。"""

from __future__ import annotations

import hmac

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.requests import HTTPConnection

from app.config import Settings, WebUser

COOKIE_NAME = "eve_portal_session"
SESSION_SECONDS = 12 * 60 * 60


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.app_secret, salt="eve-portal-session")


def password_matches(given: str, stored: str) -> bool:
    try:
        given_bytes = given.encode("utf-8")
        stored_bytes = stored.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if stored.startswith(("$2a$", "$2b$", "$2y$")):
        try:
            return bcrypt.checkpw(given_bytes, stored_bytes)
        except ValueError:
            return False
    return hmac.compare_digest(given_bytes, stored_bytes)


def authenticate(settings: Settings, username: str, password: str) -> WebUser | None:
    user = settings.find_user((username or "").strip())
    if user is None:
        password_matches(password or "", "not-a-real-secret")
        return None
    if not password_matches(password or "", user.secret):
        return None
    return user


def issue_token(settings: Settings, user: WebUser) -> str:
    return _serializer(settings).dumps({"u": user.username})


def read_user(connection: HTTPConnection, settings: Settings) -> WebUser | None:
    token = connection.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = _serializer(settings).loads(token, max_age=SESSION_SECONDS)
    except (BadSignature, SignatureExpired):
        return None
    username = data.get("u") if isinstance(data, dict) else None
    if not isinstance(username, str):
        return None
    return settings.find_user(username)


def public_session(user: WebUser, settings: Settings) -> dict:
    return {
        "username": user.username,
        "is_admin": user.is_admin,
        "mock": settings.mock,
        "topology_poll_seconds": settings.topology_poll_seconds,
    }
