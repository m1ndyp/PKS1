import socket
import json
import sys
import os
import uuid
import time

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))

from crc import verify_crc
from logger import Logger

class Server:
    def __init__(self, ip:str, port: int):
        self.ip = ip
        self.port = port
        self.logger = Logger("server.log", True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sensors = {}

    def start(self):
        try:
            self.sock.bind((self.ip, self.port))
        except OSError as e:
            self.logger.log("SYSTEM", "ERROR", "SERVER", f"Failed to bind {self.ip}:{self.port} - {e}")
            print(f"Error: Could not bind to port {self.port}, exiting")
            return
        self.logger.log("SYSTEM", "INFO", "SERVER", f"Server listening on {self.ip}:{self.port}")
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
                "last_seen": time.time()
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
            sensor["last_seen"] = time.time()

            # Log received data 
            self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor_type}:{sensor_id}", msg)

            # Preparing acknowledgment message about everything is ok
            ack_msg = {
                "type": "ACK",
                "seq": 1,
                "ack_for": seq
            }

            self.sock.sendto(json.dumps(ack_msg).encode("utf-8"), addr)
            self.logger.log("MESSAGE","INFO","SERVER", ack_msg)
            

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