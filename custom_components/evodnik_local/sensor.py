"""Sensors for eVodnik Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DAY_LABELS, DAY_NAMES, DOMAIN, MODE_LABELS, REASON_LABELS
from .coordinator import EvodnikCoordinator
from .entity import EvodnikEntity


CONFIG_SENSORS: dict[str, tuple[str, str | None, bool]] = {
    "attenuation_limit_1_liters": ("Limit v době útlumu – průtokoměr 1", UnitOfVolume.LITERS, True),
    "attenuation_limit_2_liters": ("Limit v době útlumu – průtokoměr 2", UnitOfVolume.LITERS, False),
    "zero_flow_timeout_1_seconds": ("Doba nulového průtoku – průtokoměr 1", UnitOfTime.SECONDS, True),
    "leak_evaluation_1_minutes": ("Doba vyhodnocení úkapu – průtokoměr 1", UnitOfTime.MINUTES, True),
    "leak_volume_1_liters": ("Množství pro vyhodnocení úkapu – průtokoměr 1", UnitOfVolume.LITERS, True),
    "leak_block_minutes": ("Blokace měření úkapu po nulování", UnitOfTime.MINUTES, True),
    "flowmeter_count": ("Počet průtokoměrů", None, True),
    "test_limit_liters": ("Limit režimu TEST", UnitOfVolume.LITERS, True),
    "minimum_flow_countdown_1_lpm": ("Minimální průtok pro odpočet – průtokoměr 1", "L/min", False),
    "packed_output_flags": ("Příznaky výstupů", None, False),
    "valve_exercise_delay_minutes": ("Zpoždění povelu proti zatuhnutí", UnitOfTime.MINUTES, True),
    "valve_exercise_duration_seconds": ("Doba sepnutí proti zatuhnutí", UnitOfTime.SECONDS, True),
    "mode_code": ("Kód režimu", None, False),
    "liters_per_pulse": ("Počet litrů na impulz", UnitOfVolume.LITERS, True),
    "zero_flow_timeout_2_seconds": ("Doba nulového průtoku – průtokoměr 2", UnitOfTime.SECONDS, False),
    "leak_evaluation_mode_hours": ("Nastavení vyhodnocení úkapu", UnitOfTime.HOURS, True),
    "leak_evaluation_2_minutes": ("Doba vyhodnocení úkapu – průtokoměr 2", UnitOfTime.MINUTES, False),
    "leak_volume_2_liters": ("Množství pro vyhodnocení úkapu – průtokoměr 2", UnitOfVolume.LITERS, False),
    "minimum_flow_countdown_2_lpm": ("Minimální průtok pro odpočet – průtokoměr 2", "L/min", False),
    "return_from_off_hours": ("Návrat z režimu OFF", UnitOfTime.HOURS, True),
    "valve_exercise_time_code": ("Čas povelu proti zatuhnutí – kód", None, False),
    "packed_schedule_flags": ("Příznaky plánu", None, False),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[EvodnikCoordinator] = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = []
    for coordinator in coordinators:
        entities.extend(
            [
                EvodnikStatusSensor(coordinator, "mode", "Aktuální režim"),
                EvodnikStatusSensor(coordinator, "reason", "Důvod stavu ventilu"),
                EvodnikGatewayVersionSensor(coordinator),
                EvodnikReopenExpectedSensor(coordinator),
                EvodnikPersistentVolumeSensor(coordinator),
                EvodnikVolumeCheckpointSensor(coordinator),
                EvodnikCurrentScheduleSensor(coordinator, 1),
                EvodnikCurrentScheduleSensor(coordinator, 2),
            ]
        )
        entities.extend(
            EvodnikConfigSensor(coordinator, key, label, unit, enabled)
            for key, (label, unit, enabled) in CONFIG_SENSORS.items()
        )
        for flowmeter in (1, 2):
            for day in DAY_NAMES:
                entities.append(EvodnikDailyLimitSensor(coordinator, flowmeter, day))
        entities.extend(EvodnikScheduleSensor(coordinator, day) for day in DAY_NAMES)
    async_add_entities(entities)


class EvodnikStatusSensor(EvodnikEntity, SensorEntity):
    def __init__(self, coordinator: EvodnikCoordinator, key: str, name: str) -> None:
        super().__init__(coordinator, key)
        self._key = key
        self._attr_name = name
        self._attr_icon = "mdi:shield-home" if key == "mode" else "mdi:information-outline"

    @property
    def native_value(self) -> str | None:
        value = self.coordinator.device_state.get(self._key)
        if value is None:
            return None
        if self._key == "mode":
            return MODE_LABELS.get(str(value), str(value))
        return REASON_LABELS.get(str(value), str(value))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.coordinator.device_state
        return {
            "raw_value": state.get(self._key),
            "code": state.get(f"{self._key}_code"),
            "observed_at": state.get("observed_at"),
        }


class EvodnikGatewayVersionSensor(EvodnikEntity, SensorEntity):
    _attr_name = "Verze gateway"
    _attr_icon = "mdi:router-network"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "gateway_version")

    @property
    def native_value(self) -> str | None:
        return self.coordinator.status.get("version")


class EvodnikReopenExpectedSensor(EvodnikEntity, SensorEntity):
    """Expose the device's 60-second safety delay as a live HA timestamp."""

    _attr_name = "Očekávané otevření ventilu"
    _attr_icon = "mdi:timer-sand"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "reopen_expected_at")

    @property
    def native_value(self):
        value = self.coordinator.device_state.get("reopen_expected_at")
        if not isinstance(value, str):
            return None
        expected = dt_util.parse_datetime(value)
        if expected is None or expected <= dt_util.utcnow():
            return None
        if self.coordinator.device_state.get("physical_valve_open") is True:
            return None
        return expected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "delay_seconds": self.coordinator.device_state.get(
                "reopen_delay_seconds", 60
            ),
            "source": "local_command_ack",
        }


class EvodnikVolumeCheckpointSensor(EvodnikEntity, SensorEntity):
    _attr_name = "Poslední kontrolní hodnota spotřeby"
    _attr_icon = "mdi:water-sync"
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "volume_checkpoint")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.status.get("protocol", {}).get(
            "latest_volume_counter_liters"
        )

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {
            "note": "Surový checkpoint posledního intervalu; není monotónní a není určen pro dlouhodobé statistiky."
        }


class EvodnikPersistentVolumeSensor(EvodnikEntity, SensorEntity):
    """Gateway-derived monotonic total suitable for HA water statistics."""

    _attr_name = "Kumulativní spotřeba vody"
    _attr_icon = "mdi:water"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "persistent_total_consumption")

    @property
    def native_value(self) -> int | None:
        value = self.coordinator.status.get("protocol", {}).get(
            "persistent_total_liters"
        )
        return int(value) if isinstance(value, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        consumption = self.coordinator.status.get("protocol", {}).get(
            "persistent_consumption", {}
        )
        if not isinstance(consumption, dict):
            consumption = {}
        return {
            "measurement_started_at": consumption.get("started_at"),
            "updated_at": consumption.get("updated_at"),
            "last_delta_liters": consumption.get("last_delta_liters"),
            "channels": consumption.get("channels", {}),
            "source": "gateway_event_checkpoint_deltas",
        }


class EvodnikConfigSensor(EvodnikEntity, SensorEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: EvodnikCoordinator,
        field: str,
        name: str,
        unit: str | None,
        enabled: bool,
    ) -> None:
        super().__init__(coordinator, f"config_{field}")
        self._field = field
        self._attr_name = name
        self._attr_native_unit_of_measurement = unit
        self._attr_entity_registry_enabled_default = enabled

    @property
    def native_value(self) -> int | None:
        field = self.coordinator.main_configuration.get("fields", {}).get(self._field)
        return field.get("value") if isinstance(field, dict) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        field = self.coordinator.main_configuration.get("fields", {}).get(self._field)
        if not isinstance(field, dict):
            return None
        result = {"write_tier": field.get("write_tier")}
        if "time" in field:
            result["decoded_time"] = field["time"]
        return result


class EvodnikDailyLimitSensor(EvodnikEntity, SensorEntity):
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EvodnikCoordinator, flowmeter: int, day: str) -> None:
        super().__init__(coordinator, f"daily_limit_{flowmeter}_{day}")
        self._flowmeter = flowmeter
        self._day = day
        self._attr_name = f"Denní limit {DAY_LABELS[day]} – průtokoměr {flowmeter}"
        self._attr_entity_registry_enabled_default = flowmeter == 1

    @property
    def native_value(self) -> int | None:
        return (
            self.coordinator.main_configuration.get("daily_limits_liters", {})
            .get(f"flowmeter_{self._flowmeter}", {})
            .get(self._day)
        )


class EvodnikScheduleSensor(EvodnikEntity, SensorEntity):
    _attr_icon = "mdi:calendar-clock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EvodnikCoordinator, day: str) -> None:
        super().__init__(coordinator, f"schedule_{day}")
        self._day = day
        self._attr_name = f"Plán {DAY_LABELS[day]}"

    def _slots(self) -> list[dict[str, Any]]:
        pages: list[tuple[int, list[Any]]] = []
        for item in self.coordinator.shadow.get("schedules", {}).values():
            schedule = item.get("schedule", {}) if isinstance(item, dict) else {}
            if schedule.get("day") == self._day:
                pages.append((int(schedule.get("page", 0)), schedule.get("slots", [])))
        slots: list[dict[str, Any]] = []
        for _page, values in sorted(pages):
            slots.extend(value for value in values if isinstance(value, dict))
        return slots

    @property
    def native_value(self) -> int:
        return len(self._slots())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"intervals": self._slots()}


class EvodnikCurrentScheduleSensor(EvodnikEntity, SensorEntity):
    """Resolve the active schedule slot for the current HA-local wall clock."""

    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_icon = "mdi:water-sync"

    def __init__(self, coordinator: EvodnikCoordinator, flowmeter: int) -> None:
        super().__init__(coordinator, f"current_schedule_limit_{flowmeter}")
        self._flowmeter = flowmeter
        self._attr_name = f"Aktuální limit nepřerušeného odběru – průtokoměr {flowmeter}"
        self._attr_entity_registry_enabled_default = flowmeter == 1

    def _active_slot(self) -> dict[str, Any] | None:
        now = dt_util.now()
        day = DAY_NAMES[now.weekday()]
        minutes = now.hour * 60 + now.minute
        for item in self.coordinator.shadow.get("schedules", {}).values():
            schedule = item.get("schedule", {}) if isinstance(item, dict) else {}
            if schedule.get("day") != day:
                continue
            for slot in schedule.get("slots", []):
                if not isinstance(slot, dict):
                    continue
                try:
                    start_h, start_m = (int(part) for part in slot["start"].split(":"))
                    end_h, end_m = (int(part) for part in slot["end"].split(":"))
                except (KeyError, TypeError, ValueError):
                    continue
                start = start_h * 60 + start_m
                end = end_h * 60 + end_m
                if start <= minutes < end or (end == 1440 and minutes >= start):
                    return {"day": day, **slot}
        return None

    @property
    def native_value(self) -> int | None:
        slot = self._active_slot()
        return (
            slot.get(f"flowmeter_{self._flowmeter}_limit_liters")
            if slot
            else None
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        slot = self._active_slot()
        if not slot:
            return None
        return {
            "day": DAY_LABELS.get(slot["day"], slot["day"]),
            "start": slot.get("start"),
            "end": slot.get("end"),
        }
