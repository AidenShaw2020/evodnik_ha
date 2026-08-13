"""Mode control for eVodnik Local."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import EvodnikApiError
from .const import DOMAIN, MODE_LABELS
from .coordinator import EvodnikCoordinator
from .entity import EvodnikEntity

MODES = ("automatic", "permanently_closed", "permanently_open")
MODE_BY_LABEL = {MODE_LABELS[mode]: mode for mode in MODES}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[EvodnikCoordinator] = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(EvodnikModeSelect(item) for item in coordinators)


class EvodnikModeSelect(EvodnikEntity, SelectEntity):
    _attr_name = "Režim zařízení"
    _attr_icon = "mdi:shield-home"
    _attr_options = [MODE_LABELS[mode] for mode in MODES]

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "mode_control")

    @property
    def current_option(self) -> str | None:
        mode = self.coordinator.device_state.get("mode")
        return MODE_LABELS.get(mode) if mode else None

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.controls_available

    async def async_select_option(self, option: str) -> None:
        mode = MODE_BY_LABEL.get(option)
        if mode is None:
            raise HomeAssistantError(f"Neznámý režim: {option}")
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_mode(mode, self.coordinator.device_id)
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Změna režimu selhala: {err}") from err
