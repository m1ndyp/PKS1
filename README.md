# FIITMeteo – binary UDP protocol for IoT weather sensors

A custom application-layer protocol over UDP for low-power weather stations, with a server, a sensor simulator, a Wireshark dissector and a size comparison against JSON and CoAP+CBOR.

Built in Python (standard library only) as a semester project for the *Computer and Communication Networks* course at FIIT STU Bratislava.

## Features

- **Compact binary format:** 2-byte header, bit-packed sensor values (e.g. 4 temperature/humidity readings in 6 bytes), CRC-16/CCITT integrity check.
- **Reliability over UDP:** sequence numbers, ACKs, retransmission (3 s timeout, 3 attempts), duplicate detection.
- **Session management:** sensor registration with session tokens, duplicate-ID and type-mismatch rejection.
- **Liveness detection:** the server marks silent sensors as IDLE, sends KEEPALIVEs and disconnects them after 30 s.
- **Multithreaded server** with fault injection (dropping ACKs) for testing retransmissions.
- **Wireshark dissector** in Lua (`lua/fiitmeteo.lua`), so captured traffic is decoded field by field.

## Results

Scenario: 4 sensors, 1 hour, one reading every 10 s, every reading acknowledged.

| Protocol   | Application-layer bytes | vs JSON |
|------------|------------------------:|--------:|
| JSON       | 295 407 | 100 % |
| CoAP+CBOR  | 113 904 | 38.6 % |
| **FIITMeteo (binary)** | **21 288** | **7.2 %** |

On the wire the saving is smaller (~50 %), because frames this small are padded to the Ethernet minimum. `measure.py` prints the full per-layer breakdown.

## Running

Requires Python 3.10+.

```
python server-tester/server.py     # asks for IP and port (default 0.0.0.0:9000), logs to server.log
python server-tester/tester.py     # simulates sensors, asks for the server address
python server-tester/measure.py    # size comparison table (+ chart if matplotlib is installed)
```

Wireshark: copy `server-tester/lua/fiitmeteo.lua` into *Personal Lua Plugins* and filter by `fiitmeteo`.

## Protocol specification

Message types, header layout, payload encoding and timers are in [PROTOCOL.md](server-tester/PROTOCOL.md) (in Slovak).

## Structure (`server-tester/`)

```
server.py            UDP server: sessions, ACKs, keepalive watchdog
tester.py            sensor simulator (client)
measure.py           JSON vs binary vs CoAP+CBOR size comparison
helpful/protocol.py  message encoding/decoding, bit packing
helpful/crc.py       CRC-16/CCITT-FALSE
helpful/logger.py    file/console logging
lua/fiitmeteo.lua    Wireshark dissector
```
