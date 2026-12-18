import struct
from crc import compute_crc16

# Message types - 4 bits

REGISTER = 0
REG_ACK = 1
DATA = 2
ACK = 3
RETRANSMIT_REQ = 4
REJECT = 5
KEEPALIVE = 6
KEEPALIVE_ACK = 7

# Representation of our 4-bit numbers in words, we don't want to waste 4 to 8 bytes on sending words directly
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

# Bits:   0   1   2   3   4   5   6   7 |  8   9  10  11  12  13  14  15
#       +---------------+---------------+-------------------------------+
#       |  TYPE (4b)    |  FLAGS (4b)   |     SEQUENCE / ACK_FOR (8b)   | 
#       +---------------+---------------+-------------------------------+
#       | Hex digit 1   | Hex digit 2   |     Hex digit 3 & 4           |
#       +---------------+---------------+-------------------------------+
#       |                    SESSION TOKEN (16b)                        | 
#       +---------------------------------------------------------------+
#       |                    Hex digits 5, 6, 7 & 8                     |
#       +---------------------------------------------------------------+

# Flags (lower 4 bits)
FLAG_RETX = 0b0010
FLAG_CUSTOM = 0b0001

# Reject reason codex (lower 4 bits of byte in reject messages)
REASON_INVALID_TOKEN = 1
REASON_DUPLICATE_ID = 2
REASON_TYPE_MISMATCH = 3
REASON_NAMES = {
    REASON_INVALID_TOKEN: "INVALID_TOKEN",
    REASON_DUPLICATE_ID: "DUPLICATE_ID",
    REASON_TYPE_MISMATCH: "TYPE_MISMATCH",
}

# sensor definition
# 2 bits is enough for 4 types
SENSOR_TYPES = ["ThermoNode", "WindSense", "RainDetect", "AirQuality"]
SENSOR_PREFIX = ["T", "W", "R", "A"]
# another 14 bits we will leave for the id 
MAX_SENSOR_NUM = (1 << 14) - 1

""" 
Sensor field definitions: (name, min_val, max_val, scale)
how do I calculate bits: 
In my representation I have min_val, max_val(the physical range),
it's easy to understand,
but what does the scale mean? 
it's made for optimization, because float type is too heavy, so we want
to count some "ticks" and represent measurements as compact integers.
We have a predefined number of digits behind the dot, so we just multiply
the range by scale to get a representation of every number except non integer numbers
"""

SENSOR_FIELDS = {
    "ThermoNode": [
        ("temperature", -50.0, 60.0, 10),# 11 bits
        ("humidity", 0.0, 100.0, 10),# 10 bits
        ("dew_point", -50.0, 60.0, 10),# 11 bits
        ("pressure", 800.0, 1100.0, 100),# 15 bits
    ],# Total: 47 bits -> 6 bytes
    "WindSense": [
        ("wind_speed", 0.0, 50.0, 10),# 9 bits
        ("wind_gust", 0.0, 70.0, 10),# 10 bits
        ("wind_direction", 0, 359, 1),# 9 bits
        ("turbulence", 0.0, 1.0, 10),# 4 bits
    ],# Total: 32 bits -> 4 bytes
    "RainDetect": [
        ("rainfall", 0.0, 500.0, 10),# 13 bits
        ("soil_moisture", 0.0, 100.0, 10),# 10 bits
        ("flood_risk", 0, 3, 1),# 2 bits
        ("rain_duration", 0, 60, 1), # 6 bits
    ], # Total: 31 bits -> 4 bytes
    "AirQuality": [
        ("co2", 300, 5000, 1),# 13 bits
        ("ozone", 0.0, 500.0, 10),# 13 bits
        ("air_quality_index", 0, 500, 1),# 9 bits
    ], # Total: 35 bits -> 5 bytes
}

def field_bits(f_min, f_max, scale) -> int:
    # Calculates the exact number of bits needed to store values in range fmin, fmax with scale
    return round((f_max - f_min) * scale).bit_length()

def payload_length(sensor_type: str) -> int:
    total_bits = sum(field_bits(min, max, scale) for i, min, max, scale in SENSOR_FIELDS[sensor_type])
    return (total_bits + 7) // 8


def make_sensor_id(type_code: int, num: int) -> str:
    # sensor representation (0, 1) -> T-01
    return f"{SENSOR_PREFIX[type_code]}-{num:02d}"

def parse_sensor_id(sensor_id: str):
    # validates the format and range of sensor
    prefix, i, num_str = sensor_id.strip().upper().partition("-")
    if prefix not in SENSOR_PREFIX or not num_str.isdigit():
        raise ValueError(f"Invalid sensor id '{sensor_id}', expected format like 'T-01' ")
    num = int(num_str)
    if not (0 <= num <= MAX_SENSOR_NUM):
        raise ValueError(f"Sensor number must be between 0 and {MAX_SENSOR_NUM}")
    return SENSOR_PREFIX.index(prefix), num

def pack_sensor(type_code: int, num: int) -> int:
    # Combine 2-bit type and 14-bit num into a 16-bit int
    return (type_code << 14) | num

def unpack_sensor(value: int):
    # Makes the opposite of pack_sensor
    return (value >> 14), (value & MAX_SENSOR_NUM)

def encode_payload(sensor_type: str, readings: dict) -> bytes:
    # packing all the weather measurements of a sensor into binary bytes
    acc = 0
    total_bits = 0
    for name, f_min, f_max, scale in SENSOR_FIELDS[sensor_type]:
        value = readings[name]
        # we need this check because every field is allocated with fixed amount of bits
        # so if this value is out of range, there can be a problem with decoding this because 
        # it breaks a whole bit stream
        if not (f_min <= value <= f_max):
            raise ValueError(f"{name}={value} is out of range [{f_min}, {f_max}]")

        # we find a "tick" for value in range, if it's negative value - -f_min in any way gives
        # positive value
        raw = round((value - f_min) * scale)
        bits = field_bits(f_min, f_max, scale)

        acc = (acc << bits) | raw
        total_bits += bits

    # We can send only bits divisible by 8, so if there is not an int number, 
    # we round it up to the int byte by adding 7 bits
    length = (total_bits + 7) // 8
    acc <<= (length * 8 - total_bits)

    return acc.to_bytes(length, "big")

def decode_payload(sensor_type: str, data: bytes) -> dict:
    # makes the opposite of encoding
    fields = SENSOR_FIELDS[sensor_type]
    total_bits = sum(field_bits(mn, mx, sc) for i, mn, mx, sc in fields)

    acc = int.from_bytes(data, "big") >> (len(data) * 8 - total_bits)

    readings = {}
    for name, f_min, f_max, scale in reversed(fields):
        bits = field_bits(f_min, f_max, scale)
        raw = acc & ((1 << bits) - 1)
        acc >>= bits

        if scale == 1:
            readings[name] = int(f_min + raw)
        else:
            decimals = len(str(scale)) - 1
            readings[name] = round(f_min + (raw / scale), decimals)

    return dict(reversed(list(readings.items())))

def header(msg_type: int, flags: int, seq: int) -> bytes:
    # Builds the common 2-byte header: byte 0 - Type(4bits) | Flags(4bits), Byte 1 = Seq(8bits)
    return bytes([(msg_type << 4) | (flags & 0x0F), seq & 0xFF])

def encode_register(seq: int, type_code: int, num: int) -> bytes:
    # Register (6 bytes) Header (2B) | Sensor (2B: 2b type + 14b id) | CRC-16 (2B)
    body = header(REGISTER, 0, seq) + struct.pack("!H", pack_sensor(type_code, num))
    return body + struct.pack("!H", compute_crc16(body))

def encode_reg_ack(ack_for: int, type_code: int, num: int, token: int) -> bytes:
    # RegACK Header (2B) | Sensor (2B) | Assigned Token (2B)
    return header(REG_ACK, 0, ack_for) + struct.pack("!HH", pack_sensor(type_code, num), token)

def encode_data(seq: int, token: int, type_code: int, readings: dict, custom=False, retx=False) -> bytes:
    # DATA Header (2B) | Token (2B) | Bit-packed payload (4-6B) | CRC-16 (2B)
    flags = (type_code << 2) | (FLAG_RETX if retx else 0) | (FLAG_CUSTOM if custom else 0)
    body = header(DATA, flags, seq) + struct.pack("!H", token) + encode_payload(SENSOR_TYPES[type_code], readings)
    return body + struct.pack("!H", compute_crc16(body))

def encode_short(msg_type: int, seq: int, token: int, flags: int = 0) -> bytes:
    # 4-byte builder for ACK, RETR_REQ, KEEPALIVE, KEEPALIVE_ACK and another
    # Header (2B) | Token or reference (2B)
    return header(msg_type, flags, seq) + struct.pack("!H", token)

def encode_reject(reason: int, ack_for: int, ref: int) -> bytes:
    # Reject(4 bytes ) Header with reason in flags (2B) | Reference: token or sensor (2B)
    return encode_short(REJECT, ack_for, ref, flags=reason)

def decode(data: bytes) -> dict:
    # Decode binary datagram into a python dict
    if len(data) < 4:
        raise ValueError(f"Message too short ({len(data)} B)")
    msg_type = data[0] >> 4
    flags = data[0] & 0x0F
    seq = data[1]
    name = TYPE_NAMES.get(msg_type)
    if name is None:
        raise ValueError(f"Unknown message type {msg_type}")
    msg = {"type": name}
    # REGISTER (6 bytes)
    if msg_type == REGISTER:
        if len(data) != 6:
            raise ValueError("REGISTER must be 6 bytes")
        type_code, num = unpack_sensor(struct.unpack("!H", data[2:4])[0])
        crc = struct.unpack("!H", data[4:6])[0]
        msg.update({
            "seq": seq,
            "sensor_type": SENSOR_TYPES[type_code],
            "sensor_id": make_sensor_id(type_code, num),
            "crc": crc,
            "crc_ok": compute_crc16(data[:4]) == crc,
            "type_code": type_code,
            "num": num,
        })
    # REG_ACK (6 bytes)
    elif msg_type == REG_ACK:
        if len(data) != 6:
            raise ValueError("REG_ACK must be 6 bytes")
        sensor_val, token = struct.unpack("!HH", data[2:6])
        type_code, num = unpack_sensor(sensor_val)
        msg.update({
            "ack_for": seq,
            "sensor_type": SENSOR_TYPES[type_code],
            "sensor_id": make_sensor_id(type_code, num),
            "token": token,
            "type_code": type_code,
            "num": num,
        })
    # DATA (10-12 bytes)
    elif msg_type == DATA:
        type_code = flags >> 2
        sensor_type = SENSOR_TYPES[type_code]
        expected = 4 + payload_length(sensor_type) + 2
        if len(data) != expected:
            msg.update({
                "seq": seq,
                "token": struct.unpack("!H", data[2:4])[0],
                "sensor_type": sensor_type,
                "crc_ok": False,
                "length_error": True,
            })
            return msg
        token = struct.unpack("!H", data[2:4])[0]
        crc = struct.unpack("!H", data[-2:])[0]
        msg.update({
            "seq": seq,
            "token": token,
            "sensor_type": sensor_type,
            "retx": bool(flags & FLAG_RETX),
            "custom": bool(flags & FLAG_CUSTOM),
        })
        msg.update(decode_payload(sensor_type, data[4:-2]))
        msg.update({
            "crc": crc,
            "crc_ok": compute_crc16(data[:-2]) == crc,
            "type_code": type_code,
        })
    # Short 4-byte messages (ACK, RETRANSMIT_REQ, KEEPALIVE, KEEPALIVE_ACK, REJECT)
    else:
        if len(data) != 4:
            raise ValueError(f"{name} must be 4 bytes")
        ref = struct.unpack("!H", data[2:4])[0]
        if msg_type == KEEPALIVE:
            msg.update({"seq": seq, "token": ref})
        elif msg_type == REJECT:
            msg["reason"] = REASON_NAMES.get(flags, f"UNKNOWN({flags})")
            msg["ack_for"] = seq
            if flags == REASON_DUPLICATE_ID:
                type_code, num = unpack_sensor(ref)
                msg.update({
                    "sensor_id": make_sensor_id(type_code, num),
                    "type_code": type_code,
                    "num": num,
                })
            else:
                msg["token"] = ref
        else:
            # ACK, RETRANSMIT_REQ, KEEPALIVE_ACK
            msg.update({"ack_for": seq, "token": ref})
    return msg

def readable(msg: dict, **extra) -> dict:
    # Formats decoded message dictionary for JSON logs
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
            out.update(extra)
            extra = {}
    out.update(extra)
    return out
