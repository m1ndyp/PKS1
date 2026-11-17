import json
import threading
from datetime import datetime, timezone

class Logger:
    def __init__(self, filename, also_print=False):
        self.filename = filename
        self.also_print = also_print
        self.lock = threading.Lock()

        #There is w, because I want each session to be logged from nothing
        with open(self.filename, "w", encoding="utf-8") as f:
            pass

    def log(self,log_type, level, source, event):
        time_now = datetime.now(timezone.utc)
        timestamp = time_now.isoformat(timespec="milliseconds").replace("+00:00", "Z")

        if isinstance(event, dict):
            event_str = json.dumps(event, separators=(",", ":"))
        else:
            event_str = str(event)

        line = f"{timestamp} | {log_type} | {level} | {source} | {event_str}"

        with self.lock:
            with open(self.filename, "a", encoding="utf-8") as f: # setting encoding is for the unexpected values in sensors
                f.write(line + "\n")
                f.flush()

            if self.also_print:
                print(line)

    def log_message(self, source, text, msg: dict, level = "INFO"):
        # Helper for message logs
        self.log("MESSAGE", level, source, f"{text} {json.dumps(msg, separators=(',', ':'))}")

    def toggle_console(self):
        # Toogle live console output on or off(in two sides)
        self.also_print = not self.also_print
        return self.also_print