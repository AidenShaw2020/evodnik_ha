"""HTTP client for the eVodnik gateway API."""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import ClientError, ClientResponseError, ClientSession

class EvodnikApiError(Exception):
    """Base API error."""


class EvodnikApiConnectionError(EvodnikApiError):
    """The gateway could not be reached."""


class EvodnikApiResponseError(EvodnikApiError):
    """The gateway returned an invalid or unsuccessful response."""

    def __init__(self, status: int, code: str, detail: str | None = None) -> None:
        super().__init__(detail or code)
        self.status = status
        self.code = code
        self.detail = detail


class EvodnikApi:
    """Small asynchronous client for gateway 0.3 and newer."""

    def __init__(
        self,
        session: ClientSession,
        host: str,
        port: int,
    ) -> None:
        self._session = session
        self.host = host.strip().strip("/")
        self.port = int(port)

    @property
    def base_url(self) -> str:
        """Return the API root URL."""
        host = self.host
        if not host.startswith(("http://", "https://")):
            host = f"http://{host}"
        return f"{host}:{self.port}/api/v1"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        try:
            async with asyncio.timeout(10):
                async with self._session.request(
                    method,
                    f"{self.base_url}/{path.lstrip('/')}",
                    json=payload,
                    headers=headers,
                ) as response:
                    try:
                        body = await response.json(content_type=None)
                    except (ValueError, TypeError) as err:
                        raise EvodnikApiResponseError(
                            response.status,
                            "invalid_json",
                            "Gateway nevrátil platný JSON",
                        ) from err
                    if response.status >= 400:
                        code = str(body.get("error", f"http_{response.status}"))
                        detail = body.get("detail")
                        raise EvodnikApiResponseError(response.status, code, detail)
                    if not isinstance(body, dict):
                        raise EvodnikApiResponseError(
                            response.status,
                            "invalid_response",
                            "Kořen odpovědi není objekt",
                        )
                    return body
        except EvodnikApiResponseError:
            raise
        except (TimeoutError, ClientError, ClientResponseError, OSError) as err:
            raise EvodnikApiConnectionError(str(err)) from err

    async def async_status(self) -> dict[str, Any]:
        return await self._request("GET", "status")

    async def async_device(self) -> dict[str, Any]:
        return await self._request("GET", "device")

    async def async_devices(self) -> dict[str, Any]:
        return await self._request("GET", "devices")

    async def async_device_by_id(self, device_id: str) -> dict[str, Any]:
        return await self._request("GET", f"devices/{device_id}")

    async def async_control_schema(self) -> dict[str, Any]:
        return await self._request("GET", "control/schema")

    async def async_control(
        self, payload: dict[str, Any], device_id: str | None = None
    ) -> dict[str, Any]:
        if device_id is not None:
            payload = {**payload, "device_id": device_id}
        return await self._request("POST", "control", payload=payload)

    async def async_set_mode(
        self, mode: str, device_id: str | None = None
    ) -> dict[str, Any]:
        return await self.async_control(
            {"action": "set_mode", "mode": mode}, device_id
        )

    async def async_approve_open(self, device_id: str | None = None) -> dict[str, Any]:
        return await self.async_control({"action": "approve_open"}, device_id)

    async def async_refresh_snapshot(
        self, device_id: str | None = None
    ) -> dict[str, Any]:
        """Read configuration and schedules from the connected device."""
        return await self.async_control({"action": "refresh_snapshot"}, device_id)

    async def async_set_config_field(
        self, field: str, value: int, device_id: str | None = None
    ) -> dict[str, Any]:
        return await self.async_control(
            {"action": "set_config_field", "field": field, "value": value},
            device_id,
        )

    async def async_set_daily_limit(
        self,
        day: str,
        flowmeter: int,
        liters: int,
        device_id: str | None = None,
    ) -> dict[str, Any]:
        return await self.async_control(
            {
                "action": "set_daily_limit",
                "day": day,
                "flowmeter": flowmeter,
                "liters": liters,
            },
            device_id,
        )

    async def async_set_schedule_day(
        self,
        day: str,
        slots: list[dict[str, Any]],
        device_id: str | None = None,
    ) -> dict[str, Any]:
        return await self.async_control(
            {"action": "set_schedule_day", "day": day, "slots": slots},
            device_id,
        )

    async def async_set_higher_consumption_intervals(
        self,
        intervals: list[dict[str, int]],
        device_id: str | None = None,
    ) -> dict[str, Any]:
        return await self.async_control(
            {"action": "set_higher_consumption_intervals", "intervals": intervals},
            device_id,
        )

    async def async_set_vacation_intervals(
        self,
        intervals: list[dict[str, int]],
        device_id: str | None = None,
    ) -> dict[str, Any]:
        return await self.async_control(
            {"action": "set_vacation_intervals", "intervals": intervals},
            device_id,
        )

    async def async_set_simulation_until(
        self, until_epoch: int, device_id: str | None = None
    ) -> dict[str, Any]:
        return await self.async_control(
            {"action": "set_simulation_until", "until_epoch": until_epoch},
            device_id,
        )
