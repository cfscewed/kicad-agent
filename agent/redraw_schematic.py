#!/usr/bin/env python3
"""Draw the schematic of a saved design again with the current drawing code. The parts, nets and the PCB stay as they are.

  python3 redraw_schematic.py                    lists the saved designs
  python3 redraw_schematic.py <design>           redraws it on this machine only
  python3 redraw_schematic.py <design> --save    redraws it and copies the design to the NAS and Forgejo
The old schematic goes to <design folder>/schematic_before_redraw/ the first time."""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE / ".venv/bin/python3"
if PY.exists() and Path(sys.prefix).resolve() != (HERE / ".venv").resolve():       # the agent's own Python has the packages
    os.execv(PY, [str(PY), str(Path(__file__).resolve()), *sys.argv[1:]])
sys.path.insert(0, str(HERE))

from kicad_agent.core import LOCAL_STAGE, store         # noqa: E402
from kicad_agent.schematic import write_schematic       # noqa: E402

names = [a for a in sys.argv[1:] if not a.startswith("-")]
known = sorted(p.parent.name for p in LOCAL_STAGE.glob("*/spec.json"))
if len(names) != 1 or names[0] not in known:
    sys.exit("Usage: python3 redraw_schematic.py <design> [--save]\nSaved designs: " + (", ".join(known) or "none"))
folder = LOCAL_STAGE / names[0]
spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
old = folder / "schematic_before_redraw"
if not old.exists():
    old.mkdir()
    for f in folder.glob("*.kicad_sch"):
        shutil.copy2(f, old / f.name)
print("Drawing, up to a minute for a large board ...", flush=True)
first = write_schematic(spec, folder)
print(f"Drawn: {first} ({len(list(folder.glob('*.kicad_sch')))} pages)")
if "--save" in sys.argv:
    print(store(names[0], folder))
