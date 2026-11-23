import socket
import random
import json
import sys
import os
import uuid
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
        self.logger = Logger
        self.running = True

        # For optimizing we only send 16bit token, because 
        # sensorID costs bits
        self.sessions = {}
        # first letter will be representing sensor type, second
        # sensor unique id 
        self.by_sensor = {}
        self.lock = threading.Lock()

        # drop the next X ACKs for UAT 5
        self.drop_ack_count = 0
        self.drop_ack_sensor = None

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind((self.ip, self.port))
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to bind {self.ip}:{self.port} - {e}")
            print(f"Error: Could not bind to {self.ip}:{self.port} ({e})")
            self.sock.close()
            return False
        
        self.sock.settimeout(0.5)
        self.running = True
        self.logger.log("SYSTEM", "INFO", "SERVER", f"Server listening on {self.ip}:{self.port}")

        threading.Thread(target=self.listen, daemon=True).start()
        threading.Thread(target=self.watchdog_loop, daemon=True).start()
        return True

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

    def watchdog_loop(self):
        # Background thread runs every second,
        # At 15s without data: logs SENSOR IDLEm sends KEEPALIVE every 5s
        # After 3 unanswered KEEPALIVE pings (30s in total) logs, that SENSOR DISCONNECTED, invalidates token
        # Method is logic for thread, not the thread itself.
        while self.running:
            time.sleep(1)
            now = time.time()

            for sensor_id, info in list(self.sensors.items()):
                # Define idle_time
                idle_time = now - info["last_seen"]

                # If idle time is more than 15, send 3 keepalives every 5 second
                if idle_time >= 15.0:
                    if not info["is_idle"]:
                        info["is_idle"] = True
                        self.logger.log("SYSTEM", "INFO", "SERVER", f"SENSOR IDLE: {info['type']}:{sensor_id}")
                    # Check if it's time to send a KEEPALIVE
                    if now - info["last_keepalive_sent"] >= 5.0:
                        info["keepalive_count"] += 1
                        info["last_keepalive_sent"] = now

                        # 3 KEEPALIVES without answer = 15 + 5 + 5 + 5 = 30
                        if info["keepalive_count"] > 3:
                            self.logger.log("SYSTEM", "INFO", "SERVER", f"SENSOR DISCONNECTED: {info['type']}:{sensor_id}")
                            del self.sensors[sensor_id]
                            print(f"[SERVER] Sensor {sensor_id} timed out (30s) - DISCONNECTED and token revoked \n")
                            continue

                        ka_msg = {
                            "type": "KEEPALIVE",
                            "seq": 1,
                            "sensor_id": sensor_id,
                            "token": info["token"]
                        }
                        self.sock.sendto(json.dumps(ka_msg).encode("utf-8"), info['addr'])
                        self.logger.log("MESSAGE", "INFO", "SERVER", ka_msg)
                
    def start_watchdog(self):
        thread = threading.Thread(target=self.watchdog_loop, daemon=True)
        thread.start()

def main():
    while True:
        ip = input("Enter server IP: ").strip()
        try:
            socket.inet_aton(ip)
            break
        except OSError:
            print("Invalid IP address format, try again")
    while True: 
        port_str = input("Enter server port(1-65535): ").strip()
        try:
            port = int(port_str)
            if 1 <= port <= 65535:
                break
            else:
                print("Entered port is out of range")
        except ValueError:
            print("Post must be a whole number, try again")
    server = Server(ip, port)
    server.start()


if __name__ == "__main__":
    main()