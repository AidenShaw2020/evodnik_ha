"""Zero-configuration setup flow for eVodnik Local."""

from __future__ import annotations

import asyncio

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import EvodnikApi, EvodnikApiConnectionError, EvodnikApiResponseError
from .const import AUTO_DISCOVERY_HOSTS, DEFAULT_PORT, DOMAIN


async def _auto_discover(hass: HomeAssistant) -> EvodnikApi | None:
    """Find the co-located add-on on Home Assistant's internal network."""

    session = async_get_clientsession(hass)
    for host in AUTO_DISCOVERY_HOSTS:
        api = EvodnikApi(session, host, DEFAULT_PORT)
        try:
            async with asyncio.timeout(2):
                status = await api.async_status()
        except (TimeoutError, EvodnikApiConnectionError, EvodnikApiResponseError):
            continue
        if status.get("service") == "evodnik-gateway":
            return api
    return None


class EvodnikConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle initial eVodnik Local setup."""

    VERSION = 3

    async def async_step_user(
        self, user_input: dict[str, object] | None = None
    ) -> FlowResult:
        await self.async_set_unique_id("evodnik_gateway_local")
        self._abort_if_unique_id_configured()

        if await _auto_discover(self.hass) is not None:
            return self.async_create_entry(title="eVodnik Local", data={})

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({}),
            errors={"base": "cannot_connect"} if user_input is not None else {},
        )
