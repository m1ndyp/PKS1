import socket
import json
import sys
import os

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
from logger import Logger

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

    port = 9000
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