# eVodnik Gateway

This release remains a transparent TCP proxy during normal operation and adds a
guarded local command path. It reassembles `C0...C1` messages, validates
CRC-16/X-25, persists the latest observed configuration and exposes decoded
device state for Home Assistant. Local control is disabled by default.

## Network

- Device endpoint: `<HOME_ASSISTANT_IP>:10062`
- Internal Home Assistant API: `http://local-evodnik-gateway:10063/api/v1/`

Gateway can actively refresh its persistent read-only configuration shadow from
the connected device. Home Assistant requests this once when the main
configuration or weekly schedules are missing.
- Upstream: `servis.evodnik.cz:10062`

Allow only the eVodnik device (`<EVODNIK_IP>`) to initiate TCP connections to the
Home Assistant host on port `10062`. Port `10063` is not published to the LAN;
it is reachable only on Home Assistant's private add-on network.

## First capture procedure

1. Install and start the app.
2. Open the app log and confirm that both listeners started.
3. Add the eVodnik Local integration; it discovers the internal API automatically.
4. Change only the eVodnik application server address to `<HOME_ASSISTANT_IP>`, keeping
   TCP client mode and port `10062`.
5. Confirm in diagnostics that both `device.connected` and `cloud.connected`
   are `true`.
6. Confirm in the official VTS that the device remains online.

The original device target is `78.24.236.74:10062` with URL
`servis.evodnik.cz`. Restore these values if the proxy test fails.

## Logs

Traffic is written as JSON Lines to `/config/traffic.jsonl` inside the public app
configuration directory. For a local installation, it is available on the HA
host as `/addon_configs/local_evodnik_gateway/traffic.jsonl`. A rotated backup
is kept as `traffic.jsonl.1`. Each chunk contains a UTC timestamp, session ID,
direction, byte length and hexadecimal payload.

Decoded event fields are explicitly marked experimental until each value has
been correlated with controlled device actions. The `volume_counter_liters`
field currently represents a session/checkpoint counter, not the cloud's daily
total.

Gateway 0.4.4 derives a separate monotonic total from changes between unique
checkpoint records. It persists this value per device in
`devices/<device_id>/consumption_state.json`. On first upgrade it replays any
complete retained event frames and then counts every newly observed record once.
The raw checkpoint remains diagnostic data and must not be used as a Home
Assistant total-increasing sensor.

Per-device configuration shadows are stored under
`/addon_configs/local_evodnik_gateway/devices/<device_id>/shadow_state.json`.
They let the gateway patch one known value without fabricating unknown bytes.
When upgrading from 0.2.1, the gateway automatically reconstructs this shadow
from the existing `traffic.jsonl` capture when possible.

## Guarded control API

Enable `control_enabled` when local writes are required. The API is intentionally
internal-only: Home Assistant discovers it through the private add-on DNS and no
IP address, port, token or trusted-network list is user-configurable. Every write
is serialized with official-cloud traffic. The matching ACK is consumed locally.

Example automatic-mode request:

```text
POST /api/v1/control
Content-Type: application/json

{"action":"set_mode","mode":"automatic"}
```

For more than one connected device, include `"device_id": "192.0.2.102"` in the
request. Calls are accepted only from Home Assistant's internal add-on network.

Confirmed actions:

- `set_mode`: `automatic`, `permanently_closed`, `permanently_open`;
- `approve_open`: manual approval after a protection trip;
- `set_daily_limit`: day, flowmeter and litres divisible by 10;
- `set_config_field`: verified fields listed by the schema endpoint.

Experimental actions enabled by `experimental_writes`:

- `set_schedule_day`: up to 24 ten-minute intervals for one weekday;
- `set_higher_consumption_intervals`: up to four temporary protection pauses;
- `set_vacation_intervals`: up to eight vacation periods with a litre limit;
- `set_simulation_until`: simulation mode expiry.

Service parameters inferred from the HSP4 manual are marked `experimental`.
They remain blocked unless `experimental_writes` is also enabled and are clearly
marked as experimental in Home Assistant.

With cloud forwarding disabled, locally initiated commands and their ACKs work,
but a complete replacement for the cloud's periodic time/status polling is not
yet implemented. Keep cloud forwarding enabled for the first 0.4 deployment.
