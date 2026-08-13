"""Dependency-free tests for the gateway HTTP client."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest


class ClientError(Exception):
    pass


class ClientResponseError(ClientError):
    pass


aiohttp = types.ModuleType("aiohttp")
aiohttp.ClientError = ClientError
aiohttp.ClientResponseError = ClientResponseError
aiohttp.ClientSession = object
sys.modules.setdefault("aiohttp", aiohttp)

API_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "evodnik_local"
    / "api.py"
)
SPEC = importlib.util.spec_from_file_location("evodnik_local_api", API_PATH)
assert SPEC and SPEC.loader
api_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(api_module)


class FakeResponse:
    def __init__(self, status: int, body: dict[str, object]) -> None:
        self.status = status
        self._body = body

    async def json(self, content_type: object = None) -> dict[str, object]:
        return self._body


class FakeContext:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response

    async def __aenter__(self) -> FakeResponse:
        return self.response

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[dict[str, object]] = []

    def request(self, method: str, url: str, **kwargs: object) -> FakeContext:
        self.calls.append({"method": method, "url": url, **kwargs})
        return FakeContext(self.responses.pop(0))


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_status_from_expected_url(self) -> None:
        session = FakeSession([FakeResponse(200, {"service": "evodnik-gateway"})])
        api = api_module.EvodnikApi(session, "192.0.2.180", 10063)
        result = await api.async_status()
        self.assertEqual(result["service"], "evodnik-gateway")
        self.assertEqual(
            session.calls[0]["url"],
            "http://192.0.2.180:10063/api/v1/status",
        )

    async def test_control_uses_internal_api_without_credentials(self) -> None:
        session = FakeSession([FakeResponse(200, {"ok": True})])
        api = api_module.EvodnikApi(session, "local-evodnik-gateway", 10063)
        await api.async_set_mode("automatic")
        call = session.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertNotIn("Authorization", call["headers"])
        self.assertEqual(call["json"], {"action": "set_mode", "mode": "automatic"})

    async def test_control_targets_one_gateway_device(self) -> None:
        session = FakeSession([FakeResponse(200, {"ok": True})])
        api = api_module.EvodnikApi(session, "local-evodnik-gateway", 10063)
        await api.async_set_mode("automatic", "192.0.2.102")
        self.assertEqual(
            session.calls[0]["json"],
            {
                "action": "set_mode",
                "mode": "automatic",
                "device_id": "192.0.2.102",
            },
        )

    async def test_refresh_snapshot_targets_one_gateway_device(self) -> None:
        session = FakeSession([FakeResponse(200, {"ok": True})])
        api = api_module.EvodnikApi(session, "local-evodnik-gateway", 10063)
        await api.async_refresh_snapshot("192.0.2.102")
        self.assertEqual(
            session.calls[0]["json"],
            {"action": "refresh_snapshot", "device_id": "192.0.2.102"},
        )

    async def test_reads_multi_device_endpoint(self) -> None:
        session = FakeSession([FakeResponse(200, {"devices": []})])
        api = api_module.EvodnikApi(session, "local-evodnik-gateway", 10063)
        await api.async_devices()
        self.assertEqual(
            session.calls[0]["url"],
            "http://local-evodnik-gateway:10063/api/v1/devices",
        )

    async def test_schedule_and_temporary_mode_payloads(self) -> None:
        session = FakeSession(
            [FakeResponse(200, {"ok": True}), FakeResponse(200, {"ok": True})]
        )
        api = api_module.EvodnikApi(session, "local-evodnik-gateway", 10063)
        slots = [
            {
                "start": "18:00",
                "end": "19:00",
                "flowmeter_1_limit_liters": 50,
                "flowmeter_2_limit_liters": 50,
            }
        ]
        await api.async_set_schedule_day("wednesday", slots, "192.0.2.102")
        await api.async_set_simulation_until(1786550400, "192.0.2.102")
        self.assertEqual(session.calls[0]["json"]["action"], "set_schedule_day")
        self.assertEqual(session.calls[0]["json"]["slots"], slots)
        self.assertEqual(
            session.calls[1]["json"]["until_epoch"], 1786550400
        )

    async def test_gateway_error_is_preserved(self) -> None:
        session = FakeSession(
            [FakeResponse(403, {"error": "control_disabled"})]
        )
        api = api_module.EvodnikApi(session, "local-evodnik-gateway", 10063)
        with self.assertRaises(api_module.EvodnikApiResponseError) as raised:
            await api.async_approve_open()
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(raised.exception.code, "control_disabled")


class PackageTests(unittest.TestCase):
    def test_required_manifest_fields_and_translations(self) -> None:
        root = Path(__file__).parents[1] / "custom_components" / "evodnik_local"
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["domain"], "evodnik_local")
        self.assertTrue(manifest["config_flow"])
        self.assertEqual(manifest["iot_class"], "local_polling")
        self.assertEqual(manifest["version"], "0.2.11")
        self.assertEqual(manifest["integration_type"], "hub")
        self.assertTrue(manifest["single_config_entry"])
        const_source = (root / "const.py").read_text(encoding="utf-8")
        number_source = (root / "number.py").read_text(encoding="utf-8")
        init_source = (root / "__init__.py").read_text(encoding="utf-8")
        calendar_source = (root / "calendar.py").read_text(encoding="utf-8")
        button_source = (root / "button.py").read_text(encoding="utf-8")
        sensor_source = (root / "sensor.py").read_text(encoding="utf-8")
        self.assertIn("local-evodnik-gateway", const_source)
        self.assertIn("fef1937e-evodnik-gateway", const_source)
        self.assertIn("timedelta(seconds=2)", const_source)
        self.assertNotIn("api_token", const_source)
        self.assertIn("EvodnikExperimentalConfigNumber", number_source)
        self.assertIn("home_assistant_fallback", (root / "coordinator.py").read_text(encoding="utf-8"))
        self.assertIn("_valid_schedule_slot", calendar_source)
        self.assertIn("async_migrate_entry", init_source)
        self.assertIn("async_entries_for_config_entry", init_source)
        self.assertIn("CalendarEntityFeature.CREATE_EVENT", calendar_source)
        self.assertIn('f"editable_schedule_{day}"', calendar_source)
        self.assertIn('f"editable_{kind}"', calendar_source)
        self.assertIn("EvodnikSimulationCalendar", calendar_source)
        self.assertIn('"editable_simulation"', calendar_source)
        self.assertNotIn("entities.extend(EvodnikScheduleSensor", sensor_source)
        self.assertIn("obsolete_schedule_sensor_ids", init_source)
        self.assertIn("calendar_unique_id_migrations", init_source)
        self.assertIn("obsolete_simulation_datetime_ids", init_source)
        self.assertNotIn("Platform.DATETIME", init_source)
        self.assertFalse((root / "datetime.py").exists())
        entity_source = (root / "entity.py").read_text(encoding="utf-8")
        self.assertIn("get_url(self.coordinator.hass", entity_source)
        self.assertIn("/calendar", entity_source)
        self.assertNotIn("hass.states.get(registry_entry.entity_id)", (root / "__init__.py").read_text(encoding="utf-8"))
        self.assertIn("EvodnikReopenExpectedSensor", sensor_source)
        self.assertIn("EvodnikPersistentVolumeSensor", sensor_source)
        self.assertTrue((root / "brand" / "icon.png").is_file())
        self.assertTrue((root / "brand" / "logo.png").is_file())
        self.assertNotIn('state.get("mode") == "automatic"', button_source)
        for language in ("en", "cs"):
            translation = json.loads(
                (root / "translations" / f"{language}.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertIn("config", translation)


if __name__ == "__main__":
    unittest.main()
