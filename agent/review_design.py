#!/usr/bin/env python3
"""Looks at the whole circuit of a saved design: the review, the simulation of the supplies and the track widths its currents need (plan-fix v1.11).
Builds nothing and changes nothing in the design; writes review.md and simulation.md into its folder.
Usage: python3 review_design.py <design name> [brief.md] [--no-model]     brief.md = the brief it was built from, for the voltages and your choices"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(HERE, ".venv")
if os.path.exists(f"{VENV}/bin/python3") and os.path.realpath(sys.prefix) != os.path.realpath(VENV):   # the agent's own Python has its packages
    os.execv(f"{VENV}/bin/python3", [f"{VENV}/bin/python3", os.path.abspath(__file__), *sys.argv[1:]])
args = [a for a in sys.argv[1:] if not a.startswith("--")]
if not args:
    sys.exit(__doc__)
from kicad_agent.model_key import use_model                      # noqa: E402
model = "--no-model" not in sys.argv and use_model(need=False)

from kicad_agent import agent                                    # noqa: E402, F401
from kicad_agent import brief_plan, design_review, pcb, power_tree, whole_check   # noqa: E402
from kicad_agent.core import LOCAL_STAGE                         # noqa: E402

folder = LOCAL_STAGE / args[0]
if not (folder / "spec.json").exists():
    sys.exit(f"No saved design named {args[0]}. Saved: {', '.join(pcb.saved_projects()) or 'none'}")
spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
brief = open(args[1], encoding="utf-8").read() if len(args) > 1 else spec.get("description") or ""
if not model:
    def no_model(*a, **k):
        raise RuntimeError("no model was used")
    design_review.by_model.__defaults__ = (no_model,)
    design_review.run.__defaults__ = ("", None, no_model, design_review.pin_types)
print("\n".join(whole_check.run(spec, folder, brief)))
if spec.get("board"):
    c = power_tree.plan(spec, brief, brief_plan.rail_volts(brief), ((spec["board"].get("layout") or {}).get("copper")))
    print("\n" + pcb.power_text(c) + "\n\n| Net | Max A | Track mm |\n|---|---|---|")
    print("\n".join(f"| {n} | {a:.2f} | {c['width'][n]:g}{' + copper area' if n in c['pour'] else ''} |" for n, a in sorted(c["amps"].items(), key=lambda q: -q[1])))
for f in ("review.md", "simulation.md"):
    if (folder / f).exists():
        print(f"\nWritten: {folder / f}")
