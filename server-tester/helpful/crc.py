def compute_crc16(data: bytes) -> int:
    # CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no final xor)
    # In the first part I used zlib.crc32 over JSON, but for the binary protocol 32 bits is too much,
    # 16 bits is enough for messages that have around 10 bytes. Implemented by hand, without libraries
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            # If the highest bit is 1, we shift and xor with the polynomial, in other way only shift
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def verify_crc16(data: bytes, expected_crc: int) -> bool:
    return compute_crc16(data) == expected_crc
