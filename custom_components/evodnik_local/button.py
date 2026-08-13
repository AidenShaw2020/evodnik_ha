"""Command buttons for eVodnik Local."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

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
    async_add_entities(EvodnikApproveOpenButton(item) for item in coordinators)


class EvodnikApproveOpenButton(EvodnikEntity, ButtonEntity):
    _attr_name = "Schválit znovuotevření ventilu"
    _attr_icon = "mdi:valve-open"

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "approve_open")

    @property
    def available(self) -> bool:
        return bool(super().available and self.coordinator.controls_available)

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_approve_open(self.coordinator.device_id)
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Otevření ventilu selhalo: {err}") from err
