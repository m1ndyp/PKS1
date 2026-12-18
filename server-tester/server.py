import socket
import random
import sys
import os
import time
import threading

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
sys.path.append(os.path.join(os.path.dirname(__file__), "helpful"))

import protocol as p
from logger import Logger

IDLE_TIMEOUT = 15.0
KEEPALIVE_INTERVAL = 5.0
MAX_MISSED_KEEPALIVE = 3

class Server:
    def __init__(self, ip:str, port: int, logger: Logger):
        self.ip = ip
        self.port = port
        self.logger = logger
        self.running = False

        # For optimizing we only send 16bit token, because 
        # sensorID costs bits
        self.sessions = {}
        # first letter will be representing sensor type, second
        # sensor unique id 
        self.by_sensor = {}
        self.lock = threading.Lock()
        self.sock = None

        # drop the next X ACKs for UAT 5
        self.drop_ack_count = 0
        self.drop_ack_sensor = None
        self.integrity_stats = {}

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind((self.ip, self.port))
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to bind {self.ip}:{self.port} - {e}")
            print(f"Error: Could not bind to {self.ip}:{self.port} ({e})")
            self.sock.close()
            return False

        if hasattr(socket, "SIO_UDP_CONNRESET"):
            self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)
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
        if self.sock:
            self.sock.close()

    def send(self, data: bytes, addr: tuple, log_msg: dict, level="INFO"):
        # Centralized sender so every outgoing packet is logged uniformly
        try:
            self.sock.sendto(data, addr)
            self.logger.log_message("SERVER", "Sent", log_msg, level)
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to send to {addr}: {e}")

    def new_token(self) -> int:
        # Generate 16-bit random token (1..0xFFFF) that is not currently in use
        while True:
            token = random.randint(1, 0xFFFF)
            if token not in self.sessions:
                return token

    def listen(self):
        while self.running:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout as e:
                continue
            except OSError as e:
                # Socket was closed during shutdown
                if self.running:
                    self.logger.log("SYSTEM", "ERROR", "SERVER", f"Error receiving data: {e}")
                continue

            try:
                self.handle_message(data, addr)
            except Exception as e:
                # An error in one message must never crash the server thread
                self.logger.log("SYSTEM", "ERROR", "SERVER", f"Error handling message from {addr}: {e}")

    def handle_message(self, data: bytes, addr: tuple):
        try:
            msg = p.decode(data) #Decode raw bytes to the JSON and then to the Python dict
        except ValueError as e:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Malformed message from {addr[0]}:{addr[1]} ({len(data)} B): {e} raw={data.hex()}")
            return
        # In the previous version this method was responding 
        # for everything, now I make refactoring to make it 
        # more readable and easier to change
        msg_type = msg["type"]
        if msg_type == "REGISTER":
            self.handle_register(msg, addr)
        elif msg_type == "DATA":
            self.handle_data(msg, addr, data)
        elif msg_type == "KEEPALIVE_ACK":
            self.handle_keepalive_ack(msg, addr)
        else:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Unexpected {msg_type} from {addr[0]}:{addr[1]}, ignored")

    def handle_register(self, msg: dict, addr: tuple):
        source = f"TESTER:{msg['sensor_type']}:{msg['sensor_id']}"
        # Integrity check, if CRC failed, ignore so tester retransmits after timeout
        if not msg["crc_ok"]:
            self.logger.log_message(source, "Received", p.readable(msg), "WARNING")
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Integrity check failed for REGISTER from {addr[0]}:{addr[1]}, ignored")
            return
        
        self.logger.log_message(source, "Received", p.readable(msg))
        key = (msg["type_code"], msg["num"])

        with self.lock:
            old_token = self.by_sensor.get(key)
            if old_token is not None:
                old = self.sessions[old_token]
                # Duplicate ID from another address -> reject (Requirement P10)
                if old["addr"] != addr:
                    reject = p.encode_reject(p.REASON_DUPLICATE_ID, msg["seq"], p.pack_sensor(*key))
                    self.send(reject, addr, p.readable(p.decode(reject)), "WARNING")
                    self.logger.log("SYSTEM", "WARNING", "SERVER", f"Registration of {msg['sensor_id']} rejected, ID already in use by {old['addr'][0]}:{old['addr'][1]}")
                    return
                # Duplicate REGISTER from same client -> retransmit existing token
                if old["reg_seq"] == msg["seq"]:
                    token = old_token
                    self.logger.log("SYSTEM", "INFO", "SERVER", f"Duplicate REGISTER from {msg['sensor_id']}, re-sending token")
                else:
                    # Sensor re-registering under new session -> invalidate old session
                    del self.sessions[old_token]
                    del self.by_sensor[key]
                    self.logger.log("SYSTEM", "INFO", "SERVER", f"Sensor {msg['sensor_type']}:{msg['sensor_id']} re-registered, old token 0x{old_token:04x} invalidated")
                    old_token = None
            # Create new session if this is a fresh registration
            if old_token is None:
                token = self.new_token()
                now = time.monotonic()
                self.sessions[token] = {
                    "token": token,
                    "type_code": msg["type_code"],
                    "num": msg["num"],
                    "type": msg["sensor_type"],
                    "sensor_id": msg["sensor_id"],
                    "addr": addr,
                    "reg_seq": msg["seq"],
                    "last_seen": now,
                    "next_keepalive": 0,
                    "missed": 0,
                    "ka_seq": 0,
                    "is_idle": False,
                    "last_seq": None,
                    "last_readings": None,
                    "received_count": 0,
                }
                self.by_sensor[key] = token
                self.logger.log("SYSTEM", "INFO", "SERVER", f"Registered new sensor {msg['sensor_type']}:{msg['sensor_id']} with token 0x{token:04x}")
        # Send REG_ACK (6 bytes)
        reply = p.encode_reg_ack(msg["seq"], msg["type_code"], msg["num"], token)
        self.send(reply, addr, p.readable(p.decode(reply)))

    def handle_data(self, msg: dict, addr: tuple, raw: bytes):
        token = msg["token"]
        seq = msg["seq"]
        
        with self.lock:
            sensor = self.sessions.get(token)
        
        # Integrity check failed 
        if not msg["crc_ok"]:
            with self.lock:
                if sensor is not None:
                    sensor_type = sensor["type"]
                    sensor_id = sensor["sensor_id"]
                    key = (sensor_type, sensor_id)
                    state = self.integrity_stats.setdefault(key, {"errors": 0, "first_error_ts": None})
                    state["errors"] += 1
                    if state["first_error_ts"] is None:
                        state["first_error_ts"] = time.monotonic()
                    self.logger.log("SYSTEM", "WARNING", "SERVER", f"Corrupted message from {sensor_type}:{sensor_id} (errors: {state['errors']})")
                name = f"{sensor['type']}:{sensor['sensor_id']}" if sensor else f"unknown sensor at {addr[0]}:{addr[1]}"
                self.logger.log("MESSAGE", "WARNING", "SERVER", f"Received corrupted DATA raw={raw.hex()}")
                self.logger.log("SYSTEM", "WARNING", "SERVER", f"Integrity check failed for {name}, retransmission requested")
                # Request retransmission immediately
                retr = p.encode_short(p.RETRANSMIT_REQ, seq, token)
                self.send(retr, addr, p.readable(p.decode(retr)), "WARNING")
                return

        # Token validation
        if sensor is None:
            self.logger.log_message(f"TESTER:{msg['sensor_type']}:?", "Received", p.readable(msg), "WARNING")
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Rejected DATA from {addr[0]}:{addr[1]}, token 0x{token:04x} is invalid or unknown")
            reject = p.encode_reject(p.REASON_INVALID_TOKEN, seq, token)
            self.send(reject, addr, p.readable(p.decode(reject)), "WARNING")
            return

        source = f"TESTER:{sensor['type']}:{sensor['sensor_id']}"

        # Verify sensor type matches the session
        if msg["type_code"] != sensor["type_code"]:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Rejected DATA for {sensor['sensor_id']}, type mismatch: expected {sensor['type']} got {msg['sensor_type']}")
            reject = p.encode_reject(p.REASON_TYPE_MISMATCH, seq, token)
            self.send(reject, addr, p.readable(p.decode(reject)), "WARNING")
            return
        # Valid data: update activity and check for duplicate packets
        with self.lock:
            sensor["last_seen"] = time.monotonic()
            sensor["missed"] = 0
            if sensor["is_idle"]:
                sensor["is_idle"] = False
                self.logger.log("SYSTEM", "INFO", "SERVER", f"SENSOR ACTIVE: {sensor['type']}:{sensor['sensor_id']}")
            sensor["addr"] = addr

            duplicate = (sensor["last_seq"] == seq)
            if not duplicate:
                sensor["last_seq"] = seq
                # Extract only weather measurements for logging and display
                sensor["last_readings"] = {k: v for k, v in msg.items() if k in [f[0] for f in p.SENSOR_FIELDS[sensor["type"]]]}
                sensor["received_count"] += 1
        
        with self.lock:
            key = (sensor["type"], sensor["sensor_id"])
            state = self.integrity_stats.get(key)
            if state is not None and state["first_error_ts"] is not None:
                elapsed_ms = round((time.monotonic() - state["first_error_ts"]) * 1000)
                self.logger.log("SYSTEM", "INFO", "SERVER", f"Recovered {sensor['type']}:{sensor['sensor_id']} after {elapsed_ms} ms")
                state["first_error_ts"] = None
        
        if duplicate:
            self.logger.log_message(source, "Received duplicate", p.readable(msg, sensor_id=sensor["sensor_id"]), "NOTICE")
        else:
            self.logger.log_message(source, "Received", p.readable(msg, sensor_id=sensor["sensor_id"]))

        # Simulated ACK drop for UAT 5 testing
        with self.lock:
            drop = self.drop_ack_count > 0 and (self.drop_ack_sensor is None or self.drop_ack_sensor == sensor["sensor_id"])
            if drop:
                self.drop_ack_count -= 1
                remaining = self.drop_ack_count

        if drop:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Simulated drop: ACK suppressed for {sensor['sensor_id']} seq {seq} ({remaining} drops remaining)")
            return

        #Send ACK (4 bytes)
        ack = p.encode_short(p.ACK, seq, token)
        self.send(ack, addr, p.readable(p.decode(ack)))

    def handle_keepalive_ack(self, msg: dict, addr: tuple):
        # KEEPALIVE_ACK proves the sensor is alive, so we reset missed counter
        # last_seen is NOT updated, KEEPALIVE_ACK is not DATA, so sensor stays IDLE
        with self.lock:
            sensor = self.sessions.get(msg["token"])
            if sensor:
                sensor["missed"] = 0
        if sensor:
            self.logger.log_message(f"TESTER:{sensor['type']}:{sensor['sensor_id']}", "Received", p.readable(msg))
        else:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"KEEPALIVE_ACK with unknown token 0x{msg['token']:04x} from {addr[0]}:{addr[1]}, ignored")

    def watchdog_loop(self):
        # Background thread runs every 100 ms (0.1s gives precise timing for 30s)
        # At 15s without data: logs SENSOR IDLE, sends KEEPALIVE immediately and every 5s
        # After 3 unanswered KEEPALIVE pings (30s total) -> SENSOR DISCONNECTED, revokes token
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

            # Send KEEPALIVE messages outside of the lock to prevent blocking
            for data, addr, sensor_id in to_send:
                self.send(data, addr, p.readable(p.decode(data), sensor_id=sensor_id))

    def show_sessions(self):
        # Displays all connected sensors and latest measurements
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
        # Configures simulated ACK suppressuion for UAT 5
        with self.lock:
            self.drop_ack_sensor = sensor_id
            self.drop_ack_count = count
        target = sensor_id if sensor_id else "all sensors"
        self.logger.log("SYSTEM", "INFO", "SERVER", f"Next {count} ACKs for {target} will be suppressed (UAT 5)")

def ask_ip(prompt: str, default: str) -> str:
    while True:
        ip = input(f"{prompt} [{default}]: ").strip() or default
        try:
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
            print("Entered port is out of range (1-65535)")
        except ValueError:
            print("Port must be a whole number, try again")

def main():
    console = input("Print logs also to console? (y/N): ").strip().lower() == "y"
    logger = Logger("server.log", console)
    # Retry loop in case the port is occupied by another program (P13 / P14)
    server = None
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
                count_str = input("How many ACKs to drop (including retransmissions): ").strip()
                if not count_str.isdigit() or int(count_str) < 1:
                    print("Count must be a positive whole number")
                    continue
                server.set_ack_drop(s_id, int(count_str))
                print(f"Next {count_str} ACKs for {s_id or 'all sensors'} will be suppressed")
            elif choice == "3":
                state = logger.toggle_console()
                print(f"Console logging is now {'ON' if state else 'OFF'}")
            elif choice == "4":
                print("Shutting down server...")
                break
    except (KeyboardInterrupt, EOFError):
        print("\nShutting down server...")
    finally:
        if server: server.stop()
if __name__ == "__main__":
    main()