from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway import (  # noqa: E402
    DEFAULTS,
    ControlError,
    FrameExtractor,
    Gateway,
    build_ack,
    build_register_read,
    build_register_write,
    crc16_x25,
    decode_main_config,
    decode_frame,
    decode_schedule_block,
    stuff_frame,
    unstuff_frame,
)


STATUS_QUERY = bytes.fromhex("c0 01 88 31 00 00 00 20 10 aa 74 c1")
STATUS_RESPONSE = bytes.fromhex(
    "c0 88 01 31 00 00 00 20 10 00 30 60 2f 8a 00 00 01 01 00 ff 01 00 "
    "c7 00 00 bd 41 c1"
)
EVENT_1L = bytes.fromhex(
    "c0 89 01 41 00 00 2f 60 20 03 a8 7c 6a 00 01 02 12 1d 67 05 00 00 "
    "00 00 00 02 00 21 4e 21 4e c7 01 01 00 00 00 00 00 8a 00 59 f0 c1"
)
EVENT_4L = bytes.fromhex(
    "c0 bd 01 41 00 00 2f a0 20 97 a9 7c 6a 00 01 02 10 21 67 05 00 00 "
    "00 00 00 02 02 21 4e 21 4e c7 01 04 00 00 00 00 00 8a 00 0f 4a c1"
)
EVENT_BATCH_21_TO_36 = bytes.fromhex(
    "c0 b7 01 41 00 00 32 7d e0 80 30 dd 7c 6a 80 00 02 10 53 67 05 00 "
    "00 00 00 00 7a 01 21 4e 21 4e c7 01 15 00 00 00 00 00 8a 00 60 dd "
    "7c 6a 80 00 02 10 58 67 05 00 00 00 00 00 7b 01 21 4e 21 4e c7 01 "
    "1a 00 00 00 00 00 8a 00 8f dd 7c 6a 80 00 02 12 5d 67 05 00 00 00 "
    "00 00 90 01 21 4e 21 4e c7 01 1f 00 00 00 00 00 8a 00 be dd 7c 6a "
    "80 00 02 10 62 67 05 00 00 00 00 00 7a 01 21 4e 21 4e c7 01 24 00 "
    "00 00 00 00 8a 00 09 5e c1"
)
ESCAPED_STATUS = bytes.fromhex(
    "c0 95 01 31 00 00 00 20 10 00 30 7d e0 2f 8a 00 00 01 01 00 ff 01 "
    "00 c7 00 00 f6 72 c1"
)
ESCAPED_CRC_STATUS = bytes.fromhex(
    "c0 a3 01 31 00 00 00 20 10 00 38 e0 2f 8a 00 00 01 01 00 ff 01 00 "
    "c7 00 00 7d 5d 18 c1"
)
SIMULATION_ENABLE = bytes.fromhex(
    "c0 01 84 20 00 00 00 50 04 48 b2 7c 6a b1 ac c1"
)
SIMULATION_DISABLE = bytes.fromhex(
    "c0 01 ae 20 00 00 00 50 04 2d af 7c 6a c9 f7 c1"
)
INTERVAL_CLEAR = bytes.fromhex(
    "c0 01 b8 20 00 00 00 64 20 ff ff ff ff ff ff ff ff ff ff ff ff ff ff "
    "ff ff ff ff ff ff ff ff ff ff ff ff ff ff ff ff ff ff 80 58 c1"
)


class ProtocolDecoderTest(unittest.TestCase):
    def test_crc_x25_known_frame(self) -> None:
        self.assertEqual(crc16_x25(STATUS_QUERY[1:-3]), 0xAA74)
        decoded = decode_frame(STATUS_QUERY, "cloud_to_device")
        self.assertTrue(decoded["crc_valid"])
        self.assertEqual(decoded["command"], 0x31)
        self.assertEqual(decoded["message_type"], "status_query")

    def test_reassembles_split_and_combined_frames(self) -> None:
        extractor = FrameExtractor()
        self.assertEqual(extractor.feed(STATUS_QUERY[:1]), [])
        self.assertEqual(extractor.feed(STATUS_QUERY[1:7]), [])
        frames = extractor.feed(STATUS_QUERY[7:] + STATUS_RESPONSE)
        self.assertEqual(frames, [STATUS_QUERY, STATUS_RESPONSE])

    def test_decodes_status_event_address(self) -> None:
        decoded = decode_frame(STATUS_RESPONSE, "device_to_cloud")
        self.assertTrue(decoded["crc_valid"])
        self.assertEqual(decoded["message_type"], "status_response")
        self.assertEqual(decoded["event_address"], 0x2F60)
        self.assertTrue(decoded["device_state"]["physical_valve_open"])
        self.assertTrue(decoded["device_state"]["requested_valve_open"])
        self.assertEqual(decoded["device_state"]["reason"], "normal")
        self.assertEqual(decoded["device_state"]["mode"], "automatic")

    def test_decodes_observed_volume_checkpoint(self) -> None:
        one_liter = decode_frame(EVENT_1L, "device_to_cloud")
        four_liters = decode_frame(EVENT_4L, "device_to_cloud")
        self.assertTrue(one_liter["crc_valid"])
        self.assertTrue(four_liters["crc_valid"])
        self.assertEqual(one_liter["event_address"], 0x2F60)
        self.assertEqual(four_liters["event_address"], 0x2FA0)
        self.assertEqual(one_liter["volume_counter_liters"], 1)
        self.assertEqual(four_liters["volume_counter_liters"], 4)
        self.assertTrue(four_liters["experimental_fields"])

    def test_uses_latest_checkpoint_from_batched_event_records(self) -> None:
        decoded = decode_frame(EVENT_BATCH_21_TO_36, "device_to_cloud")
        self.assertTrue(decoded["crc_valid"])
        self.assertEqual(decoded["event_record_count"], 4)
        self.assertEqual(
            [record["volume_counter_liters"] for record in decoded["event_records"]],
            [21, 26, 31, 36],
        )
        self.assertEqual(decoded["volume_counter_liters"], 36)

    def test_crc_failure_is_reported(self) -> None:
        damaged = bytearray(STATUS_QUERY)
        damaged[8] ^= 0x01
        self.assertFalse(decode_frame(bytes(damaged), "cloud_to_device")["crc_valid"])

    def test_unstuffs_payload_and_crc(self) -> None:
        logical = unstuff_frame(ESCAPED_STATUS)
        self.assertIn(bytes.fromhex("30 c0 2f"), logical)
        decoded = decode_frame(ESCAPED_STATUS, "device_to_cloud")
        self.assertTrue(decoded["byte_stuffed"])
        self.assertTrue(decoded["crc_valid"])
        self.assertEqual(decoded["event_address"], 0x2FC0)

        crc_decoded = decode_frame(ESCAPED_CRC_STATUS, "device_to_cloud")
        self.assertTrue(crc_decoded["byte_stuffed"])
        self.assertTrue(crc_decoded["crc_valid"])
        self.assertEqual(crc_decoded["crc_wire"], "0x7d18")

    def test_decodes_memory_write_registers(self) -> None:
        enabled = decode_frame(SIMULATION_ENABLE, "cloud_to_device")
        disabled = decode_frame(SIMULATION_DISABLE, "cloud_to_device")
        cleared = decode_frame(INTERVAL_CLEAR, "cloud_to_device")
        self.assertTrue(enabled["crc_valid"])
        self.assertEqual(enabled["message_type"], "memory_write")
        self.assertEqual(enabled["write_address"], 0x50)
        self.assertEqual(enabled["register_name"], "simulation_until")
        self.assertEqual(enabled["device_local_datetime"], "2026-08-12T17:50:00+00:00")
        self.assertEqual(disabled["device_local_datetime"], "2026-08-12T17:36:45+00:00")
        self.assertEqual(cleared["write_address"], 0x64)
        self.assertEqual(cleared["intervals"], [None, None, None, None])

    def test_builds_and_stuffs_register_write(self) -> None:
        frame = build_register_write(0xE1, 0x20, 0x50, bytes((0xC0, 0xC1, 0x7D)))
        self.assertIn(bytes.fromhex("7d e0"), frame)
        self.assertIn(bytes.fromhex("7d e1"), frame)
        self.assertIn(bytes.fromhex("7d 5d"), frame)
        decoded = decode_frame(frame, "gateway_to_device")
        self.assertTrue(decoded["crc_valid"])
        self.assertEqual(decoded["sequence"], 0xE1)
        self.assertEqual(decoded["write_data_hex"], "c0 c1 7d")

    def test_decodes_open_approval_command_write(self) -> None:
        frame = build_register_write(0x8A, 0x30, 0x40, b"\x00")
        decoded = decode_frame(frame, "cloud_to_device")
        self.assertEqual(decoded["message_type"], "command_write_request")
        self.assertEqual(decoded["write_address"], 0x40)
        self.assertTrue(decoded["write_length_valid"])

    def test_builds_and_decodes_configuration_read(self) -> None:
        request = build_register_read(0xE2, 0x21, 0x02, 78)
        decoded_request = decode_frame(request, "gateway_to_device")
        self.assertTrue(decoded_request["crc_valid"])
        self.assertEqual(decoded_request["message_type"], "memory_read_request")
        self.assertEqual(decoded_request["read_address"], 0x02)
        self.assertEqual(decoded_request["read_length"], 78)

        data = bytearray(78)
        data[4:6] = (60).to_bytes(2, "big")
        body = bytes((0xE2, 0x01, 0x21)) + (2).to_bytes(4, "big") + bytes((78,)) + data
        response = stuff_frame(
            b"\xc0" + body + crc16_x25(body).to_bytes(2, "big") + b"\xc1"
        )
        decoded_response = decode_frame(response, "device_to_cloud")
        self.assertTrue(decoded_response["crc_valid"])
        self.assertEqual(decoded_response["message_type"], "memory_read_response")
        self.assertTrue(decoded_response["read_length_valid"])
        self.assertEqual(
            decoded_response["configuration"]["fields"]["zero_flow_timeout_1_seconds"]["value"],
            60,
        )
        with tempfile.TemporaryDirectory() as temporary:
            gateway = Gateway(dict(DEFAULTS), Path(temporary))
            gateway.record_frame("read", "device_to_cloud", response)
            saved = gateway.shadow["registers"]["0x00000002"]
            self.assertEqual(saved["source"], "device_read")
            self.assertEqual(saved["length"], 78)

    def test_decodes_main_configuration_and_daily_limits(self) -> None:
        data = bytearray(78)
        values = {
            0: 15,
            2: 15,
            4: 60,
            6: 30,
            8: 6,
            10: 5,
            12: 1,
            14: 5,
            16: 8,
            20: 10,
            22: 60,
            24: 0xC7,
            26: 1,
            28: 60,
            30: 0,
            32: 30,
            34: 6,
            36: 8,
            38: 1,
            40: 0x2D,
            42: 0xB7,
        }
        for offset, value in values.items():
            data[offset : offset + 2] = value.to_bytes(2, "big")
        data[50:52] = (1).to_bytes(2, "big")
        decoded = decode_main_config(bytes(data))
        self.assertTrue(decoded["valid_length"])
        self.assertEqual(decoded["fields"]["zero_flow_timeout_1_seconds"]["value"], 60)
        self.assertEqual(decoded["fields"]["valve_exercise_time_code"]["time"], "04:00")
        self.assertEqual(decoded["daily_limits_liters"]["flowmeter_1"]["monday"], 10)
        self.assertEqual(decoded["daily_limits_liters"]["flowmeter_2"]["monday"], 0)

    def test_decodes_weekly_schedule_page(self) -> None:
        data = bytearray(b"\xff" * 72)
        data[0:6] = bytes.fromhex("00 32 00 32 15 39")
        data[6:12] = bytes.fromhex("00 96 00 96 39 9f")
        decoded = decode_schedule_block(0x120, bytes(data))
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual(decoded["day"], "wednesday")
        self.assertEqual(decoded["page"], 0)
        self.assertEqual(decoded["slots"][0]["start"], "00:00")
        self.assertEqual(decoded["slots"][0]["end"], "06:00")
        self.assertEqual(decoded["slots"][1]["flowmeter_1_limit_liters"], 150)


class GatewayIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name)
        self.upstream_received = asyncio.Future()

        async def upstream_handler(reader, writer):
            writer.write(bytes.fromhex("c0 01 a2 31 00 00 00 00 80 97 1a c1"))
            await writer.drain()
            try:
                payload = await reader.readexactly(9)
            except asyncio.IncompleteReadError:
                writer.close()
                await writer.wait_closed()
                return
            self.upstream_received.set_result(payload)
            writer.write(b"cloud-cmd")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        self.upstream = await asyncio.start_server(upstream_handler, "127.0.0.1", 0)
        upstream_port = self.upstream.sockets[0].getsockname()[1]

        config = dict(DEFAULTS)
        config.update(
            {
                "cloud_host": "127.0.0.1",
                "cloud_port": upstream_port,
                "listen_port": 0,
                "api_port": 0,
                "recent_chunks": 20,
                "control_enabled": True,
            }
        )
        self.gateway = Gateway(config, self.data_dir)
        await self.gateway.start()

    async def asyncTearDown(self) -> None:
        await self.gateway.stop()
        self.upstream.close()
        await self.upstream.wait_closed()
        self.temp.cleanup()

    async def test_bidirectional_forwarding_and_status_api(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.gateway.listen_port)
        challenge = await reader.readexactly(12)
        self.assertEqual(challenge, bytes.fromhex("c0 01 a2 31 00 00 00 00 80 97 1a c1"))

        writer.write(b"telemetry")
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(self.upstream_received, 1), b"telemetry")
        self.assertEqual(await reader.readexactly(9), b"cloud-cmd")

        api_reader, api_writer = await asyncio.open_connection(
            "127.0.0.1", self.gateway.api_port
        )
        api_writer.write(
            b"GET /api/v1/status HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        )
        await api_writer.drain()
        response = await api_reader.read()
        api_writer.close()
        await api_writer.wait_closed()
        body = response.split(b"\r\n\r\n", 1)[1]
        status = json.loads(body)
        self.assertEqual(status["service"], "evodnik-gateway")
        self.assertEqual(status["counters"]["device_to_cloud_bytes"], 9)
        self.assertEqual(status["counters"]["cloud_to_device_bytes"], 21)
        self.assertEqual(status["protocol"]["frames_total"], 1)
        self.assertEqual(status["protocol"]["frames_valid_crc"], 1)

        protocol_reader, protocol_writer = await asyncio.open_connection(
            "127.0.0.1", self.gateway.api_port
        )
        protocol_writer.write(
            b"GET /api/v1/protocol HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        )
        await protocol_writer.drain()
        protocol_response = await protocol_reader.read()
        protocol_writer.close()
        await protocol_writer.wait_closed()
        protocol = json.loads(protocol_response.split(b"\r\n\r\n", 1)[1])
        self.assertEqual(protocol["version"], "0.4.7")
        self.assertIn(
            "cloud_to_device:0x31",
            protocol["devices"]["127.0.0.1"]["latest_by_command"],
        )

        writer.close()
        await writer.wait_closed()

        records = [
            json.loads(line)
            for line in (
                self.data_dir / "devices" / "127.0.0.1" / "traffic.jsonl"
            ).read_text().splitlines()
        ]
        directions = {record.get("direction") for record in records}
        self.assertIn("device_to_cloud", directions)
        self.assertIn("cloud_to_device", directions)

    async def test_two_device_peers_have_independent_runtimes(self) -> None:
        reader_1, writer_1 = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.1", 0)
        )
        reader_2, writer_2 = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.2", 0)
        )
        await reader_1.readexactly(12)
        await reader_2.readexactly(12)

        api_reader, api_writer = await asyncio.open_connection(
            "127.0.0.1", self.gateway.api_port
        )
        api_writer.write(
            b"GET /api/v1/devices HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        )
        await api_writer.drain()
        response = await api_reader.read()
        api_writer.close()
        await api_writer.wait_closed()
        payload = json.loads(response.split(b"\r\n\r\n", 1)[1])
        self.assertEqual(
            {item["device_id"] for item in payload["devices"]},
            {"127.0.0.1", "127.0.0.2"},
        )
        self.assertIsNot(
            self.gateway.devices["127.0.0.1"].device_write_lock,
            self.gateway.devices["127.0.0.2"].device_write_lock,
        )

        writer_1.close()
        writer_2.close()
        await writer_1.wait_closed()
        await writer_2.wait_closed()

    async def test_new_connection_replaces_stale_session_from_same_device(self) -> None:
        _reader_1, writer_1 = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.2", 0)
        )
        await asyncio.sleep(0.05)
        runtime = self.gateway.devices["127.0.0.2"]
        first_session = runtime.current_session
        first_server_writer = runtime.device_writer

        _reader_2, writer_2 = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.2", 0)
        )
        await asyncio.sleep(0.1)

        self.assertTrue(runtime.device_connected)
        self.assertNotEqual(runtime.current_session, first_session)
        self.assertIsNot(runtime.device_writer, first_server_writer)

        writer_1.close()
        writer_2.close()
        await writer_1.wait_closed()
        await writer_2.wait_closed()

    async def test_control_is_routed_to_requested_device(self) -> None:
        reader_1, writer_1 = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.1", 0)
        )
        reader_2, writer_2 = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.2", 0)
        )
        await reader_1.readexactly(12)
        await reader_2.readexactly(12)

        runtime = self.gateway.devices["127.0.0.2"]
        runtime.latest_device_state = {
            "physical_valve_open": False,
            "requested_valve_open": False,
            "valve_transition": False,
            "mode": "permanently_closed",
            "mode_code": 0xC8,
        }
        command = asyncio.create_task(
            self.gateway.handle_control_action(
                {
                    "device_id": "127.0.0.2",
                    "action": "set_mode",
                    "mode": "automatic",
                }
            )
        )
        injected = await asyncio.wait_for(reader_2.readuntil(b"\xc1"), 1)
        decoded = decode_frame(injected, "cloud_to_device")
        self.assertEqual(decoded["write_address"], 0x1A)
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(reader_1.read(1), 0.05)
        writer_2.write(build_ack(decoded["sequence"], 0x20))
        await writer_2.drain()
        result = await asyncio.wait_for(command, 1)
        self.assertEqual(result["device_id"], "127.0.0.2")
        state = self.gateway.devices["127.0.0.2"].latest_device_state
        self.assertEqual(state["mode"], "automatic")
        self.assertEqual(state["mode_code"], 0xC7)
        self.assertEqual(state["mode_source"], "local_command_ack")
        self.assertTrue(state["requested_valve_open"])
        expected_at = datetime.fromisoformat(state["reopen_expected_at"])
        remaining = (expected_at - datetime.now(timezone.utc)).total_seconds()
        self.assertGreater(remaining, 58)
        self.assertLessEqual(remaining, 60)

        reopen = asyncio.create_task(
            self.gateway.handle_control_action(
                {"device_id": "127.0.0.2", "action": "approve_open"}
            )
        )
        injected = await asyncio.wait_for(reader_2.readuntil(b"\xc1"), 1)
        decoded = decode_frame(injected, "cloud_to_device")
        self.assertEqual(decoded["command"], 0x30)
        writer_2.write(build_ack(decoded["sequence"], 0x30))
        await writer_2.drain()
        result = await asyncio.wait_for(reopen, 1)
        state = result["device_state"]
        self.assertTrue(state["requested_valve_open"])
        self.assertEqual(state["reopen_delay_seconds"], 60)
        expected_at = datetime.fromisoformat(state["reopen_expected_at"])
        remaining = (expected_at - datetime.now(timezone.utc)).total_seconds()
        self.assertGreater(remaining, 58)
        self.assertLessEqual(remaining, 60)

        writer_1.close()
        writer_2.close()
        await writer_1.wait_closed()
        await writer_2.wait_closed()

    async def test_local_short_status_query_updates_live_state(self) -> None:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.2", 0)
        )
        await reader.readexactly(12)
        runtime = self.gateway.devices["127.0.0.2"]
        runtime.inject_sequence = 0x88

        query_task = asyncio.create_task(runtime.execute_status_query())
        injected = await asyncio.wait_for(reader.readuntil(b"\xc1"), 1)
        self.assertEqual(injected, STATUS_QUERY)
        writer.write(STATUS_RESPONSE)
        await writer.drain()

        result = await asyncio.wait_for(query_task, 1)
        self.assertTrue(result["device_state"]["physical_valve_open"])
        self.assertTrue(runtime.latest_device_state["physical_valve_open"])
        self.assertFalse(runtime.latest_device_state["valve_transition"])

        writer.close()
        await writer.wait_closed()

    async def test_cloud_valve_commands_start_fast_tracking(self) -> None:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port, local_addr=("127.0.0.2", 0)
        )
        await reader.readexactly(12)
        runtime = self.gateway.devices["127.0.0.2"]
        runtime.latest_device_state = {
            "physical_valve_open": True,
            "requested_valve_open": True,
            "mode": "automatic",
        }

        close = build_register_write(0x71, 0x20, 0x1A, b"\x00\xc8")
        runtime.record_frame(runtime.current_session or "test", "cloud_to_device", close)
        self.assertEqual(runtime.latest_device_state["mode"], "permanently_closed")
        self.assertFalse(runtime.latest_device_state["requested_valve_open"])
        self.assertTrue(runtime.latest_device_state["valve_transition"])

        runtime.latest_device_state["physical_valve_open"] = False
        approve = build_register_write(0x72, 0x30, 0x40, b"\x00")
        runtime.record_frame(runtime.current_session or "test", "cloud_to_device", approve)
        self.assertTrue(runtime.latest_device_state["requested_valve_open"])
        expected_at = datetime.fromisoformat(
            runtime.latest_device_state["reopen_expected_at"]
        )
        self.assertGreater(
            (expected_at - datetime.now(timezone.utc)).total_seconds(), 58
        )

        writer.close()
        await writer.wait_closed()

    def test_control_trust_is_limited_to_internal_networks(self) -> None:
        self.assertTrue(self.gateway.source_is_trusted_for_control("127.0.0.1"))
        self.assertTrue(self.gateway.source_is_trusted_for_control("172.30.32.1"))
        self.assertFalse(self.gateway.source_is_trusted_for_control("10.0.0.50"))

    async def test_local_command_ack_is_not_forwarded_to_cloud(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.gateway.listen_port)
        await reader.readexactly(12)  # upstream challenge

        body = json.dumps({"action": "set_mode", "mode": "automatic"}).encode()

        async def post_control():
            api_reader, api_writer = await asyncio.open_connection(
                "127.0.0.1", self.gateway.api_port
            )
            api_writer.write(
                b"POST /api/v1/control HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n".encode()
                + b"Connection: close\r\n\r\n"
                + body
            )
            await api_writer.drain()
            response = await api_reader.read()
            api_writer.close()
            await api_writer.wait_closed()
            return response

        request_task = asyncio.create_task(post_control())
        injected = await asyncio.wait_for(reader.readuntil(b"\xc1"), 1)
        decoded = decode_frame(injected, "cloud_to_device")
        self.assertEqual(decoded["command"], 0x20)
        self.assertEqual(decoded["write_address"], 0x1A)
        self.assertEqual(decoded["write_data_hex"], "00 c7")

        writer.write(build_ack(decoded["sequence"], 0x20))
        await writer.drain()
        response = await asyncio.wait_for(request_task, 1)
        self.assertIn(b"200 OK", response)

        writer.write(b"telemetry")
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(self.upstream_received, 1), b"telemetry")

        writer.close()
        await writer.wait_closed()

    async def test_experimental_field_is_blocked_by_default(self) -> None:
        with self.assertRaises(ControlError) as raised:
            await self.gateway.handle_control_action(
                {
                    "action": "set_config_field",
                    "field": "zero_flow_timeout_1_seconds",
                    "value": 61,
                }
            )
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(raised.exception.code, "experimental_writes_disabled")

    async def test_weekly_schedule_write_encodes_two_pages(self) -> None:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.gateway.listen_port
        )
        await reader.readexactly(12)
        runtime = self.gateway.devices["127.0.0.1"]
        runtime.config["experimental_writes"] = True
        command = asyncio.create_task(
            self.gateway.handle_control_action(
                {
                    "action": "set_schedule_day",
                    "day": "wednesday",
                    "slots": [
                        {
                            "start": "18:00",
                            "end": "19:00",
                            "flowmeter_1_limit_liters": 50,
                            "flowmeter_2_limit_liters": 60,
                        }
                    ],
                }
            )
        )
        addresses = []
        first_data = None
        for _index in range(2):
            injected = await asyncio.wait_for(reader.readuntil(b"\xc1"), 1)
            decoded = decode_frame(injected, "cloud_to_device")
            addresses.append(decoded["write_address"])
            if first_data is None:
                first_data = bytes.fromhex(decoded["write_data_hex"])
            writer.write(build_ack(decoded["sequence"], 0x50))
            await writer.drain()
        result = await asyncio.wait_for(command, 1)
        self.assertTrue(result["ok"])
        self.assertEqual(addresses, [4 * 72, 5 * 72])
        self.assertEqual(first_data[:4], b"\x00\x32\x00\x3c")
        self.assertEqual(first_data[4:6], bytes((0x81, 0x87)))
        self.assertEqual(len(first_data), 72)
        writer.close()
        await writer.wait_closed()

    async def test_verified_config_patch_preserves_other_bytes(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.gateway.listen_port)
        await reader.readexactly(12)

        original = bytearray(range(78))
        original[0:2] = (15).to_bytes(2, "big")
        seed = build_register_write(0x61, 0x20, 0x02, bytes(original))
        self.gateway.devices["127.0.0.1"].record_frame(
            "seed", "cloud_to_device", seed
        )

        body = json.dumps(
            {
                "action": "set_config_field",
                "field": "attenuation_limit_1_liters",
                "value": 16,
            }
        ).encode()

        async def post_control():
            api_reader, api_writer = await asyncio.open_connection(
                "127.0.0.1", self.gateway.api_port
            )
            api_writer.write(
                b"POST /api/v1/control HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            await api_writer.drain()
            response = await api_reader.read()
            api_writer.close()
            await api_writer.wait_closed()
            return response

        request_task = asyncio.create_task(post_control())
        injected = await asyncio.wait_for(reader.readuntil(b"\xc1"), 1)
        decoded = decode_frame(injected, "cloud_to_device")
        patched = bytes.fromhex(decoded["write_data_hex"])
        self.assertEqual(patched[0:2], b"\x00\x10")
        self.assertEqual(patched[2:], original[2:])

        writer.write(build_ack(decoded["sequence"], 0x20))
        await writer.drain()
        self.assertIn(b"200 OK", await asyncio.wait_for(request_task, 1))

        writer.write(b"telemetry")
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(self.upstream_received, 1), b"telemetry")
        writer.close()
        await writer.wait_closed()


class ShadowStateTest(unittest.TestCase):
    def test_consumption_is_recovered_from_retained_traffic(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            old_record = {
                "timestamp": "2026-08-12T18:00:00+00:00",
                "kind": "frame",
                "session": "old",
                "direction": "device_to_cloud",
                "length": len(EVENT_BATCH_21_TO_36),
                "decoded": {"message_type": "event_record"},
                "hex": EVENT_BATCH_21_TO_36.hex(" "),
            }
            (data_dir / "traffic.jsonl").write_text(
                json.dumps(old_record) + "\n", encoding="utf-8"
            )
            gateway = Gateway(dict(DEFAULTS), data_dir)
            self.assertEqual(gateway.consumption["total_liters"], 36)

    def test_consumption_delta_is_monotonic_deduplicated_and_persistent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            first = Gateway(dict(DEFAULTS), data_dir)
            first.record_frame("draw-1", "device_to_cloud", EVENT_BATCH_21_TO_36)
            self.assertEqual(first.consumption["total_liters"], 36)

            # A replayed cloud response must not be counted twice.
            first.record_frame("draw-1-replay", "device_to_cloud", EVENT_BATCH_21_TO_36)
            self.assertEqual(first.consumption["total_liters"], 36)

            # A later checkpoint reset from 36 to 4 denotes a new draw.
            reset = decode_frame(EVENT_4L, "device_to_cloud")
            reset["event_records"][0]["device_local_epoch"] = (
                decode_frame(EVENT_BATCH_21_TO_36, "device_to_cloud")[
                    "event_records"
                ][-1]["device_local_epoch"]
                + 60
            )
            first.update_persistent_consumption(reset)
            self.assertEqual(first.consumption["total_liters"], 40)
            self.assertTrue((data_dir / "consumption_state.json").exists())

            second = Gateway(dict(DEFAULTS), data_dir)
            self.assertEqual(second.consumption["total_liters"], 40)
            second.update_persistent_consumption(reset)
            self.assertEqual(second.consumption["total_liters"], 40)

    def test_observed_configuration_persists_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            config = dict(DEFAULTS)
            data = bytearray(78)
            data[0:2] = (15).to_bytes(2, "big")
            data[4:6] = (60).to_bytes(2, "big")
            data[50:52] = (1).to_bytes(2, "big")
            frame = build_register_write(0x91, 0x20, 0x02, bytes(data))

            first = Gateway(config, data_dir)
            first.record_frame("test-1", "cloud_to_device", frame)
            self.assertTrue((data_dir / "shadow_state.json").exists())

            second = Gateway(config, data_dir)
            shadow = second.shadow_status()
            self.assertTrue(shadow["available"])
            self.assertEqual(
                shadow["main_configuration"]["fields"]["zero_flow_timeout_1_seconds"]["value"],
                60,
            )
            self.assertEqual(
                shadow["main_configuration"]["daily_limits_liters"]["flowmeter_1"]["monday"],
                10,
            )

    def test_legacy_shadow_merges_into_partially_populated_device(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            root = Gateway(dict(DEFAULTS), data_dir)
            runtime = Gateway(
                dict(DEFAULTS), data_dir / "devices" / "192.0.2.102", runtime_only=True
            )
            root.shadow = {
                "version": 1,
                "updated_at": "2026-08-12T18:00:00+00:00",
                "registers": {
                    "0x00000002": {
                        "data_hex": bytes(78).hex(" "),
                        "observed_at": "2026-08-12T18:00:00+00:00",
                    }
                },
                "schedules": {
                    "0x00000000": {
                        "data_hex": bytes([0xFF] * 72).hex(" "),
                        "observed_at": "2026-08-12T18:00:00+00:00",
                    }
                },
            }
            runtime.shadow = {
                "version": 1,
                "updated_at": "2026-08-12T19:00:00+00:00",
                "registers": {
                    "0x0000001a": {
                        "data_hex": "00 c7",
                        "observed_at": "2026-08-12T19:00:00+00:00",
                    }
                },
                "schedules": {},
            }

            self.assertEqual(root.merge_legacy_shadow(runtime), 2)
            self.assertIn("0x00000002", runtime.shadow["registers"])
            self.assertIn("0x0000001a", runtime.shadow["registers"])
            self.assertIn("0x00000000", runtime.shadow["schedules"])
            self.assertEqual(root.merge_legacy_shadow(runtime), 0)

    def test_shadow_is_recovered_from_021_traffic_log(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            data = bytearray(78)
            data[0:2] = (15).to_bytes(2, "big")
            data[4:6] = (60).to_bytes(2, "big")
            frame = build_register_write(0x92, 0x20, 0x02, bytes(data))
            old_record = {
                "timestamp": "2026-08-12T16:00:00+00:00",
                "kind": "frame",
                "session": "old",
                "direction": "cloud_to_device",
                "length": len(frame),
                "decoded": {"message_type": "memory_write"},
                "hex": frame.hex(" "),
            }
            (data_dir / "traffic.jsonl").write_text(
                json.dumps(old_record) + "\n", encoding="utf-8"
            )
            gateway = Gateway(dict(DEFAULTS), data_dir)
            shadow = gateway.shadow_status()
            self.assertTrue(shadow["available"])
            self.assertEqual(
                shadow["main_configuration"]["fields"]["zero_flow_timeout_1_seconds"]["value"],
                60,
            )


if __name__ == "__main__":
    unittest.main()
