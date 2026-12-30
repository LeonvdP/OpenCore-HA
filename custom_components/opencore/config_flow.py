"""Adding an OpenCore server: its address (or found on the network), then an OpenCore account."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import OpenCoreApi, OpenCoreAuthError, OpenCoreConnectionError, OpenCoreTotpRequired, normalise_url
from .const import CONF_INSTALL_ID, CONF_REFRESH_TOKEN, CONF_USER_ID, DOMAIN

CONF_TOTP = "totp"
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password"))
URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


class OpenCoreConfigFlow(ConfigFlow, domain=DOMAIN):
    """Address, account, and (with two-factor sign-in) a code."""

    VERSION = 1

    def __init__(self) -> None:
        self._url: str | None = None
        self._server: str = "OpenCore"
        self._username: str | None = None
        self._password: str | None = None
        self._install_id = uuid.uuid4().hex

    def _api(self) -> OpenCoreApi:
        assert self._url
        return OpenCoreApi(async_get_clientsession(self.hass), self._url)

    async def _check(self, url: str) -> str | None:
        """An error key, or None when `url` is an OpenCore server."""
        self._url = normalise_url(url)
        try:
            info = await self._api().server_info()
        except OpenCoreConnectionError:
            return "cannot_connect"
        if info.get("setup_required"):
            return "setup_required"
        if not info.get("local", True):
            return "no_local_accounts"
        self._server = (info.get("server") or {}).get("name") or "OpenCore"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._check(user_input[CONF_URL])
            if error is None:
                self._async_abort_entries_match({CONF_URL: self._url})
                return await self.async_step_credentials()
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            description_placeholders={"example": "http://192.168.1.20:8443"},
            data_schema=vol.Schema({vol.Required(CONF_URL, default=(user_input or {}).get(CONF_URL, "")): URL}),
            errors=errors,
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """Found on the network: its own address and port (plain HTTP on the LAN)."""
        host = discovery_info.host
        if ":" in host:
            host = f"[{host}]"
        url = f"http://{host}:{discovery_info.port}"
        self._async_abort_entries_match({CONF_URL: normalise_url(url)})
        if await self._check(url) is not None:
            return self.async_abort(reason="cannot_connect")
        self.context["title_placeholders"] = {"name": self._server}
        return await self.async_step_credentials()

    async def _login(self, totp: str | None = None) -> dict[str, Any] | str:
        """The Session, or an error key."""
        assert self._username and self._password
        try:
            return await self._api().login(self._username, self._password, self._install_id, totp)
        except OpenCoreTotpRequired:
            return "totp_required"
        except OpenCoreAuthError:
            return "invalid_auth"
        except OpenCoreConnectionError:
            return "cannot_connect"

    async def _finish(self, session: dict[str, Any]) -> ConfigFlowResult:
        user = session.get("user") or {}
        data = {
            CONF_URL: self._url,
            CONF_USERNAME: self._username,
            CONF_REFRESH_TOKEN: session["refresh_token"],
            CONF_INSTALL_ID: self._install_id,
            CONF_USER_ID: user.get("id"),
        }
        if self.source == "reauth":
            await self.async_set_unique_id(user.get("id"))
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            entry = self._get_reauth_entry()
            return self.async_update_reload_and_abort(entry, data={**entry.data, **data})
        await self.async_set_unique_id(user.get("id"))
        self._abort_if_unique_id_configured(updates={CONF_URL: self._url, CONF_REFRESH_TOKEN: session["refresh_token"]})
        return self.async_create_entry(title=f"{self._server} ({user.get('username') or self._username})", data=data)

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._username = user_input[CONF_USERNAME].strip()
            self._password = user_input[CONF_PASSWORD]
            result = await self._login()
            if result == "totp_required":
                return await self.async_step_totp()
            if isinstance(result, dict):
                return await self._finish(result)
            errors["base"] = result
        return self.async_show_form(
            step_id="credentials",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=self._username or ""): str,
                    vol.Required(CONF_PASSWORD): PASSWORD,
                }
            ),
            description_placeholders={"server": self._server, "url": self._url or ""},
            errors=errors,
        )

    async def async_step_totp(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._login(user_input[CONF_TOTP].strip())
            if isinstance(result, dict):
                return await self._finish(result)
            errors["base"] = "invalid_totp" if result in ("invalid_auth", "totp_required") else result
        return self.async_show_form(step_id="totp", data_schema=vol.Schema({vol.Required(CONF_TOTP): str}), errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._url = entry_data[CONF_URL]
        self._username = entry_data.get(CONF_USERNAME)
        self._install_id = entry_data.get(CONF_INSTALL_ID) or self._install_id
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            result = await self._login()
            if result == "totp_required":
                return await self.async_step_totp()
            if isinstance(result, dict):
                return await self._finish(result)
            errors["base"] = result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
            description_placeholders={"username": self._username or "", "url": self._url or ""},
            errors=errors,
        )
