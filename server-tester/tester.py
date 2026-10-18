import socket
import json
import sys
import os
import random

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
from logger import Logger

class Sensor:
    def __init__(self, sensor_type: str, sensor_id: str):
        self.sensor_type = sensor_type
        self.sensor_id = sensor_id
        self.token = None
        self.seq = 1
        self.is_sending = True
        self.corrupt_next = False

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
    def __init__(self, server_ip: str, server_port: int):
        self.server_ip = server_ip
        self.server_port = server_port
        self.server_addr = (server_ip, server_port)
        self.logger = Logger("tester.log", also_print = True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.token = None

    def register(self, sensor_type: str = "ThermoNode", sensor_id: str = "T-01"):
        # Building of a register packet
        register_msg = {
            "type": "REGISTER",
            "seq": 1,
            "sensor_type": sensor_type,
            "sensor_id": sensor_id
        }

        #Send builded message to the server
        self.sock.sendto(json.dumps(register_msg).encode("utf-8"), self.server_addr)
        self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor_type}:{sensor_id}", register_msg)

        # Waiting for ACK from the server 
        try: 
            data, addr = self.sock.recvfrom(4096)
            reply = json.loads(data.decode("utf-8"))
            self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor_type}:{sensor_id}", reply)
            if reply.get("type") == "ACK":
                self.token = reply.get("token")
                self.logger.log("SYSTEM", "INFO", f"TESTER:{sensor_type}:{sensor_id}", f"Successfully registered, token: {self.token}")
                print(f"\n Success, registered with token:{self.token}")
        except Exception as e:
            self.logger.log("SYSTEM", "ERROR", f"TESTER:{sensor_type}:{sensor_id}", f"Error waiting for ACK: {e}")


def main():
    while True:
        ip = input("Enter server IP to connect to [127.0.0.1]: ").strip()
        if not ip:
            ip = "127.0.0.1"
        try:
            socket.inet_aton(ip)
            break
        except OSError:
            print("Invalid IP address format")

    while True:
        port_str = input("Enter server port [9000]: ").strip()
        if not port_str:
            port = 9000
            break
        try:
            port = int(port_str)
            if 1 <= port <= 65535:
                break
            else:
                print("Port is out of range")
        except ValueError:
            print("Port must be a whole number")

    tester = Tester(ip, port)
    tester.register("ThermoNode", "T-01")

if __name__ == "__main__":
    main()