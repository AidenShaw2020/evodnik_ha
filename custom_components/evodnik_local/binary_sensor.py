"""Binary sensors for eVodnik Local."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import EvodnikCoordinator
from .entity import EvodnikEntity


@dataclass(frozen=True, kw_only=True)
class EvodnikBinaryDescription(BinarySensorEntityDescription):
    """Binary sensor with a coordinator value function."""

    value_fn: Callable[[EvodnikCoordinator], bool | None]


DESCRIPTIONS = (
    EvodnikBinaryDescription(
        key="device_connected",
        name="Připojení zařízení",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda c: c.status.get("device", {}).get("connected"),
    ),
    EvodnikBinaryDescription(
        key="cloud_connected",
        name="Připojení cloudu",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda c: c.status.get("cloud", {}).get("connected"),
    ),
    EvodnikBinaryDescription(
        key="valve_open",
        name="Ventil otevřen",
        device_class=BinarySensorDeviceClass.OPENING,
        icon="mdi:valve-open",
        value_fn=lambda c: c.device_state.get("physical_valve_open"),
    ),
    EvodnikBinaryDescription(
        key="requested_valve_open",
        name="Požadováno otevření ventilu",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.device_state.get("requested_valve_open"),
    ),
    EvodnikBinaryDescription(
        key="valve_transition",
        name="Pohyb ventilu",
        device_class=BinarySensorDeviceClass.RUNNING,
        icon="mdi:valve",
        value_fn=lambda c: c.device_state.get("valve_transition"),
    ),
    EvodnikBinaryDescription(
        key="protection_triggered",
        name="Aktivní ochranné uzavření",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:water-alert",
        value_fn=lambda c: (
            c.device_state.get("reason") not in (None, "normal")
            and c.device_state.get("physical_valve_open") is False
        ),
    ),
    EvodnikBinaryDescription(
        key="control_enabled",
        name="Lokální ovládání povoleno",
        entity_registry_enabled_default=False,
        icon="mdi:remote",
        value_fn=lambda c: bool(c.schema.get("control_enabled")),
    ),
    EvodnikBinaryDescription(
        key="shadow_available",
        name="Konfigurace načtena",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.shadow.get("available"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[EvodnikCoordinator] = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        EvodnikBinarySensor(coordinator, item)
        for coordinator in coordinators
        for item in DESCRIPTIONS
    )


class EvodnikBinarySensor(EvodnikEntity, BinarySensorEntity):
    """One binary state exposed by the gateway."""

    entity_description: EvodnikBinaryDescription

    def __init__(
        self, coordinator: EvodnikCoordinator, description: EvodnikBinaryDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key not in ("valve_open", "protection_triggered"):
            return None
        state = self.coordinator.device_state
        return {
            "reason": state.get("reason"),
            "reason_code": state.get("reason_code"),
            "mode": state.get("mode"),
            "observed_at": state.get("observed_at"),
        }
