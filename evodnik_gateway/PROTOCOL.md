# eVodnik protocol notes

These notes describe observations from firmware `HSP47/9`. Unknown fields are
kept raw and must not be used for control until confirmed by multiple captures.

## Framing and CRC

```text
C0 <body> <crc_hi> <crc_lo> C1
```

- `C0` starts a frame and `C1` ends it.
- The checksum is CRC-16/X-25 (`poly=0x1021`, reflected `0x8408`,
  `init=0xffff`, `xorout=0xffff`).
- CRC covers `<body>` only and is transmitted big-endian.
- The wire stream byte-stuffs reserved values with `7D` followed by the original
  byte XOR `20` (`7D E0` decodes to `C0`; `7D 5D` decodes to `7D`). CRC is
  validated over the unstuffed logical body.
- The cloud sequence byte is at offset 2 in a request and is echoed at offset 1
  in the device response.
- The command byte is at absolute frame offset 3.

## Observed commands

### `0x20` - memory/configuration write

The cloud sends a 32-bit big-endian address, a one-byte length and data. The
device returns a 12-byte ACK. Confirmed registers:

- `0x50`, 4 bytes: simulation-mode expiry as a little-endian device-local epoch;
- `0x64`, 32 bytes: four 8-byte higher-consumption slots, each containing
  little-endian start and end epochs; an unused slot is eight `FF` bytes.
- `0x02`, 78 bytes: main HSP4/HSP47 configuration. Confirmed fields include
  attenuation limit at offset 0 and fourteen daily regulation limits from
  offset 50 (seven per flowmeter, big-endian, unit 10 litres).
- `0x1a`, 2 bytes: mode (`00 c7` automatic, `00 c8` permanently closed,
  `00 c9` permanently open).
- `0x84`, 96 bytes: eight vacation slots. Each slot contains little-endian
  start/end epochs, a big-endian 16-bit litre limit and two reserved bytes.

### `0x30` - time synchronization

The cloud sends a 16-byte frame. Bytes 9..12 contain a little-endian Unix-like
timestamp representing the local wall clock. The device returns a 12-byte ACK.

The same command family is used by the confirmed manual reopen operation:
address `0x40`, length `1`, data `00`.

### `0x31` - identification and status

- Selector `00 00 00 00 80` requests the long identification record.
- Selector `00 00 00 20 10` requests the short status record.
- The long response contains printable identifiers and firmware/build strings.
- The short response exposes a changing event-record address; more state fields
  are still being correlated.
- In the 16-byte short-status payload, offset 7 is the physical valve state,
  offset 8 is the reason, offset 11 is the requested valve state and offset 13
  is the mode code. Reason `04` was confirmed as flowmeter-1 limit exceeded.

### `0x50` - weekly schedule page write

Each day has two 72-byte pages (12 slots per page, up to 24 intervals). A slot
contains two big-endian 16-bit flowmeter limits followed by one-byte start and
end time codes. Time code `0x15` is 00:00 and each increment is ten minutes.
Unused slots are six `FF` bytes.

### `0x41` - event record read

The cloud request contains a big-endian event address at offsets 6..7 and a
record length at offset 8. All observed record lengths are `0x20` (32 bytes).

For a 32-byte record in the device response:

- record offsets 0..3: device-local timestamp, little-endian;
- record offset 16: experimental event code;
- record offset 17: experimental event value;
- record offset 23: experimental channel/flag candidate;
- each response can contain multiple chronological 32-byte records;
- record offsets 24..27: little-endian volume checkpoint counter;
- the newest checkpoint is taken from the last complete record in the response.

The volume checkpoint changed from `1` to `4` after controlled draws of 1 litre
and then 3 litres. It is not the cloud daily total; the cloud combines this
checkpoint/delta with previously stored history.

The local persistent total uses a conservative per-channel delta rule: rising
checkpoints add only their difference, a lower checkpoint is treated as a new
draw and adds its value, and identical or replayed records add nothing. Record
hashes and the last per-channel checkpoint are persisted atomically.
