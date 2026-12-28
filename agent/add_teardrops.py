#!/usr/bin/env python3
"""Put teardrops on the vias and through-hole pads of a board that is already made. Parts, tracks and nets stay as they are.

  python3 add_teardrops.py                       lists the saved designs
  python3 add_teardrops.py <design>              on the saved design, on this machine only
  python3 add_teardrops.py <design> --save       and copies the design to the NAS and Forgejo
  python3 add_teardrops.py <file.kicad_pcb>      on a board file, for example one you finished by hand in KiCad
                                                 (its .kicad_pro should be next to it: it holds the board's rules)
The old board is kept: <design folder>/pcb_before_teardrops/, or <file>.before_teardrops next to a board file.
KiCad's rule check runs before and after. A teardrop that causes a new fault is left out."""
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE / ".venv/bin/python3"
if PY.exists() and Path(sys.prefix).resolve() != (HERE / ".venv").resolve():       # the agent's own Python has the packages
    os.execv(PY, [str(PY), str(Path(__file__).resolve()), *sys.argv[1:]])
sys.path.insert(0, str(HERE))

from kicad_agent.core import LOCAL_STAGE, store         # noqa: E402
from kicad_agent.pcb import teardrops_on_pi             # noqa: E402

names = [a for a in sys.argv[1:] if not a.startswith("-")]
known = sorted(p.parent.name for p in LOCAL_STAGE.glob("*/spec.json"))
if len(names) != 1 or names[0] not in known and not (names[0].endswith(".kicad_pcb") and Path(names[0]).is_file()):
    sys.exit("Usage: python3 add_teardrops.py <design> [--save]   or   add_teardrops.py <file.kicad_pcb>\n"
             "Saved designs: " + (", ".join(known) or "none"))
saved = names[0] in known
board = LOCAL_STAGE / names[0] / f"{names[0]}.kicad_pcb" if saved else Path(names[0]).resolve()
if not board.exists():
    sys.exit(f"{names[0]} has no board file yet ({board})")
print("Drawing the teardrops and running KiCad's rule check, about a minute for a large board ...", flush=True)
data, count = teardrops_on_pi(board)
if count.get("teardrops"):
    if saved:
        old = board.parent / "pcb_before_teardrops"
        old.mkdir(exist_ok=True)
        old = old / board.name
    else:
        old = board.with_name(board.name + ".before_teardrops")
    if b"(type padvia)" not in board.read_bytes():       # run again on a board that has them: the copy without them stays
        if old.exists():
            old = old.with_name(f"{time.strftime('%Y%m%d-%H%M%S')}-{old.name}")
        shutil.copy2(board, old)
        print(f"The board without teardrops is kept in {old}")
    board.write_bytes(data)
    rep = board.parent / "pcb_report.json"
    if saved and rep.exists():
        report = json.loads(rep.read_text(encoding="utf-8"))
        report.setdefault("routing", {})["teardrops"] = count
        rep.write_text(json.dumps(report, indent=2), encoding="utf-8")
print(count["text"][:1].upper() + count["text"][1:])
if saved and "--save" in sys.argv:
    print(store(names[0], board.parent))
