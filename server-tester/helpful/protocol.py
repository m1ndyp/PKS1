import struct

from crc import compute_crc16

# ---------------------------------------------------------------------------
# FIITMeteo binary protocol
#
# Every message starts with the same 2-byte header:
#   byte 0: | type (4 bits) | flags (4 bits) |
#   byte 1: | seq / ack_for (8 bits)         |
#
# Then the body depends on the type (all multi-byte numbers are big endian):
#   REGISTER       hdr | sensor (16b = type 2b + id 14b) | crc16          = 6 B
#   REG_ACK        hdr | sensor (16b)                    | token (16b)    = 6 B
#   DATA           hdr | token (16b) | payload (4-6 B)   | crc16          = 10-12 B
#   ACK            hdr | token (16b)                                      = 4 B
#   RETRANSMIT_REQ hdr | token (16b)                                      = 4 B
#   REJECT         hdr | ref (16b: token, or sensor for REGISTER)         = 4 B
#   KEEPALIVE      hdr | token (16b)                                      = 4 B
#   KEEPALIVE_ACK  hdr | token (16b)                                      = 4 B
#
# For the "answer" messages (REG_ACK, ACK, RETRANSMIT_REQ, REJECT, KEEPALIVE_ACK) byte 1 is ack_for,
# so we don't need extra byte for own seq. Server doesn't need sensor_id in DATA, token is enough.
# ---------------------------------------------------------------------------

# Message types (4 bits -> up to 16 types, so there is a space for new ones)
REGISTER = 0
REG_ACK = 1
DATA = 2
ACK = 3
RETRANSMIT_REQ = 4
REJECT = 5
KEEPALIVE = 6
KEEPALIVE_ACK = 7

TYPE_NAMES = {
    REGISTER: "REGISTER",
    REG_ACK: "REG_ACK",
    DATA: "DATA",
    ACK: "ACK",
    RETRANSMIT_REQ: "RETRANSMIT_REQ",
    REJECT: "REJECT",
    KEEPALIVE: "KEEPALIVE",
    KEEPALIVE_ACK: "KEEPALIVE_ACK",
}

# Flags in DATA (low 4 bits of byte 0):
#   bits 3-2: sensor type (so the DATA message is self-describing, server and dissector know the payload length)
#   bit 1: RETX  - this is a retransmission of a message that was already sent
#   bit 0: CUSTOM - values were entered by the user (UAT 2)
FLAG_RETX = 0b0010
FLAG_CUSTOM = 0b0001

# Reject reasons (low 4 bits of byte 0 in REJECT)
REASON_INVALID_TOKEN = 1
REASON_DUPLICATE_ID = 2
REASON_TYPE_MISMATCH = 3

REASON_NAMES = {
    REASON_INVALID_TOKEN: "INVALID_TOKEN",
    REASON_DUPLICATE_ID: "DUPLICATE_ID",
    REASON_TYPE_MISMATCH: "TYPE_MISMATCH",
}

# Sensor types: 2 bits for 4 types
SENSOR_TYPES = ["ThermoNode", "WindSense", "RainDetect", "AirQuality"]
SENSOR_PREFIX = ["T", "W", "R", "A"]
MAX_SENSOR_NUM = (1 << 14) - 1  # 14 bits for id -> 0..16383

# Description of every parameter: (name, min, max, scale)
# scale = 10 means 1 decimal place, 100 = 2 decimal places, 1 = whole number
# Number of bits is computed from the range, so we use the smallest possible amount of bits:
#   bits = ((max - min) * scale).bit_length()
SENSOR_FIELDS = {
    "ThermoNode": [
        ("temperature", -50.0, 60.0, 10),       # 1101 values -> 11 bits
        ("humidity", 0.0, 100.0, 10),           # 1001 values -> 10 bits
        ("dew_point", -50.0, 60.0, 10),         # 11 bits
        ("pressure", 800.0, 1100.0, 100),       # 30001 values -> 15 bits
    ],                                          # 47 bits -> 6 B
    "WindSense": [
        ("wind_speed", 0.0, 50.0, 10),          # 9 bits
        ("wind_gust", 0.0, 70.0, 10),           # 10 bits
        ("wind_direction", 0, 359, 1),          # 9 bits
        ("turbulence", 0.0, 1.0, 10),           # 4 bits
    ],                                          # 32 bits -> 4 B
    "RainDetect": [
        ("rainfall", 0.0, 500.0, 10),           # 13 bits
        ("soil_moisture", 0.0, 100.0, 10),      # 10 bits
        ("flood_risk", 0, 3, 1),                # 2 bits
        ("rain_duration", 0, 60, 1),            # 6 bits
    ],                                          # 31 bits -> 4 B
    "AirQuality": [
        ("co2", 300, 5000, 1),                  # 13 bits
        ("ozone", 0.0, 500.0, 10),              # 13 bits
        ("air_quality_index", 0, 500, 1),       # 9 bits
    ],                                          # 35 bits -> 5 B
}


def field_bits(f_min, f_max, scale) -> int:
    return round((f_max - f_min) * scale).bit_length()


def payload_length(sensor_type: str) -> int:
    # Length of the payload in bytes (bits are rounded up to whole bytes)
    total_bits = sum(field_bits(mn, mx, sc) for _, mn, mx, sc in SENSOR_FIELDS[sensor_type])
    return (total_bits + 7) // 8


# ---------- sensor id helpers ----------

def make_sensor_id(type_code: int, num: int) -> str:
    # 0, 1 -> "T-01"
    return f"{SENSOR_PREFIX[type_code]}-{num:02d}"


def parse_sensor_id(sensor_id: str):
    # "T-01" -> (0, 1), raises ValueError if the format is wrong
    prefix, _, num_str = sensor_id.strip().upper().partition("-")
    if prefix not in SENSOR_PREFIX or not num_str.isdigit():
        raise ValueError(f"Invalid sensor id '{sensor_id}', expected e.g. T-01")
    num = int(num_str)
    if not 0 <= num <= MAX_SENSOR_NUM:
        raise ValueError(f"Sensor number must be 0-{MAX_SENSOR_NUM}")
    return SENSOR_PREFIX.index(prefix), num


def pack_sensor(type_code: int, num: int) -> int:
    return (type_code << 14) | num


def unpack_sensor(value: int):
    return value >> 14, value & MAX_SENSOR_NUM


# ---------- payload (bit packing) ----------

def encode_payload(sensor_type: str, readings: dict) -> bytes:
    # All values are put one after another into one big integer, then converted to bytes
    acc = 0
    total_bits = 0
    for name, f_min, f_max, scale in SENSOR_FIELDS[sensor_type]:
        value = readings[name]
        if not f_min <= value <= f_max:
            raise ValueError(f"{name}={value} is out of range {f_min}-{f_max}")
        raw = round((value - f_min) * scale)
        bits = field_bits(f_min, f_max, scale)
        acc = (acc << bits) | raw
        total_bits += bits

    # Padding with zeros at the end, so the last byte is full
    length = (total_bits + 7) // 8
    acc <<= length * 8 - total_bits
    return acc.to_bytes(length, "big")


def decode_payload(sensor_type: str, data: bytes) -> dict:
    fields = SENSOR_FIELDS[sensor_type]
    total_bits = sum(field_bits(mn, mx, sc) for _, mn, mx, sc in fields)
    acc = int.from_bytes(data, "big") >> (len(data) * 8 - total_bits)

    readings = {}
    # We read from the end, because the last field is in the lowest bits
    for name, f_min, f_max, scale in reversed(fields):
        bits = field_bits(f_min, f_max, scale)
        raw = acc & ((1 << bits) - 1)
        acc >>= bits
        if scale == 1:
            readings[name] = int(f_min + raw)
        else:
            decimals = len(str(scale)) - 1
            readings[name] = round(f_min + raw / scale, decimals)

    # Reverse back so the order is the same as in the task
    return dict(reversed(list(readings.items())))


# ---------- encoding of the messages ----------

def header(msg_type: int, flags: int, seq: int) -> bytes:
    return bytes([(msg_type << 4) | (flags & 0x0F), seq & 0xFF])


def encode_register(seq: int, type_code: int, num: int) -> bytes:
    body = header(REGISTER, 0, seq) + struct.pack("!H", pack_sensor(type_code, num))
    return body + struct.pack("!H", compute_crc16(body))


def encode_reg_ack(ack_for: int, type_code: int, num: int, token: int) -> bytes:
    return header(REG_ACK, 0, ack_for) + struct.pack("!HH", pack_sensor(type_code, num), token)


def encode_data(seq: int, token: int, type_code: int, readings: dict, custom=False, retx=False) -> bytes:
    flags = (type_code << 2) | (FLAG_RETX if retx else 0) | (FLAG_CUSTOM if custom else 0)
    body = header(DATA, flags, seq) + struct.pack("!H", token) + encode_payload(SENSOR_TYPES[type_code], readings)
    return body + struct.pack("!H", compute_crc16(body))


def encode_short(msg_type: int, seq: int, token: int, flags: int = 0) -> bytes:
    # ACK, RETRANSMIT_REQ, KEEPALIVE, KEEPALIVE_ACK and REJECT have the same 4-byte shape
    return header(msg_type, flags, seq) + struct.pack("!H", token)


def encode_reject(reason: int, ack_for: int, ref: int) -> bytes:
    return encode_short(REJECT, ack_for, ref, flags=reason)


# ---------- decoding ----------

def decode(data: bytes) -> dict:
    # Returns a dict with all the fields of the message, raises ValueError if the message is broken
    # For messages with CRC there is "crc_ok" key, which says if the integrity check passed
    if len(data) < 4:
        raise ValueError(f"Message too short ({len(data)} B)")

    msg_type = data[0] >> 4
    flags = data[0] & 0x0F
    seq = data[1]
    name = TYPE_NAMES.get(msg_type)
    if name is None:
        raise ValueError(f"Unknown message type {msg_type}")

    msg = {"type": name}

    if msg_type == REGISTER:
        if len(data) != 6:
            raise ValueError("REGISTER must have 6 bytes")
        type_code, num = unpack_sensor(struct.unpack("!H", data[2:4])[0])
        crc = struct.unpack("!H", data[4:6])[0]
        msg.update({"seq": seq, "sensor_type": SENSOR_TYPES[type_code], "sensor_id": make_sensor_id(type_code, num),
                    "crc": crc, "crc_ok": compute_crc16(data[:4]) == crc,
                    "type_code": type_code, "num": num})

    elif msg_type == REG_ACK:
        if len(data) != 6:
            raise ValueError("REG_ACK must have 6 bytes")
        sensor_val, token = struct.unpack("!HH", data[2:6])
        type_code, num = unpack_sensor(sensor_val)
        msg.update({"ack_for": seq, "sensor_type": SENSOR_TYPES[type_code], "sensor_id": make_sensor_id(type_code, num),
                    "token": token, "type_code": type_code, "num": num})

    elif msg_type == DATA:
        type_code = flags >> 2
        sensor_type = SENSOR_TYPES[type_code]
        expected = 4 + payload_length(sensor_type) + 2
        if len(data) != expected:
            # Wrong length can also be a corruption, so we report it as failed integrity
            msg.update({"seq": seq, "token": struct.unpack("!H", data[2:4])[0], "sensor_type": sensor_type,
                        "crc_ok": False, "length_error": True})
            return msg
        token = struct.unpack("!H", data[2:4])[0]
        crc = struct.unpack("!H", data[-2:])[0]
        msg.update({"seq": seq, "token": token, "sensor_type": sensor_type,
                    "retx": bool(flags & FLAG_RETX), "custom": bool(flags & FLAG_CUSTOM)})
        msg.update(decode_payload(sensor_type, data[4:-2]))
        msg.update({"crc": crc, "crc_ok": compute_crc16(data[:-2]) == crc, "type_code": type_code})

    else:
        if len(data) != 4:
            raise ValueError(f"{name} must have 4 bytes")
        ref = struct.unpack("!H", data[2:4])[0]
        if msg_type == KEEPALIVE:
            msg.update({"seq": seq, "token": ref})
        elif msg_type == REJECT:
            msg["reason"] = REASON_NAMES.get(flags, f"UNKNOWN({flags})")
            msg["ack_for"] = seq
            if flags == REASON_DUPLICATE_ID:
                type_code, num = unpack_sensor(ref)
                msg.update({"sensor_id": make_sensor_id(type_code, num), "type_code": type_code, "num": num})
            else:
                msg["token"] = ref
        else:
            msg.update({"ack_for": seq, "token": ref})

    return msg


def readable(msg: dict, **extra) -> dict:
    # Version of the message for logs: without helper keys, token and crc in hex
    # extra is for things that are not inside the binary message (e.g. sensor_id in DATA on the server side)
    hidden = ("crc_ok", "type_code", "num", "length_error")
    out = {}
    for k, v in msg.items():
        if k in hidden:
            continue
        if k in ("token", "crc"):
            v = f"0x{v:04x}"
        if k in ("retx", "custom") and not v:
            continue
        out[k] = v
        if k in ("seq", "ack_for") and extra:
            # Put extra info right after seq, so the log looks like the example in the task
            out.update(extra)
            extra = {}
    out.update(extra)
    return out
