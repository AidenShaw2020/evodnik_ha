"""Date/time controls for eVodnik Local."""

from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import EvodnikApiError
from .const import DOMAIN
from .coordinator import EvodnikCoordinator
from .entity import EvodnikEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[EvodnikCoordinator] = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(EvodnikSimulationUntil(item) for item in coordinators)


class EvodnikSimulationUntil(EvodnikEntity, DateTimeEntity):
    _attr_name = "Simulační režim do"
    _attr_icon = "mdi:sine-wave"

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "simulation_until")

    @property
    def available(self) -> bool:
        return bool(
            super().available
            and self.coordinator.controls_available
            and self.coordinator.schema.get("experimental_writes")
        )

    @property
    def native_value(self) -> datetime | None:
        register = self.coordinator.shadow.get("registers", {}).get(
            "0x00000050", {}
        )
        try:
            data = bytes.fromhex(register.get("data_hex", ""))
        except (TypeError, ValueError):
            return None
        if len(data) != 4:
            return None
        value = int.from_bytes(data, "little")
        if not value:
            return None
        wall_clock = datetime.fromtimestamp(value, timezone.utc).replace(tzinfo=None)
        return wall_clock.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)

    async def async_set_value(self, value: datetime) -> None:
        local = dt_util.as_local(value)
        if local <= dt_util.now():
            raise HomeAssistantError("Konec simulačního režimu musí být v budoucnosti")
        epoch = int(local.replace(tzinfo=timezone.utc).timestamp())
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_simulation_until(
                    epoch, self.coordinator.device_id
                )
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Nastavení simulace selhalo: {err}") from err
