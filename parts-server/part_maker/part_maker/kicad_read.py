"""Read pins from KiCad symbol libraries and pads from footprints."""
import os
import re

from . import sexpr


def symbol_names(path_or_text):
    tree = sexpr.parse(_text(path_or_text))
    root = sexpr.first(tree, "kicad_symbol_lib") or tree
    return [s[1] for s in sexpr.find(root, "symbol")]


def symbol_pins(path_or_text, name):
    """[{number, name, type, style, x, y, rot, hidden}] of a top-level symbol (follows 'extends')."""
    tree = sexpr.parse(_text(path_or_text))
    root = sexpr.first(tree, "kicad_symbol_lib") or tree
    syms = {s[1]: s for s in sexpr.find(root, "symbol")}
    if name not in syms:
        raise KeyError(f"symbol {name!r} not found (have: {', '.join(syms)})")
    sym = syms[name]
    ext = sexpr.first(sym, "extends")
    if ext:
        sym = syms[ext[1]]
    pins = []

    def walk(n):
        for x in n:
            if isinstance(x, list) and x:
                if x[0] == "pin":
                    at = sexpr.first(x, "at") or ["at", 0, 0, 0]
                    hid = "hide" in x or any(isinstance(h, list) and h[:2] == ["hide", "yes"] for h in x)
                    pins.append({"number": (sexpr.first(x, "number") or ["", ""])[1],
                                 "name": (sexpr.first(x, "name") or ["", ""])[1],
                                 "type": x[1], "style": x[2] if len(x) > 2 and isinstance(x[2], str) else "line",
                                 "x": float(at[1]), "y": float(at[2]), "rot": float(at[3]) if len(at) > 3 else 0.0,
                                 "hidden": hid})
                else:
                    walk(x)
    walk(sym)
    return pins


def symbol_props(path_or_text, name):
    tree = sexpr.parse(_text(path_or_text))
    root = sexpr.first(tree, "kicad_symbol_lib") or tree
    sym = next(s for s in sexpr.find(root, "symbol") if s[1] == name)
    return {p[1]: p[2] for p in sexpr.find(sym, "property") if len(p) > 2}


def footprint_pads(path_or_text):
    """{'name', 'pads': {number: {type, w, h, x, y}}, 'ep': number or None}. NPTH and unnumbered pads skipped."""
    tree = sexpr.parse(_text(path_or_text))
    fp = next((x for x in tree if isinstance(x, list) and x and x[0] in ("footprint", "module")), [])
    pads = {}
    for p in sexpr.find(fp, "pad"):
        num, typ = p[1], p[2]
        if not num or typ == "np_thru_hole":
            continue
        at = sexpr.first(p, "at") or ["at", 0, 0]
        size = sexpr.first(p, "size") or ["size", 0, 0]
        w, h = float(size[1]), float(size[2])
        prev = pads.get(num)
        if prev is None or w * h > prev["w"] * prev["h"]:
            pads[num] = {"type": typ, "w": w, "h": h, "x": float(at[1]), "y": float(at[2])}
    name = fp[1] if len(fp) > 1 else ""
    return {"name": name, "pads": pads, "ep": exposed_pad(name, pads)}


def exposed_pad(fp_name, pads):
    """Pad number of the exposed/thermal pad, if the footprint has one."""
    if not pads:
        return None
    if re.search(r"(^|[_-])\d*EP|ThermalPad|EPAD|PowerPAD", fp_name or "", re.I):
        big = max(pads, key=lambda n: pads[n]["w"] * pads[n]["h"])
        p = pads[big]
        if abs(p["x"]) < 0.5 and abs(p["y"]) < 0.5:
            return big
        nums = sorted((int(n) for n in pads if n.isdigit()), reverse=True)
        return str(nums[0]) if nums else big
    # no name hint: a large centred pad is still an EP
    big = max(pads, key=lambda n: pads[n]["w"] * pads[n]["h"])
    areas = sorted(v["w"] * v["h"] for v in pads.values())
    p = pads[big]
    if len(pads) > 4 and abs(p["x"]) < 0.3 and abs(p["y"]) < 0.3 and p["w"] * p["h"] > 4 * areas[len(areas) // 2]:
        return big
    return None


def _text(path_or_text):
    if "\n" not in path_or_text and os.path.isfile(path_or_text):
        return open(path_or_text, encoding="utf-8", errors="replace").read()
    return path_or_text
