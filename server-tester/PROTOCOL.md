# FIITMeteo – binárny protokol (finálna verzia)

## Spustenie
```
python server.py      # IP [0.0.0.0], port [9000], logy do server.log
python tester.py      # IP a port servera, lokálny port (0 = ľubovoľný), logy do tester.log
python measure.py     # tabuľka JSON vs binárny vs CoAP+CBOR (+ measure.png, ak je matplotlib)
```
Wireshark: `lua/fiitmeteo.lua` skopírovať do *Personal Lua Plugins*, filter `fiitmeteo`.

## Hlavička (2 B, všetky správy)
| bity | pole | popis |
|---|---|---|
| 7–4 | type | 0 REGISTER, 1 REG_ACK, 2 DATA, 3 ACK, 4 RETRANSMIT_REQ, 5 REJECT, 6 KEEPALIVE, 7 KEEPALIVE_ACK |
| 3–0 | flags | DATA: `sensor_type(2b) RETX(1b) CUSTOM(1b)`; REJECT: kód dôvodu; inak 0 |
| 8 b | seq / ack_for | odpovede (REG_ACK, ACK, RETRANSMIT_REQ, REJECT, KEEPALIVE_ACK) tu nesú ack_for |

## Správy
| Správa | Telo po hlavičke | Veľkosť |
|---|---|---|
| REGISTER | sensor (2b typ + 14b číslo) · CRC-16 | 6 B |
| REG_ACK | sensor · token (16b) | 6 B |
| DATA | token · payload · CRC-16 | 10–12 B |
| ACK / RETRANSMIT_REQ / KEEPALIVE / KEEPALIVE_ACK | token | 4 B |
| REJECT | token (INVALID_TOKEN=1, TYPE_MISMATCH=3) alebo sensor (DUPLICATE_ID=2) | 4 B |

CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) sa počíta zo všetkých bajtov pred CRC.

## Payload DATA (bitovo zbalený, big endian, doplnený nulami na celé bajty)
`raw = round((hodnota - min) * scale)`, počet bitov = `((max - min) * scale).bit_length()`

| Senzor | polia (bity) | spolu |
|---|---|---|
| ThermoNode | temperature 11, humidity 10, dew_point 11, pressure 15 | 47 b → 6 B |
| WindSense | wind_speed 9, wind_gust 10, wind_direction 9, turbulence 4 | 32 b → 4 B |
| RainDetect | rainfall 13, soil_moisture 10, flood_risk 2, rain_duration 6 | 31 b → 4 B |
| AirQuality | co2 13, ozone 13, air_quality_index 9 | 35 b → 5 B |

## Časovače
- Tester: DATA každých 10 s, ACK timeout 3 s, max 3 pokusy (RETRANSMIT_REQ = ďalší pokus hneď).
- Server: 15 s bez DATA → SENSOR IDLE + KEEPALIVE, potom každých 5 s; keď sú 3 KEEPALIVE bez odpovede → SENSOR DISCONNECTED (15+5+5+5 = 30 s). KEEPALIVE_ACK nuluje počítadlo, ale nie je to DATA, senzor ostáva IDLE.
- Tester: 30 s bez akejkoľvek správy od servera pre daný senzor → ukončí reláciu lokálne.
- Duplicitný DATA (rovnaké seq, stratené ACK) server znovu potvrdí, ale neuloží ako nové meranie.
