"""OpenCore music server: every zone as a media player (docs/home-assistant.md)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import OpenCoreApi, OpenCoreAuthError, OpenCoreError
from .const import CONF_REFRESH_TOKEN, DOMAIN
from .hub import OpenCoreHub

PLATFORMS = [Platform.MEDIA_PLAYER]

type OpenCoreConfigEntry = ConfigEntry[OpenCoreHub]


def make_api(hass: HomeAssistant, entry: ConfigEntry) -> OpenCoreApi:
    @callback
    def store(refresh_token: str) -> None:
        # the refresh token rotates on every use: keep the new one
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: refresh_token})

    return OpenCoreApi(async_get_clientsession(hass), entry.data[CONF_URL], entry.data.get(CONF_REFRESH_TOKEN), store)


async def async_setup_entry(hass: HomeAssistant, entry: OpenCoreConfigEntry) -> bool:
    api = make_api(hass, entry)
    hub = OpenCoreHub(hass, entry, api)
    try:
        await hub.async_start()
    except OpenCoreAuthError as e:
        raise ConfigEntryAuthFailed(str(e)) from e
    except OpenCoreError as e:
        raise ConfigEntryNotReady(f"OpenCore cannot be reached: {e}") from e
    entry.runtime_data = hub
    entry.async_on_unload(hub.async_stop)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OpenCoreConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Ends Home Assistant's session on the server, so it is not left among the account's devices."""
    await make_api(hass, entry).logout()


async def async_remove_config_entry_device(hass: HomeAssistant, entry: OpenCoreConfigEntry, device: dr.DeviceEntry) -> bool:
    """A zone's device may be deleted once the zone is gone from the server."""
    hub = entry.runtime_data
    return not any(ident[0] == DOMAIN and ident[1] in hub.zones for ident in device.identifiers)
