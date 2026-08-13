"""eVodnik Local integration."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from .api import EvodnikApi, EvodnikApiError
from .const import (
    AUTO_DISCOVERY_HOSTS,
    CONF_LEGACY_ENTITY_ID,
    DAY_NAMES,
    DEFAULT_PORT,
    DOMAIN,
)
from .coordinator import EvodnikCoordinator

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.NUMBER,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up eVodnik Local from a config entry."""
    session = async_get_clientsession(hass)
    api: EvodnikApi | None = None
    candidates = [
        EvodnikApi(session, candidate, DEFAULT_PORT)
        for candidate in AUTO_DISCOVERY_HOSTS
    ]
    for candidate in candidates:
        try:
            async with asyncio.timeout(2):
                status = await candidate.async_status()
            if status.get("service") == "evodnik-gateway":
                api = candidate
                break
        except (TimeoutError, EvodnikApiError):
            continue
    if api is None:
        raise ConfigEntryNotReady("eVodnik Gateway nebyla nalezena")
    try:
        devices = await api.async_devices()
        device_ids = [
            str(item["device_id"])
            for item in devices.get("devices", [])
            if isinstance(item, dict) and item.get("device_id")
        ]
        if not device_ids:
            raise ConfigEntryNotReady("Gateway zatím nemá připojený žádný eVodník")
        legacy_entity_id = entry.data.get(CONF_LEGACY_ENTITY_ID)
        coordinators = [
            EvodnikCoordinator(
                hass,
                api,
                item,
                str(legacy_entity_id)
                if index == 0 and legacy_entity_id
                else None,
            )
            for index, item in enumerate(device_ids)
        ]
        for coordinator in coordinators:
            await coordinator.async_config_entry_first_refresh()
    except EvodnikApiError as err:
        raise ConfigEntryNotReady(str(err)) from err

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinators

    # Development versions used more than one unique-ID prefix.  Remove only
    # orphaned registry rows owned by this config entry so HA no longer shows
    # duplicate "integration no longer provides this entity" items.  Active
    # entity IDs and their registry customizations are retained unchanged.
    registry = er.async_get(hass)

    # Schedule summaries used to be exposed as read-only sensor entities while
    # editable calendars used the same key in another entity domain.  Clean up
    # those obsolete sensors and migrate any already registered calendars to
    # explicit calendar-only unique IDs before the platforms are forwarded.
    calendar_unique_id_migrations: dict[str, str] = {}
    obsolete_schedule_sensor_ids: set[str] = set()
    obsolete_simulation_datetime_ids: set[str] = set()
    for coordinator in coordinators:
        prefix = coordinator.entity_id
        obsolete_simulation_datetime_ids.add(f"{prefix}_simulation_until")
        for day in DAY_NAMES:
            old_unique_id = f"{prefix}_schedule_{day}"
            calendar_unique_id_migrations[old_unique_id] = (
                f"{prefix}_editable_schedule_{day}"
            )
            obsolete_schedule_sensor_ids.add(old_unique_id)
        calendar_unique_id_migrations[f"{prefix}_higher_consumption"] = (
            f"{prefix}_editable_higher_consumption"
        )
        calendar_unique_id_migrations[f"{prefix}_vacation"] = (
            f"{prefix}_editable_vacation"
        )

    for registry_entry in er.async_entries_for_config_entry(
        registry, entry.entry_id
    ):
        if (
            registry_entry.entity_id.startswith("datetime.")
            and registry_entry.unique_id in obsolete_simulation_datetime_ids
        ):
            registry.async_remove(registry_entry.entity_id)
            continue
        if (
            registry_entry.entity_id.startswith("sensor.")
            and registry_entry.unique_id in obsolete_schedule_sensor_ids
        ):
            registry.async_remove(registry_entry.entity_id)
            continue
        if (
            registry_entry.entity_id.startswith("calendar.")
            and (
                new_unique_id := calendar_unique_id_migrations.get(
                    registry_entry.unique_id
                )
            )
        ):
            existing_entity_id = registry.async_get_entity_id(
                Platform.CALENDAR, DOMAIN, new_unique_id
            )
            if existing_entity_id and existing_entity_id != registry_entry.entity_id:
                registry.async_remove(registry_entry.entity_id)
            else:
                registry.async_update_entity(
                    registry_entry.entity_id, new_unique_id=new_unique_id
                )

    active_prefixes = tuple(f"{item.entity_id}_" for item in coordinators)
    for registry_entry in er.async_entries_for_config_entry(
        registry, entry.entry_id
    ):
        if (
            registry_entry.platform == DOMAIN
            and not registry_entry.unique_id.startswith(active_prefixes)
        ):
            registry.async_remove(registry_entry.entity_id)

    known_device_ids = frozenset(device_ids)

    async def _discover_new_devices(_now: object) -> None:
        try:
            payload = await api.async_devices()
        except EvodnikApiError:
            return
        current = frozenset(
            str(item["device_id"])
            for item in payload.get("devices", [])
            if isinstance(item, dict) and item.get("device_id")
        )
        if current != known_device_ids:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(
        async_track_time_interval(hass, _discover_new_devices, timedelta(seconds=30))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an eVodnik Local config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unloaded


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Keep all unique IDs created by integration 0.1 for the first device."""

    if entry.version < 3:
        legacy_entity_id = entry.data.get(CONF_LEGACY_ENTITY_ID)
        if entry.version == 1:
            legacy_entity_id = entry.entry_id
        data = (
            {CONF_LEGACY_ENTITY_ID: legacy_entity_id}
            if legacy_entity_id
            else {}
        )
        hass.config_entries.async_update_entry(
            entry, data=data, options={}, version=3
        )
    return True
