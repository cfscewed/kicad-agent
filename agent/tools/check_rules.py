#!/usr/bin/env python3
"""Dry run of the board rules on a saved design (changes nothing).
Usage (in ~/kicad-agent): .venv/bin/python3 /path/tests/check_rules.py ~/kicad-work/water-sensor-node/spec.json SPEC.md"""
import json, sys, os
sys.path.insert(0, os.path.expanduser("~/kicad-agent"))
from kicad_agent import board_rules as BR
spec = json.load(open(sys.argv[1]))
BR.set_idea(open(sys.argv[2]).read() if len(sys.argv) > 2 else "")
print("request:", BR.requirements())
print("parts table rows:", len(BR.parts_table()), "| trusted names found in the libraries:", len(BR.trusted_names()))
notes, problems = BR.apply(spec, set())
print("\nFixes the rules would make:"); print("\n".join("  - " + n for n in notes) or "  none")
print("\nProblems left for the module redesign:"); print("\n".join("  - " + p for p in problems) or "  none")
BR.add_layout(spec)
print("\nPCB layout hints:", json.dumps(spec.get("board", {}).get("layout"), indent=1))
