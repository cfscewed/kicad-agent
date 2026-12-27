"""Finds the key of the llama-server on this machine and writes it to a private file. The key is never printed."""
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request

host, port, out = sys.argv[1:4]


def works(key):
    """True / False, or None when the server can't be reached. /tokenize needs the key but not a free model slot."""
    req = urllib.request.Request(f"http://{host}:{port}/tokenize", json.dumps({"content": "hi"}).encode(),
                                 {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=30):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code in (401, 403) else None
    except OSError:
        return None


def from_args(a):
    for i, x in enumerate(a):
        k, eq, v = x.partition("=")
        v = v if eq else (a[i + 1] if i + 1 < len(a) else "")
        if k == "--api-key":
            yield from v.split(",")
        elif k == "--api-key-file":
            try:
                with open(v, encoding="utf-8") as f:
                    yield from f.read().split()
            except OSError:
                pass


def candidates():
    yield ""
    if os.environ.get("LLAMA_API_KEY"):
        yield os.environ["LLAMA_API_KEY"]
    for f in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(f, "rb") as h:
                a = h.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if "llama-server" in a[0]:
            yield from from_args(a)
    r = subprocess.run(["systemctl", "cat", "*llama*"], capture_output=True, text=True)
    for line in re.sub(r"\\\n", " ", r.stdout).splitlines():
        m = re.match(r"\s*Environment=.*LLAMA_API_KEY=([^\s\"']+)", line)
        if m:
            yield m[1]
        if line.startswith("ExecStart="):
            try:
                yield from from_args(shlex.split(line[10:]))
            except ValueError:
                pass


if works("") is None:
    sys.exit(f"The model server does not answer at {host}:{port}. Start it (or wait until it has loaded) and run this again.")
for k in dict.fromkeys(candidates()):
    if works(k):
        with open(out, "w", encoding="utf-8") as f:
            f.write(f"LLM_URL=http://{host}:{port}\nLLM_KEY={k}\n")
        os.chmod(out, 0o600)
        print("    model server settings found and tested")
        sys.exit(0)
sys.exit("Could not find the key of the model server. Run:  LLAMA_API_KEY=<key> bash install.sh")
