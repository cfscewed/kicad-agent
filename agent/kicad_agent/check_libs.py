"""Runs on the KiCad runner, inside the KiCad 9 image.

For each part in spec.json, checks that its symbol and footprint exist in the
KiCad libraries. Any that are missing get a placeholder written to ./generated/
and a WARNING line in the job log. Placeholders never fail the job, but each one
needs a datasheet check before a board is made.
"""
import json
import math
import os
import re
import sys
from pathlib import Path

SHARE = Path(os.environ.get("KICAD_SHARE", "/usr/share/kicad"))
SYM_DIR = SHARE / "symbols"
FP_DIR = SHARE / "footprints"
OUT = Path("generated")


def has_symbol(lib_id: str) -> bool:
    lib, _, name = lib_id.partition(":")
    f = SYM_DIR / (lib + ".kicad_sym")
    return f.exists() and ('(symbol "' + name + '"') in f.read_text(errors="ignore")


def has_footprint(lib_id: str) -> bool:
    lib, _, name = lib_id.partition(":")
    return (FP_DIR / (lib + ".pretty") / (name + ".kicad_mod")).exists()


def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def pin_order(pins: dict) -> list:
    """Pin numbers as (number, net) pairs, numeric pins first in order."""
    return sorted(pins.items(), key=lambda kv: (0, int(kv[0])) if kv[0].isdigit() else (1, kv[0]))


def placeholder_symbol(name: str, pins: list) -> str:
    half = math.ceil(len(pins) / 2)
    left, right = pins[:half], pins[half:]
    rows = max(len(left), len(right), 1)
    top = 1.27 * rows + 1.27
    lines = [
        '(kicad_symbol_lib (version 20241209) (generator "kicad-agent")',
        f' (symbol "{name}" (in_bom yes) (on_board yes)',
        f'  (property "Reference" "U" (at 0 {top + 1.27:.2f} 0) (effects (font (size 1.27 1.27))))',
        f'  (property "Value" "{name}" (at 0 {-top - 1.27:.2f} 0) (effects (font (size 1.27 1.27))))',
        f'  (property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))',
        f'  (symbol "{name}_0_1"',
        f'   (rectangle (start -5.08 {top:.2f}) (end 5.08 {-top:.2f}) (stroke (width 0.254) (type default)) (fill (type background)))',
        '  )',
        f'  (symbol "{name}_1_1"',
    ]
    for i, (num, net) in enumerate(left):
        y = top - 1.27 - i * 2.54
        lines.append(f'   (pin passive line (at -7.62 {y:.2f} 0) (length 2.54) (name "{net}" (effects (font (size 1.27 1.27)))) (number "{num}" (effects (font (size 1.27 1.27)))))')
    for i, (num, net) in enumerate(right):
        y = top - 1.27 - i * 2.54
        lines.append(f'   (pin passive line (at 7.62 {y:.2f} 180) (length 2.54) (name "{net}" (effects (font (size 1.27 1.27)))) (number "{num}" (effects (font (size 1.27 1.27)))))')
    lines += ['  )', ' )', ')']
    return "\n".join(lines) + "\n"


def placeholder_footprint(name: str, pins: list) -> str:
    half = math.ceil(len(pins) / 2)
    left, right = pins[:half], pins[half:]
    lines = [
        f'(footprint "{name}" (version 20240108) (generator "kicad-agent") (layer "F.Cu")',
        '  (descr "PLACEHOLDER - verify pads against the datasheet")',
    ]
    for i, (num, _net) in enumerate(left):
        y = (i - (len(left) - 1) / 2) * 1.27
        lines.append(f'  (pad "{num}" smd rect (at -3.0 {y:.2f}) (size 1.0 0.6) (layers "F.Cu" "F.Paste" "F.Mask"))')
    for i, (num, _net) in enumerate(right):
        y = (i - (len(right) - 1) / 2) * 1.27
        lines.append(f'  (pad "{num}" smd rect (at 3.0 {y:.2f}) (size 1.0 0.6) (layers "F.Cu" "F.Paste" "F.Mask"))')
    lines.append(')')
    return "\n".join(lines) + "\n"


def main() -> int:
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    OUT.mkdir(exist_ok=True)
    warnings = []
    for part in spec["parts"]:
        ref = part["ref"]
        pins = pin_order(part.get("pins") or {})
        if not has_symbol(part["symbol"]):
            name = safe(part["symbol"].partition(":")[2])
            (OUT / (name + ".kicad_sym")).write_text(placeholder_symbol(name, pins), encoding="utf-8")
            warnings.append(f"WARNING {ref}: symbol {part['symbol']} not in KiCad libraries; placeholder written to generated/{name}.kicad_sym")
        if not has_footprint(part["footprint"]):
            name = safe(part["footprint"].partition(":")[2])
            (OUT / (name + ".kicad_mod")).write_text(placeholder_footprint(name, pins), encoding="utf-8")
            warnings.append(f"WARNING {ref}: footprint {part['footprint']} not in KiCad libraries; placeholder written to generated/{name}.kicad_mod")
    for w in warnings:
        print(w)
    print(f"{len(warnings)} placeholder(s) generated; verify each against its datasheet." if warnings
          else "all symbols and footprints found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
