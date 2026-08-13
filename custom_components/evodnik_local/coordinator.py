"""Data coordinator for eVodnik Local."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import EvodnikApi, EvodnikApiError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

LOGGER = logging.getLogger(__name__)


class EvodnikCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll all stable gateway endpoints as one consistent HA update."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: EvodnikApi,
        device_id: str,
        entity_id: str | None = None,
    ) -> None:
        super().__init__(
            hass,
            logger=LOGGER,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.api = api
        self.device_id = device_id
        self.entity_id = entity_id or device_id

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if self.device_id != "legacy":
                payload = await self.api.async_device_by_id(self.device_id)
                return {
                    "status": payload.get("status", {}),
                    "device": {
                        "device_state": payload.get("device_state"),
                        "shadow": payload.get("shadow", {}),
                    },
                    "schema": payload.get("schema", {}),
                }
            status, device, schema = await asyncio.gather(
                self.api.async_status(),
                self.api.async_device(),
                self.api.async_control_schema(),
            )
        except EvodnikApiError as err:
            raise UpdateFailed(f"Chyba komunikace s eVodnik gateway: {err}") from err
        return {"status": status, "device": device, "schema": schema}

    @property
    def status(self) -> dict[str, Any]:
        return self.data.get("status", {}) if self.data else {}

    @property
    def device(self) -> dict[str, Any]:
        return self.data.get("device", {}) if self.data else {}

    @property
    def schema(self) -> dict[str, Any]:
        return self.data.get("schema", {}) if self.data else {}

    @property
    def device_state(self) -> dict[str, Any]:
        return self.device.get("device_state") or self.status.get("device_state") or {}

    @property
    def shadow(self) -> dict[str, Any]:
        return self.device.get("shadow", {})

    @property
    def main_configuration(self) -> dict[str, Any]:
        return self.shadow.get("main_configuration", {})

    @property
    def controls_available(self) -> bool:
        return bool(
            self.schema.get("control_enabled")
            and self.status.get("device", {}).get("connected")
        )

    async def async_execute(self, operation: Any) -> None:
        """Run one guarded write and immediately refresh state."""
        await operation
        await self.async_request_refresh()
