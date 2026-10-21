import json
from datetime import datetime, timezone

class Logger:
    def __init__(self, filename, also_print=False):
        self.filename = filename
        self.also_print = also_print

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

        with open(self.filename, "a", encoding="utf-8") as f: # setting encoding is for the unexpected values in sensors
            f.write(line + "\n")
            f.flush()

        if self.also_print:
            print(line)