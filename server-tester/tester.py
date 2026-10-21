import socket
import json
import sys
import os
import random
import threading
import time

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "helpful"))
sys.path.append(os.path.join(os.path.dirname(__file__), "helpful"))

from crc import compute_crc, verify_crc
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

    def build_data_packet(self, custom_readings=None) -> dict:
        # If we wrote custom data for this packet we take it, in other way we just generate this data
        readings = custom_readings if custom_readings else self.generate_data()

        #Compute crc 
        crc = compute_crc(readings)

        # If we request the corruption
        if self.corrupt_next:
            # We change crc so the packet will not be 
            crc = crc ^ 0xFFFFFFFF
            self.corrupt_next = False

        # Incrementing sequence. Important note: in our simulation 1 packet = 1 reading, in any possible way there will be a space for 1 reading(~170 bytes readings / 1472 bytes of possible data part)
        self.seq += 1

        packet = {
            "type": "DATA",
            "seq": self.seq,
            "sensor_id": self.sensor_id,
            "token": self.token,
            **readings,# unpacking of all the weather readings directly into this dictionary. 67
            "crc": crc
        }

        return packet
    
class Tester:
    def __init__(self, server_ip: str, server_port: int):
        self.server_ip = server_ip
        self.server_port = server_port
        self.server_addr = (server_ip, server_port)
        self.logger = Logger("tester.log", also_print = False)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.running = True

        # Dict of 4 sensors, where sensor id -> sensor OBJECT
        self.sensors = {
            "T-01": Sensor("ThermoNode", "T-01"),
            "W-01": Sensor("WindSense", "W-01"),
            "R-01": Sensor("RainDetect", "R-01"),
            "A-01": Sensor("AirQuality", "A-01")
        }

    def register(self, sensor_id: str):
        # Building of a register packet
        sensor = self.sensors.get(sensor_id)
        if not sensor:
            print(f"Unknown sensor: {sensor_id}")
            return False
        
        register_msg = {
            "type": "REGISTER",
            "seq": 1,
            "sensor_type": sensor.sensor_type,
            "sensor_id": sensor.sensor_id
        }

        #Send builded message to the server
        self.sock.sendto(json.dumps(register_msg).encode("utf-8"), self.server_addr)
        self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor.sensor_type}:{sensor_id}", register_msg)
        # Waiting for ACK from the server 
        try:
            data, addr = self.sock.recvfrom(4096)
            reply = json.loads(data.decode("utf-8"))
            self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor.sensor_type}:{sensor_id}", reply)
            if reply.get("type") == "ACK":
                sensor.token = reply.get("token")
                self.logger.log("SYSTEM", "INFO", f"TESTER:{sensor.sensor_type}:{sensor_id}", f"Successfully registered, token: {sensor.token}")
                print(f"\n Success, registered with token:{sensor.token}")
        except Exception as e:
            self.logger.log("SYSTEM", "ERROR", f"TESTER:{sensor.sensor_type}:{sensor_id}", f"Error waiting for ACK: {e}")

    def send_data_packet(self, sensor_id: str, custom_readings=None):
        sensor = self.sensors.get(sensor_id)
        if not sensor:
            print(f"Unknown sensor: {sensor_id}")
            return
        if not sensor.token:
            print(f"Sensor {sensor_id} is not registered yet, please, register it first")
            return

        # Build packet
        packet = sensor.build_data_packet(custom_readings)

        #Stop and wait loop, 1 original + 2 retries
        max_attempts = 3
        self.sock.settimeout(3.0)

        for attempt in range(1, max_attempts + 1):
            #Send by using UDP
            self.sock.sendto(json.dumps(packet).encode("utf-8"), self.server_addr)
            if attempt == 1:
                self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor.sensor_type}:{sensor_id}", packet)
            else:
                self.logger.log("MESSAGE", "WARNING", f"TESTER:{sensor.sensor_type}:{sensor_id}", f"Retransmitting seq {packet['seq']} (attempt){attempt}/{max_attempts}")

            # Wait for acknowledgment or RETRANSMIT_REQ
            try:
                data, i = self.sock.recvfrom(4096)
                reply = json.loads(data.decode("utf-8"))
                self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor.sensor_type}:{sensor_id}", reply)
                if reply.get("type") == "ACK" and reply.get('ack_for') == packet['seq']:
                    if custom_readings is not None:
                        print(f"! {sensor_id} Data ACK confirmed for seq: {packet['seq']}")
                    #Success, so we don't need to continue working with this packet
                    return
                elif reply.get("type") == "RETRANSMIT_REQ" and reply.get('ack_for') == packet['seq']:
                    print(f"! {sensor_id} Server requested retransmission (bad CRC)")
                    # here is the thing, we have a ready calculated crc in our packet, but we can't calculate new crc using the packet with the ready crc
                    clean_readings = {k: v for k, v in packet.items() if k not in ("type", "sensor_id", "token", "seq", "crc")}
                    packet['crc'] = compute_crc(clean_readings)
                    # DON'T return something, because we have to continue working with this packet
            except socket.timeout:
                print(f"No ACK received within 3 s for seq {packet['seq']} (attempt {attempt}/{max_attempts})")
        #If loop finishes without returning, all of 3 attempts failed
        self.logger.log("SYSTEM", "WARNING", f"TESTER:{sensor.sensor_type}:{sensor_id}", f"Packet seq {packet['seq']} discarded after {max_attempts}")
        print(f"{sensor_id} Packet seq {packet['seq']} DISCARDED(no ack for 3 attempts)")

    def periodic_loop(self):
        # Loop that works until program is running, the task is to send data every 10 seconds
        second_counter = 0
        while self.running:
            # Defines periodic 10 seconds
            # CHANGING: time.sleep(10) is changed on check_and_reply_keepalive
            time.sleep(1)
            self.check_and_reply_keepalive()
            if not self.running:
                break
            second_counter += 1
            
            if second_counter >= 10:
                second_counter = 0
                for sensor_id, sensor in list(self.sensors.items()):
                    # Send data packet only if the sensor has it's own token(so it's registered on the server) and if the option is_sending is turned on
                    if sensor.token and sensor.is_sending:
                        self.send_data_packet(sensor_id)
        # Method is logic for thread, not the thread itself

    def check_and_reply_keepalive(self):
        "Checks if a KEEPALIVE packet arrived and replies with KEEPALIVE_ACK"
        "We implement it in isolated method, because I want to use the time we are waiting between 10 seconds of sending packets"
        try: 
            # Crucial: 0.1s timeout prevents recvfrom from blocking this background thread forever 
            # when no message is waiting. Without this, the 10-second timer would freeze completely 
            self.sock.settimeout(0.1)
            data, i = self.sock.recvfrom(4096)
            msg = json.loads(data.decode("utf-8"))
            if msg.get("type") == "KEEPALIVE":
                s_id = msg.get("sensor_id")
                tok = msg.get("token")
                sensor = self.sensors.get(s_id)
                # Reply that we are alive
                if sensor and sensor.token == tok:
                    reply = {
                        "type": "KEEPALIVE_ACK",
                        "sensor_id": s_id,
                        "token": tok
                    }
                    self.sock.sendto(json.dumps(reply).encode("utf-8"), self.server_addr)
                    self.logger.log("MESSAGE", "INFO", f"TESTER:{sensor.sensor_type}:{s_id}", reply)
                    print(f"[{s_id}] Responded to KEEPALIVE")
        except(socket.timeout, OSError):
            pass

    def start_background_loop(self):
        # This function start the periodic_loop on the daemon(background) thread
        # Daemon is used for when the program closed, this thread also stops with the program
        thread = threading.Thread(target=self.periodic_loop, daemon=True)
        thread.start()

    def register_all(self):
        # Registers all the sensors (UAT1)
        for sensor_id in self.sensors:
            self.register(sensor_id)

    def toggle_sensor_sending(self, sensor_id: str):
        # Method for pause and resume data sending (UAT4)
        sensor = self.sensors.get(sensor_id)
        #Basic check if the sensor exists
        if not sensor:
            print(f"Unknown sensor {sensor_id}")
            return
        # We are not hardcoding there, so it can be change in both ways, either turning on sending the data or turning off
        sensor.is_sending = not sensor.is_sending
        status = "ENABLED" if sensor.is_sending else "PAUSED"
        self.logger.log("SYSTEM", "INFO", f"TESTER:{sensor.sensor_type}:{sensor.sensor_id}", f"Data sending {status}")
        print(f"[{sensor_id}] Data sending is now {status}!")

    def inject_error(self, sensor_id: str):
        "Tells a sensor to corrupt next packet (UAT3)"
        sensor = self.sensors.get(sensor_id)
        #Basic check if the sensor exists
        if not sensor:
            print(f"Unknown sensor: {sensor_id}")
            return
        sensor.corrupt_next = True
        print(f"[{sensor_id}] Will corrupt the CRC of the next packet")

    def toggle_all_sending(self):
        #QA method
        #Toggles data sending on/off for ALL sensors at once 
        # Check current state of first sensor to decide whether we are turning all ON or OFF
        first_sensor = next(iter(self.sensors.values()))
        new_state = not first_sensor.is_sending

        for s_id, sensor in self.sensors.items():
            sensor.is_sending = new_state
            status = "ENABLED" if sensor.is_sending else "PAUSED"
            self.logger.log("SYSTEM", "INFO", f"TESTER:{sensor.sensor_type}:{s_id}", f"Data sending {status}")

        status = "ENABLED" if new_state else "PAUSED"
        print(f"\n--> All sensors data sending is now {status}!\n")

        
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

    def get_valid_input(prompt: str, min_val: float, max_val: float, is_int: bool=False):
        #Method for validating input, check if it's float or int and compare with max and min values
        while True:
            val_str = input(prompt).strip()
            try:
                if is_int:
                    val = int(val_str)
                else:
                    val = float(val_str)

                if min_val <= val <= max_val:
                    return val
                else:
                    print(f"Value must be between {min_val} and {max_val}")
            except ValueError:
                expected_type = "a whole number" if is_int else "a number"
                print(f"Invalid input: must be {expected_type}. Try again.")

    tester = Tester(ip, port)

    tester.start_background_loop()

    while True:
        print("\n ---- FIITMeteo Tester Menu ----")
        print("1. Register all 4 sensors (UAT 1)")
        print("2. Send custom data for a sensor (UAT 2)")
        print("3. Inject CRC error into next packet (UAT 3)")
        print("4. Toggle automatic sending on/off (UAT 4)")
        print("5. Exit")
        choice = input("Select an option (1-5): ").strip()

        if choice == "1":
            tester.register_all()

        elif choice == "2":
            s_id = input("Enter sensor ID (T-01, W-01, R-01, A-01): ").strip()
            sensor = tester.sensors.get(s_id)
            # Validation if this sensor is registered and exists
            if not sensor or not sensor.token:
                print("Sensor not found or not registered yet")
                # Return the user back to the menu
                continue
            custom = {}
            if sensor.sensor_type == "ThermoNode":
                custom["temperature"] = get_valid_input("Enter temperature (-50.0-60.0): ", -50.0, 60.0)
                custom["humidity"] = get_valid_input("Enter humidity (0.0-100.0): ", 0.0, 100.0)
                custom["dew_point"] = get_valid_input("Enter dew point (-50.0-60.0): ", -50.0, 60.0)
                custom["pressure"] = get_valid_input("Enter pressure (800.00-1100.00): ", 800.0, 1100.0)
            elif sensor.sensor_type == "WindSense":
                custom["wind_speed"] = get_valid_input("Enter wind speed (0.0-50.0): ", 0.0, 50.0)
                custom["wind_gust"] = get_valid_input("Enter wind gust (0.0-70.0): ", 0.0, 70.0)
                custom["wind_direction"] = get_valid_input("Enter wind direction (0-359): ", 0, 359, is_int=True)
                custom["turbulence"] = get_valid_input("Enter turbulence (0.0-1.0): ", 0.0, 1.0)
            elif sensor.sensor_type == "RainDetect":
                custom["rainfall"] = get_valid_input("Enter rainfall (0.0-500.0): ", 0.0, 500.0)
                custom["soil_moisture"] = get_valid_input("Enter soil moisture (0.0-100.0): ", 0.0, 100.0)
                custom["flood_risk"] = get_valid_input("Enter flood risk (0-none, 1-low, 2-med, 3-high): ", 0, 3, is_int=True)
                custom["rain_duration"] = get_valid_input("Enter rain duration in min (0-60): ", 0, 60, is_int=True)
            elif sensor.sensor_type == "AirQuality":
                custom["co2"] = get_valid_input("Enter CO2 in ppm (300-5000): ", 300, 5000, is_int=True)
                custom["ozone"] = get_valid_input("Enter ozone (0.0-500.0): ", 0.0, 500.0)
                custom["air_quality_index"] = get_valid_input("Enter AQI (0-500): ", 0, 500, is_int=True)

            tester.send_data_packet(s_id, custom_readings=custom)

        elif choice == "3":
            s_id = input("Enter sensor ID to corrupt (T-01, W-01, R-01, A-01): ").strip()
            tester.inject_error(s_id)

        elif choice == "4":
            s_id = input("Enter sensor ID to toggle (T-01, W-01, R-01, A-01) or write all to manipulate with each one: ").strip()
            if not s_id or s_id.lower() == "all":
                tester.toggle_all_sending()
            else:
                tester.toggle_sensor_sending(s_id)

        elif choice == "5":
            print("Exiting tester...")
            tester.running = False
            break

if __name__ == "__main__":
    main()