"""Constants for eVodnik Local."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "evodnik_local"
DEFAULT_PORT = 10063
DEFAULT_SCAN_INTERVAL = timedelta(seconds=10)

CONF_LEGACY_ENTITY_ID = "legacy_entity_id"

AUTO_DISCOVERY_HOSTS = (
    "local-evodnik-gateway",
    "127.0.0.1",
    "local_evodnik_gateway",
    "evodnik-gateway",
)

PLATFORMS = ["binary_sensor", "sensor", "select", "button", "calendar", "datetime", "number"]

DAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

DAY_LABELS = {
    "monday": "Pondělí",
    "tuesday": "Úterý",
    "wednesday": "Středa",
    "thursday": "Čtvrtek",
    "friday": "Pátek",
    "saturday": "Sobota",
    "sunday": "Neděle",
}

MODE_LABELS = {
    "automatic": "Automatický",
    "permanently_closed": "Trvale zavřená voda",
    "permanently_open": "Trvale otevřená voda",
    "unknown": "Neznámý",
}

REASON_LABELS = {
    "normal": "Normální stav",
    "flowmeter_1_limit_exceeded": "Překročen limit 1. průtokoměru",
    "unknown": "Neznámý důvod",
}
