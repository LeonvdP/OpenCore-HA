"""A small client of the OpenCore API (docs/api.md): sign-in, token refresh and JSON requests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time
from typing import Any

import aiohttp

from .const import API, DEVICE_NAME, PLATFORM


class OpenCoreError(Exception):
    """Something went wrong talking to the server."""


class OpenCoreConnectionError(OpenCoreError):
    """The server cannot be reached (or answered with a server error)."""


class OpenCoreAuthError(OpenCoreError):
    """The sign-in was refused or has run out: sign in again."""


class OpenCoreTotpRequired(OpenCoreAuthError):
    """The account has two-factor sign-in: a code is needed."""


class OpenCoreApiError(OpenCoreError):
    """The server refused a request (4xx)."""

    def __init__(self, status: int, code: str | None, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


TIMEOUT = aiohttp.ClientTimeout(total=20)


def normalise_url(url: str) -> str:
    """`music.lan:8443` -> `http://music.lan:8443`, without a trailing slash or API path."""
    url = url.strip().rstrip("/")
    if "://" not in url:
        url = f"http://{url}"
    if url.endswith(API):
        url = url[: -len(API)]
    return url


async def _error(r: aiohttp.ClientResponse) -> tuple[str | None, str]:
    try:
        body = await r.json(content_type=None)
        err = body.get("error") or {}
        return err.get("code"), err.get("message") or r.reason or str(r.status)
    except (aiohttp.ClientError, ValueError, AttributeError):
        return None, r.reason or str(r.status)


class OpenCoreApi:
    """Keeps the access token fresh. The refresh token rotates on every use: `on_refresh` stores the new one."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        refresh_token: str | None = None,
        on_refresh: Callable[[str], None] | None = None,
    ) -> None:
        self.session = session
        self.url = normalise_url(url)
        self._refresh = refresh_token
        self._access: str | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self._on_refresh = on_refresh

    # ── sign-in ──

    async def server_info(self) -> dict[str, Any]:
        """`GET /auth/config`: `{setup_required, local, oidc, cf_access, server: {name, version}}`."""
        try:
            async with self.session.get(f"{self.url}{API}/auth/config", timeout=TIMEOUT) as r:
                if r.status != 200:
                    raise OpenCoreConnectionError(f"HTTP {r.status}")
                info = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise OpenCoreConnectionError(str(e)) from e
        except ValueError as e:
            raise OpenCoreConnectionError("not an OpenCore server") from e
        if not isinstance(info, dict) or "server" not in info:
            raise OpenCoreConnectionError("not an OpenCore server")
        return info

    def _session(self, s: dict[str, Any]) -> dict[str, Any]:
        self._access = s["access_token"]
        self._expires = time.monotonic() + float(s.get("expires_in") or 900)
        self._refresh = s["refresh_token"]
        if self._on_refresh:
            self._on_refresh(self._refresh)
        return s

    async def login(self, username: str, password: str, install_id: str, totp: str | None = None) -> dict[str, Any]:
        """Signs in as a device of its own ("Home Assistant"); returns the Session (with `user`)."""
        body = {"username": username, "password": password, "device_name": DEVICE_NAME, "platform": PLATFORM, "install_id": install_id}
        if totp:
            body["totp"] = totp
        try:
            async with self.session.post(f"{self.url}{API}/auth/login", json=body, timeout=TIMEOUT) as r:
                if r.status == 200:
                    return self._session(await r.json(content_type=None))
                code, message = await _error(r)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise OpenCoreConnectionError(str(e)) from e
        if code == "totp_required":
            raise OpenCoreTotpRequired(message)
        if r.status in (400, 401, 403, 429):
            raise OpenCoreAuthError(message)
        raise OpenCoreConnectionError(message)

    async def _refresh_now(self) -> None:
        if not self._refresh:
            raise OpenCoreAuthError("not signed in")
        try:
            async with self.session.post(f"{self.url}{API}/auth/refresh", json={"refresh_token": self._refresh}, timeout=TIMEOUT) as r:
                if r.status == 200:
                    self._session(await r.json(content_type=None))
                    return
                _, message = await _error(r)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise OpenCoreConnectionError(str(e)) from e
        if r.status in (400, 401, 403):
            raise OpenCoreAuthError(message)
        raise OpenCoreConnectionError(message)

    async def access_token(self, force: bool = False) -> str:
        """A valid access token, refreshed when it is about to run out."""
        async with self._lock:
            if force or not self._access or time.monotonic() > self._expires - 60:
                await self._refresh_now()
            assert self._access
            return self._access

    async def keep_alive(self) -> None:
        """Uses the refresh token, so it never runs out while Home Assistant only listens."""
        await self.access_token(force=True)

    async def logout(self) -> None:
        """Ends this device's session on the server (best effort)."""
        try:
            await self.request("POST", "/auth/logout")
        except OpenCoreError:
            pass

    # ── requests ──

    async def request(self, method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None) -> Any:
        """A JSON request to `/api/v1<path>`; `None` for an empty answer."""
        for attempt in range(2):
            token = await self.access_token(force=attempt > 0)
            try:
                async with self.session.request(
                    method,
                    f"{self.url}{API}{path}",
                    json=json,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=TIMEOUT,
                ) as r:
                    if r.status == 401 and attempt == 0:
                        continue
                    if r.status >= 400:
                        code, message = await _error(r)
                        if r.status == 401:
                            raise OpenCoreAuthError(message)
                        if r.status >= 500:
                            raise OpenCoreConnectionError(message)
                        raise OpenCoreApiError(r.status, code, message)
                    if r.status == 204 or r.content_length == 0:
                        return None
                    return await r.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise OpenCoreConnectionError(str(e)) from e
        raise OpenCoreAuthError("signed out")

    async def image(self, image: str, size: int = 600) -> tuple[bytes, str] | tuple[None, None]:
        """An image by id or by its `/api/v1/images/<id>` address: (bytes, content type)."""
        image_id = image.rsplit("/", 1)[-1].split("?", 1)[0]
        token = await self.access_token()
        try:
            async with self.session.get(
                f"{self.url}{API}/images/{image_id}",
                params={"size": size},
                headers={"Authorization": f"Bearer {token}"},
                timeout=TIMEOUT,
            ) as r:
                if r.status != 200:
                    return None, None
                return await r.read(), r.content_type
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None, None

    def ws_url(self, token: str) -> str:
        base = "wss://" + self.url[len("https://") :] if self.url.startswith("https://") else "ws://" + self.url.split("://", 1)[1]
        return f"{base}{API}/ws?access_token={token}"
