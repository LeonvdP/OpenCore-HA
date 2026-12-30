"""The zones of one OpenCore server, kept current through its WebSocket (`zone.state`, `zone.removed`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import json
import logging
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .api import OpenCoreApi, OpenCoreAuthError, OpenCoreError

_LOGGER = logging.getLogger(__name__)

# the refresh token is used at least this often, so it cannot run out while nothing else needs a new access token
KEEP_ALIVE = timedelta(hours=12)


class OpenCoreHub:
    """Zones by id; listeners hear about every change (a zone, the connection)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: OpenCoreApi) -> None:
        self.hass = hass
        self.entry = entry
        self.api = api
        self.zones: dict[str, dict[str, Any]] = {}
        self.connected = False
        self.server: dict[str, Any] = {}
        self._listeners: list[Callable[[], None]] = []
        self._task: asyncio.Task | None = None
        self._unsub: CALLBACK_TYPE | None = None

    async def async_start(self) -> None:
        """Loads the zones (raises when the server cannot be used) and starts listening."""
        try:
            self.server = (await self.api.server_info()).get("server") or {}
        except OpenCoreError:
            self.server = {}
        await self._load_zones()
        self.connected = True
        self._task = self.entry.async_create_background_task(self.hass, self._listen(), "opencore websocket")
        self._unsub = async_track_time_interval(self.hass, self._keep_alive, KEEP_ALIVE)

    async def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._task:
            self._task.cancel()
            self._task = None

    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(cb)

        @callback
        def remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return remove

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    async def _load_zones(self) -> None:
        zones = await self.api.request("GET", "/zones")
        self.zones = {z["id"]: z for z in zones or []}

    async def _keep_alive(self, _now: Any = None) -> None:
        try:
            await self.api.keep_alive()
        except OpenCoreAuthError:
            self.entry.async_start_reauth(self.hass)
        except OpenCoreError as e:
            _LOGGER.debug("OpenCore token refresh failed: %s", e)

    async def _listen(self) -> None:
        delay = 2
        while True:
            try:
                token = await self.api.access_token()
                async with self.api.session.ws_connect(self.api.ws_url(token), heartbeat=30, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
                    # what changed while we were away
                    await self._load_zones()
                    if not self.connected:
                        _LOGGER.info("OpenCore connected again")
                    self.connected = True
                    delay = 2
                    self._notify()
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            await self._message(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                            break
            except asyncio.CancelledError:
                raise
            except OpenCoreAuthError:
                _LOGGER.warning("OpenCore asks to sign in again")
                self.connected = False
                self._notify()
                self.entry.async_start_reauth(self.hass)
                return
            except (OpenCoreError, aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                if self.connected:
                    _LOGGER.warning("OpenCore connection lost: %s", e)
            if self.connected:
                self.connected = False
                self._notify()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _message(self, data: str) -> None:
        try:
            msg = json.loads(data)
        except ValueError:
            return
        kind, body = msg.get("type"), msg.get("data") or {}
        if kind == "zone.state" and body.get("id"):
            self.zones[body["id"]] = body
            self._notify()
        elif kind == "zone.removed" and body.get("id"):
            if self.zones.pop(body["id"], None) is not None:
                self._notify()
        elif kind == "resync":
            await self._load_zones()
            self._notify()
        elif kind == "session.revoked":
            raise OpenCoreAuthError("session revoked")

    # ── commands ──

    async def control(self, zone_id: str, action: str, **extra: Any) -> None:
        await self.api.request("POST", f"/zones/{zone_id}/control", json={"action": action, **extra})

    async def queue(self, zone_id: str, body: dict[str, Any]) -> None:
        await self.api.request("POST", f"/zones/{zone_id}/queue", json=body)

    async def clear_upcoming(self, zone_id: str) -> None:
        await self.api.request("POST", f"/zones/{zone_id}/queue/clear-upcoming")
