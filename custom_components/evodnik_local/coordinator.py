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

# The gateway normally includes an already decoded ``main_configuration``
# object.  Keep the register layout here as a read-only fallback so entities
# do not lose their values when upgrading an older persisted shadow.
MAIN_CONFIG_FIELDS: dict[str, tuple[int, str]] = {
    "attenuation_limit_1_liters": (0, "verified"),
    "attenuation_limit_2_liters": (2, "read_only"),
    "zero_flow_timeout_1_seconds": (4, "experimental"),
    "leak_evaluation_1_minutes": (6, "experimental"),
    "leak_volume_1_liters": (8, "experimental"),
    "leak_block_minutes": (10, "experimental"),
    "flowmeter_count": (12, "read_only"),
    "test_limit_liters": (14, "experimental"),
    "minimum_flow_countdown_1_lpm": (16, "read_only"),
    "packed_output_flags": (18, "read_only"),
    "valve_exercise_delay_minutes": (20, "experimental"),
    "valve_exercise_duration_seconds": (22, "experimental"),
    "mode_code": (24, "read_only"),
    "liters_per_pulse": (26, "read_only"),
    "zero_flow_timeout_2_seconds": (28, "read_only"),
    "leak_evaluation_mode_hours": (30, "experimental"),
    "leak_evaluation_2_minutes": (32, "read_only"),
    "leak_volume_2_liters": (34, "read_only"),
    "minimum_flow_countdown_2_lpm": (36, "read_only"),
    "return_from_off_hours": (38, "experimental"),
    "valve_exercise_time_code": (40, "read_only"),
    "packed_schedule_flags": (42, "read_only"),
}

DAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def _register_data(shadow: dict[str, Any], address: int) -> bytes | None:
    """Return a register regardless of the hexadecimal key formatting."""

    for key, register in shadow.get("registers", {}).items():
        try:
            if int(str(key), 0) != address or not isinstance(register, dict):
                continue
            data = bytes.fromhex(str(register.get("data_hex", "")))
        except (TypeError, ValueError):
            continue
        return data
    return None


def _decode_main_configuration(data: bytes) -> dict[str, Any]:
    """Decode the observed 78-byte configuration block locally."""

    if len(data) != 78:
        return {}
    fields = {
        name: {
            "value": int.from_bytes(data[offset : offset + 2], "big"),
            "offset": offset,
            "write_tier": tier,
        }
        for name, (offset, tier) in MAIN_CONFIG_FIELDS.items()
    }
    daily_limits: dict[str, dict[str, int]] = {}
    for channel in range(2):
        base = 50 + channel * 14
        daily_limits[f"flowmeter_{channel + 1}"] = {
            day: int.from_bytes(
                data[base + index * 2 : base + index * 2 + 2], "big"
            )
            * 10
            for index, day in enumerate(DAY_NAMES)
        }
    return {
        "valid_length": True,
        "length": len(data),
        "raw_hex": data.hex(" "),
        "fields": fields,
        "daily_limits_liters": daily_limits,
        "decoded_by": "home_assistant_fallback",
    }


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
        self._snapshot_attempted = False

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if self.device_id != "legacy":
                payload = await self.api.async_device_by_id(self.device_id)
                shadow = payload.get("shadow", {})
                if (
                    not self._snapshot_attempted
                    and isinstance(shadow, dict)
                    and (
                        not shadow.get("main_configuration")
                        or not shadow.get("schedules")
                    )
                ):
                    self._snapshot_attempted = True
                    try:
                        await self.api.async_refresh_snapshot(self.device_id)
                        payload = await self.api.async_device_by_id(self.device_id)
                    except EvodnikApiError as err:
                        # Telemetry remains useful even when an older gateway
                        # does not yet support active configuration reads.
                        LOGGER.warning(
                            "Unable to refresh eVodnik configuration snapshot: %s",
                            err,
                        )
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
        decoded = self.shadow.get("main_configuration")
        if isinstance(decoded, dict) and decoded.get("fields"):
            return decoded
        data = _register_data(self.shadow, 0x02)
        return _decode_main_configuration(data) if data is not None else {}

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
