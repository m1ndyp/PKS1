import socket
import json

from helpful.logger import Logger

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
                print(f"Received raw data from {addr}: {data}")
            except Exception as e:
                self.logger.log("SYSTEM", "ERROR", "SERVER", f"Error while receiving data: {e}")



def main():
    while True:
        ip = input("Enter server IP").strip()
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