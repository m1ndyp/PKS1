import socket
import json
import sys
import os
import uuid
import time
import threading

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
sys.path.append(os.path.join(os.path.dirname(__file__), "helpful"))

from crc import verify_crc
from logger import Logger

class Server:
    def __init__(self, ip:str, port: int):
        self.ip = ip
        self.port = port
        self.logger = Logger("server.log", False)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sensors = {}
        self.running = True

        # drop the next X ACKs for UAT 5
        self.drop_ack_count = 0
        self.drop_ack_sensor = None

    def start(self):
        try:
            self.sock.bind((self.ip, self.port))
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to bind {self.ip}:{self.port} - {e}")
            print(f"Error: Could not bind to port {self.port}, exiting")
            return
        self.logger.log("SYSTEM", "INFO", "SERVER", f"Server listening on {self.ip}:{self.port}")
        self.start_watchdog()
        self.listen()

    def listen(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(4096)
                self.handle_message(data, addr)
            except Exception as e:
                self.logger.log("SYSTEM", "ERROR", "SERVER", f"Error while receiving data: {e}")

    def handle_message(self, data: bytes, addr: tuple):
        try:
            msg = json.loads(data.decode("utf-8")) #Decode raw bytes to the JSON and then to the Python dict
        except Exception as e:
            self.logger.log("SYSTEM", "WARNING", "SERVER", f"Failed to parse JSON from {addr}: {e}")
            return

        msg_type = msg.get("type") 

        # Handling message from the register
        if msg_type == "REGISTER": 
            # Extracting type of sensor and sequence of this part
            sensor_type = msg.get("sensor_type", "Unknown")
            sensor_id = msg.get("sensor_id", "Unknown")
            seq = msg.get("seq", 1) 

            # Logging
            self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor_type}:{sensor_id}", msg)

            # 6-character random hex token
            token = f"tok_{uuid.uuid4().hex[:6]}"

            # Save the sensor session in server memory
            self.sensors[sensor_id] = {
                "token": token,
                "type": sensor_type,
                "addr": addr,
                "last_seen": time.time(),
                "last_keepalive_sent": 0,
                "keepalive_count": 0,
                "is_idle": False
            }

            # Acknowledgment message
            ack_msg = {
                "type": "ACK",
                "seq": 1,
                "ack_for":seq,
                "token": token
            }

            # SEnd ACK back to the sensor
            reply_bytes = json.dumps(ack_msg).encode("utf-8")
            self.sock.sendto(reply_bytes, addr)

            #Logs

            self.logger.log("MESSAGE", "INFO", "SERVER", ack_msg)
            self.logger.log("SYSTEM", "INFO", "SERVER", f"Registered new sensor {sensor_type}:{sensor_id} with token {token}")
        elif msg_type == "DATA":
            #Getting the information 
            sensor_id = msg.get("sensor_id", "Unknown")
            token = msg.get("token")
            seq = msg.get("seq", 1)
            received_crc = msg.get("crc")

            #Validation of the session token
            sensor = self.sensors.get(sensor_id)
            if not sensor or sensor["token"] != token:
                # I don't put here sensor_type, because it can be one more calculation for useless sensor
                self.logger.log("SYSTEM", "WARNING", "SERVER", f"Rejected DATA from {sensor_id}, token is invalid or unknown")
                return

            sensor_type = sensor["type"]

            # Then we want to extract only the needed data to calculate and check crc
            weather_data = {k: v for k, v in msg.items() if k not in ("type", "sensor_id", "token", "seq", "crc")}
            
            if not verify_crc(weather_data, received_crc):
                # verifying of crc is failed, log it and prepare retransmit request
                self.logger.log("SYSTEM", "WARNING", "SERVER", f"Integrity check for {sensor_id}:{sensor_type} failed, retransmission requested")
                retr_msg = {
                    "type": "RETRANSMIT_REQ",
                    "sensor_id": sensor_id,
                    "ack_for": seq
                }
                self.sock.sendto(json.dumps(retr_msg).encode("utf-8"), addr)
                self.logger.log("MESSAGE", "INFO", "SERVER", retr_msg)
                return

            # In another cycle our data is valid, so updating sensor activity 
            # adding: added dropping of the keepalive_count and so on, because in fact it's answer, that shows that the server is alive
            sensor["last_seen"] = time.time()
            sensor["keepalive_count"] = 0
            sensor["is_idle"] = False

            # Log received data 
            self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor_type}:{sensor_id}", msg)

            # Preparing acknowledgment message about everything is ok
            ack_msg = {
                "type": "ACK",
                "seq": 1,
                "ack_for": seq
            }
            
            # Check if we should drop this ACK for testing(UAT5)
            if self.drop_ack_count > 0 and (self.drop_ack_sensor is None or self.drop_ack_sensor == sensor_id):
                self.drop_ack_count-=1
                self.logger.log("SYSTEM", "WARNING", "SERVER", f"Simulated drop: ACK suppressed for{sensor_id} seq {seq} *{self.drop_ack_count} drops remaining")
                print(f"[SERVER SIMULATION] Dropped ACK for {sensor_id} seq {seq}, ({self.drop_ack_count} drops remaining)")
                return
            
            self.sock.sendto(json.dumps(ack_msg).encode("utf-8"), addr)
            self.logger.log("MESSAGE","INFO","SERVER", ack_msg)
            
        elif msg_type == "KEEPALIVE_ACK":
            # If we get a reply from the tester, it means, that it's alive, so we are dropping keepalive_count and is_idle
            sensor_id = msg.get("sensor_id")
            token = msg.get("token")
            sensor = self.sensors.get(sensor_id)
            if sensor and sensor["token"] == token:
                sensor["last_seen"] = time.time()
                sensor["keepalive_count"] = 0
                sensor["is_idle"] = False
                self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor['type']}:{sensor_id}", msg)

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