"""Base entity for eVodnik Local."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EvodnikCoordinator


class EvodnikEntity(CoordinatorEntity[EvodnikCoordinator]):
    """Shared device and unique-ID implementation."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EvodnikCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entity_id}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        info = DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.entity_id)},
            name=f"eVodník {self.coordinator.device_id}",
            manufacturer="Unisavers s.r.o.",
            model="eVodník HSP47",
        )
        try:
            base_url = get_url(self.coordinator.hass, prefer_external=False)
        except NoURLAvailableError:
            pass
        else:
            info["configuration_url"] = f"{base_url.rstrip('/')}/calendar"
        return info
