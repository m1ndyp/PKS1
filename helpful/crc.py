import zlib
import json

def compute_crc(data_dict: dict) -> int:
    #Compute a 32-bit CRC over the given dictionary
    #Keys are sorted 
    serialized = json.dumps(data_dict, sort_keys = True)
    return zlib.crc32(serialized.encode("utf-8"))