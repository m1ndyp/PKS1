import socket
import sys
import os
import random
import threading
import queue
import time

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
sys.path.append(os.path.join(os.path.dirname(__file__), "helpful"))

import protocol as p
from logger import Logger

SEND_INTERVAL = 10.0    # automatic DATA every 10 s (P4)
ACK_TIMEOUT = 3.0       # wait for ACK 3 s (P11)
MAX_ATTEMPTS = 3        # 1 original + 2 retries (P11)
SESSION_TIMEOUT = 30.0  # sensor ends the session, if server is silent for 30 s (P9)


class Sensor:
    def __init__(self, type_code: int, num: int):
        self.type_code = type_code
        self.num = num
        self.sensor_type = p.SENSOR_TYPES[type_code]
        self.sensor_id = p.make_sensor_id(type_code, num)
        self.source = f"TESTER:{self.sensor_type}:{self.sensor_id}"
        self.token = None
        self.seq = 0
        self.is_sending = True
        self.corrupt_next = False

        # Receiving thread puts here the replies for this sensor (ACK, REG_ACK, RETRANSMIT_REQ, REJECT)
        # In the first part I called recvfrom from more places on one socket, so one thread could "steal"
        # the ACK of another one. Now only one thread reads the socket and gives the messages to the sensors
        self.replies = queue.Queue()
        # Only one message of this sensor can wait for the ACK at a time (stop and wait)
        self.send_lock = threading.Lock()

        self.next_send = 0.0
        self.last_contact = 0.0  # last message from the server for this sensor (for the 30 s timer)

    def next_seq(self) -> int:
        # seq has 8 bits in the protocol, so after 255 goes 0 (for stop and wait it's more than enough)
        self.seq = (self.seq + 1) & 0xFF
        return self.seq

    def generate_data(self) -> dict:
        # the function is for the generation data in the sensors. All the data is randomed due to the task
        if self.sensor_type == "ThermoNode":
            return {
                "temperature": round(random.uniform(-50.0, 60.0), 1),
                "humidity": round(random.uniform(0.0, 100.0), 1),
                "dew_point": round(random.uniform(-50.0, 60.0), 1),
                "pressure": round(random.uniform(800.00, 1100.00), 2)
            }
        elif self.sensor_type == "WindSense":
            return {
                "wind_speed": round(random.uniform(0.0, 50.0), 1),
                "wind_gust": round(random.uniform(0.0, 70.0), 1),
                "wind_direction": random.randint(0, 359),
                "turbulence": round(random.uniform(0.0, 1.0), 1)
            }
        elif self.sensor_type == "RainDetect":
            return {
                "rainfall": round(random.uniform(0.0, 500.0), 1),
                "soil_moisture": round(random.uniform(0.0, 100.0), 1),
                "flood_risk": random.randint(0, 3),
                "rain_duration": random.randint(0, 60)
            }
        elif self.sensor_type == "AirQuality":
            return {
                "co2": random.randint(300, 5000),
                "ozone": round(random.uniform(0.0, 500.0), 1),
                "air_quality_index": random.randint(0, 500)
            }
        return {}


class Tester:
    def __init__(self, server_ip: str, server_port: int, logger: Logger):
        self.server_addr = (server_ip, server_port)
        self.logger = logger
        self.sock = None
        self.running = False

        # Dict of sensors, where sensor id -> sensor OBJECT, by default one of each type
        self.sensors = {}
        for type_code in range(4):
            self.add_sensor(type_code, 1)

    def start(self, local_port: int) -> bool:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # 0 = OS chooses a free port
            self.sock.bind(("0.0.0.0", local_port))
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "TESTER", f"Failed to bind local port {local_port} - {e}")
            print(f"Error: Could not bind local port {local_port} ({e})")
            self.sock.close()
            return False

        # Same Windows problem as on the server (WinError 10054 when the server is not running)
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)

        self.sock.settimeout(0.5)
        self.running = True
        local = self.sock.getsockname()
        self.logger.log("SYSTEM", "INFO", "TESTER", f"Tester started on {local[0]}:{local[1]}, server is {self.server_addr[0]}:{self.server_addr[1]}")

        threading.Thread(target=self.receive_loop, daemon=True).start()
        threading.Thread(target=self.periodic_loop, daemon=True).start()
        return True

    def stop(self):
        self.running = False
        self.logger.log("SYSTEM", "INFO", "TESTER", "Tester stopped")
        time.sleep(0.6)
        self.sock.close()

    def add_sensor(self, type_code: int, num: int):
        sensor = Sensor(type_code, num)
        if sensor.sensor_id in self.sensors:
            return None
        self.sensors[sensor.sensor_id] = sensor
        return sensor

    def find_by_token(self, token: int):
        for sensor in list(self.sensors.values()):
            if sensor.token == token:
                return sensor
        return None

    def send(self, sensor: Sensor, data: bytes, text="Sent", level="INFO", log_msg=None):
        try:
            self.sock.sendto(data, self.server_addr)
        except OSError as e:
            # e.g. network cable is unplugged / no route, program must not fall (P14)
            self.logger.log("SYSTEM", "ERROR", sensor.source, f"Failed to send: {e}")
            return
        if log_msg is None:
            log_msg = p.readable(p.decode(data))
        self.logger.log_message(sensor.source, text, log_msg, level)

    # ---------- receiving ----------

    def receive_loop(self):
        # The only place where we read from the socket
        # Method is logic for thread, not the thread itself
        while self.running:
            try:
                data, addr = self.sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError as e:
                if self.running:
                    self.logger.log("SYSTEM", "ERROR", "TESTER", f"Error while receiving data: {e}")
                    time.sleep(0.5)
                continue

            if addr != self.server_addr:
                self.logger.log("SYSTEM", "WARNING", "TESTER", f"Message from unknown address {addr[0]}:{addr[1]} ignored")
                continue
            try:
                msg = p.decode(data)
            except ValueError as e:
                self.logger.log("SYSTEM", "WARNING", "TESTER", f"Malformed message from server: {e} raw={data.hex()}")
                continue

            # Find to which sensor the message belongs
            if msg["type"] == "REG_ACK" or (msg["type"] == "REJECT" and "sensor_id" in msg):
                sensor = self.sensors.get(msg["sensor_id"])
            else:
                sensor = self.find_by_token(msg["token"])

            if sensor is None:
                # e.g. KEEPALIVE for a session that we already ended locally -> no answer (UAT 4)
                self.logger.log_message("TESTER", "Received (no active session, ignored)", p.readable(msg), "NOTICE")
                continue

            sensor.last_contact = time.monotonic()
            level = "WARNING" if msg["type"] in ("RETRANSMIT_REQ", "REJECT") else "INFO"
            self.logger.log_message(sensor.source, "Received", p.readable(msg), level)

            if msg["type"] == "KEEPALIVE":
                # Sensor answers KEEPALIVE also when the sending of data is paused
                reply = p.encode_short(p.KEEPALIVE_ACK, msg["seq"], sensor.token)
                self.send(sensor, reply)
            else:
                sensor.replies.put(msg)

    def wait_reply(self, sensor: Sensor, match, timeout=ACK_TIMEOUT):
        # Waits max timeout seconds for the reply which match() accepts
        # Late replies for older messages are thrown away, they don't stop the timer
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                msg = sensor.replies.get(timeout=remaining)
            except queue.Empty:
                return None
            if match(msg):
                return msg

    @staticmethod
    def clear_replies(sensor: Sensor):
        while not sensor.replies.empty():
            sensor.replies.get_nowait()

    # ---------- registration ----------

    def register(self, sensor: Sensor) -> bool:
        with sensor.send_lock:
            if sensor.token is not None:
                self.logger.log("SYSTEM", "INFO", sensor.source, f"Registering again, old token 0x{sensor.token:04x} will be replaced")
                sensor.token = None

            seq = sensor.next_seq()
            packet = p.encode_register(seq, sensor.type_code, sensor.num)
            self.clear_replies(sensor)

            for attempt in range(1, MAX_ATTEMPTS + 1):
                text = "Sent" if attempt == 1 else f"Retransmitted (attempt {attempt}/{MAX_ATTEMPTS})"
                self.send(sensor, packet, text, "INFO" if attempt == 1 else "WARNING")

                reply = self.wait_reply(sensor, lambda m: m["type"] in ("REG_ACK", "REJECT") and m["ack_for"] == seq)
                if reply is None:
                    self.logger.log("SYSTEM", "WARNING", sensor.source, f"No REG_ACK within {ACK_TIMEOUT:.0f} s (attempt {attempt}/{MAX_ATTEMPTS})")
                    continue
                if reply["type"] == "REJECT":
                    self.logger.log("SYSTEM", "ERROR", sensor.source, f"Registration rejected: {reply['reason']}")
                    print(f"[{sensor.sensor_id}] Registration rejected by server ({reply['reason']})")
                    return False

                now = time.monotonic()
                sensor.token = reply["token"]
                sensor.last_contact = now
                # P4: after registration the sending is automatically ON, first DATA after 10 s
                sensor.is_sending = True
                sensor.next_send = now + SEND_INTERVAL
                self.logger.log("SYSTEM", "INFO", sensor.source, f"Successfully registered, token: 0x{sensor.token:04x}")
                print(f"[{sensor.sensor_id}] Registered with token 0x{sensor.token:04x}")
                return True

            self.logger.log("SYSTEM", "ERROR", sensor.source, f"Registration failed, no answer from server after {MAX_ATTEMPTS} attempts")
            print(f"[{sensor.sensor_id}] Registration failed, server is not answering")
            return False

    def register_all(self):
        # Registers all the sensors (UAT1)
        for sensor in list(self.sensors.values()):
            self.register(sensor)

    def end_session(self, sensor: Sensor, reason: str):
        # Sensor forgets its token -> it stops sending DATA and stops answering KEEPALIVE (UAT 4)
        if sensor.token is None:
            return
        self.logger.log("SYSTEM", "WARNING", sensor.source, f"Session ended ({reason}), token 0x{sensor.token:04x} dropped")
        print(f"\n[{sensor.sensor_id}] Session ended: {reason}")
        sensor.token = None

    # ---------- data ----------

    def send_data_packet(self, sensor: Sensor, custom_readings=None) -> bool:
        with sensor.send_lock:
            if sensor.token is None:
                return False

            # If we wrote custom data for this packet we take it, in other way we just generate this data
            readings = custom_readings if custom_readings else sensor.generate_data()
            custom = custom_readings is not None
            seq = sensor.next_seq()
            token = sensor.token
            self.clear_replies(sensor)

            clean = p.encode_data(seq, token, sensor.type_code, readings, custom=custom)
            packet = clean

            # If we request the corruption, we flip one random bit in the measured values AFTER the CRC was computed.
            # So the message really is damaged (not only the crc changed), CRC-16 always detects 1 flipped bit
            if sensor.corrupt_next:
                sensor.corrupt_next = False
                broken = bytearray(clean)
                bit = random.randrange(4 * 8, (len(broken) - 2) * 8)
                broken[bit // 8] ^= 0x80 >> (bit % 8)
                packet = bytes(broken)
                self.logger.log("SYSTEM", "WARNING", sensor.source, f"Error injected into DATA seq {seq} (bit {bit} flipped)")

            #Stop and wait loop, 1 original + 2 retries
            for attempt in range(1, MAX_ATTEMPTS + 1):
                if sensor.token != token:
                    # Session was ended while we were waiting
                    return False

                if attempt == 1:
                    log_msg = p.readable(p.decode(clean), sensor_id=sensor.sensor_id)
                    if packet is not clean:
                        log_msg["corrupted"] = packet.hex()
                    self.send(sensor, packet, "Sent", log_msg=log_msg)
                else:
                    # Retransmission is always without the error and has RETX flag
                    packet = p.encode_data(seq, token, sensor.type_code, readings, custom=custom, retx=True)
                    self.send(sensor, packet, f"Retransmitted (attempt {attempt}/{MAX_ATTEMPTS})", "WARNING",
                              p.readable(p.decode(packet), sensor_id=sensor.sensor_id))

                # Wait for acknowledgment or RETRANSMIT_REQ or REJECT
                reply = self.wait_reply(sensor, lambda m: m["ack_for"] == seq and m["type"] in ("ACK", "RETRANSMIT_REQ", "REJECT"))
                if reply is None:
                    self.logger.log("SYSTEM", "WARNING", sensor.source, f"No ACK received within {ACK_TIMEOUT:.0f} s for seq {seq} (attempt {attempt}/{MAX_ATTEMPTS})")
                    continue

                if reply["type"] == "ACK":
                    if custom:
                        print(f"[{sensor.sensor_id}] Custom data ACK confirmed for seq {seq}")
                    #Success, so we don't need to continue working with this packet
                    return True
                if reply["type"] == "RETRANSMIT_REQ":
                    self.logger.log("SYSTEM", "WARNING", sensor.source, f"Server requested retransmission of seq {seq} (integrity check failed)")
                    # DON'T return something, because we have to continue working with this packet
                    continue
                if reply["type"] == "REJECT":
                    # Token is not valid on the server (e.g. server already ended the session)
                    self.end_session(sensor, f"server rejected DATA: {reply['reason']}, register again")
                    return False

            #If loop finishes without returning, all of 3 attempts failed
            self.logger.log("SYSTEM", "WARNING", sensor.source, f"Packet seq {seq} discarded after {MAX_ATTEMPTS} attempts without ACK")
            print(f"\n[{sensor.sensor_id}] Packet seq {seq} DISCARDED (no ACK for {MAX_ATTEMPTS} attempts)")
            return False

    def periodic_loop(self):
        # Every 100 ms checks all the sensors:
        #   - if the server is silent for 30 s -> ends the session (P9)
        #   - if it's time for the next DATA -> starts a thread which sends it
        # Every sensor sends in its own thread, so waiting for the ACK of one sensor (up to 9 s)
        # doesn't stop other sensors (UAT 2: "automatic sending of other sensors continues")
        # Method is logic for thread, not the thread itself
        while self.running:
            time.sleep(0.1)
            now = time.monotonic()
            for sensor in list(self.sensors.values()):
                if sensor.token is None:
                    continue
                if now - sensor.last_contact > SESSION_TIMEOUT:
                    self.end_session(sensor, f"no message from server for {SESSION_TIMEOUT:.0f} s")
                    continue
                if sensor.is_sending and now >= sensor.next_send:
                    sensor.next_send += SEND_INTERVAL
                    if sensor.next_send < now:
                        sensor.next_send = now + SEND_INTERVAL
                    threading.Thread(target=self.send_data_packet, args=(sensor,), daemon=True).start()

    # ---------- methods for the menu ----------

    def toggle_sensor_sending(self, sensor: Sensor, state=None):
        # Method for pause and resume data sending (UAT4)
        # We are not hardcoding there, so it can be change in both ways, either turning on sending the data or turning off
        sensor.is_sending = (not sensor.is_sending) if state is None else state
        if sensor.is_sending:
            # After turning on we send the data right away and then again every 10 s
            sensor.next_send = time.monotonic()
        status = "ENABLED" if sensor.is_sending else "PAUSED"
        self.logger.log("SYSTEM", "INFO", sensor.source, f"Data sending {status}")
        print(f"[{sensor.sensor_id}] Data sending is now {status}")

    def toggle_all_sending(self):
        #QA method
        # Check current state of first sensor to decide whether we are turning all ON or OFF
        first_sensor = next(iter(self.sensors.values()))
        new_state = not first_sensor.is_sending
        for sensor in self.sensors.values():
            self.toggle_sensor_sending(sensor, new_state)

    def inject_error(self, sensor: Sensor):
        "Tells a sensor to corrupt next packet (UAT3)"
        sensor.corrupt_next = True
        self.logger.log("SYSTEM", "INFO", sensor.source, "Next DATA message will be corrupted")
        print(f"[{sensor.sensor_id}] Will corrupt the next DATA message")

    def show_sensors(self):
        now = time.monotonic()
        print(f"\n{'SENSOR':<20}{'TOKEN':<9}{'SENDING':<10}{'SEQ':<5}SERVER SILENT")
        for s in self.sensors.values():
            token = f"0x{s.token:04x}" if s.token is not None else "-"
            sending = ("ON" if s.is_sending else "PAUSED") if s.token is not None else "-"
            silent = f"{now - s.last_contact:.1f}s" if s.token is not None else "-"
            print(f"{s.sensor_type + ':' + s.sensor_id:<20}{token:<9}{sending:<10}{s.seq:<5}{silent}")


def ask_ip(prompt: str, default: str) -> str:
    while True:
        ip = input(f"{prompt} [{default}]: ").strip() or default
        try:
            # inet_aton accepts also "1" or "1.2", so I check also that there are 4 parts
            socket.inet_aton(ip)
            if len(ip.split(".")) == 4:
                return ip
        except OSError:
            pass
        print("Invalid IP address format, try again")


def ask_port(prompt: str, default: int, min_port=1) -> int:
    while True:
        port_str = input(f"{prompt} [{default}]: ").strip()
        if not port_str:
            return default
        try:
            port = int(port_str)
            if min_port <= port <= 65535:
                return port
            print("Port is out of range")
        except ValueError:
            print("Port must be a whole number")


def get_valid_input(prompt: str, min_val: float, max_val: float, scale: int):
    #Method for validating input, check if it's float or int, number of decimal places and compare with max and min values
    # Decimal places are checked, because protocol can carry only 1 (or 2 for pressure) decimal places,
    # and server must log exactly the values the user entered (UAT 2)
    is_int = scale == 1
    decimals = len(str(scale)) - 1
    while True:
        val_str = input(prompt).strip().replace(",", ".")
        try:
            if is_int:
                val = int(val_str)
            else:
                val = float(val_str)
                if "." in val_str and len(val_str.split(".")[1]) > decimals:
                    print(f"Max {decimals} decimal place(s) allowed")
                    continue
                val = round(val, decimals)

            if min_val <= val <= max_val:
                return val
            else:
                print(f"Value must be between {min_val} and {max_val}")
        except ValueError:
            expected_type = "a whole number" if is_int else "a number"
            print(f"Invalid input: must be {expected_type}. Try again.")


def choose_sensor(tester: Tester, prompt="Enter sensor ID"):
    ids = ", ".join(tester.sensors)
    s_id = input(f"{prompt} ({ids}): ").strip()
    try:
        sensor = tester.sensors.get(p.make_sensor_id(*p.parse_sensor_id(s_id)))
    except ValueError as e:
        print(e)
        return None
    if not sensor:
        print("Sensor not found")
    return sensor


HINTS = {"flood_risk": " (0-none, 1-low, 2-medium, 3-high)", "rain_duration": " in min", "co2": " in ppm"}


def main():
    console = input("Print logs also to console? (y/N): ").strip().lower() == "y"
    logger = Logger("tester.log", console)

    server_ip = ask_ip("Enter server IP to connect to", "127.0.0.1")
    server_port = ask_port("Enter server port", 9000)
    tester = Tester(server_ip, server_port, logger)

    while not tester.start(ask_port("Enter local port of the tester (0 = any free)", 0, min_port=0)):
        print("Try another port")

    try:
        while True:
            print("\n ---- FIITMeteo Tester Menu ----")
            print("1. Register all sensors (UAT 1)")
            print("2. Register one sensor")
            print("3. Add new sensor")
            print("4. Send custom data for a sensor (UAT 2)")
            print("5. Inject error into next DATA message (UAT 3)")
            print("6. Toggle automatic sending on/off (UAT 4)")
            print("7. End local session of a sensor (UAT 4)")
            print("8. Show sensors")
            print("9. Toggle console logging")
            print("0. Exit")
            choice = input("Select an option (0-9): ").strip()

            if choice == "1":
                tester.register_all()

            elif choice == "2":
                sensor = choose_sensor(tester)
                if sensor:
                    tester.register(sensor)

            elif choice == "3":
                for i, name in enumerate(p.SENSOR_TYPES, start=1):
                    print(f"  {i}. {name}")
                t = input("Select type (1-4): ").strip()
                if t not in ("1", "2", "3", "4"):
                    print("Invalid type")
                    continue
                num_str = input(f"Enter sensor number (0-{p.MAX_SENSOR_NUM}): ").strip()
                if not num_str.isdigit() or int(num_str) > p.MAX_SENSOR_NUM:
                    print("Invalid number")
                    continue
                sensor = tester.add_sensor(int(t) - 1, int(num_str))
                if sensor:
                    print(f"Sensor {sensor.sensor_id} added, register it with option 2")
                else:
                    print("Sensor with this ID already exists")

            elif choice == "4":
                sensor = choose_sensor(tester)
                # Validation if this sensor is registered and exists
                if not sensor:
                    continue
                if sensor.token is None:
                    print("Sensor is not registered yet")
                    continue
                custom = {}
                for name, f_min, f_max, scale in p.SENSOR_FIELDS[sensor.sensor_type]:
                    custom[name] = get_valid_input(f"Enter {name}{HINTS.get(name, '')} ({f_min}-{f_max}): ", f_min, f_max, scale)
                tester.send_data_packet(sensor, custom_readings=custom)

            elif choice == "5":
                sensor = choose_sensor(tester, "Enter sensor ID to corrupt")
                if sensor:
                    tester.inject_error(sensor)

            elif choice == "6":
                s_id = input(f"Enter sensor ID to toggle ({', '.join(tester.sensors)}) or 'all': ").strip()
                if not s_id or s_id.lower() == "all":
                    tester.toggle_all_sending()
                else:
                    try:
                        sensor = tester.sensors.get(p.make_sensor_id(*p.parse_sensor_id(s_id)))
                    except ValueError as e:
                        print(e)
                        continue
                    if sensor:
                        tester.toggle_sensor_sending(sensor)
                    else:
                        print("Sensor not found")

            elif choice == "7":
                sensor = choose_sensor(tester, "Enter sensor ID to disconnect")
                if sensor:
                    if sensor.token is None:
                        print("Sensor has no active session")
                    else:
                        tester.end_session(sensor, "ended by user")

            elif choice == "8":
                tester.show_sensors()

            elif choice == "9":
                state = logger.toggle_console()
                print(f"Console logging is now {'ON' if state else 'OFF'}")

            elif choice == "0":
                print("Exiting tester...")
                break
    except (KeyboardInterrupt, EOFError):
        print("\nExiting tester...")
    finally:
        tester.stop()


if __name__ == "__main__":
    main()
