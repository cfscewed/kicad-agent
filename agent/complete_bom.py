#!/usr/bin/env python3
"""Completes the BOM of a finished design. The board is not placed or routed again (plan-fix v1.12).
Usage: python3 complete_bom.py <design name> [brief.md] ["VALUE = Manufacturer | MFG PN" ...] [--no-lookup]
  brief.md         its table "Part numbers" is used first, then DigiKey is asked for the lines that are still open
  "12nH = Murata Electronics | LQG15HS12NJ02D"   one part by hand; "RX TX 5V GND = not fitted" when nothing is bought for it
Every line complete: writes <design>-BOM (.xlsx, .csv), puts the part numbers into the schematic and saves the design to the NAS and Forgejo.
Otherwise it writes no BOM and lists the lines that are open."""
import csv
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(HERE, ".venv")
if os.path.exists(f"{VENV}/bin/python3") and os.path.realpath(sys.prefix) != os.path.realpath(VENV):   # the agent's own Python has its packages
    os.execv(f"{VENV}/bin/python3", [f"{VENV}/bin/python3", os.path.abspath(__file__), *sys.argv[1:]])
args = [a for a in sys.argv[1:] if not a.startswith("--")]
if not args:
    sys.exit(__doc__)
from kicad_agent import bom_gate, fabfiles                         # noqa: E402
from kicad_agent.core import LOCAL_STAGE, store                  # noqa: E402

name = args[0]
folder = LOCAL_STAGE / name
if not (folder / "spec.json").exists():
    sys.exit(f"No saved design named {name} in {LOCAL_STAGE}")
spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
log = lambda m: print(m, file=sys.stderr, flush=True)            # noqa: E731
notes = []
for a in args[1:]:
    if os.path.isfile(a):
        brief = open(a, encoding="utf-8").read()
        if not bom_gate.table(brief):
            print(f"{a} has no table \"Part numbers\" (Value, Footprint, Manufacturer, MFG PN).")
        notes += bom_gate.apply(spec, brief, log)
        continue
    value, eq, part = a.partition("=")
    maker, bar, pn = part.partition("|")
    if not eq or not (bar or bom_gate.UNFITTED.match(part.strip())):
        sys.exit(f"Not a file and not \"VALUE = Manufacturer | MFG PN\": {a}")
    if not bar:
        maker, pn = "", part
    prints = sorted({p["footprint"].split(":")[-1] for p in spec["parts"] if str(p.get("value", "")).strip().lower() == value.strip().lower()})
    if len(prints) != 1:
        sys.exit(f"{value.strip()}: " + (f"used with {' and '.join(prints)}, so give it in the brief's table" if prints else "no part has this value"))
    notes += bom_gate.apply(spec, f"| Value | Footprint | Manufacturer | MFG PN |\n|---|---|---|---|\n| {value} | {prints[0]} | {maker} | {pn} |\n", log)
if "--no-lookup" not in sys.argv and bom_gate.missing(spec):
    try:
        from kicad_agent.bom_pn_client import fill
        from kicad_agent.parts_mcp import call_parts_tool
        print(fill(spec, call_parts_tool, log))
    except Exception as e:                                       # noqa: BLE001
        print(f"DigiKey lookup failed: {str(e)[:200]}")
for n in notes:
    print("Note:", n)
(folder / "spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")      # what is known now is kept
rows, bom = bom_gate.rows(spec), folder / f"{name}-BOM.xlsx"
miss = fabfiles.release_bom(rows, str(bom))
for x in ("xlsx", "csv"):                                        # the BOM of a build before plan-fix v1.9 is out of date either way
    for f in folder.glob(f"{name}-BOM-*.{x}"):
        f.unlink(missing_ok=True)
if miss:
    if (folder / f"{name}-PNP.xlsx").exists():                   # saving takes the older BOM off the NAS too
        try:
            print(store(name, folder))
        except Exception as e:                                   # noqa: BLE001
            print(f"The older BOM may still be on the NAS: {str(e)[:200]}")
    print(f"\nNO BOM: {len(miss)} of {len(rows)} lines have no manufacturer or part number:")
    sys.exit("\n".join("  " + m for m in miss))
off = {p["ref"] for p in spec["parts"] if p.get("dnp")}
pnp = folder / f"{name}-PNP.csv"
if off and pnp.exists():                                         # parts that are not fitted leave the PNP too
    lines = list(csv.reader(open(pnp, encoding="utf-8-sig", newline="")))
    keep = [r for r in lines if r and r[0] not in off]
    if len(keep) < len(lines):
        num = lambda v: fabfiles._num(float(v))                    # noqa: E731
        fabfiles.write_xlsx([keep[0]] + [r[:4] + [num(r[4])] for r in keep[1:]], str(pnp)[:-4] + ".xlsx")
        print("Not fitted, taken out of the PNP: " + ", ".join(sorted({r[0] for r in lines} - {r[0] for r in keep})))
board = folder / f"{name}.kicad_pcb"
if off and board.exists():                                       # the same marks in the board file: the build server makes its own PNP from it
    text = board.read_text(encoding="utf-8")
    parts = re.split(r"(?m)^(?=\t\(footprint )", text)
    for i, block in enumerate(parts):
        m = re.search(r'\(property "Reference" "([^"]+)"', block)
        if m and m[1] in off and block.startswith("\t(footprint "):
            def marks(a):
                have = a[1].split()
                return "(attr " + " ".join(have + [w for w in ("exclude_from_pos_files", "exclude_from_bom", "dnp") if w not in have]) + ")"
            parts[i] = re.sub(r"\(attr ([a-z_ ]+)\)", marks, block, count=1)
    new = "".join(parts)
    if new != text:
        board.write_text(new, encoding="utf-8")
report = folder / "pcb_report.json"
if report.exists():                                              # the verdict of the board step no longer counts the BOM
    rep = json.loads(report.read_text(encoding="utf-8"))
    (rep.get("routing") or {}).pop("bom_missing", None)
    rep["not_ready"] = [w for w in rep.get("not_ready") or [] if "BOM is not released" not in w]
    if "ready" in rep:
        rep["ready"] = not rep["not_ready"]
    report.write_text(json.dumps(rep, indent=2), encoding="utf-8")
from kicad_agent.schematic import write_schematic                # noqa: E402
write_schematic(spec, folder)
print(f"\nBOM complete: {len(rows)} lines, every one with manufacturer and part number.\n{bom}")
print(store(name, folder))
