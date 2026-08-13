# Changelog

## 0.4.7

- Actively poll the device's short live status after a local valve/mode command,
  removing the dependency on the official cloud's roughly minute-long polling
  interval for final valve position.
- Start the 60-second reopen timestamp immediately when returning from
  permanently closed mode or selecting permanently open mode.
- Apply fast valve transition tracking to matching official-cloud commands too.
- Replace a stale TCP session when the same device reconnects instead of
  rejecting the valid new connection indefinitely.

## 0.4.6

- Actively read the main configuration, temporary-mode intervals and weekly
  schedules from a connected eVodnik when Home Assistant requests a snapshot.
- Persist read responses in the per-device shadow so configuration values
  survive restarts without depending on cloud-side writes.

## 0.4.5

- Merge legacy configuration and schedule records into a partially populated
  per-device shadow instead of migrating only to a completely empty shadow.
- Preserve newer per-device records while restoring missing older settings.

## 0.4.4

- Add a persistent, monotonic water-consumption accumulator derived from unique
  event-record checkpoint deltas.
- Persist record identities and channel checkpoints to prevent double counting
  after cloud replays or add-on restarts.
- Seed the accumulator from retained complete traffic frames on first upgrade.
- Add the official eVodnik icon and logo from Home Assistant Brands PR 8682.

## 0.4.3

- Publish an acknowledged local mode change immediately instead of waiting for
  the next periodic device status poll.
- Publish the requested open state immediately after an acknowledged reopen
  command while keeping physical valve position telemetry-driven.
- Expose the device's 60-second reopen delay as an expected-opening timestamp.

## 0.4.2

- Add guarded writes for weekly plans, higher-consumption intervals, vacations and simulation expiry.
- Return the new capabilities in the control schema.

## 0.4.1

- Make the Home Assistant API internal-only and remove token/network configuration.
- Keep TCP port 10063 unpublished and accept writes only from the private add-on network.

## 0.4.0

- Support multiple simultaneous eVodnik TCP sessions with independent cloud links.
- Persist state and configuration separately per device IP.
- Add `/api/v1/devices` and `/api/v1/devices/{device_id}`.
- Route local commands to an explicit `device_id`.
- Permit tokenless control only from configured internal trusted networks; LAN clients still require a token.

## 0.3.1

- Decode all 32-byte records in batched `0x41` responses.
- Report the newest (last) volume checkpoint instead of the oldest record in the batch.
- Expose the decoded batch as `event_records` for diagnostics.

## 0.3.0

- Decode the 78-byte main configuration block and both 72-byte weekly schedule pages per day.
- Decode physical/requested valve state, transition state, reason and confirmed mode codes.
- Persist observed registers and schedules to `/config/shadow_state.json`.
- Add read-only device/shadow and control-schema API endpoints.
- Add a bearer-token protected control API, disabled by default.
- Serialize local commands with cloud traffic and intercept only their matching ACKs.
- Add verified controls for mode, manual reopening, attenuation limit and daily limits.
- Keep service-parameter writes behind the separate `experimental_writes` switch.

## 0.2.1

- Decode `0x7d` byte stuffing before CRC validation and field parsing.
- Decode `0x20` memory writes and acknowledgements.
- Decode simulation-until register `0x50`.
- Decode four higher-consumption interval slots in register block `0x64`.

## 0.2.0

- Reassemble complete `C0...C1` frames across arbitrary TCP chunks.
- Validate the big-endian CRC field using CRC-16/X-25.
- Decode handshake/time (`0x30`), status (`0x31`) and event-record (`0x41`) messages.
- Expose protocol state and recent decoded frames through read-only HTTP endpoints.
- Track the experimental volume checkpoint observed in event records.

## 0.1.0

- Initial transparent TCP proxy and bidirectional chunk recorder.
