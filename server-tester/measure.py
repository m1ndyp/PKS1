import json
import struct
import sys
import os

sys.path.append(os.path.join(os.path.dirname(__file__), "helpful"))

import protocol as p

# Measurement of the efficiency: JSON protocol (first part) vs binary protocol vs CoAP + CBOR (used in practice)
# Same scenario for all of them: 4 sensors (one of each type), 1 hour, DATA every 10 s, every DATA is ACKed
# Lower layers are counted too: UDP 8 B, IPv4 20 B, Ethernet II 14 B + FCS 4 B,
# minimal Ethernet payload is 46 B (shorter frames are padded!), on the wire also preamble 8 B + IFG 12 B

UDP, IPV4, ETH, FCS, ETH_MIN_PAYLOAD, WIRE_EXTRA = 8, 20, 14, 4, 46, 20
HOUR_MESSAGES = 360  # 3600 s / 10 s


def frame_size(l7: int) -> int:
    # Size of the Ethernet frame (header + payload with padding + FCS)
    return ETH + max(l7 + UDP + IPV4, ETH_MIN_PAYLOAD) + FCS


def wire_size(l7: int) -> int:
    return frame_size(l7) + WIRE_EXTRA


def sample_readings(sensor_type: str) -> dict:
    # Middle values with all decimal places, so the JSON is not shorter by luck
    out = {}
    for name, mn, mx, sc in p.SENSOR_FIELDS[sensor_type]:
        v = mn + (mx - mn) * 0.537
        out[name] = int(v) if sc == 1 else round(v, len(str(sc)) - 1)
    return out


# ---------- JSON (exactly like in the first part, json.dumps with default separators) ----------

def json_messages(type_code: int):
    t = p.SENSOR_TYPES[type_code]
    s_id = p.make_sensor_id(type_code, 1)
    r = sample_readings(t)
    reg = {"type": "REGISTER", "seq": 1, "sensor_type": t, "sensor_id": s_id}
    reg_ack = {"type": "ACK", "seq": 1, "ack_for": 1, "token": "tok_1a2b3c"}
    data = {"type": "DATA", "seq": 123, "sensor_id": s_id, "token": "tok_1a2b3c", **r, "crc": 3735928559}
    ack = {"type": "ACK", "seq": 1, "ack_for": 123}
    return [len(json.dumps(m).encode()) for m in (reg, reg_ack, data, ack)]


# ---------- binary (our protocol) ----------

def binary_messages(type_code: int):
    r = sample_readings(p.SENSOR_TYPES[type_code])
    return [len(p.encode_register(1, type_code, 1)),
            len(p.encode_reg_ack(1, type_code, 1, 0x1A2B)),
            len(p.encode_data(123, 0x1A2B, type_code, r)),
            len(p.encode_short(p.ACK, 123, 0x1A2B))]


# ---------- CoAP (RFC 7252) + CBOR (RFC 8949) ----------
# Confirmable POST /d with 2 B token, payload is CBOR map {"name": value}
# Server answers with piggybacked ACK 2.04 Changed (header 4 B + token 2 B)
# Registration is modeled as POST /r with CBOR {"t": type, "id": "T-01"} and answer 2.01 Created with 2 B token in payload

def cbor_len(value) -> int:
    if isinstance(value, dict):
        return 1 + sum(cbor_len(k) + cbor_len(v) for k, v in value.items())
    if isinstance(value, str):
        n = len(value.encode())
        return (1 if n < 24 else 2) + n
    if isinstance(value, int):
        v = abs(value)
        return 1 if v < 24 else 2 if v < 256 else 3 if v < 65536 else 5
    # float: shortest exact form, 21.3 is not exact in float16/32, so libraries use float64 = 9 B
    if struct.unpack("!f", struct.pack("!f", value))[0] == value:
        return 5
    return 9


def coap_messages(type_code: int):
    r = sample_readings(p.SENSOR_TYPES[type_code])
    header, token, uri_path, marker = 4, 2, 2, 1  # Uri-Path option "d" = 1 B option header + 1 B value
    reg = header + token + uri_path + marker + cbor_len({"t": type_code, "id": p.make_sensor_id(type_code, 1)})
    reg_ack = header + token + marker + cbor_len({"tok": 0x1A2B})
    data = header + token + uri_path + marker + cbor_len(r)
    ack = header + token
    return [reg, reg_ack, data, ack]


def useful_bits(type_code: int) -> int:
    return sum(p.field_bits(mn, mx, sc) for _, mn, mx, sc in p.SENSOR_FIELDS[p.SENSOR_TYPES[type_code]])


def main():
    protocols = {"JSON": json_messages, "Binary": binary_messages, "CoAP+CBOR": coap_messages}
    names = ["REGISTER", "REG_ACK", "DATA", "ACK"]

    print("Message sizes in bytes (L7 = application / L2 = Ethernet frame incl. padding)\n")
    print(f"{'Sensor':<12}{'Message':<10}" + "".join(f"{k + ' L7':>14}{k + ' L2':>14}" for k in protocols))
    for tc, t in enumerate(p.SENSOR_TYPES):
        sizes = {k: f(tc) for k, f in protocols.items()}
        for i, n in enumerate(names):
            row = "".join(f"{sizes[k][i]:>14}{frame_size(sizes[k][i]):>14}" for k in protocols)
            print(f"{t:<12}{n:<10}{row}")

    print(f"\nScenario: 4 sensors, 1 hour, DATA every 10 s ({HOUR_MESSAGES} DATA + {HOUR_MESSAGES} ACK per sensor)\n")
    print(f"{'Protocol':<12}{'L7 total':>12}{'Frames L2':>12}{'On wire':>12}{'Useful %':>10}{'vs JSON':>10}")
    totals = {}
    useful = sum(useful_bits(tc) for tc in range(4)) * HOUR_MESSAGES / 8
    for k, f in protocols.items():
        l7 = l2 = wire = 0
        for tc in range(4):
            reg, reg_ack, data, ack = f(tc)
            for size, count in ((reg, 1), (reg_ack, 1), (data, HOUR_MESSAGES), (ack, HOUR_MESSAGES)):
                l7 += size * count
                l2 += frame_size(size) * count
                wire += wire_size(size) * count
        totals[k] = (l7, l2, wire)
    for k, (l7, l2, wire) in totals.items():
        print(f"{k:<12}{l7:>12}{l2:>12}{wire:>12}{100 * useful / wire:>9.2f}%{100 * wire / totals['JSON'][2]:>9.1f}%")

    print(f"\nUseful data (only measured values, minimal bits): {useful:.0f} B per hour")
    print("Binary DATA: header 1 B + seq 1 B + token 2 B + CRC 2 B = 6 B management, the rest is payload")
    print("Note: binary frames are smaller than 64 B, so Ethernet adds padding - on L2 the saving is smaller than on L7")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(8, 4.5))
        labels = ["L7 (application)", "L2 (Ethernet frames)", "On wire"]
        width = 0.25
        for i, (k, vals) in enumerate(totals.items()):
            ax.bar([x + i * width for x in range(3)], [v / 1024 for v in vals], width, label=k)
        ax.set_xticks([x + width for x in range(3)], labels)
        ax.set_ylabel("KiB per hour (4 sensors)")
        ax.set_title("Transferred data: JSON vs binary vs CoAP+CBOR")
        ax.legend()
        fig.tight_layout()
        fig.savefig("measure.png", dpi=150)
        print("\nGraph saved to measure.png")
    except ImportError:
        print("\n(matplotlib is not installed, graph was not created)")


if __name__ == "__main__":
    main()
