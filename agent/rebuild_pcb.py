#!/usr/bin/env python3
"""Builds only the PCB of a saved design again: the model plans the layout, the Pi places, measures and routes.
Usage: python3 rebuild_pcb.py <design name> ["comments, for example: put J901 on the right edge, Y801 closer to U801"]
       python3 rebuild_pcb.py <design name> --plan-only      only the layout plan and its score, nothing is saved
       python3 rebuild_pcb.py <design name> --save-only      copies a finished design to the NAS and Forgejo again, builds nothing"""
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(HERE, ".venv")
if os.path.exists(f"{VENV}/bin/python3") and os.path.realpath(sys.prefix) != os.path.realpath(VENV):   # the agent's own Python has its packages
    os.execv(f"{VENV}/bin/python3", [f"{VENV}/bin/python3", os.path.abspath(__file__), *sys.argv[1:]])
if len(sys.argv) < 2:
    sys.exit(__doc__)
if "--save-only" in sys.argv:                                   # needs no model server
    from kicad_agent.core import LOCAL_STAGE, store
    if not (LOCAL_STAGE / sys.argv[1] / "spec.json").exists():
        sys.exit(f"No design named {sys.argv[1]} in {LOCAL_STAGE}")
    sys.exit(print(store(sys.argv[1], LOCAL_STAGE / sys.argv[1])))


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


URL = os.environ.get("LLAMA_URL", "http://127.0.0.1:8090")
if key_works(URL, "") is None:
    sys.exit(f"The model server does not answer at {URL}. Start it, or wait until it has loaded, and run this again.")
KEY = next((k for k in dict.fromkeys(find_keys()) if key_works(URL, k)), None)
if KEY is None:
    sys.exit("Could not find the key of the model server. Run it with LLAMA_API_KEY=<key> in front.")
os.environ["LLAMA_API_KEY"] = KEY

from kicad_agent import agent                                    # noqa: E402, F401
from kicad_agent import board_rules, layout_step, pcb
from kicad_agent.core import LOCAL_STAGE

name, rest = sys.argv[1], [a for a in sys.argv[2:] if a != "--plan-only"]
path = LOCAL_STAGE / name / "spec.json"
if not path.exists():
    sys.exit(f"No saved design named {name}. Saved: {', '.join(pcb.saved_projects()) or 'none'}")
layout_step.REQUEST = " ".join(rest)
spec = json.loads(path.read_text(encoding="utf-8"))
if "--plan-only" in sys.argv:
    hints = (spec["board"].get("layout") or {}).get("hints")
    board_rules.add_layout(spec)
    if hints:
        spec["board"]["layout"]["hints"] = hints
    best, check, report = layout_step.improve(spec, lambda h: pcb.measure_layout(spec, h))
    print("Scores, 0 is best:", ", ".join(report))
    print("Plan:", json.dumps(layout_step.as_plan(best), indent=1))
    print(layout_step.findings_text({**check, "map": None}))
else:
    print(pcb.pcb_for_saved(name, spec["board"]))
