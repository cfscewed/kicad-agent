"""Finds the key of the model server on this machine for the tools that are started by hand (moved here from rebuild_pcb.py in plan-fix v1.11)."""
import glob
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request


def key_works(url, key):
    """True or False, None when the model server can't be reached. /tokenize needs the key but no free model slot."""
    req = urllib.request.Request(f"{url}/tokenize", b'{"content": "hi"}',
                                 {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=30):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code in (401, 403) else None
    except OSError:
        return None


def keys_in(args):
    for i, x in enumerate(args):
        k, eq, v = x.partition("=")
        v = v if eq else (args[i + 1] if i + 1 < len(args) else "")
        if k == "--api-key":
            yield from v.split(",")
        elif k == "--api-key-file":
            try:
                with open(v, encoding="utf-8") as f:
                    yield from f.read().split()
            except OSError:
                pass


def find_keys():
    """The key the model server on this machine was started with. It is never printed or saved."""
    yield os.environ.get("LLAMA_API_KEY", "")
    yield ""
    for f in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(f, "rb") as h:
                a = h.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if "llama-server" in a[0]:
            yield from keys_in(a)
    try:
        units = subprocess.run(["systemctl", "cat", "*llama*"], capture_output=True, text=True).stdout
    except OSError:
        units = ""
    for line in re.sub(r"\\\n", " ", units).splitlines():
        m = re.match(r"\s*Environment=.*LLAMA_API_KEY=([^\s\"']+)", line)
        if m:
            yield m[1]
        if line.startswith("ExecStart="):
            try:
                yield from keys_in(shlex.split(line[10:]))
            except ValueError:
                pass


def use_model(need=True):
    """Puts the key into LLAMA_API_KEY. Without a server or key: ends the program, or returns False when need is False."""
    url = os.environ.get("LLAMA_URL", "http://127.0.0.1:8090")
    key = None
    if key_works(url, "") is None:
        why = f"The model server does not answer at {url}. Start it, or wait until it has loaded, and run this again."
    else:
        key = next((k for k in dict.fromkeys(find_keys()) if key_works(url, k)), None)
        why = "Could not find the key of the model server. Run it with LLAMA_API_KEY=<key> in front."
    if key is None:
        if need:
            sys.exit(why)
        print(why, file=sys.stderr)
        return False
    os.environ["LLAMA_API_KEY"] = key
    return True
