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
