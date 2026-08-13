#!/usr/bin/env python3
"""Local eVodnik TCP gateway, cloud proxy and guarded control API."""

from __future__ import annotations

import argparse
import asyncio
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import ipaddress
import logging
import os
from pathlib import Path
import signal
import socket
import time
from typing import Any, Deque
from urllib.parse import parse_qs, urlsplit


VERSION = "0.4.7"
TRUSTED_CONTROL_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("127.0.0.0/8", "::1/128", "172.30.32.0/23")
)
DEFAULTS: dict[str, Any] = {
    "cloud_enabled": True,
    "cloud_host": "servis.evodnik.cz",
    "cloud_port": 10062,
    "listen_port": 10062,
    "api_port": 10063,
    "log_payloads": True,
    "log_max_mb": 25,
    "recent_chunks": 200,
    "control_enabled": False,
    "experimental_writes": False,
    "command_timeout_seconds": 3,
}

LOGGER = logging.getLogger("evodnik_gateway")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def crc16_x25(data: bytes) -> int:
    """Return CRC-16/X-25 (reflected 0x1021, init/xorout 0xffff)."""

    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def unstuff_frame(frame: bytes) -> bytes:
    """Remove 0x7d byte stuffing from a framed wire message.

    Delimiter bytes are not part of the escaped body. Every byte following 0x7d
    in the body is XORed with 0x20 (for example 7d e0 -> c0 and 7d 5d -> 7d).
    """

    if len(frame) < 2 or frame[0] != 0xC0 or frame[-1] != 0xC1:
        return frame
    result = bytearray([0xC0])
    index = 1
    end = len(frame) - 1
    while index < end:
        byte = frame[index]
        if byte == 0x7D and index + 1 < end:
            result.append(frame[index + 1] ^ 0x20)
            index += 2
        else:
            result.append(byte)
            index += 1
    result.append(0xC1)
    return bytes(result)


def stuff_frame(frame: bytes) -> bytes:
    """Apply eVodnik byte stuffing to a complete logical frame."""

    if len(frame) < 2 or frame[0] != 0xC0 or frame[-1] != 0xC1:
        raise ValueError("frame must be delimited by c0/c1")
    result = bytearray([0xC0])
    for byte in frame[1:-1]:
        if byte in (0xC0, 0xC1, 0x7D):
            result.extend((0x7D, byte ^ 0x20))
        else:
            result.append(byte)
    result.append(0xC1)
    return bytes(result)


def build_request(sequence: int, command: int, parameters: bytes) -> bytes:
    """Build and stuff a cloud/gateway-to-device request frame."""

    if not 0 <= sequence <= 0xFF or not 0 <= command <= 0xFF:
        raise ValueError("sequence and command must fit in one byte")
    body = bytes((0x01, sequence, command)) + parameters
    crc = crc16_x25(body).to_bytes(2, "big")
    return stuff_frame(b"\xc0" + body + crc + b"\xc1")


def build_register_write(sequence: int, command: int, address: int, data: bytes) -> bytes:
    """Build a guarded register/block write request."""

    if not 0 <= address <= 0xFFFFFFFF:
        raise ValueError("address must fit in four bytes")
    if len(data) > 0xFF:
        raise ValueError("write data is too long")
    parameters = address.to_bytes(4, "big") + bytes((len(data),)) + data
    return build_request(sequence, command, parameters)


def build_register_read(sequence: int, command: int, address: int, length: int) -> bytes:
    """Build a read-only register/block request."""

    if not 0 <= address <= 0xFFFFFFFF:
        raise ValueError("address must fit in four bytes")
    if not 1 <= length <= 0xFF:
        raise ValueError("read length must be 1..255")
    return build_request(
        sequence,
        command,
        address.to_bytes(4, "big") + bytes((length,)),
    )


def build_ack(sequence: int, command: int) -> bytes:
    """Build a device-style ACK (used by tests and local emulation work)."""

    body = bytes((sequence, 0x01, command)) + b"\x00" * 5
    crc = crc16_x25(body).to_bytes(2, "big")
    return stuff_frame(b"\xc0" + body + crc + b"\xc1")


def decode_time_code(value: int) -> str | None:
    """Decode the observed 10-minute schedule code (0x15 == 00:00)."""

    minutes = (value - 0x15) * 10
    if not 0 <= minutes <= 24 * 60:
        return None
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


CONFIG_FIELDS: dict[str, dict[str, Any]] = {
    "attenuation_limit_1_liters": {"offset": 0, "minimum": 1, "maximum": 999, "tier": "verified"},
    "attenuation_limit_2_liters": {"offset": 2, "minimum": 1, "maximum": 999, "tier": "read_only"},
    "zero_flow_timeout_1_seconds": {"offset": 4, "minimum": 1, "maximum": 120, "tier": "experimental"},
    "leak_evaluation_1_minutes": {"offset": 6, "minimum": 1, "maximum": 999, "tier": "experimental"},
    "leak_volume_1_liters": {"offset": 8, "minimum": 3, "maximum": 999, "tier": "experimental"},
    "leak_block_minutes": {"offset": 10, "minimum": 0, "maximum": 900, "tier": "experimental"},
    "flowmeter_count": {"offset": 12, "minimum": 1, "maximum": 2, "tier": "read_only"},
    "test_limit_liters": {"offset": 14, "minimum": 1, "maximum": 999, "tier": "experimental"},
    "minimum_flow_countdown_1_lpm": {"offset": 16, "minimum": 1, "maximum": 999, "tier": "read_only"},
    "packed_output_flags": {"offset": 18, "minimum": 0, "maximum": 65535, "tier": "read_only"},
    "valve_exercise_delay_minutes": {"offset": 20, "minimum": 1, "maximum": 999, "tier": "experimental"},
    "valve_exercise_duration_seconds": {"offset": 22, "minimum": 1, "maximum": 999, "tier": "experimental"},
    "mode_code": {"offset": 24, "minimum": 0, "maximum": 65535, "tier": "read_only"},
    "liters_per_pulse": {"offset": 26, "minimum": 1, "maximum": 10, "tier": "read_only"},
    "zero_flow_timeout_2_seconds": {"offset": 28, "minimum": 1, "maximum": 120, "tier": "read_only"},
    "leak_evaluation_mode_hours": {"offset": 30, "minimum": 0, "maximum": 12, "tier": "experimental"},
    "leak_evaluation_2_minutes": {"offset": 32, "minimum": 1, "maximum": 999, "tier": "read_only"},
    "leak_volume_2_liters": {"offset": 34, "minimum": 3, "maximum": 999, "tier": "read_only"},
    "minimum_flow_countdown_2_lpm": {"offset": 36, "minimum": 1, "maximum": 999, "tier": "read_only"},
    "return_from_off_hours": {"offset": 38, "minimum": 0, "maximum": 24, "tier": "experimental"},
    "valve_exercise_time_code": {"offset": 40, "minimum": 0, "maximum": 255, "tier": "read_only"},
    "packed_schedule_flags": {"offset": 42, "minimum": 0, "maximum": 65535, "tier": "read_only"},
}


DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def decode_main_config(data: bytes) -> dict[str, Any]:
    """Decode the observed 78-byte HSP4/HSP47 main configuration block."""

    result: dict[str, Any] = {
        "valid_length": len(data) == 78,
        "length": len(data),
        "raw_hex": data.hex(" "),
        "fields": {},
        "daily_limits_liters": {},
    }
    for name, spec in CONFIG_FIELDS.items():
        offset = int(spec["offset"])
        if offset + 2 <= len(data):
            result["fields"][name] = {
                "value": int.from_bytes(data[offset : offset + 2], "big"),
                "offset": offset,
                "write_tier": spec["tier"],
            }
    time_field = result["fields"].get("valve_exercise_time_code")
    if time_field:
        time_field["time"] = decode_time_code(int(time_field["value"]))

    # Confirmed by the controlled 0 -> 10 litre Monday test. The stored unit is 10 l.
    if len(data) >= 78:
        for channel in range(2):
            values: dict[str, int] = {}
            base = 50 + channel * 14
            for day, name in enumerate(DAY_NAMES):
                values[name] = int.from_bytes(data[base + day * 2 : base + day * 2 + 2], "big") * 10
            result["daily_limits_liters"][f"flowmeter_{channel + 1}"] = values
    return result


def decode_schedule_block(address: int, data: bytes) -> dict[str, Any] | None:
    """Decode one of fourteen 72-byte weekly schedule pages."""

    if len(data) != 72 or address % 72:
        return None
    block = address // 72
    if not 0 <= block < 14:
        return None
    slots: list[dict[str, Any] | None] = []
    for index in range(12):
        raw = data[index * 6 : index * 6 + 6]
        if raw == b"\xff" * 6:
            slots.append(None)
            continue
        slots.append(
            {
                "flowmeter_1_limit_liters": int.from_bytes(raw[0:2], "big"),
                "flowmeter_2_limit_liters": int.from_bytes(raw[2:4], "big"),
                "start_code": raw[4],
                "start": decode_time_code(raw[4]),
                "end_code": raw[5],
                "end": decode_time_code(raw[5]),
            }
        )
    return {
        "day": DAY_NAMES[block // 2],
        "page": block % 2,
        "address": address,
        "slots": slots,
        "raw_hex": data.hex(" "),
    }


class FrameExtractor:
    """Reassemble C0...C1 protocol frames from an arbitrary TCP byte stream."""

    MAX_BUFFER = 64 * 1024

    def __init__(self) -> None:
        self.buffer = bytearray()

    def feed(self, payload: bytes) -> list[bytes]:
        self.buffer.extend(payload)
        frames: list[bytes] = []

        while self.buffer:
            try:
                start = self.buffer.index(0xC0)
            except ValueError:
                self.buffer.clear()
                break

            if start:
                del self.buffer[:start]

            try:
                end = self.buffer.index(0xC1, 1)
            except ValueError:
                if len(self.buffer) > self.MAX_BUFFER:
                    self.buffer.clear()
                break

            frames.append(bytes(self.buffer[: end + 1]))
            del self.buffer[: end + 1]

        return frames


def device_local_epoch(value: int) -> str | None:
    """Render the device's local-wall-clock epoch without applying a timezone."""

    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def decode_event_record(record: bytes) -> dict[str, Any]:
    """Decode one observed 32-byte event record."""

    epoch = int.from_bytes(record[0:4], "little")
    return {
        "device_local_epoch": epoch,
        "device_local_datetime": device_local_epoch(epoch),
        "event_category_candidate": record[6],
        "event_code_candidate": record[7],
        "channel_candidate": record[23],
        "volume_counter_liters": int.from_bytes(record[24:28], "little"),
        "record_hex": record.hex(" "),
    }


def printable_strings(payload: bytes, minimum: int = 4) -> list[str]:
    strings: list[str] = []
    current = bytearray()
    for byte in payload + b"\x00":
        if 0x20 <= byte <= 0x7E:
            current.append(byte)
        else:
            if len(current) >= minimum:
                strings.append(current.decode("ascii"))
            current.clear()
    return strings


def decode_frame(frame: bytes, direction: str) -> dict[str, Any]:
    """Decode known protocol structure while retaining unknown fields."""

    wire_frame = frame
    frame = unstuff_frame(wire_frame)
    decoded: dict[str, Any] = {
        "valid_envelope": len(frame) >= 7 and frame[0] == 0xC0 and frame[-1] == 0xC1,
        "byte_stuffed": wire_frame != frame,
        "wire_length": len(wire_frame),
        "logical_length": len(frame),
    }
    if wire_frame != frame:
        decoded["logical_hex"] = frame.hex(" ")
    if not decoded["valid_envelope"]:
        return decoded

    wire_crc = int.from_bytes(frame[-3:-1], "big")
    calculated_crc = crc16_x25(frame[1:-3])
    command = frame[3]
    is_request = direction in ("cloud_to_device", "gateway_to_device")
    sequence = frame[2] if is_request else frame[1]
    decoded.update(
        {
            "command": command,
            "command_hex": f"0x{command:02x}",
            "sequence": sequence,
            "sequence_hex": f"0x{sequence:02x}",
            "crc_valid": wire_crc == calculated_crc,
            "crc_wire": f"0x{wire_crc:04x}",
            "crc_calculated": f"0x{calculated_crc:04x}",
            "parameters_hex": frame[4:-3].hex(" "),
        }
    )

    if command == 0x20:
        if is_request and len(frame) >= 12:
            address = int.from_bytes(frame[4:8], "big")
            length = frame[8]
            data = frame[9:-3]
            decoded.update(
                {
                    "message_type": "memory_write",
                    "write_address": address,
                    "write_address_hex": f"0x{address:08x}",
                    "write_length": length,
                    "write_data_hex": data.hex(" "),
                    "write_length_valid": length == len(data),
                }
            )
            if address == 0x50 and len(data) == 4:
                epoch = int.from_bytes(data, "little")
                decoded.update(
                    {
                        "register_name": "simulation_until",
                        "device_local_epoch": epoch,
                        "device_local_datetime": device_local_epoch(epoch),
                    }
                )
            elif address == 0x64 and len(data) == 32:
                slots: list[dict[str, Any] | None] = []
                for slot in range(4):
                    raw = data[slot * 8 : slot * 8 + 8]
                    if raw == b"\xff" * 8:
                        slots.append(None)
                        continue
                    start = int.from_bytes(raw[:4], "little")
                    end_epoch = int.from_bytes(raw[4:], "little")
                    slots.append(
                        {
                            "start_epoch": start,
                            "start_datetime": device_local_epoch(start),
                            "end_epoch": end_epoch,
                            "end_datetime": device_local_epoch(end_epoch),
                        }
                    )
                decoded["register_name"] = "higher_consumption_intervals"
                decoded["intervals"] = slots
            elif address == 0x02 and len(data) == 78:
                decoded["register_name"] = "main_configuration"
                decoded["configuration"] = decode_main_config(data)
            elif address == 0x1A and len(data) == 2:
                mode_code = int.from_bytes(data, "big")
                decoded.update(
                    {
                        "register_name": "mode",
                        "mode_code": mode_code,
                        "mode": {
                            0xC7: "automatic",
                            0xC8: "permanently_closed",
                            0xC9: "permanently_open",
                        }.get(mode_code, "unknown"),
                    }
                )
            elif address == 0x84 and len(data) == 96:
                slots = []
                for slot in range(8):
                    raw = data[slot * 12 : slot * 12 + 12]
                    if raw == b"\xff" * 12:
                        slots.append(None)
                        continue
                    start = int.from_bytes(raw[0:4], "little")
                    end_epoch = int.from_bytes(raw[4:8], "little")
                    slots.append(
                        {
                            "start_epoch": start,
                            "start_datetime": device_local_epoch(start),
                            "end_epoch": end_epoch,
                            "end_datetime": device_local_epoch(end_epoch),
                            "limit_liters": int.from_bytes(raw[8:10], "big"),
                            "reserved_hex": raw[10:12].hex(" "),
                        }
                    )
                decoded["register_name"] = "vacation_intervals"
                decoded["intervals"] = slots
        else:
            decoded["message_type"] = "memory_write_ack"

    elif command in (0x21, 0x51):
        kind = "memory" if command == 0x21 else "schedule"
        if len(frame) >= 12:
            address = int.from_bytes(frame[4:8], "big")
            length = frame[8]
            data = frame[9:-3]
            decoded.update(
                {
                    "message_type": f"{kind}_read_request"
                    if is_request
                    else f"{kind}_read_response",
                    "read_address": address,
                    "read_address_hex": f"0x{address:08x}",
                    "read_length": length,
                    "read_data_hex": data.hex(" "),
                    "read_length_valid": not is_request and length == len(data),
                }
            )
            if not is_request and command == 0x21:
                if address == 0x02 and len(data) == 78:
                    decoded["register_name"] = "main_configuration"
                    decoded["configuration"] = decode_main_config(data)
                elif address == 0x50 and len(data) == 4:
                    decoded["register_name"] = "simulation_until"
                elif address == 0x64 and len(data) == 32:
                    decoded["register_name"] = "higher_consumption_intervals"
                elif address == 0x84 and len(data) == 96:
                    decoded["register_name"] = "vacation_intervals"
            elif not is_request and command == 0x51:
                schedule = decode_schedule_block(address, data)
                if schedule is not None:
                    decoded["schedule"] = schedule

    elif command == 0x30:
        if is_request and len(frame) == 16:
            decoded["message_type"] = "time_sync"
            epoch = int.from_bytes(frame[9:13], "little")
            decoded["device_local_epoch"] = epoch
            decoded["device_local_datetime"] = device_local_epoch(epoch)
        elif is_request and len(frame) >= 12:
            address = int.from_bytes(frame[4:8], "big")
            length = frame[8]
            data = frame[9:-3]
            decoded.update(
                {
                    "message_type": "command_write_request",
                    "write_address": address,
                    "write_address_hex": f"0x{address:08x}",
                    "write_length": length,
                    "write_data_hex": data.hex(" "),
                    "write_length_valid": length == len(data),
                }
            )
        else:
            decoded["message_type"] = "command_write_ack"

    elif command == 0x31:
        if is_request:
            decoded["message_type"] = "status_query"
            decoded["query_selector_hex"] = frame[4:9].hex(" ")
        elif len(frame) >= 100:
            decoded["message_type"] = "device_identification"
            decoded["ascii_strings"] = printable_strings(frame[9:-3])
            epoch = int.from_bytes(frame[9:13], "little")
            decoded["device_local_epoch"] = epoch
            decoded["device_local_datetime"] = device_local_epoch(epoch)
        else:
            decoded["message_type"] = "status_response"
            status_payload = frame[9:-3]
            decoded["status_payload_hex"] = status_payload.hex(" ")
            if len(frame) >= 28:
                decoded["event_address"] = int.from_bytes(frame[11:13], "little")
                decoded["event_address_hex"] = f"0x{decoded['event_address']:04x}"
            if len(status_payload) >= 16:
                physical_open = status_payload[7] == 1
                requested_open = status_payload[11] == 1
                reason_code = status_payload[8]
                mode_code = status_payload[13]
                decoded["device_state"] = {
                    "physical_valve_open": physical_open,
                    "requested_valve_open": requested_open,
                    "valve_transition": physical_open != requested_open,
                    "reason_code": reason_code,
                    "reason": {
                        0x01: "normal",
                        0x04: "flowmeter_1_limit_exceeded",
                    }.get(reason_code, "unknown"),
                    "mode_code": mode_code,
                    "mode": {
                        0xC7: "automatic",
                        0xC8: "permanently_closed",
                        0xC9: "permanently_open",
                    }.get(mode_code, "unknown"),
                }

    elif command == 0x41:
        address = int.from_bytes(frame[6:8], "big") if len(frame) >= 12 else None
        length = frame[8] if len(frame) >= 12 else None
        decoded["event_address"] = address
        decoded["event_address_hex"] = f"0x{address:04x}" if address is not None else None
        decoded["requested_length"] = length
        if is_request:
            decoded["message_type"] = "event_record_query"
        else:
            decoded["message_type"] = "event_record"
            record = frame[9:-3]
            decoded["record_hex"] = record.hex(" ")
            if len(record) >= 32:
                records = [
                    decode_event_record(record[offset : offset + 32])
                    for offset in range(0, len(record) - 31, 32)
                ]
                decoded.update(records[-1])
                decoded["event_records"] = records
                decoded["event_record_count"] = len(records)
                decoded["trailing_record_bytes"] = len(record) % 32
                decoded["experimental_fields"] = True
    elif command == 0x50:
        if is_request and len(frame) >= 12:
            address = int.from_bytes(frame[4:8], "big")
            length = frame[8]
            data = frame[9:-3]
            decoded.update(
                {
                    "message_type": "schedule_write",
                    "write_address": address,
                    "write_address_hex": f"0x{address:08x}",
                    "write_length": length,
                    "write_data_hex": data.hex(" "),
                    "write_length_valid": length == len(data),
                }
            )
            schedule = decode_schedule_block(address, data)
            if schedule is not None:
                decoded["schedule"] = schedule
        else:
            decoded["message_type"] = "schedule_write_ack"
    else:
        decoded["message_type"] = "unknown"

    return decoded


def load_config(path: Path) -> dict[str, Any]:
    config = dict(DEFAULTS)
    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, dict):
            raise ValueError("Configuration root must be a JSON object")
        config.update(loaded)

    for key in (
        "cloud_port",
        "listen_port",
        "api_port",
        "log_max_mb",
        "recent_chunks",
        "command_timeout_seconds",
    ):
        config[key] = int(config[key])
    for key in ("cloud_enabled", "log_payloads", "control_enabled", "experimental_writes"):
        config[key] = bool(config[key])
    config["cloud_host"] = str(config["cloud_host"])
    return config


class JsonlTrafficLog:
    """Append-only JSONL traffic log with a single rotated backup."""

    def __init__(self, path: Path, max_bytes: int) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict[str, Any]) -> None:
        encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        if self.path.exists() and self.path.stat().st_size + len(encoded.encode("utf-8")) > self.max_bytes:
            rotated = self.path.with_suffix(self.path.suffix + ".1")
            if rotated.exists():
                rotated.unlink()
            self.path.replace(rotated)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
            handle.flush()


@dataclass
class Counters:
    device_to_cloud_bytes: int = 0
    cloud_to_device_bytes: int = 0
    device_to_cloud_chunks: int = 0
    cloud_to_device_chunks: int = 0


class ControlError(Exception):
    def __init__(self, status: int, code: str, detail: str | None = None) -> None:
        super().__init__(detail or code)
        self.status = status
        self.code = code
        self.detail = detail


class Gateway:
    def __init__(
        self, config: dict[str, Any], data_dir: Path, *, runtime_only: bool = False
    ) -> None:
        self.config = config
        self.data_dir = data_dir
        self.started_monotonic = time.monotonic()
        self.started_at = utc_now()
        self.counters = Counters()
        self.recent: Deque[dict[str, Any]] = deque(maxlen=config["recent_chunks"])
        self.recent_frames: Deque[dict[str, Any]] = deque(maxlen=config["recent_chunks"])
        self.frame_extractors: dict[tuple[str, str], FrameExtractor] = {}
        self.protocol_stats: dict[str, int] = {
            "frames_total": 0,
            "frames_valid_crc": 0,
            "frames_invalid_crc": 0,
            "cloud_to_device_frames": 0,
            "device_to_cloud_frames": 0,
            "gateway_to_device_frames": 0,
        }
        self.protocol_latest: dict[str, dict[str, Any]] = {}
        self.latest_volume_counter_liters: int | None = None
        self.consumption_path = data_dir / "consumption_state.json"
        consumption_state_exists = self.consumption_path.exists()
        self.consumption = self.load_consumption()
        if not consumption_state_exists:
            self.recover_consumption_from_traffic()
        self.latest_event: dict[str, Any] | None = None
        self.latest_device_state: dict[str, Any] | None = None
        self.shadow_path = data_dir / "shadow_state.json"
        self.shadow: dict[str, Any] = self.load_shadow()
        if not self.shadow.get("registers") and not self.shadow.get("schedules"):
            self.recover_shadow_from_traffic()
        self.traffic_log = JsonlTrafficLog(
            data_dir / "traffic.jsonl", config["log_max_mb"] * 1024 * 1024
        )
        self.device_server: asyncio.AbstractServer | None = None
        self.api_server: asyncio.AbstractServer | None = None
        self.device_connected = False
        self.upstream_connected = False
        self.device_peer: str | None = None
        self.current_session: str | None = None
        self.session_sequence = 0
        self.last_device_data_at: str | None = None
        self.last_cloud_data_at: str | None = None
        self.device_writer: asyncio.StreamWriter | None = None
        self.cloud_writer: asyncio.StreamWriter | None = None
        self.device_write_lock = asyncio.Lock()
        self.command_lock = asyncio.Lock()
        self.session_replace_lock = asyncio.Lock()
        self.pending_commands: dict[tuple[int, int], asyncio.Future[dict[str, Any]]] = {}
        self.valve_status_poll_task: asyncio.Task[None] | None = None
        self.inject_sequence = 0xF0
        self.recent_cloud_sequences: Deque[int] = deque(maxlen=64)
        self.last_cloud_write_monotonic = 0.0
        self.runtime_only = runtime_only
        self.devices: dict[str, Gateway] = {}
        self.legacy_shadow_claimed = False

    def load_shadow(self) -> dict[str, Any]:
        if not self.shadow_path.exists():
            return {"version": 1, "updated_at": None, "registers": {}, "schedules": {}}
        try:
            loaded = json.loads(self.shadow_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("shadow root is not an object")
            loaded.setdefault("registers", {})
            loaded.setdefault("schedules", {})
            return loaded
        except (OSError, ValueError, json.JSONDecodeError):
            LOGGER.exception("Unable to load shadow state; starting empty")
            return {"version": 1, "updated_at": None, "registers": {}, "schedules": {}}

    def save_shadow(self) -> None:
        self.shadow["version"] = 1
        self.shadow["updated_at"] = utc_now()
        temporary = self.shadow_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.shadow, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        temporary.replace(self.shadow_path)

    def merge_legacy_shadow(self, runtime: "Gateway") -> int:
        """Merge the pre-multi-device shadow into the first connected device.

        Older releases stored all observed registers at the add-on root.  A
        device shadow may already contain a recent mode write, so requiring it
        to be completely empty would discard the older main configuration and
        schedules.  Merge each record independently and retain the newest copy.
        """

        if self.runtime_only or self.legacy_shadow_claimed:
            return 0
        if not self.shadow.get("registers") and not self.shadow.get("schedules"):
            return 0

        merged = 0
        for section in ("registers", "schedules"):
            source = self.shadow.get(section, {})
            target = runtime.shadow.setdefault(section, {})
            if not isinstance(source, dict) or not isinstance(target, dict):
                continue
            for key, candidate in source.items():
                current = target.get(key)
                candidate_time = (
                    str(candidate.get("observed_at", ""))
                    if isinstance(candidate, dict)
                    else ""
                )
                current_time = (
                    str(current.get("observed_at", ""))
                    if isinstance(current, dict)
                    else ""
                )
                if current is None or (
                    candidate_time and candidate_time > current_time
                ):
                    target[key] = json.loads(json.dumps(candidate))
                    merged += 1

        self.legacy_shadow_claimed = True
        if merged:
            runtime.save_shadow()
        return merged

    def load_consumption(self) -> dict[str, Any]:
        """Load the gateway-derived monotonic water counter."""

        default = {
            "version": 1,
            "started_at": utc_now(),
            "updated_at": None,
            "total_liters": 0,
            "channels": {},
            "seen_record_ids": [],
        }
        if not self.consumption_path.exists():
            return default
        try:
            loaded = json.loads(self.consumption_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("consumption state is not an object")
            loaded.setdefault("version", 1)
            loaded.setdefault("started_at", utc_now())
            loaded.setdefault("updated_at", None)
            loaded.setdefault("total_liters", 0)
            loaded.setdefault("channels", {})
            loaded.setdefault("seen_record_ids", [])
            return loaded
        except (OSError, ValueError, json.JSONDecodeError):
            LOGGER.exception("Unable to load consumption state; starting at zero")
            return default

    def save_consumption(self) -> None:
        self.consumption["version"] = 1
        self.consumption["updated_at"] = utc_now()
        temporary = self.consumption_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.consumption, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        temporary.replace(self.consumption_path)

    def update_persistent_consumption(self, decoded: dict[str, Any]) -> None:
        """Accumulate checkpoint deltas once per unique event record.

        The device counter rises during one draw and can reset for the next one.
        Therefore an increase contributes only the difference, while a decrease
        contributes the new checkpoint.  Identical/replayed records contribute
        nothing, including after an add-on restart.
        """

        records = decoded.get("event_records")
        if not isinstance(records, list):
            return
        seen_list = self.consumption.get("seen_record_ids", [])
        if not isinstance(seen_list, list):
            seen_list = []
        seen = set(str(value) for value in seen_list)
        channels = self.consumption.get("channels", {})
        if not isinstance(channels, dict):
            channels = {}
        changed = False
        last_delta = 0
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("record_hex"), str):
                continue
            try:
                raw = bytes.fromhex(record["record_hex"])
                checkpoint = int(record["volume_counter_liters"])
                epoch = int(record["device_local_epoch"])
                channel = str(int(record.get("channel_candidate", 1)))
            except (TypeError, ValueError, KeyError):
                continue
            record_id = hashlib.sha256(raw).hexdigest()
            if record_id in seen:
                continue
            seen.add(record_id)
            seen_list.append(record_id)
            changed = True

            channel_state = channels.get(channel, {})
            if not isinstance(channel_state, dict):
                channel_state = {}
            previous_epoch = channel_state.get("last_epoch")
            previous = channel_state.get("last_checkpoint_liters")
            if isinstance(previous_epoch, int) and epoch < previous_epoch:
                # A previously unseen historical record must not move the live
                # accumulator backwards or be counted as a new draw.
                continue
            if not isinstance(previous, int):
                delta = checkpoint
            elif checkpoint >= previous:
                delta = checkpoint - previous
            else:
                delta = checkpoint
            delta = max(0, delta)
            channel_state.update(
                {
                    "total_liters": int(channel_state.get("total_liters", 0)) + delta,
                    "last_checkpoint_liters": checkpoint,
                    "last_epoch": epoch,
                    "last_record_id": record_id,
                }
            )
            channels[channel] = channel_state
            last_delta += delta

        if changed:
            self.consumption["seen_record_ids"] = seen_list[-4096:]
            self.consumption["channels"] = channels
            self.consumption["total_liters"] = sum(
                int(value.get("total_liters", 0))
                for value in channels.values()
                if isinstance(value, dict)
            )
            self.consumption["last_delta_liters"] = last_delta
            self.save_consumption()

    def recover_consumption_from_traffic(self) -> None:
        """Seed the accumulator from retained, complete historical frames."""

        before = int(self.consumption.get("total_liters", 0))
        frames = 0
        for path in (self.data_dir / "traffic.jsonl.1", self.data_dir / "traffic.jsonl"):
            if not path.exists():
                continue
            try:
                with path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            record = json.loads(line)
                            if (
                                record.get("kind") != "frame"
                                or record.get("direction") != "device_to_cloud"
                                or not isinstance(record.get("hex"), str)
                            ):
                                continue
                            decoded = decode_frame(
                                bytes.fromhex(record["hex"]), "device_to_cloud"
                            )
                            if (
                                decoded.get("crc_valid")
                                and decoded.get("message_type") == "event_record"
                            ):
                                self.update_persistent_consumption(decoded)
                                frames += 1
                        except (ValueError, json.JSONDecodeError, TypeError):
                            continue
            except OSError:
                LOGGER.exception("Unable to scan %s for consumption recovery", path)
        if frames:
            LOGGER.info(
                "Recovered persistent consumption from %d event frames: %d -> %d liters",
                frames,
                before,
                int(self.consumption.get("total_liters", 0)),
            )

    def recover_shadow_from_traffic(self) -> None:
        recovered = 0
        for path in (self.data_dir / "traffic.jsonl.1", self.data_dir / "traffic.jsonl"):
            if not path.exists():
                continue
            try:
                with path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            record = json.loads(line)
                            if (
                                record.get("kind") != "frame"
                                or record.get("direction") != "cloud_to_device"
                                or not isinstance(record.get("hex"), str)
                            ):
                                continue
                            decoded = decode_frame(bytes.fromhex(record["hex"]), "cloud_to_device")
                            before = (
                                len(self.shadow.get("registers", {})),
                                len(self.shadow.get("schedules", {})),
                            )
                            self.update_shadow_from_frame(decoded, "cloud_to_device")
                            after = (
                                len(self.shadow.get("registers", {})),
                                len(self.shadow.get("schedules", {})),
                            )
                            if after != before or decoded.get("message_type") in (
                                "memory_write",
                                "schedule_write",
                            ):
                                recovered += 1
                        except (ValueError, json.JSONDecodeError, TypeError):
                            continue
            except OSError:
                LOGGER.exception("Unable to scan %s for shadow recovery", path)
        if recovered:
            LOGGER.info("Recovered configuration shadow from %d traffic frames", recovered)

    def update_shadow_from_frame(self, decoded: dict[str, Any], direction: str) -> None:
        if not decoded.get("crc_valid"):
            return
        message_type = decoded.get("message_type")
        if direction == "cloud_to_device" and message_type == "memory_write":
            address = decoded.get("write_address")
            data_hex = decoded.get("write_data_hex")
            if address is None or data_hex is None:
                return
            self.shadow["registers"][f"0x{int(address):08x}"] = {
                "data_hex": data_hex,
                "length": decoded.get("write_length"),
                "observed_at": utc_now(),
                "register_name": decoded.get("register_name"),
            }
            self.save_shadow()
        elif (
            direction == "cloud_to_device"
            and message_type == "schedule_write"
            and decoded.get("schedule")
        ):
            address = int(decoded["write_address"])
            self.shadow["schedules"][f"0x{address:08x}"] = {
                "data_hex": decoded["write_data_hex"],
                "length": decoded["write_length"],
                "observed_at": utc_now(),
                "schedule": decoded["schedule"],
            }
            self.save_shadow()
        elif (
            direction == "device_to_cloud"
            and message_type == "memory_read_response"
            and decoded.get("read_length_valid")
        ):
            address = int(decoded["read_address"])
            self.shadow["registers"][f"0x{address:08x}"] = {
                "data_hex": decoded["read_data_hex"],
                "length": decoded["read_length"],
                "observed_at": utc_now(),
                "register_name": decoded.get("register_name"),
                "source": "device_read",
            }
            self.save_shadow()
        elif (
            direction == "device_to_cloud"
            and message_type == "schedule_read_response"
            and decoded.get("read_length_valid")
            and decoded.get("schedule")
        ):
            address = int(decoded["read_address"])
            self.shadow["schedules"][f"0x{address:08x}"] = {
                "data_hex": decoded["read_data_hex"],
                "length": decoded["read_length"],
                "observed_at": utc_now(),
                "schedule": decoded["schedule"],
                "source": "device_read",
            }
            self.save_shadow()

    @property
    def listen_port(self) -> int:
        if self.device_server and self.device_server.sockets:
            return int(self.device_server.sockets[0].getsockname()[1])
        return int(self.config["listen_port"])

    @property
    def api_port(self) -> int:
        if self.api_server and self.api_server.sockets:
            return int(self.api_server.sockets[0].getsockname()[1])
        return int(self.config["api_port"])

    async def start(self) -> None:
        self.device_server = await asyncio.start_server(
            self.handle_device, "0.0.0.0", self.config["listen_port"]
        )
        self.api_server = await asyncio.start_server(
            self.handle_api, "0.0.0.0", self.config["api_port"]
        )
        self.record_event(
            "gateway_started",
            listen_port=self.listen_port,
            api_port=self.api_port,
            cloud_enabled=self.config["cloud_enabled"],
            cloud_host=self.config["cloud_host"],
            cloud_port=self.config["cloud_port"],
        )
        LOGGER.info(
            "Gateway listening on TCP %s; diagnostics API on TCP %s; upstream %s:%s (%s)",
            self.listen_port,
            self.api_port,
            self.config["cloud_host"],
            self.config["cloud_port"],
            "enabled" if self.config["cloud_enabled"] else "disabled",
        )

    async def stop(self) -> None:
        for server in (self.device_server, self.api_server):
            if server:
                server.close()
                await server.wait_closed()
        background_tasks: list[asyncio.Task[None]] = []
        for runtime in (self, *self.devices.values()):
            if runtime.valve_status_poll_task is not None:
                runtime.valve_status_poll_task.cancel()
                background_tasks.append(runtime.valve_status_poll_task)
                runtime.valve_status_poll_task = None
        if background_tasks:
            await asyncio.gather(*background_tasks, return_exceptions=True)
        for runtime in self.devices.values():
            for writer in (runtime.device_writer, runtime.cloud_writer):
                if writer is not None:
                    writer.close()
        self.record_event("gateway_stopped")

    def record_event(self, event: str, **fields: Any) -> None:
        record: dict[str, Any] = {"timestamp": utc_now(), "kind": "event", "event": event}
        record.update(fields)
        self.traffic_log.append(record)
        LOGGER.info("%s %s", event, fields if fields else "")

    def record_chunk(self, session: str, direction: str, payload: bytes) -> None:
        record: dict[str, Any] = {
            "timestamp": utc_now(),
            "kind": "chunk",
            "session": session,
            "direction": direction,
            "length": len(payload),
        }
        if self.config["log_payloads"]:
            record["hex"] = payload.hex(" ")
        self.traffic_log.append(record)
        self.recent.append(record)
        console_payload = payload.hex(" ") if self.config["log_payloads"] else "<hidden>"
        LOGGER.info("%s %d bytes: %s", direction, len(payload), console_payload)

        if direction == "device_to_cloud":
            self.counters.device_to_cloud_bytes += len(payload)
            self.counters.device_to_cloud_chunks += 1
            self.last_device_data_at = record["timestamp"]
        else:
            self.counters.cloud_to_device_bytes += len(payload)
            self.counters.cloud_to_device_chunks += 1
            self.last_cloud_data_at = record["timestamp"]

        extractor = self.frame_extractors.setdefault(
            (session, direction), FrameExtractor()
        )
        for frame in extractor.feed(payload):
            self.record_frame(session, direction, frame)

    def record_frame(self, session: str, direction: str, frame: bytes) -> None:
        decoded = decode_frame(frame, direction)
        record: dict[str, Any] = {
            "timestamp": utc_now(),
            "kind": "frame",
            "session": session,
            "direction": direction,
            "length": len(frame),
            "decoded": decoded,
        }
        if self.config["log_payloads"]:
            record["hex"] = frame.hex(" ")
        self.traffic_log.append(record)
        self.recent_frames.append(record)

        self.protocol_stats["frames_total"] += 1
        direction_key = f"{direction}_frames"
        self.protocol_stats[direction_key] = self.protocol_stats.get(direction_key, 0) + 1
        if decoded.get("crc_valid"):
            self.protocol_stats["frames_valid_crc"] += 1
        else:
            self.protocol_stats["frames_invalid_crc"] += 1

        command_hex = decoded.get("command_hex", "unknown")
        self.protocol_latest[f"{direction}:{command_hex}"] = record
        if decoded.get("crc_valid") and decoded.get("message_type") == "event_record":
            self.latest_event = record
            self.update_persistent_consumption(decoded)
        if decoded.get("crc_valid") and "volume_counter_liters" in decoded:
            self.latest_volume_counter_liters = int(decoded["volume_counter_liters"])
        if decoded.get("message_type") == "status_response" and decoded.get("device_state"):
            previous_state = self.latest_device_state or {}
            next_state = {
                "observed_at": record["timestamp"],
                **decoded["device_state"],
            }
            # Keep an in-progress local reopen countdown until physical
            # telemetry confirms that the valve has opened.  This metadata is
            # local-only and does not override the physical valve bit.
            if (
                not next_state.get("physical_valve_open")
                and next_state.get("requested_valve_open") is True
                and previous_state.get("reopen_expected_at")
            ):
                next_state["reopen_expected_at"] = previous_state[
                    "reopen_expected_at"
                ]
                next_state["reopen_delay_seconds"] = previous_state.get(
                    "reopen_delay_seconds", 60
                )
            self.latest_device_state = next_state
        if direction == "cloud_to_device" and "sequence" in decoded:
            self.recent_cloud_sequences.append(int(decoded["sequence"]))
            self.last_cloud_write_monotonic = time.monotonic()
        self.update_shadow_from_frame(decoded, direction)
        if direction == "cloud_to_device" and decoded.get("crc_valid"):
            self.observe_cloud_valve_command(decoded)

        LOGGER.info(
            "frame %s cmd=%s seq=%s len=%d crc=%s",
            direction,
            command_hex,
            decoded.get("sequence_hex", "unknown"),
            len(frame),
            "ok" if decoded.get("crc_valid") else "INVALID",
        )

    def observe_cloud_valve_command(self, decoded: dict[str, Any]) -> None:
        """Apply the same fast transition tracking to official-cloud controls."""

        state = dict(self.latest_device_state or {})
        acknowledged_at = datetime.now(timezone.utc)
        changed = False
        mode = decoded.get("mode") if decoded.get("register_name") == "mode" else None
        if mode in ("automatic", "permanently_closed", "permanently_open"):
            previous_mode = state.get("mode")
            state.update(
                {
                    "mode": mode,
                    "mode_code": decoded.get("mode_code"),
                    "mode_updated_at": acknowledged_at.isoformat(),
                    "mode_source": "cloud_command",
                }
            )
            if mode == "permanently_closed":
                state["requested_valve_open"] = False
                state.pop("reopen_expected_at", None)
                state.pop("reopen_delay_seconds", None)
            elif mode == "permanently_open":
                state["requested_valve_open"] = True
            elif (
                previous_mode == "permanently_closed"
                and state.get("physical_valve_open") is False
            ):
                state["requested_valve_open"] = True
            if (
                state.get("requested_valve_open") is True
                and state.get("physical_valve_open") is False
                and mode in ("automatic", "permanently_open")
            ):
                state["reopen_expected_at"] = (
                    acknowledged_at + timedelta(seconds=60)
                ).isoformat()
                state["reopen_delay_seconds"] = 60
            changed = True
        elif (
            decoded.get("command") == 0x30
            and decoded.get("message_type") == "command_write_request"
            and decoded.get("write_address") == 0x40
            and decoded.get("write_length_valid")
        ):
            state.update(
                {
                    "requested_valve_open": True,
                    "requested_valve_updated_at": acknowledged_at.isoformat(),
                    "requested_valve_source": "cloud_command",
                    "reopen_expected_at": (
                        acknowledged_at + timedelta(seconds=60)
                    ).isoformat(),
                    "reopen_delay_seconds": 60,
                }
            )
            changed = True
        if not changed:
            return
        if "physical_valve_open" in state and "requested_valve_open" in state:
            state["valve_transition"] = (
                state["physical_valve_open"] != state["requested_valve_open"]
            )
        self.latest_device_state = state
        self.schedule_valve_status_poll()
        self.record_event(
            "cloud_valve_command_observed",
            mode=mode,
            command=decoded.get("command_hex"),
        )

    @staticmethod
    def tune_socket(writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        if sock is None:
            return
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            LOGGER.debug("Unable to set TCP socket options", exc_info=True)

    @staticmethod
    def device_id_from_peer(peer: str) -> str:
        """Return a stable URL-safe ID; one eVodnik has one static VLAN address."""

        return peer.replace(":", "-").replace("%", "-")

    async def handle_device(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Route every peer to an independent device/cloud runtime."""

        peer_info = writer.get_extra_info("peername")
        peer = str(peer_info[0]) if isinstance(peer_info, tuple) else str(peer_info)
        device_id = self.device_id_from_peer(peer)
        runtime = self.devices.get(device_id)
        if runtime is None:
            device_dir = self.data_dir / "devices" / device_id
            device_dir.mkdir(parents=True, exist_ok=True)
            runtime = Gateway(self.config, device_dir, runtime_only=True)
            self.devices[device_id] = runtime
        merged = self.merge_legacy_shadow(runtime)
        if merged:
            LOGGER.info(
                "Merged %d legacy shadow records into device %s", merged, device_id
            )
        await runtime._handle_device_session(reader, writer)

    async def _handle_device_session(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer_info = writer.get_extra_info("peername")
        peer = str(peer_info[0]) if isinstance(peer_info, tuple) else str(peer_info)

        async with self.session_replace_lock:
            if self.device_connected:
                replaced_session = self.current_session
                previous_device_writer = self.device_writer
                previous_cloud_writer = self.cloud_writer
                self.record_event(
                    "device_session_replaced",
                    peer=peer,
                    replaced_session=replaced_session,
                )
                for previous_writer in (previous_device_writer, previous_cloud_writer):
                    if previous_writer is not None and previous_writer is not writer:
                        previous_writer.close()
                if self.valve_status_poll_task is not None:
                    self.valve_status_poll_task.cancel()
                    self.valve_status_poll_task = None
                for future in self.pending_commands.values():
                    if not future.done():
                        future.set_exception(ConnectionError("device session replaced"))
                self.pending_commands.clear()
            self.device_connected = True
            self.device_peer = peer
            self.session_sequence += 1
            session = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{self.session_sequence}"
            self.current_session = session
            self.device_writer = writer
        self.tune_socket(writer)
        self.record_event("device_connected", session=session, peer=peer)

        upstream_reader: asyncio.StreamReader | None = None
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            if not self.config["cloud_enabled"]:
                self.record_event("capture_only_session", session=session)
                await self.pipe_device_local_only(reader, session)
                return

            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(
                        self.config["cloud_host"], self.config["cloud_port"]
                    ),
                    timeout=10,
                )
            except Exception as err:
                self.record_event(
                    "upstream_connect_failed",
                    session=session,
                    error=f"{type(err).__name__}: {err}",
                )
                return

            self.tune_socket(upstream_writer)
            self.cloud_writer = upstream_writer
            self.upstream_connected = True
            self.record_event(
                "upstream_connected",
                session=session,
                host=self.config["cloud_host"],
                port=self.config["cloud_port"],
            )

            tasks = {
                asyncio.create_task(
                    self.pipe_device_to_cloud(reader, upstream_writer, session)
                ),
                asyncio.create_task(
                    self.pipe_cloud_to_device(upstream_reader, writer, session)
                ),
            }
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*done, *pending, return_exceptions=True)
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
                try:
                    await upstream_writer.wait_closed()
                except (ConnectionError, OSError):
                    pass
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
            self.record_event("session_closed", session=session, peer=peer)
            self.frame_extractors.pop((session, "device_to_cloud"), None)
            self.frame_extractors.pop((session, "cloud_to_device"), None)
            # A newer connection from the same device may already own this
            # runtime. Never let the superseded session clear the new one.
            if self.current_session == session:
                self.device_connected = False
                self.upstream_connected = False
                self.device_peer = None
                self.current_session = None
                self.device_writer = None
                self.cloud_writer = None
                if self.valve_status_poll_task is not None:
                    self.valve_status_poll_task.cancel()
                    self.valve_status_poll_task = None
                for future in self.pending_commands.values():
                    if not future.done():
                        future.set_exception(ConnectionError("device session closed"))
                self.pending_commands.clear()

    async def pipe_cloud_to_device(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        session: str,
    ) -> None:
        while True:
            payload = await reader.read(4096)
            if not payload:
                return
            self.record_chunk(session, "cloud_to_device", payload)
            async with self.device_write_lock:
                writer.write(payload)
                await writer.drain()

    async def pipe_device_to_cloud(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        session: str,
    ) -> None:
        """Forward device data while consuming ACKs for gateway-generated commands."""

        buffer = bytearray()
        while True:
            payload = await reader.read(4096)
            if not payload:
                if buffer:
                    writer.write(buffer)
                    await writer.drain()
                return
            self.record_chunk(session, "device_to_cloud", payload)
            buffer.extend(payload)

            while buffer:
                try:
                    start = buffer.index(0xC0)
                except ValueError:
                    writer.write(buffer)
                    await writer.drain()
                    buffer.clear()
                    break
                if start:
                    writer.write(buffer[:start])
                    await writer.drain()
                    del buffer[:start]
                try:
                    end = buffer.index(0xC1, 1)
                except ValueError:
                    break
                frame = bytes(buffer[: end + 1])
                del buffer[: end + 1]
                decoded = decode_frame(frame, "device_to_cloud")
                key = (int(decoded.get("command", -1)), int(decoded.get("sequence", -1)))
                future = self.pending_commands.get(key)
                if future is not None and not future.done() and decoded.get("crc_valid"):
                    result = {"frame_hex": frame.hex(" "), "decoded": decoded}
                    future.set_result(result)
                    self.record_event(
                        "local_command_ack_intercepted",
                        session=session,
                        command=decoded.get("command_hex"),
                        sequence=decoded.get("sequence_hex"),
                    )
                    continue
                writer.write(frame)
                await writer.drain()

    async def pipe_device_local_only(
        self, reader: asyncio.StreamReader, session: str
    ) -> None:
        """Consume device frames without an upstream and resolve local ACKs."""

        extractor = FrameExtractor()
        while payload := await reader.read(4096):
            self.record_chunk(session, "device_to_cloud", payload)
            for frame in extractor.feed(payload):
                decoded = decode_frame(frame, "device_to_cloud")
                key = (int(decoded.get("command", -1)), int(decoded.get("sequence", -1)))
                future = self.pending_commands.get(key)
                if future is not None and not future.done() and decoded.get("crc_valid"):
                    future.set_result({"frame_hex": frame.hex(" "), "decoded": decoded})
                    self.record_event(
                        "local_command_ack_intercepted",
                        session=session,
                        command=decoded.get("command_hex"),
                        sequence=decoded.get("sequence_hex"),
                    )

    def next_injection_sequence(self) -> int:
        unavailable = set(self.recent_cloud_sequences)
        unavailable.update(sequence for _command, sequence in self.pending_commands)
        for _ in range(256):
            candidate = self.inject_sequence
            self.inject_sequence = (self.inject_sequence + 1) & 0xFF
            if candidate not in unavailable:
                return candidate
        raise ControlError(409, "no_sequence_available")

    async def execute_register_write(
        self, command: int, address: int, data: bytes
    ) -> dict[str, Any]:
        if not self.config["control_enabled"]:
            raise ControlError(403, "control_disabled")
        if self.device_writer is None or self.current_session is None or not self.device_connected:
            raise ControlError(409, "device_not_connected")

        async with self.command_lock:
            sequence = self.next_injection_sequence()
            frame = build_register_write(sequence, command, address, data)
            key = (command, sequence)
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self.pending_commands[key] = future
            try:
                # Hold the lock through the ACK so a cloud request cannot share the
                # device's single request/response window with the local command.
                async with self.device_write_lock:
                    if self.device_writer is None:
                        raise ControlError(409, "device_not_connected")
                    self.record_frame(self.current_session, "gateway_to_device", frame)
                    self.record_event(
                        "local_command_sent",
                        session=self.current_session,
                        command=f"0x{command:02x}",
                        sequence=f"0x{sequence:02x}",
                        address=f"0x{address:08x}",
                        length=len(data),
                    )
                    self.device_writer.write(frame)
                    await self.device_writer.drain()
                    try:
                        ack = await asyncio.wait_for(
                            asyncio.shield(future),
                            timeout=float(self.config["command_timeout_seconds"]),
                        )
                    except TimeoutError as err:
                        raise ControlError(504, "device_ack_timeout") from err
                result = {
                    "ok": True,
                    "command": f"0x{command:02x}",
                    "sequence": f"0x{sequence:02x}",
                    "address": f"0x{address:08x}",
                    "data_hex": data.hex(" "),
                    "ack": ack,
                }
                decoded_request = decode_frame(frame, "cloud_to_device")
                self.update_shadow_from_frame(decoded_request, "cloud_to_device")
                return result
            except ControlError:
                raise
            except (ConnectionError, OSError) as err:
                raise ControlError(409, "device_connection_lost") from err
            finally:
                self.pending_commands.pop(key, None)

    async def execute_register_read(
        self, command: int, address: int, length: int
    ) -> dict[str, Any]:
        """Read one device block without forwarding the response to cloud."""

        if self.device_writer is None or self.current_session is None or not self.device_connected:
            raise ControlError(409, "device_not_connected")

        async with self.command_lock:
            sequence = self.next_injection_sequence()
            frame = build_register_read(sequence, command, address, length)
            key = (command, sequence)
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self.pending_commands[key] = future
            try:
                async with self.device_write_lock:
                    if self.device_writer is None:
                        raise ControlError(409, "device_not_connected")
                    self.record_frame(self.current_session, "gateway_to_device", frame)
                    self.record_event(
                        "local_read_sent",
                        session=self.current_session,
                        command=f"0x{command:02x}",
                        sequence=f"0x{sequence:02x}",
                        address=f"0x{address:08x}",
                        length=length,
                    )
                    self.device_writer.write(frame)
                    await self.device_writer.drain()
                    try:
                        response = await asyncio.wait_for(
                            asyncio.shield(future),
                            timeout=float(self.config["command_timeout_seconds"]),
                        )
                    except TimeoutError as err:
                        raise ControlError(504, "device_read_timeout") from err
                decoded = response.get("decoded", {})
                if (
                    decoded.get("message_type")
                    not in ("memory_read_response", "schedule_read_response")
                    or not decoded.get("read_length_valid")
                ):
                    raise ControlError(502, "invalid_device_read_response")
                return {
                    "ok": True,
                    "command": f"0x{command:02x}",
                    "address": f"0x{address:08x}",
                    "length": length,
                }
            finally:
                self.pending_commands.pop(key, None)

    async def execute_status_query(self) -> dict[str, Any]:
        """Read the short live device status without waiting for the cloud poll."""

        if self.device_writer is None or self.current_session is None or not self.device_connected:
            raise ControlError(409, "device_not_connected")

        async with self.command_lock:
            sequence = self.next_injection_sequence()
            frame = build_request(sequence, 0x31, b"\x00\x00\x00\x20\x10")
            key = (0x31, sequence)
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self.pending_commands[key] = future
            try:
                # A cloud request normally receives its response in well under a
                # second. Avoid injecting into that small request/response window.
                cloud_age = time.monotonic() - self.last_cloud_write_monotonic
                if cloud_age < 0.35:
                    await asyncio.sleep(0.35 - cloud_age)
                async with self.device_write_lock:
                    if self.device_writer is None:
                        raise ControlError(409, "device_not_connected")
                    self.record_frame(self.current_session, "gateway_to_device", frame)
                    self.record_event(
                        "local_status_query_sent",
                        session=self.current_session,
                        sequence=f"0x{sequence:02x}",
                    )
                    self.device_writer.write(frame)
                    await self.device_writer.drain()
                    try:
                        response = await asyncio.wait_for(
                            asyncio.shield(future),
                            timeout=float(self.config["command_timeout_seconds"]),
                        )
                    except TimeoutError as err:
                        raise ControlError(504, "device_status_timeout") from err
                decoded = response.get("decoded", {})
                if (
                    decoded.get("message_type") != "status_response"
                    or not isinstance(decoded.get("device_state"), dict)
                ):
                    raise ControlError(502, "invalid_device_status_response")
                return {
                    "ok": True,
                    "command": "0x31",
                    "device_state": decoded["device_state"],
                }
            finally:
                self.pending_commands.pop(key, None)

    def schedule_valve_status_poll(self) -> None:
        """Actively follow a locally requested valve transition to completion."""

        if self.valve_status_poll_task is not None:
            self.valve_status_poll_task.cancel()
        self.valve_status_poll_task = asyncio.create_task(
            self.poll_valve_status(), name="evodnik-valve-status-poll"
        )

    async def poll_valve_status(self) -> None:
        """Poll more frequently while the valve is expected to move."""

        started = time.monotonic()
        try:
            for delay in (2, 7, 12, 17, 25, 40, 55, 65, 75, 90):
                await asyncio.sleep(max(0.0, started + delay - time.monotonic()))
                try:
                    await self.execute_status_query()
                except ControlError as err:
                    self.record_event(
                        "local_status_poll_failed",
                        status=err.status,
                        reason=err.reason,
                    )
                    if err.status == 409:
                        return
                    continue
                state = self.latest_device_state or {}
                physical = state.get("physical_valve_open")
                requested = state.get("requested_valve_open")
                if physical is not None and requested is not None and physical == requested:
                    self.record_event(
                        "local_valve_transition_confirmed",
                        physical_valve_open=physical,
                    )
                    return
        except asyncio.CancelledError:
            raise
        finally:
            if self.valve_status_poll_task is asyncio.current_task():
                self.valve_status_poll_task = None

    async def refresh_configuration_snapshot(self) -> dict[str, Any]:
        """Actively read configuration, mode intervals and weekly schedules."""

        reads: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        memory_blocks = ((0x02, 78), (0x50, 4), (0x64, 32), (0x84, 96))
        for address, length in memory_blocks:
            try:
                reads.append(await self.execute_register_read(0x21, address, length))
            except ControlError as err:
                errors.append(
                    {"command": "0x21", "address": f"0x{address:08x}", "error": err.code}
                )
                break

        for page in range(14):
            address = page * 72
            try:
                reads.append(await self.execute_register_read(0x51, address, 72))
            except ControlError as err:
                errors.append(
                    {"command": "0x51", "address": f"0x{address:08x}", "error": err.code}
                )
                break
        return {"ok": bool(reads), "reads": reads, "errors": errors}

    def shadow_status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "available": bool(self.shadow.get("registers") or self.shadow.get("schedules")),
            "updated_at": self.shadow.get("updated_at"),
            "registers": self.shadow.get("registers", {}),
            "schedules": self.shadow.get("schedules", {}),
        }
        main = self.shadow.get("registers", {}).get("0x00000002")
        if isinstance(main, dict) and isinstance(main.get("data_hex"), str):
            try:
                result["main_configuration"] = decode_main_config(bytes.fromhex(main["data_hex"]))
            except ValueError:
                result["main_configuration_error"] = "invalid_hex"
        return result

    def main_config_bytes(self) -> bytearray:
        main = self.shadow.get("registers", {}).get("0x00000002")
        if not isinstance(main, dict) or not isinstance(main.get("data_hex"), str):
            raise ControlError(409, "main_configuration_unavailable")
        try:
            data = bytearray.fromhex(main["data_hex"])
        except ValueError as err:
            raise ControlError(409, "main_configuration_invalid") from err
        if len(data) != 78:
            raise ControlError(409, "main_configuration_invalid_length")
        return data

    @staticmethod
    def integer_value(payload: dict[str, Any], name: str = "value") -> int:
        value = payload.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ControlError(422, "invalid_value", f"{name} must be an integer")
        return value

    @staticmethod
    def interval_epochs(item: Any) -> tuple[int, int]:
        if not isinstance(item, dict):
            raise ControlError(422, "invalid_interval")
        start = item.get("start_epoch")
        end = item.get("end_epoch")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
            or not 0 <= start < end <= 0xFFFFFFFF
        ):
            raise ControlError(422, "invalid_interval")
        return start, end

    @staticmethod
    def schedule_time_code(value: Any) -> int:
        if not isinstance(value, str):
            raise ControlError(422, "invalid_schedule_time")
        try:
            hour, minute = (int(part) for part in value.split(":"))
        except (TypeError, ValueError) as err:
            raise ControlError(422, "invalid_schedule_time") from err
        total = hour * 60 + minute
        if minute not in range(60) or total not in range(0, 1441, 10):
            raise ControlError(422, "invalid_schedule_time")
        return 0x15 + total // 10

    async def handle_control_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.runtime_only and self.devices:
            requested_id = payload.get("device_id")
            if requested_id is None and len(self.devices) == 1:
                requested_id = next(iter(self.devices))
            runtime = self.devices.get(str(requested_id))
            if runtime is None:
                raise ControlError(422, "unknown_device")
            child_payload = dict(payload)
            child_payload.pop("device_id", None)
            result = await runtime.handle_control_action(child_payload)
            result["device_id"] = requested_id
            return result

        action = payload.get("action")
        if action == "refresh_snapshot":
            return await self.refresh_configuration_snapshot()

        if action == "set_mode":
            mode = payload.get("mode")
            modes = {"automatic": 0xC7, "permanently_closed": 0xC8, "permanently_open": 0xC9}
            if mode not in modes:
                raise ControlError(422, "invalid_mode")
            result = await self.execute_register_write(
                0x20, 0x1A, modes[mode].to_bytes(2, "big")
            )
            # The device ACK confirms that the mode write was accepted.  Do not
            # make HA wait for the cloud's next ~60 s short-status poll before
            # showing the new mode.  Physical valve position remains telemetry
            # driven; only the requested position is safe to infer for the two
            # permanent modes.
            state = dict(self.latest_device_state or {})
            previous_mode = state.get("mode")
            acknowledged_at = datetime.now(timezone.utc)
            state.update(
                {
                    "mode_code": modes[mode],
                    "mode": mode,
                    "mode_updated_at": utc_now(),
                    "mode_source": "local_command_ack",
                }
            )
            if mode == "permanently_closed":
                state["requested_valve_open"] = False
                state.pop("reopen_expected_at", None)
                state.pop("reopen_delay_seconds", None)
            elif mode == "permanently_open":
                state["requested_valve_open"] = True
            elif (
                mode == "automatic"
                and previous_mode == "permanently_closed"
                and state.get("physical_valve_open") is False
            ):
                state["requested_valve_open"] = True
            if (
                state.get("requested_valve_open") is True
                and state.get("physical_valve_open") is False
                and mode in ("automatic", "permanently_open")
            ):
                state["reopen_expected_at"] = (
                    acknowledged_at + timedelta(seconds=60)
                ).isoformat()
                state["reopen_delay_seconds"] = 60
            if "physical_valve_open" in state and "requested_valve_open" in state:
                state["valve_transition"] = (
                    state["physical_valve_open"] != state["requested_valve_open"]
                )
            self.latest_device_state = state
            self.schedule_valve_status_poll()
            result["device_state"] = state
            self.record_event(
                "local_mode_acknowledged",
                mode=mode,
                mode_code=f"0x{modes[mode]:02x}",
            )
            return result

        if action == "approve_open":
            result = await self.execute_register_write(0x30, 0x40, b"\x00")
            state = dict(self.latest_device_state or {})
            acknowledged_at = datetime.now(timezone.utc)
            state.update(
                {
                    "requested_valve_open": True,
                    "requested_valve_updated_at": acknowledged_at.isoformat(),
                    "requested_valve_source": "local_command_ack",
                    "reopen_expected_at": (
                        acknowledged_at + timedelta(seconds=60)
                    ).isoformat(),
                    "reopen_delay_seconds": 60,
                }
            )
            if "physical_valve_open" in state:
                state["valve_transition"] = not state["physical_valve_open"]
            self.latest_device_state = state
            self.schedule_valve_status_poll()
            result["device_state"] = state
            self.record_event("local_open_acknowledged")
            return result

        if action == "set_config_field":
            field = payload.get("field")
            spec = CONFIG_FIELDS.get(str(field))
            if spec is None:
                raise ControlError(422, "unknown_config_field")
            tier = spec["tier"]
            if tier == "read_only":
                raise ControlError(403, "field_read_only")
            if tier == "experimental" and not self.config["experimental_writes"]:
                raise ControlError(403, "experimental_writes_disabled")
            value = self.integer_value(payload)
            if not int(spec["minimum"]) <= value <= int(spec["maximum"]):
                raise ControlError(422, "value_out_of_range")
            data = self.main_config_bytes()
            offset = int(spec["offset"])
            data[offset : offset + 2] = value.to_bytes(2, "big")
            result = await self.execute_register_write(0x20, 0x02, bytes(data))
            result.update({"field": field, "value": value, "write_tier": tier})
            return result

        if action == "set_daily_limit":
            day = payload.get("day")
            if day not in DAY_NAMES:
                raise ControlError(422, "invalid_day")
            flowmeter = self.integer_value(payload, "flowmeter")
            if flowmeter not in (1, 2):
                raise ControlError(422, "invalid_flowmeter")
            liters = self.integer_value(payload, "liters")
            if not 0 <= liters <= 50000 or liters % 10:
                raise ControlError(422, "invalid_daily_limit", "liters must be 0..50000 and divisible by 10")
            data = self.main_config_bytes()
            offset = 50 + (flowmeter - 1) * 14 + DAY_NAMES.index(day) * 2
            data[offset : offset + 2] = (liters // 10).to_bytes(2, "big")
            result = await self.execute_register_write(0x20, 0x02, bytes(data))
            result.update({"day": day, "flowmeter": flowmeter, "liters": liters})
            return result

        if action == "set_schedule_day":
            if not self.config["experimental_writes"]:
                raise ControlError(403, "experimental_writes_disabled")
            day = payload.get("day")
            slots = payload.get("slots")
            if day not in DAY_NAMES:
                raise ControlError(422, "invalid_day")
            if not isinstance(slots, list) or len(slots) > 24:
                raise ControlError(422, "invalid_schedule_slots")
            encoded: list[tuple[int, bytes]] = []
            previous_end = -1
            for item in sorted(
                slots,
                key=lambda value: str(value.get("start", ""))
                if isinstance(value, dict)
                else "",
            ):
                if not isinstance(item, dict):
                    raise ControlError(422, "invalid_schedule_slot")
                start_code = self.schedule_time_code(item.get("start"))
                end_code = self.schedule_time_code(item.get("end"))
                if start_code >= end_code or start_code < previous_end:
                    raise ControlError(422, "overlapping_schedule_slots")
                previous_end = end_code
                limit_1 = item.get("flowmeter_1_limit_liters")
                limit_2 = item.get("flowmeter_2_limit_liters", limit_1)
                if any(
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= 65534
                    for value in (limit_1, limit_2)
                ):
                    raise ControlError(422, "invalid_schedule_limit")
                encoded.append(
                    (
                        start_code,
                        limit_1.to_bytes(2, "big")
                        + limit_2.to_bytes(2, "big")
                        + bytes((start_code, end_code)),
                    )
                )
            results = []
            block = DAY_NAMES.index(day) * 2
            for page in range(2):
                values = encoded[page * 12 : (page + 1) * 12]
                data = b"".join(raw for _code, raw in values)
                data += b"\xff" * (72 - len(data))
                results.append(
                    await self.execute_register_write(0x50, (block + page) * 72, data)
                )
            return {"ok": True, "day": day, "slots": len(encoded), "writes": results}

        if action == "set_higher_consumption_intervals":
            if not self.config["experimental_writes"]:
                raise ControlError(403, "experimental_writes_disabled")
            intervals = payload.get("intervals")
            if not isinstance(intervals, list) or len(intervals) > 4:
                raise ControlError(422, "invalid_intervals")
            data = bytearray(b"\xff" * 32)
            for index, item in enumerate(intervals):
                start, end = self.interval_epochs(item)
                data[index * 8 : index * 8 + 8] = start.to_bytes(
                    4, "little"
                ) + end.to_bytes(4, "little")
            return await self.execute_register_write(0x20, 0x64, bytes(data))

        if action == "set_vacation_intervals":
            if not self.config["experimental_writes"]:
                raise ControlError(403, "experimental_writes_disabled")
            intervals = payload.get("intervals")
            if not isinstance(intervals, list) or len(intervals) > 8:
                raise ControlError(422, "invalid_intervals")
            data = bytearray(b"\xff" * 96)
            for index, item in enumerate(intervals):
                start, end = self.interval_epochs(item)
                limit = item.get("limit_liters") if isinstance(item, dict) else None
                if (
                    isinstance(limit, bool)
                    or not isinstance(limit, int)
                    or not 1 <= limit <= 65534
                ):
                    raise ControlError(422, "invalid_vacation_limit")
                data[index * 12 : index * 12 + 12] = (
                    start.to_bytes(4, "little")
                    + end.to_bytes(4, "little")
                    + limit.to_bytes(2, "big")
                    + b"\x00\x00"
                )
            return await self.execute_register_write(0x20, 0x84, bytes(data))

        if action == "set_simulation_until":
            if not self.config["experimental_writes"]:
                raise ControlError(403, "experimental_writes_disabled")
            until = self.integer_value(payload, "until_epoch")
            if not 0 <= until <= 0xFFFFFFFF:
                raise ControlError(422, "invalid_simulation_expiry")
            return await self.execute_register_write(
                0x20, 0x50, until.to_bytes(4, "little")
            )

        raise ControlError(422, "unknown_action")

    def control_schema(self) -> dict[str, Any]:
        fields = {
            name: {
                "minimum": spec["minimum"],
                "maximum": spec["maximum"],
                "write_tier": spec["tier"],
            }
            for name, spec in CONFIG_FIELDS.items()
        }
        return {
            "control_enabled": self.config["control_enabled"],
            "experimental_writes": self.config["experimental_writes"],
            "multi_device": True,
            "authentication": {
                "internal_only": True,
            },
            "actions": {
                "set_mode": ["automatic", "permanently_closed", "permanently_open"],
                "approve_open": {},
                "refresh_snapshot": {"write_tier": "read_only"},
                "set_config_field": fields,
                "set_daily_limit": {"days": list(DAY_NAMES), "flowmeters": [1, 2], "step_liters": 10},
                "set_schedule_day": {"days": list(DAY_NAMES), "maximum_slots": 24, "step_minutes": 10, "write_tier": "experimental"},
                "set_higher_consumption_intervals": {"maximum_slots": 4, "write_tier": "experimental"},
                "set_vacation_intervals": {"maximum_slots": 8, "write_tier": "experimental"},
                "set_simulation_until": {"write_tier": "experimental"},
            },
        }

    def status(self) -> dict[str, Any]:
        if not self.runtime_only and self.devices:
            device_statuses = {
                device_id: runtime.status()
                for device_id, runtime in sorted(self.devices.items())
            }
            primary = next(iter(device_statuses.values()))
            result = dict(primary)
            result.update(
                {
                    "service": "evodnik-gateway",
                    "version": VERSION,
                    "started_at": self.started_at,
                    "uptime_seconds": round(
                        time.monotonic() - self.started_monotonic, 3
                    ),
                    "listen_port": self.listen_port,
                    "api_port": self.api_port,
                    "device_count": len(device_statuses),
                    "devices": {
                        device_id: {
                            "device_id": device_id,
                            **status,
                        }
                        for device_id, status in device_statuses.items()
                    },
                }
            )
            return result
        return {
            "service": "evodnik-gateway",
            "version": VERSION,
            "started_at": self.started_at,
            "uptime_seconds": round(time.monotonic() - self.started_monotonic, 3),
            "listen_port": self.listen_port,
            "api_port": self.api_port,
            "cloud": {
                "enabled": self.config["cloud_enabled"],
                "host": self.config["cloud_host"],
                "port": self.config["cloud_port"],
                "connected": self.upstream_connected,
            },
            "device": {
                "connected": self.device_connected,
                "peer": self.device_peer,
                "session": self.current_session,
            },
            "counters": asdict(self.counters),
            "last_device_data_at": self.last_device_data_at,
            "last_cloud_data_at": self.last_cloud_data_at,
            "protocol": {
                **self.protocol_stats,
                "latest_volume_counter_liters": self.latest_volume_counter_liters,
                "persistent_total_liters": self.consumption.get("total_liters", 0),
                "persistent_consumption": self.consumption,
                "latest_event_at": (
                    self.latest_event.get("timestamp") if self.latest_event else None
                ),
            },
            "device_state": self.latest_device_state,
            "shadow_available": bool(self.shadow.get("registers") or self.shadow.get("schedules")),
            "control": {
                "enabled": self.config["control_enabled"],
                "experimental_writes": self.config["experimental_writes"],
                "pending": len(self.pending_commands),
            },
        }

    def protocol_status(self) -> dict[str, Any]:
        if not self.runtime_only and self.devices:
            return {
                "service": "evodnik-gateway",
                "version": VERSION,
                "devices": {
                    device_id: runtime.protocol_status()
                    for device_id, runtime in sorted(self.devices.items())
                },
            }
        return {
            "service": "evodnik-gateway",
            "version": VERSION,
            "stats": dict(self.protocol_stats),
            "latest_volume_counter_liters": self.latest_volume_counter_liters,
            "persistent_total_liters": self.consumption.get("total_liters", 0),
            "persistent_consumption": self.consumption,
            "latest_event": self.latest_event,
            "latest_by_command": dict(self.protocol_latest),
            "notes": {
                "device_local_datetime": "Local wall clock encoded as Unix-like epoch; timezone is not applied.",
                "experimental_fields": "Event code/value/channel/volume labels require further captures.",
            },
        }

    def device_payload(self, device_id: str) -> dict[str, Any]:
        """Return one complete device document for HA."""

        runtime = self.devices.get(device_id)
        if runtime is None:
            raise ControlError(404, "unknown_device")
        return {
            "device_id": device_id,
            "status": runtime.status(),
            "device_state": runtime.latest_device_state,
            "shadow": runtime.shadow_status(),
            "schema": self.control_schema(),
        }

    def devices_payload(self) -> dict[str, Any]:
        return {
            "service": "evodnik-gateway",
            "version": VERSION,
            "devices": [
                self.device_payload(device_id)
                for device_id in sorted(self.devices)
            ],
        }

    def source_is_trusted_for_control(self, peer: str) -> bool:
        """Allow tokenless control only over explicitly trusted internal networks."""

        try:
            address = ipaddress.ip_address(peer)
        except ValueError:
            return False
        return any(address in network for network in TRUSTED_CONTROL_NETWORKS)

    async def handle_api(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            peer_info = writer.get_extra_info("peername")
            peer = str(peer_info[0]) if isinstance(peer_info, tuple) else str(peer_info)
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3)
            if len(raw) > 8192:
                raise ValueError("request headers too large")
            request_line = raw.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
            method, target, _version = request_line.split(" ", 2)
            if method not in ("GET", "POST"):
                await self.http_json(writer, 405, {"error": "method_not_allowed"})
                return

            header_lines = raw.split(b"\r\n")[1:]
            headers: dict[str, str] = {}
            for line in header_lines:
                if b":" not in line:
                    continue
                name, value = line.split(b":", 1)
                headers[name.decode("ascii", errors="ignore").lower()] = value.decode(
                    "utf-8", errors="replace"
                ).strip()

            parsed = urlsplit(target)
            if method == "POST":
                if parsed.path != "/api/v1/control":
                    await self.http_json(writer, 404, {"error": "not_found"})
                    return
                if not self.config["control_enabled"]:
                    await self.http_json(writer, 403, {"error": "control_disabled"})
                    return
                if not self.source_is_trusted_for_control(peer):
                    await self.http_json(writer, 401, {"error": "unauthorized"})
                    return
                try:
                    content_length = int(headers.get("content-length", "0"))
                except ValueError:
                    raise ControlError(400, "invalid_content_length")
                if not 1 <= content_length <= 16384:
                    raise ControlError(400, "invalid_content_length")
                body = await asyncio.wait_for(reader.readexactly(content_length), timeout=3)
                try:
                    payload = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as err:
                    raise ControlError(400, "invalid_json") from err
                if not isinstance(payload, dict):
                    raise ControlError(400, "json_object_required")
                result = await self.handle_control_action(payload)
                await self.http_json(writer, 200, result)
                return

            if parsed.path in ("/", "/healthz", "/api/v1/status"):
                await self.http_json(writer, 200, self.status())
                return
            if parsed.path == "/api/v1/devices":
                await self.http_json(writer, 200, self.devices_payload())
                return
            if parsed.path.startswith("/api/v1/devices/"):
                device_id = parsed.path.removeprefix("/api/v1/devices/").strip("/")
                if not device_id or "/" in device_id:
                    await self.http_json(writer, 404, {"error": "not_found"})
                    return
                await self.http_json(writer, 200, self.device_payload(device_id))
                return
            if parsed.path == "/api/v1/protocol":
                await self.http_json(writer, 200, self.protocol_status())
                return
            if parsed.path == "/api/v1/traffic":
                query = parse_qs(parsed.query)
                try:
                    limit = max(1, min(int(query.get("limit", [50])[0]), len(self.recent)))
                except (TypeError, ValueError):
                    limit = min(50, len(self.recent))
                await self.http_json(writer, 200, {"chunks": list(self.recent)[-limit:]})
                return
            if parsed.path == "/api/v1/frames":
                query = parse_qs(parsed.query)
                try:
                    limit = max(
                        1,
                        min(int(query.get("limit", [50])[0]), len(self.recent_frames)),
                    )
                except (TypeError, ValueError):
                    limit = min(50, len(self.recent_frames))
                await self.http_json(
                    writer, 200, {"frames": list(self.recent_frames)[-limit:]}
                )
                return
            if parsed.path in ("/api/v1/device", "/api/v1/shadow"):
                if self.devices:
                    device_id = next(iter(sorted(self.devices)))
                    payload = self.device_payload(device_id)
                    await self.http_json(
                        writer,
                        200,
                        {
                            "device_id": device_id,
                            "device_state": payload["device_state"],
                            "shadow": payload["shadow"],
                        },
                    )
                    return
                await self.http_json(
                    writer,
                    200,
                    {
                        "device_state": self.latest_device_state,
                        "shadow": self.shadow_status(),
                    },
                )
                return
            if parsed.path == "/api/v1/control/schema":
                await self.http_json(writer, 200, self.control_schema())
                return
            await self.http_json(writer, 404, {"error": "not_found"})
        except ControlError as err:
            payload = {"error": err.code}
            if err.detail:
                payload["detail"] = err.detail
            await self.http_json(writer, err.status, payload)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            await self.http_json(writer, 400, {"error": "bad_request"})
        except TimeoutError:
            await self.http_json(writer, 408, {"error": "request_timeout"})
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    @staticmethod
    async def http_json(
        writer: asyncio.StreamWriter, status: int, payload: dict[str, Any]
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        reason = {
            200: "OK",
            401: "Unauthorized",
            403: "Forbidden",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            409: "Conflict",
            422: "Unprocessable Entity",
            408: "Request Timeout",
            504: "Gateway Timeout",
        }.get(status, "Error")
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + body)
        await writer.drain()


async def async_main(config_path: Path, data_dir: Path) -> None:
    gateway = Gateway(load_config(config_path), data_dir)
    await gateway.start()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await stop_event.wait()
    await gateway.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/data/options.json"))
    parser.add_argument("--data-dir", type=Path, default=Path("/data"))
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(async_main(args.config, args.data_dir))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
