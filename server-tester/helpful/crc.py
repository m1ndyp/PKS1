def compute_crc16(data: bytes) -> int:
    # computes the checksum in 16-bit form
    # initial value is 1111 1111 1111 1111
    crc = 0xFFFF
    for byte in data:
        # expand 8 bit to 16 bit with shifting so we work with high bits
        crc ^= byte << 8
        for i in range(8):
            if crc & 0x8000:
                # xor with polynomical function, and with 0xFFFF because we don't need shifted bit 
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                # just shift without xor
                crc = (crc << 1) & 0xFFFF
    return crc

def verify_crc16(data: bytes, expected_crc: int) -> bool:
    return compute_crc16(data) == expected_crc