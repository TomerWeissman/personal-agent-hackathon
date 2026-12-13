"""Replay scripted HTTP steps against the world (Harbor's oracle agent runs solve.sh -> this).

Usage: python3 run_steps.py steps.json
WORLD_ADDR=host:port sends every request there with the right Host header (local testing without DNS aliases).
"""
import json, os, sys, urllib.parse, urllib.request


def call(step):
    u = urllib.parse.urlsplit(step["url"])
    addr = os.environ.get("WORLD_ADDR")
    url = f"http://{addr}{u.path}?format=json" if addr else f"{step['url']}?format=json"
    data = json.dumps(step.get("form", {})).encode() if step["do"] == "post" else None
    req = urllib.request.Request(url, data=data, headers={"Host": u.hostname, "Accept": "application/json",
                                                           "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


if __name__ == "__main__":
    for s in json.load(open(sys.argv[1])):
        out = call(s)
        print(s["do"], s["url"], "->", json.dumps(out)[:160])
