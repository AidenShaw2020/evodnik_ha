"""Editable eVodnik schedules exposed as Home Assistant calendars."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import re
from typing import Any

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.components.calendar.const import CalendarEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import EvodnikApiError
from .const import DAY_LABELS, DAY_NAMES, DOMAIN
from .coordinator import EvodnikCoordinator
from .entity import EvodnikEntity

CRUD_FEATURES = (
    CalendarEntityFeature.CREATE_EVENT
    | CalendarEntityFeature.DELETE_EVENT
    | CalendarEntityFeature.UPDATE_EVENT
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[EvodnikCoordinator] = hass.data[DOMAIN][entry.entry_id]
    entities: list[CalendarEntity] = []
    for coordinator in coordinators:
        entities.extend(EvodnikScheduleCalendar(coordinator, day) for day in DAY_NAMES)
        entities.extend(
            (
                EvodnikIntervalCalendar(coordinator, "higher_consumption"),
                EvodnikIntervalCalendar(coordinator, "vacation"),
                EvodnikSimulationCalendar(coordinator),
            )
        )
    async_add_entities(entities)


def _local_datetime(value: datetime | date) -> datetime:
    if not isinstance(value, datetime):
        return dt_util.start_of_local_day(value)
    return dt_util.as_local(value)


def _device_epoch(value: datetime) -> int:
    """Encode the device's observed local-wall-clock epoch representation."""
    local = dt_util.as_local(value)
    return int(local.replace(tzinfo=timezone.utc).timestamp())


def _from_device_epoch(value: int) -> datetime:
    wall_clock = datetime.fromtimestamp(value, timezone.utc).replace(tzinfo=None)
    return wall_clock.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)


def _summary_limits(summary: str, *, second_default: bool = True) -> tuple[int, int]:
    values = [int(value) for value in re.findall(r"\d+", summary)]
    if not values:
        raise HomeAssistantError("Do názvu události zadejte limit v litrech, např. 50 l")
    first = values[0]
    second = values[1] if len(values) > 1 else (first if second_default else 0)
    if not 0 <= first <= 65534 or not 0 <= second <= 65534:
        raise HomeAssistantError("Limit musí být v rozsahu 0 až 65534 litrů")
    return first, second


def _valid_schedule_slot(slot: Any) -> bool:
    """Reject erased or partly captured slots before CalendarEntity sees them."""

    if not isinstance(slot, dict):
        return False
    try:
        start_hour, start_minute = (
            int(value) for value in str(slot["start"]).split(":")
        )
        end_hour, end_minute = (
            int(value) for value in str(slot["end"]).split(":")
        )
        int(slot.get("flowmeter_1_limit_liters", 0))
        int(slot.get("flowmeter_2_limit_liters", 0))
    except (KeyError, TypeError, ValueError):
        return False
    start = start_hour * 60 + start_minute
    end = end_hour * 60 + end_minute
    return (
        0 <= start_hour <= 23
        and 0 <= start_minute <= 59
        and 0 <= end_hour <= 24
        and 0 <= end_minute <= 59
        and (end_hour != 24 or end_minute == 0)
        and start < end <= 24 * 60
    )


class EvodnikScheduleCalendar(EvodnikEntity, CalendarEntity):
    """One recurring weekday schedule with up to 24 editable intervals."""

    _attr_icon = "mdi:calendar-clock"
    def __init__(self, coordinator: EvodnikCoordinator, day: str) -> None:
        super().__init__(coordinator, f"editable_schedule_{day}")
        self._day = day
        self._weekday = DAY_NAMES.index(day)
        self._attr_name = f"Plán {DAY_LABELS[day]}"

    @property
    def available(self) -> bool:
        # Reading the weekly schedule must not depend on write permissions.
        return super().available

    @property
    def supported_features(self) -> int:
        return (
            CRUD_FEATURES
            if self.coordinator.controls_available
            and self.coordinator.schema.get("experimental_writes")
            else 0
        )

    def _slots(self) -> list[dict[str, Any]]:
        pages: list[tuple[int, list[Any]]] = []
        for item in self.coordinator.shadow.get("schedules", {}).values():
            schedule = item.get("schedule", {}) if isinstance(item, dict) else {}
            if schedule.get("day") == self._day:
                pages.append((int(schedule.get("page", 0)), schedule.get("slots", [])))
        result: list[dict[str, Any]] = []
        for _page, slots in sorted(pages):
            result.extend(dict(slot) for slot in slots if _valid_schedule_slot(slot))
        return result

    def _event_for(self, day_value: date, index: int, slot: dict[str, Any]) -> CalendarEvent:
        start_hour, start_minute = (int(value) for value in slot["start"].split(":"))
        end_hour, end_minute = (int(value) for value in slot["end"].split(":"))
        start = datetime.combine(day_value, time(start_hour, start_minute), dt_util.DEFAULT_TIME_ZONE)
        if end_hour == 24:
            end = datetime.combine(day_value + timedelta(days=1), time.min, dt_util.DEFAULT_TIME_ZONE)
        else:
            end = datetime.combine(day_value, time(end_hour, end_minute), dt_util.DEFAULT_TIME_ZONE)
        limit_1 = int(slot.get("flowmeter_1_limit_liters", 0))
        limit_2 = int(slot.get("flowmeter_2_limit_liters", limit_1))
        return CalendarEvent(
            start=start,
            end=end,
            summary=f"{limit_1} l / {limit_2} l",
            description="Limity průtokoměru 1 a 2. Časy musí být po 10 minutách.",
            uid=f"{self._day}:{index}",
        )

    def _events_between(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        slots = self._slots()
        current = start.date() - timedelta(days=1)
        last = end.date()
        events: list[CalendarEvent] = []
        while current <= last:
            if current.weekday() == self._weekday:
                for index, slot in enumerate(slots):
                    event = self._event_for(current, index, slot)
                    if event.end > start and event.start < end:
                        events.append(event)
            current += timedelta(days=1)
        return sorted(events, key=lambda item: item.start)

    @property
    def event(self) -> CalendarEvent | None:
        now = dt_util.now()
        events = self._events_between(now - timedelta(days=1), now + timedelta(days=8))
        return next((item for item in events if item.end > now), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return self._events_between(start_date, end_date)

    def _slot_from_event(self, event: dict[str, Any]) -> dict[str, Any]:
        start = _local_datetime(event["start"])
        end = _local_datetime(event["end"])
        if start.weekday() != self._weekday:
            raise HomeAssistantError(f"Začátek musí být v den {DAY_LABELS[self._day]}")
        if start.minute % 10 or end.minute % 10 or start.second or end.second:
            raise HomeAssistantError("Časy plánu musí být po celých 10 minutách")
        if end.date() == start.date() + timedelta(days=1) and end.time() == time.min:
            end_text = "24:00"
        elif end.date() == start.date():
            end_text = end.strftime("%H:%M")
        else:
            raise HomeAssistantError("Interval plánu musí skončit ve stejný den nebo ve 24:00")
        limit_1, limit_2 = _summary_limits(str(event.get("summary", "")))
        return {
            "start": start.strftime("%H:%M"),
            "end": end_text,
            "flowmeter_1_limit_liters": limit_1,
            "flowmeter_2_limit_liters": limit_2,
        }

    async def _write(self, slots: list[dict[str, Any]]) -> None:
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_schedule_day(
                    self._day, slots, self.coordinator.device_id
                )
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Uložení plánu selhalo: {err}") from err
        self.async_update_event_listeners()

    async def async_create_event(self, **kwargs: Any) -> None:
        slots = self._slots()
        slots.append(self._slot_from_event(kwargs))
        await self._write(slots)

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None
    ) -> None:
        try:
            index = int(uid.rsplit(":", 1)[1])
            slots = self._slots()
            slots.pop(index)
        except (IndexError, ValueError) as err:
            raise HomeAssistantError("Událost plánu již neexistuje") from err
        await self._write(slots)

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        try:
            index = int(uid.rsplit(":", 1)[1])
            slots = self._slots()
            slots[index] = self._slot_from_event(event)
        except (IndexError, ValueError) as err:
            raise HomeAssistantError("Událost plánu již neexistuje") from err
        await self._write(slots)


class EvodnikIntervalCalendar(EvodnikEntity, CalendarEntity):
    """Editable finite intervals for higher-consumption and vacation modes."""

    def __init__(self, coordinator: EvodnikCoordinator, kind: str) -> None:
        super().__init__(coordinator, f"editable_{kind}")
        self._kind = kind
        if kind == "higher_consumption":
            self._attr_name = "Vyšší spotřeba"
            self._attr_icon = "mdi:water-plus"
            self._address = "0x00000064"
            self._size = 8
            self._maximum = 4
        else:
            self._attr_name = "Jedete na dovolenou"
            self._attr_icon = "mdi:bag-suitcase"
            self._address = "0x00000084"
            self._size = 12
            self._maximum = 8

    @property
    def available(self) -> bool:
        return super().available

    @property
    def supported_features(self) -> int:
        return (
            CRUD_FEATURES
            if self.coordinator.controls_available
            and self.coordinator.schema.get("experimental_writes")
            else 0
        )

    def _intervals(self) -> list[dict[str, int]]:
        register = self.coordinator.shadow.get("registers", {}).get(self._address, {})
        try:
            data = bytes.fromhex(register.get("data_hex", ""))
        except (TypeError, ValueError):
            return []
        result: list[dict[str, int]] = []
        for index in range(0, len(data), self._size):
            raw = data[index : index + self._size]
            if len(raw) != self._size or raw == b"\xff" * self._size:
                continue
            item = {
                "start_epoch": int.from_bytes(raw[0:4], "little"),
                "end_epoch": int.from_bytes(raw[4:8], "little"),
            }
            if self._kind == "vacation":
                item["limit_liters"] = int.from_bytes(raw[8:10], "big")
            result.append(item)
        return result

    def _calendar_events(self) -> list[CalendarEvent]:
        events = []
        for index, item in enumerate(self._intervals()):
            try:
                start = _from_device_epoch(item["start_epoch"])
                end = _from_device_epoch(item["end_epoch"])
            except (KeyError, OSError, OverflowError, ValueError):
                continue
            if start >= end:
                continue
            summary = (
                f"Dovolená – limit {item['limit_liters']} l"
                if self._kind == "vacation"
                else "Vyšší spotřeba"
            )
            events.append(
                CalendarEvent(
                    start=start,
                    end=end,
                    summary=summary,
                    description=(
                        "Limit zadejte jako číslo v názvu události."
                        if self._kind == "vacation"
                        else "Po dobu intervalu je ochrana dočasně vypnuta."
                    ),
                    uid=f"{self._kind}:{index}",
                )
            )
        return events

    @property
    def event(self) -> CalendarEvent | None:
        now = dt_util.now()
        return next((item for item in self._calendar_events() if item.end > now), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [
            item
            for item in self._calendar_events()
            if item.end > start_date and item.start < end_date
        ]

    def _interval_from_event(self, event: dict[str, Any]) -> dict[str, int]:
        start = _local_datetime(event["start"])
        end = _local_datetime(event["end"])
        if start >= end:
            raise HomeAssistantError("Konec intervalu musí být po začátku")
        result = {"start_epoch": _device_epoch(start), "end_epoch": _device_epoch(end)}
        if self._kind == "vacation":
            result["limit_liters"] = _summary_limits(
                str(event.get("summary", "")), second_default=False
            )[0]
            if result["limit_liters"] < 1:
                raise HomeAssistantError("Limit dovolené musí být alespoň 1 litr")
        return result

    async def _write(self, intervals: list[dict[str, int]]) -> None:
        if len(intervals) > self._maximum:
            raise HomeAssistantError(f"Zařízení podporuje nejvýše {self._maximum} intervalů")
        try:
            operation = (
                self.coordinator.api.async_set_higher_consumption_intervals(
                    intervals, self.coordinator.device_id
                )
                if self._kind == "higher_consumption"
                else self.coordinator.api.async_set_vacation_intervals(
                    intervals, self.coordinator.device_id
                )
            )
            await self.coordinator.async_execute(operation)
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Uložení intervalu selhalo: {err}") from err
        self.async_update_event_listeners()

    async def async_create_event(self, **kwargs: Any) -> None:
        intervals = self._intervals()
        intervals.append(self._interval_from_event(kwargs))
        await self._write(intervals)

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None
    ) -> None:
        try:
            index = int(uid.rsplit(":", 1)[1])
            intervals = self._intervals()
            intervals.pop(index)
        except (IndexError, ValueError) as err:
            raise HomeAssistantError("Interval již neexistuje") from err
        await self._write(intervals)


class EvodnikSimulationCalendar(EvodnikEntity, CalendarEntity):
    """Expose the immediate simulation mode as one editable calendar event."""

    _attr_name = "Simulační režim"
    _attr_icon = "mdi:sine-wave"

    def __init__(self, coordinator: EvodnikCoordinator) -> None:
        super().__init__(coordinator, "editable_simulation")
        self._observed_expiry: int | None = None
        self._observed_start: datetime | None = None

    @property
    def supported_features(self) -> int:
        return (
            CRUD_FEATURES
            if self.coordinator.controls_available
            and self.coordinator.schema.get("experimental_writes")
            else 0
        )

    def _expiry(self) -> int | None:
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
        return value or None

    def _calendar_event(self) -> CalendarEvent | None:
        expiry = self._expiry()
        if expiry is None:
            self._observed_expiry = None
            self._observed_start = None
            return None
        try:
            end = _from_device_epoch(expiry)
        except (OSError, OverflowError, ValueError):
            return None
        now = dt_util.now()
        if end <= now:
            self._observed_expiry = None
            self._observed_start = None
            return None
        if expiry != self._observed_expiry or self._observed_start is None:
            self._observed_expiry = expiry
            self._observed_start = now
        return CalendarEvent(
            start=self._observed_start,
            end=end,
            summary="Simulační režim",
            description=(
                "Simulační režim se aktivuje ihned po uložení události; "
                "rozhodující je čas konce."
            ),
            uid="simulation:0",
        )

    @property
    def event(self) -> CalendarEvent | None:
        return self._calendar_event()

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        event = self._calendar_event()
        if event is None or event.end <= start_date or event.start >= end_date:
            return []
        return [event]

    def _expiry_from_event(self, event: dict[str, Any]) -> tuple[int, datetime]:
        start = _local_datetime(event["start"])
        end = _local_datetime(event["end"])
        now = dt_util.now()
        if start > now + timedelta(minutes=5):
            raise HomeAssistantError(
                "Simulační režim se spouští ihned; nastavte začátek na aktuální čas"
            )
        if end <= now:
            raise HomeAssistantError(
                "Konec simulačního režimu musí být v budoucnosti"
            )
        return _device_epoch(end), now

    async def _write_expiry(self, expiry: int, start: datetime | None) -> None:
        try:
            await self.coordinator.async_execute(
                self.coordinator.api.async_set_simulation_until(
                    expiry, self.coordinator.device_id
                )
            )
        except EvodnikApiError as err:
            raise HomeAssistantError(f"Nastavení simulace selhalo: {err}") from err
        self._observed_expiry = expiry or None
        self._observed_start = start if expiry else None
        self.async_update_event_listeners()

    async def async_create_event(self, **kwargs: Any) -> None:
        expiry, start = self._expiry_from_event(kwargs)
        await self._write_expiry(expiry, start)

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        if uid != "simulation:0":
            raise HomeAssistantError("Událost simulačního režimu již neexistuje")
        await self._write_expiry(0, None)

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        if uid != "simulation:0":
            raise HomeAssistantError("Událost simulačního režimu již neexistuje")
        expiry, start = self._expiry_from_event(event)
        await self._write_expiry(expiry, start)

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        try:
            index = int(uid.rsplit(":", 1)[1])
            intervals = self._intervals()
            intervals[index] = self._interval_from_event(event)
        except (IndexError, ValueError) as err:
            raise HomeAssistantError("Interval již neexistuje") from err
        await self._write(intervals)
