#!/usr/bin/env python3
"""Builds only the PCB of a saved design again: the model plans the layout, KiCad places, measures and routes.
Usage: python3 rebuild_pcb.py <design name> ["comments, for example: put J901 on the right edge, Y801 closer to U801"]
       python3 rebuild_pcb.py <design name> --plan-only      only the layout plan and its score, nothing is saved
       python3 rebuild_pcb.py <design name> --save-only      copies a finished design to the NAS and Forgejo again, builds nothing"""
import json
import os
import sys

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


from kicad_agent.model_key import use_model                      # noqa: E402  (plan-fix v1.11)
use_model()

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
    best, check, report = layout_step.improve(spec, lambda h: pcb.measure_layout(spec, h), at_once=pcb.tries_at_once)
    print("Scores, 0 is best:", ", ".join(report))
    print("Plan:", json.dumps(layout_step.as_plan(best), indent=1))
    print(layout_step.findings_text({**check, "map": None}))
else:
    print(pcb.pcb_for_saved(name, spec["board"]))
