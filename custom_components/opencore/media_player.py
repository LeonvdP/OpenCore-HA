"""One media player per OpenCore zone."""

from __future__ import annotations

from datetime import datetime
import hashlib
from typing import Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import OpenCoreConfigEntry
from .api import OpenCoreApiError, OpenCoreError
from .browse import async_browse, async_search, play_body
from .const import DOMAIN
from .hub import OpenCoreHub

try:  # Home Assistant 2025.2 and later
    from homeassistant.components.media_player import SearchMedia, SearchMediaQuery

    SEARCH = MediaPlayerEntityFeature.SEARCH_MEDIA
except ImportError:  # pragma: no cover
    SearchMedia = SearchMediaQuery = None  # type: ignore[assignment,misc]
    SEARCH = MediaPlayerEntityFeature(0)

PARALLEL_UPDATES = 0

STATES = {"playing": MediaPlayerState.PLAYING, "paused": MediaPlayerState.PAUSED, "stopped": MediaPlayerState.IDLE}

BASE = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.SHUFFLE_SET
    | MediaPlayerEntityFeature.REPEAT_SET
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.MEDIA_ENQUEUE
    | MediaPlayerEntityFeature.CLEAR_PLAYLIST
    | SEARCH
)
VOLUME = MediaPlayerEntityFeature.VOLUME_SET | MediaPlayerEntityFeature.VOLUME_STEP

# Home Assistant's enqueue -> the queue's mode ("play" means now, which is what "replace" does in OpenCore)
MODES = {
    None: "replace",
    MediaPlayerEnqueue.PLAY: "replace",
    MediaPlayerEnqueue.REPLACE: "replace",
    MediaPlayerEnqueue.NEXT: "next",
    MediaPlayerEnqueue.ADD: "end",
}

PROTOCOLS = {"slimproto": "SlimProto", "upnp": "UPnP", "snapcast": "Snapcast", "cast": "Google Cast", "airplay": "AirPlay", "group": "Group"}


async def async_setup_entry(hass: HomeAssistant, entry: OpenCoreConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new() -> None:
        new = [zid for zid in hub.zones if zid not in known]
        if new:
            known.update(new)
            async_add_entities(OpenCoreZone(hub, zid) for zid in new)

    add_new()
    entry.async_on_unload(hub.async_add_listener(add_new))


def _quality(t: dict[str, Any]) -> str | None:
    fmt = t.get("format")
    if not fmt:
        return None
    q = fmt.upper()
    if t.get("bit_depth") and t.get("sample_rate"):
        khz = t["sample_rate"] / 1000
        q += f" {t['bit_depth']}/{khz:g}"
    return q


class OpenCoreZone(MediaPlayerEntity):
    """A zone: what it plays, its queue and its controls."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_media_content_type = MediaType.MUSIC

    def __init__(self, hub: OpenCoreHub, zone_id: str) -> None:
        self.hub = hub
        self.zone_id = zone_id
        self._attr_unique_id = f"{hub.entry.unique_id}_{zone_id}"
        z = self.zone or {}
        model = "App zone" if z.get("kind") == "client" else f"{PROTOCOLS.get(z.get('protocol'), 'Network')} zone"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, zone_id)},
            name=z.get("name") or "OpenCore zone",
            manufacturer="OpenCore",
            model=model,
            sw_version=hub.server.get("version"),
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hub.async_add_listener(self.async_write_ha_state))

    @property
    def zone(self) -> dict[str, Any] | None:
        return self.hub.zones.get(self.zone_id)

    @property
    def _track(self) -> dict[str, Any]:
        return (self.zone or {}).get("now_playing") or {}

    @property
    def available(self) -> bool:
        z = self.zone
        return self.hub.connected and z is not None and bool(z.get("online"))

    @property
    def state(self) -> MediaPlayerState | None:
        z = self.zone
        if z is None:
            return None
        return STATES.get(z.get("state"), MediaPlayerState.IDLE)

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        vol = ((self.zone or {}).get("volume") or {}).get("type") == "hardware"
        return BASE | VOLUME if vol else BASE

    @property
    def media_content_id(self) -> str | None:
        return self._track.get("id")

    @property
    def media_title(self) -> str | None:
        return self._track.get("title")

    @property
    def media_artist(self) -> str | None:
        return self._track.get("artist_name")

    @property
    def media_album_name(self) -> str | None:
        return self._track.get("album_title")

    @property
    def media_track(self) -> int | None:
        return self._track.get("track_no")

    @property
    def media_duration(self) -> int | None:
        d = self._track.get("duration_ms")
        return round(d / 1000) if d else None

    @property
    def media_position(self) -> int | None:
        z = self.zone
        if not z or not self._track:
            return None
        return round((z.get("position_ms") or 0) / 1000)

    @property
    def media_position_updated_at(self) -> datetime | None:
        at = (self.zone or {}).get("position_at")
        return dt_util.parse_datetime(at) if at else None

    @property
    def volume_level(self) -> float | None:
        v = ((self.zone or {}).get("volume") or {}).get("value")
        return v / 100 if v is not None else None

    @property
    def shuffle(self) -> bool | None:
        return (self.zone or {}).get("shuffle")

    @property
    def repeat(self) -> RepeatMode | None:
        r = (self.zone or {}).get("repeat")
        return RepeatMode(r) if r in ("off", "all", "one") else None

    @property
    def media_image_url(self) -> str | None:
        # the server's images need a sign-in: Home Assistant fetches them through async_get_media_image
        cover = self._track.get("cover_url")
        return f"{self.hub.api.url}{cover}" if cover else None

    @property
    def media_image_hash(self) -> str | None:
        url = self.media_image_url
        return hashlib.sha256(url.encode()).hexdigest()[:16] if url else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        z = self.zone or {}
        return {
            "zone_id": self.zone_id,
            "quality": _quality(self._track),
            "radio": z.get("radio"),
            "queue_length": z.get("queue_length"),
            "queue_position": z.get("current_index"),
            "route": z.get("route"),
            "album_id": self._track.get("album_id"),
        }

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        cover = self._track.get("cover_url")
        if not cover:
            return None, None
        return await self.hub.api.image(cover, 600)

    async def async_get_browse_image(
        self, media_content_type: str, media_content_id: str, media_image_id: str | None = None
    ) -> tuple[bytes | None, str | None]:
        if not media_image_id:
            return None, None
        return await self.hub.api.image(media_image_id, 300)

    # ── commands ──

    async def _do(self, coro: Any) -> None:
        try:
            await coro
        except OpenCoreApiError as e:
            raise ServiceValidationError(str(e)) from e
        except OpenCoreError as e:
            raise HomeAssistantError(f"OpenCore: {e}") from e

    async def async_media_play(self) -> None:
        await self._do(self.hub.control(self.zone_id, "play"))

    async def async_media_pause(self) -> None:
        await self._do(self.hub.control(self.zone_id, "pause"))

    async def async_media_stop(self) -> None:
        await self._do(self.hub.control(self.zone_id, "stop"))

    async def async_media_next_track(self) -> None:
        await self._do(self.hub.control(self.zone_id, "next"))

    async def async_media_previous_track(self) -> None:
        await self._do(self.hub.control(self.zone_id, "previous"))

    async def async_media_seek(self, position: float) -> None:
        await self._do(self.hub.control(self.zone_id, "seek", position_ms=int(position * 1000)))

    async def async_set_volume_level(self, volume: float) -> None:
        await self._do(self.hub.control(self.zone_id, "volume", volume=max(0, min(100, round(volume * 100)))))

    async def async_set_shuffle(self, shuffle: bool) -> None:
        await self._do(self.hub.control(self.zone_id, "shuffle", shuffle=shuffle))

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        await self._do(self.hub.control(self.zone_id, "repeat", repeat=str(repeat.value if isinstance(repeat, RepeatMode) else repeat)))

    async def async_clear_playlist(self) -> None:
        await self._do(self.hub.clear_upcoming(self.zone_id))

    async def async_play_media(self, media_type: MediaType | str, media_id: str, enqueue: MediaPlayerEnqueue | None = None, **kwargs: Any) -> None:
        try:
            body = play_body(media_type, media_id)
        except ValueError as e:
            raise ServiceValidationError(str(e)) from e
        body["mode"] = MODES.get(enqueue, "replace")
        await self._do(self.hub.queue(self.zone_id, body))

    def _thumb(self, media_type: str, media_id: str, image: str | None) -> str | None:
        return self.get_browse_image_url(media_type, media_id, image) if image else None

    async def async_browse_media(self, media_content_type: MediaType | str | None = None, media_content_id: str | None = None) -> BrowseMedia:
        try:
            return await async_browse(self.hub, media_content_id, self._thumb)
        except OpenCoreError as e:
            raise HomeAssistantError(f"OpenCore: {e}") from e

    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:  # type: ignore[valid-type]
        try:
            return SearchMedia(result=await async_search(self.hub, query.search_query, self._thumb))  # type: ignore[misc]
        except OpenCoreError as e:
            raise HomeAssistantError(f"OpenCore: {e}") from e

