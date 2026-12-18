import socket
import sys
import os
import random
import time
import threading

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
sys.path.append(os.path.join(os.path.dirname(__file__), "helpful"))

import protocol as p
from logger import Logger

IDLE_TIMEOUT = 15.0       # seconds without DATA -> SENSOR IDLE
KEEPALIVE_INTERVAL = 5.0  # seconds between KEEPALIVE messages
MAX_MISSED_KEEPALIVE = 3  # after 3 unanswered KEEPALIVE -> SENSOR DISCONNECTED


class Server:
    def __init__(self, ip: str, port: int, logger: Logger):
        self.ip = ip
        self.port = port
        self.logger = logger
        self.sock = None
        self.running = False

        # token -> session dict, token is the key, because DATA has only token (not sensor_id)
        self.sessions = {}
        # (type_code, num) -> token, so we can find duplicates of sensor ids fast
        self.by_sensor = {}
        # Lock, because sessions are changed from the receiving thread and from the watchdog thread
        self.lock = threading.Lock()

        # drop the next X ACKs for UAT 5
        self.drop_ack_count = 0
        self.drop_ack_sensor = None

        # UAT 3: (sensor_type, sensor_id) -> {"errors": n, "first_error_ts": time of first error in series or None}
        self.integrity_stats = {}

    def start(self) -> bool:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind((self.ip, self.port))
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to bind {self.ip}:{self.port} - {e}")
            print(f"Error: Could not bind to {self.ip}:{self.port} ({e})")
            self.sock.close()
            return False

        # On Windows, when the tester is closed, ICMP "port unreachable" comes back and the next recvfrom
        # throws WinError 10054 (it was in my logs from the first part). This turns that behaviour off
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)

        # Timeout so the listen loop can check self.running and finish
        self.sock.settimeout(0.5)
        self.running = True
        self.logger.log("SYSTEM", "INFO", "SERVER", f"Server listening on {self.ip}:{self.port}")

        threading.Thread(target=self.listen, daemon=True).start()
        threading.Thread(target=self.watchdog_loop, daemon=True).start()
        return True

    def stop(self):
        self.running = False
        self.logger.log("SYSTEM", "INFO", "SERVER", "Server stopped")
        time.sleep(0.6)
        self.sock.close()

    def send(self, data: bytes, addr: tuple, log_msg: dict, level="INFO"):
        # Every send goes through this method, so every sent message is logged the same way
        try:
            self.sock.sendto(data, addr)
            self.logger.log_message("SERVER", "Sent", log_msg, level)
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to send to {addr}: {e}")

    def listen(self):
        # Method is logic for thread, not the thread itself.
        while self.running:
            try:
                data, addr = self.sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError as e:
                if self.running:
                    self.logger.log("SYSTEM", "ERROR", "SERVER", f"Error while receiving data: {e}")
                continue
            try:
                self.handle_message(data, addr)
            except Exception as e:
                # Something unexpected in one message must not kill the whole server
                self.logger.log("SYSTEM", "ERROR", "SERVER", f"Error while handling message from {addr}: {e}")

    def handle_message(self, data: bytes, addr: tuple):
        try:
            msg = p.decode(data)
        except ValueError as e:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Malformed message from {addr[0]}:{addr[1]} ({len(data)} B): {e} raw={data.hex()}")
            return

        msg_type = msg["type"]
        if msg_type == "REGISTER":
            self.handle_register(msg, addr)
        elif msg_type == "DATA":
            self.handle_data(msg, addr, data)
        elif msg_type == "KEEPALIVE_ACK":
            self.handle_keepalive_ack(msg, addr)
        else:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Unexpected {msg_type} from {addr[0]}:{addr[1]}, ignored")

    def new_token(self) -> int:
        # 16-bit random token, 0 is not used, and it must not be used by another active session
        while True:
            token = random.randint(1, 0xFFFF)
            if token not in self.sessions:
                return token

    def handle_register(self, msg: dict, addr: tuple):
        source = f"TESTER:{msg['sensor_type']}:{msg['sensor_id']}"
        if not msg["crc_ok"]:
            # We don't know if the sensor id is correct, so we don't answer, tester will try again after 3s
            self.logger.log_message(source, "Received", p.readable(msg), "WARNING")
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Integrity check failed for REGISTER from {addr[0]}:{addr[1]}, ignored")
            return

        self.logger.log_message(source, "Received", p.readable(msg))
        key = (msg["type_code"], msg["num"])

        with self.lock:
            old_token = self.by_sensor.get(key)
            if old_token is not None:
                old = self.sessions[old_token]
                if old["addr"] != addr:
                    # Same type and id from another device -> duplicate, we can't have 2 sensors with same id (P10)
                    reject = p.encode_reject(p.REASON_DUPLICATE_ID, msg["seq"], p.pack_sensor(*key))
                    self.send(reject, addr, p.readable(p.decode(reject)), "WARNING")
                    self.logger.log("SYSTEM", "WARNING", "SERVER", f"Registration of {msg['sensor_id']} rejected, id is already used by {old['addr'][0]}:{old['addr'][1]}")
                    return
                if old["reg_seq"] == msg["seq"]:
                    # Same REGISTER again -> our REG_ACK was lost, so we send the same token again
                    token = old_token
                    self.logger.log("SYSTEM", "INFO", "SERVER", f"Duplicate REGISTER from {msg['sensor_id']}, sending the same token again")
                else:
                    # Sensor registers again (new session), the old token is not valid anymore
                    del self.sessions[old_token]
                    del self.by_sensor[key]
                    self.logger.log("SYSTEM", "INFO", "SERVER", f"Sensor {msg['sensor_type']}:{msg['sensor_id']} registered again, old token 0x{old_token:04x} invalidated")
                    old_token = None

            if old_token is None:
                token = self.new_token()
                now = time.monotonic()
                # Save the sensor session in server memory
                self.sessions[token] = {
                    "token": token,
                    "type_code": msg["type_code"],
                    "num": msg["num"],
                    "type": msg["sensor_type"],
                    "sensor_id": msg["sensor_id"],
                    "addr": addr,
                    "reg_seq": msg["seq"],
                    "last_seen": now,        # last DATA (or registration)
                    "next_keepalive": 0,
                    "missed": 0,             # KEEPALIVE messages without answer
                    "ka_seq": 0,
                    "is_idle": False,
                    "last_seq": None,        # seq of the last accepted DATA, to find duplicates
                    "last_readings": None,
                    "received_count": 0,
                }
                self.by_sensor[key] = token
                self.logger.log("SYSTEM", "INFO", "SERVER", f"Registered new sensor {msg['sensor_type']}:{msg['sensor_id']} with token 0x{token:04x}")

        reply = p.encode_reg_ack(msg["seq"], msg["type_code"], msg["num"], token)
        self.send(reply, addr, p.readable(p.decode(reply)))

    def handle_data(self, msg: dict, addr: tuple, raw: bytes):
        token = msg["token"]
        seq = msg["seq"]

        with self.lock:
            sensor = self.sessions.get(token)

        if not msg["crc_ok"]:
            # Integrity check failed, we can't trust anything in this message, so we only ask for it again
            if sensor is not None:  #
                key = (sensor["type"], sensor["sensor_id"])
                with self.lock:
                    state = self.integrity_stats.setdefault(key, {"errors": 0, "first_error_ts": None})
                    state["errors"] += 1
                    if state["first_error_ts"] is None:
                        state["first_error_ts"] = time.monotonic()
                    errors = state["errors"]
                self.logger.log("SYSTEM", "WARNING", "SERVER", f"Corrupted message from {key[0]}:{key[1]} (errors: {errors})")
            name = f"{sensor['type']}:{sensor['sensor_id']}" if sensor else f"unknown sensor at {addr[0]}:{addr[1]}"
            self.logger.log("MESSAGE", "WARNING", "SERVER", f"Received corrupted DATA raw={raw.hex()}")
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Integrity check failed for {name}, retransmission requested")
            retr = p.encode_short(p.RETRANSMIT_REQ, seq, token)
            self.send(retr, addr, p.readable(p.decode(retr)), "WARNING")
            return

        # Validation of the session token
        if sensor is None:
            self.logger.log_message(f"TESTER:{msg['sensor_type']}:?", "Received", p.readable(msg), "WARNING")
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Rejected DATA from {addr[0]}:{addr[1]}, token 0x{token:04x} is invalid or unknown")
            reject = p.encode_reject(p.REASON_INVALID_TOKEN, seq, token)
            self.send(reject, addr, p.readable(p.decode(reject)), "WARNING")
            return

        source = f"TESTER:{sensor['type']}:{sensor['sensor_id']}"
        if msg["type_code"] != sensor["type_code"]:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Rejected DATA for {sensor['sensor_id']}, sensor type in message is {msg['sensor_type']}")
            reject = p.encode_reject(p.REASON_TYPE_MISMATCH, seq, token)
            self.send(reject, addr, p.readable(p.decode(reject)), "WARNING")
            return

        # UAT 3: first valid DATA (new or retransmission) after corrupted ones -> log recovery time once
        key = (sensor["type"], sensor["sensor_id"])
        elapsed_ms = None
        with self.lock:
            state = self.integrity_stats.get(key)
            if state is not None and state["first_error_ts"] is not None:
                elapsed_ms = int((time.monotonic() - state["first_error_ts"]) * 1000)
                state["first_error_ts"] = None
        if elapsed_ms is not None:
            self.logger.log("SYSTEM", "INFO", "SERVER", f"Recovered {key[0]}:{key[1]} after {elapsed_ms} ms")

        with self.lock:
            # Our data is valid, so updating sensor activity
            sensor["last_seen"] = time.monotonic()
            sensor["missed"] = 0
            if sensor["is_idle"]:
                sensor["is_idle"] = False
                self.logger.log("SYSTEM", "INFO", "SERVER", f"SENSOR ACTIVE: {sensor['type']}:{sensor['sensor_id']}")
            sensor["addr"] = addr

            duplicate = sensor["last_seq"] == seq
            if not duplicate:
                sensor["last_seq"] = seq
                sensor["last_readings"] = {k: v for k, v in msg.items() if k in [f[0] for f in p.SENSOR_FIELDS[sensor["type"]]]}
                sensor["received_count"] += 1

        if duplicate:
            # Same seq again -> our ACK was lost (or not sent in UAT 5), we don't save it as a new measurement
            self.logger.log_message(source, "Received duplicate", p.readable(msg, sensor_id=sensor["sensor_id"]), "NOTICE")
        else:
            # Log received data with all the values
            self.logger.log_message(source, "Received", p.readable(msg, sensor_id=sensor["sensor_id"]))

        # Check if we should drop this ACK for testing(UAT5)
        with self.lock:
            drop = self.drop_ack_count > 0 and (self.drop_ack_sensor is None or self.drop_ack_sensor == sensor["sensor_id"])
            if drop:
                self.drop_ack_count -= 1
                remaining = self.drop_ack_count
        if drop:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Simulated drop: ACK suppressed for {sensor['sensor_id']} seq {seq} ({remaining} drops remaining)")
            return

        ack = p.encode_short(p.ACK, seq, token)
        self.send(ack, addr, p.readable(p.decode(ack)))

    def handle_keepalive_ack(self, msg: dict, addr: tuple):
        # If we get a reply from the tester, it means, that it's alive, so we are dropping missed counter
        # IMPORTANT: last_seen is not changed, KEEPALIVE_ACK is not DATA, so the sensor stays IDLE
        with self.lock:
            sensor = self.sessions.get(msg["token"])
            if sensor:
                sensor["missed"] = 0
        if sensor:
            self.logger.log_message(f"TESTER:{sensor['type']}:{sensor['sensor_id']}", "Received", p.readable(msg))
        else:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"KEEPALIVE_ACK with unknown token 0x{msg['token']:04x} from {addr[0]}:{addr[1]}, ignored")

    def watchdog_loop(self):
        # Background thread runs every 100 ms (every 1 s was not precise enough for "exactly 30 s"),
        # At 15s without data: logs SENSOR IDLE, sends KEEPALIVE immediately and then every 5s
        # When it's time for the next KEEPALIVE and the last 3 were without answer -> SENSOR DISCONNECTED
        # 15 + 5 + 5 + 5 = 30 s from the last DATA
        # Method is logic for thread, not the thread itself.
        while self.running:
            time.sleep(0.1)
            now = time.monotonic()
            to_send = []

            with self.lock:
                for token, info in list(self.sessions.items()):
                    if now - info["last_seen"] < IDLE_TIMEOUT:
                        continue

                    if not info["is_idle"]:
                        info["is_idle"] = True
                        info["next_keepalive"] = now
                        self.logger.log("SYSTEM", "INFO", "SERVER", f"SENSOR IDLE: {info['type']}:{info['sensor_id']}")

                    if now >= info["next_keepalive"]:
                        if info["missed"] >= MAX_MISSED_KEEPALIVE:
                            self.logger.log("SYSTEM", "WARNING", "SERVER", f"SENSOR DISCONNECTED: {info['type']}:{info['sensor_id']} (token 0x{token:04x} invalidated)")
                            del self.sessions[token]
                            del self.by_sensor[(info["type_code"], info["num"])]
                            print(f"\n[SERVER] Sensor {info['sensor_id']} DISCONNECTED, token revoked")
                            continue

                        info["missed"] += 1
                        info["next_keepalive"] += KEEPALIVE_INTERVAL
                        info["ka_seq"] = (info["ka_seq"] + 1) & 0xFF
                        to_send.append((p.encode_short(p.KEEPALIVE, info["ka_seq"], token), info["addr"], info["sensor_id"]))

            # Sending outside of the lock, so the receiving thread is not waiting for us
            for data, addr, sensor_id in to_send:
                self.send(data, addr, p.readable(p.decode(data), sensor_id=sensor_id))

    # ---------- methods for the menu ----------

    def show_sessions(self):
        with self.lock:
            sessions = list(self.sessions.values())
        if not sessions:
            print("No active sessions")
            return
        now = time.monotonic()
        print(f"\n{'SENSOR':<20}{'TOKEN':<9}{'ADDRESS':<23}{'STATE':<8}{'RECV':<6}LAST DATA")
        for s in sessions:
            state = "IDLE" if s["is_idle"] else "ACTIVE"
            addr = f"{s['addr'][0]}:{s['addr'][1]}"
            print(f"{s['type'] + ':' + s['sensor_id']:<20}0x{s['token']:04x}   {addr:<23}{state:<8}{s['received_count']:<6}{now - s['last_seen']:.1f}s ago")
            if s["last_readings"]:
                print(f"    {s['last_readings']}")

    def set_ack_drop(self, sensor_id, count: int):
        with self.lock:
            self.drop_ack_sensor = sensor_id
            self.drop_ack_count = count
        target = sensor_id if sensor_id else "all sensors"
        self.logger.log("SYSTEM", "INFO", "SERVER", f"Next {count} ACKs for {target} will be suppressed (UAT 5)")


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


def ask_port(prompt: str, default: int) -> int:
    while True:
        port_str = input(f"{prompt} [{default}]: ").strip()
        if not port_str:
            return default
        try:
            port = int(port_str)
            if 1 <= port <= 65535:
                return port
            print("Entered port is out of range")
        except ValueError:
            print("Port must be a whole number, try again")


def main():
    console = input("Print logs also to console? (y/N): ").strip().lower() == "y"
    logger = Logger("server.log", console)

    # Repeat until we can bind (P13: port can be used by another program)
    while True:
        ip = ask_ip("Enter server IP (0.0.0.0 = all interfaces)", "0.0.0.0")
        port = ask_port("Enter server port (1-65535)", 9000)
        server = Server(ip, port, logger)
        if server.start():
            break
        print("Try another IP or port")

    print(f"Server is running on {ip}:{port}, logs are in server.log")

    try:
        while True:
            print("\n ---- FIITMeteo Server Menu ----")
            print("1. Show active sessions and last data")
            print("2. Do not ACK next X DATA messages (UAT 5)")
            print("3. Toggle console logging")
            print("4. Stop server and exit")
            choice = input("Select an option (1-4): ").strip()

            if choice == "1":
                server.show_sessions()

            elif choice == "2":
                s_id = input("Enter sensor ID (e.g. T-01) or 'all': ").strip().upper()
                if s_id and s_id != "ALL":
                    try:
                        p.parse_sensor_id(s_id)
                    except ValueError as e:
                        print(e)
                        continue
                else:
                    s_id = None
                count_str = input("How many ACKs to drop (also for retransmissions): ").strip()
                if not count_str.isdigit() or int(count_str) < 1:
                    print("Count must be a positive whole number")
                    continue
                server.set_ack_drop(s_id, int(count_str))
                print(f"Next {count_str} ACKs for {s_id or 'all sensors'} will not be sent")

            elif choice == "3":
                state = logger.toggle_console()
                print(f"Console logging is now {'ON' if state else 'OFF'}")

            elif choice == "4":
                print("Shutting down server...")
                break
    except (KeyboardInterrupt, EOFError):
        print("\nShutting down server...")
    finally:
        server.stop()


if __name__ == "__main__":
    main()
