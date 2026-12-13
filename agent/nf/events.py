"""Stub until WS4 lands: emit(kind, **data) prints one JSON line."""
import json, time
def emit(kind: str, **data):
    print(json.dumps({"t": time.time(), "kind": kind, **data}, default=str), flush=True)
