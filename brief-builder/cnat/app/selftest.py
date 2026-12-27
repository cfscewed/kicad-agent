"""selftest.py up <port>: does the page answer?   selftest.py check <port>: check the example file with the real libraries."""
import json
import os
import sys
import time
import urllib.request

BASE = f"http://127.0.0.1:{sys.argv[2]}/api/"


def api(path, body=None):
    req = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


s = api("status")
if sys.argv[1] == "up":
    sys.exit(0)
print(f"    model server: {s['model']}, parts server: {s['parts']}")
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "example.md"), encoding="utf-8") as f:
    jid = api("check", {"md": f.read(), "name": "example"})["id"]
end = time.time() + 900
while (j := api("job/" + jid))["state"] in ("queued", "running") and time.time() < end:
    time.sleep(2)
bad = [x["text"] for x in j.get("open") or []] + ([j["error"]] if j.get("error") else [])
print(f"    example: {j.get('count', 0)} parts, {len(bad)} problems")
for x in bad[:12]:
    print("      -", x)
good = j["state"] == "done" and not bad and j.get("count") == 334
if good:
    api(f"job/{jid}/delete", {})
sys.exit(0 if good and s["model"] == "ok" and s["parts"] == "ok" else 1)
