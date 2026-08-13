"""Guarded numeric controls for eVodnik Local."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import EvodnikApiError
from .const import DAY_LABELS, DAY_NAMES, DOMAIN
from .coordinator import EvodnikCoordinator
from .entity import EvodnikEntity

EXPERIMENTAL_NAMES = {
    "zero_flow_timeout_1_seconds": "Doba nulového průtoku – průtokoměr 1",
    "leak_evaluation_1_minutes": "Doba vyhodnocení úkapu – průtokoměr 1",
    "leak_volume_1_liters": "Množství pro vyhodnocení úkapu – průtokoměr 1",
    "leak_block_minutes": "Blokace měření úkapu po nulování",
    "test_limit_liters": "Limit režimu TEST",
    "valve_exercise_delay_minutes": "Zpoždění povelu proti zatuhnutí",
    "valve_exercise_duration_seconds": "Doba sepnutí proti zatuhnutí",
    "leak_evaluation_mode_hours": "Nastavení vyhodnocení úkapu",
    "return_from_off_hours": "Návrat z režimu OFF",
}


def unit_for_field(field: str) -> str | None:
    if field.endswith("_liters"):
        return UnitOfVolume.LITERS
    if field.endswith("_seconds"):
        return UnitOfTime.SECONDS
    if field.endswith("_minutes"):
        return UnitOfTime.MINUTES
    if field.endswith("_hours"):
        return UnitOfTime.HOURS
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[EvodnikCoordinator] = hass.data[DOMAIN][entry.entry_id]
    entities: list[NumberEntity] = []
    for coordinator in coordinators:
        entities.append(EvodnikAttenuationLimitNumber(coordinator))
        for flowmeter in (1, 2):
            entities.extend(
                EvodnikDailyLimitNumber(coordinator, flowmeter, day)
                for day in DAY_NAMES
            )
        fields = coordinator.schema.get("actions", {}).get("set_config_field", {})
        entities.extend(
            EvodnikExperimentalConfigNumber(coordinator, field, spec)
            for field, spec in fields.items()
            if spec.get("write_tier") == "experimental"
            and field in EXPERIMENTAL_NAMES
        )
    async_add_entities(entities)


class EvodnikControlNumber(EvodnikEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.controls_available


class EvodnikAttenuationLimitNumber(EvodnikControlNumber):
    _attr_name = "Nastavit limit v útlumu – průtokoměr 1"
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_native_min_value = 1
    _attr_native_max_value = 999
    _attr_native_step = 1

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "control_attenuation_limit_1_liters")

    @property
    def native_value(self) -> int | None:
        field = self.coordinator.main_configuration.get("fields", {}).get(
            "attenuation_limit_1_liters"
        )
        return field.get("value") if isinstance(field, dict) else None

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_config_field(
                    "attenuation_limit_1_liters",
                    int(value),
                    self.coordinator.device_id,
                )
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Uložení limitu selhalo: {err}") from err


class EvodnikDailyLimitNumber(EvodnikControlNumber):
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_native_min_value = 0
    _attr_native_max_value = 50000
    _attr_native_step = 10

    def __init__(self, coordinator: EvodnikCoordinator, flowmeter: int, day: str) -> None:
        super().__init__(coordinator, f"control_daily_limit_{flowmeter}_{day}")
        self._flowmeter = flowmeter
        self._day = day
        self._attr_name = f"Nastavit denní limit {DAY_LABELS[day]} – průtokoměr {flowmeter}"
        self._attr_entity_registry_enabled_default = flowmeter == 1

    @property
    def native_value(self) -> int | None:
        return (
            self.coordinator.main_configuration.get("daily_limits_liters", {})
            .get(f"flowmeter_{self._flowmeter}", {})
            .get(self._day)
        )

    async def async_set_native_value(self, value: float) -> None:
        liters = int(round(value / 10) * 10)
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_daily_limit(
                    self._day,
                    self._flowmeter,
                    liters,
                    self.coordinator.device_id,
                )
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Uložení denního limitu selhalo: {err}") from err


class EvodnikExperimentalConfigNumber(EvodnikControlNumber):
    """One explicitly enabled experimental main-configuration field."""

    _attr_icon = "mdi:flask-outline"

    def __init__(
        self,
        coordinator: EvodnikCoordinator,
        field: str,
        spec: dict[str, object],
    ) -> None:
        super().__init__(coordinator, f"experimental_{field}")
        self._field = field
        self._attr_name = f"Experimentální: {EXPERIMENTAL_NAMES[field]}"
        self._attr_native_min_value = float(spec["minimum"])
        self._attr_native_max_value = float(spec["maximum"])
        self._attr_native_step = 1
        self._attr_native_unit_of_measurement = unit_for_field(field)

    @property
    def native_value(self) -> int | None:
        field = self.coordinator.main_configuration.get("fields", {}).get(
            self._field
        )
        return field.get("value") if isinstance(field, dict) else None

    @property
    def available(self) -> bool:
        return bool(
            super().available
            and self.coordinator.schema.get("experimental_writes")
        )

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_config_field(
                    self._field,
                    int(value),
                    self.coordinator.device_id,
                )
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(
                f"Uložení experimentální hodnoty selhalo: {err}"
            ) from err
