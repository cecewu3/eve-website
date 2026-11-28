"""EVE-NG Pro API 客户端。

进程内复用一个管理员会话。只有 401/412 或尚未登录时才重新 login，
避免每个页面请求都占用管理员名额。证书为自签，因此关闭 TLS 校验。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.config import Settings
from app.errors import ConfigError

logger = logging.getLogger(__name__)


class EveError(Exception):
    """实验平台请求失败。消息里不应包含密码或响应正文。"""


class EveNotFound(EveError):
    pass


class EveAuthError(EveError):
    pass


class EveClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not settings.eve_username:
            raise ConfigError("真实模式需要 EVE_USERNAME")
        self._password = settings.eve_password
        self._username = settings.eve_username
        self._client = httpx.AsyncClient(
            base_url=settings.eve_base_url,
            verify=False,
            timeout=httpx.Timeout(20.0, connect=8.0),
            transport=transport,
        )
        self._lock = asyncio.Lock()
        self._logged_in = False

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_bytes(self, path: str) -> tuple[bytes, str]:
        response = await self._request(path, allow_relogin=True)
        if response.status_code == 404:
            raise EveNotFound(f"eve status 404 for {path}")
        if response.status_code in (401, 412):
            raise EveAuthError(f"eve status {response.status_code}")
        if response.status_code >= 400:
            raise EveError(f"eve status {response.status_code}")
        media = response.headers.get("content-type", "application/octet-stream").split(";", 1)[0].strip().lower()
        return response.content, media

    async def get_json(self, path: str) -> Any:
        response = await self._request(path, allow_relogin=True)
        if response.status_code == 404:
            raise EveNotFound(f"eve status 404 for {path}")
        if response.status_code in (401, 412):
            raise EveAuthError(f"eve status {response.status_code}")
        if response.status_code >= 400:
            raise EveError(f"eve status {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise EveError("eve response was not json") from exc

    async def _request(self, path: str, *, allow_relogin: bool) -> httpx.Response:
        await self._ensure_login()
        response = await self._client.get(path)
        if response.status_code in (401, 412) and allow_relogin:
            async with self._lock:
                self._logged_in = False
                await self._login_unlocked()
            response = await self._client.get(path)
        return response

    async def _ensure_login(self) -> None:
        if self._logged_in:
            return
        async with self._lock:
            if self._logged_in:
                return
            await self._login_unlocked()

    async def _login_unlocked(self) -> None:
        try:
            response = await self._client.post(
                "/api/auth/login",
                json={
                    "username": self._username,
                    "password": self._password,
                    "html5": "-1",
                },
            )
        except httpx.HTTPError as exc:
            raise EveAuthError("EVE-NG 登录请求失败") from exc
        if response.status_code != 200:
            raise EveAuthError("EVE-NG 登录失败")
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("status") == "error":
            raise EveAuthError("EVE-NG 登录失败")
        self._logged_in = True
        logger.info("EVE-NG session refreshed")
