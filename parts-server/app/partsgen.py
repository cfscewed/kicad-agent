"""Generate KiCad symbols and footprints from simple structured specs (so an LLM never writes S-expressions).

Output is KiCad 7 format (symbol lib 20220914, footprint 20221018); `kicad-cli ... upgrade` in the KiCad 9
CI image converts it to the current format when the part is checked/saved.
"""
import math
import re

PIN_TYPES = {"input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified",
             "power_in", "power_out", "open_collector", "open_emitter", "no_connect"}
PIN_ALIASES = {"in": "input", "out": "output", "io": "bidirectional", "bidir": "bidirectional", "inout": "bidirectional",
               "power": "power_in", "pwr": "power_in", "gnd": "power_in", "supply": "power_in", "nc": "no_connect",
               "tristate": "tri_state", "oc": "open_collector", "od": "open_collector", "open_drain": "open_collector",
               "analog": "passive", "pass": "passive"}
GRID = 2.54


def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _f(x):
    return f"{round(x, 4):g}"


def _snap(x, g=GRID):
    return math.ceil(x / g - 1e-9) * g


def norm_pin_type(t):
    t = (t or "passive").strip().lower().replace("-", "_").replace(" ", "_")
    t = PIN_ALIASES.get(t, t)
    return t if t in PIN_TYPES else "passive"


def make_symbol(name, pins, reference="U", value=None, footprint="", datasheet="", description="", keywords="",
                mpn="", manufacturer="", extra_fields=None):
    """pins: [{"number": "1", "name": "VDD", "type": "power_in", "side": "left|right|top|bottom"}]"""
    if not re.match(r"^[A-Za-z0-9_.+\-]+$", name or ""):
        raise ValueError("symbol name: letters, digits, _ . + - only")
    if not pins:
        raise ValueError("pins list is empty")
    norm = []
    for i, p in enumerate(pins):
        num = str(p.get("number", i + 1)).strip()
        pname = str(p.get("name") or "~").strip() or "~"
        side = (p.get("side") or "").lower()
        norm.append({"number": num, "name": pname, "type": norm_pin_type(p.get("type")), "side": side,
                     "hidden": bool(p.get("hidden"))})
    # auto-place pins without a side: power/inputs left, outputs right, rest split
    for p in norm:
        if p["side"] not in ("left", "right", "top", "bottom"):
            p["side"] = ("left" if p["type"] in ("input", "power_in") else
                         "right" if p["type"] in ("output", "power_out", "open_collector", "tri_state") else "")
    unplaced = [p for p in norm if not p["side"]]
    nl = sum(p["side"] == "left" for p in norm); nr = sum(p["side"] == "right" for p in norm)
    for p in unplaced:
        if nl <= nr:
            p["side"] = "left"; nl += 1
        else:
            p["side"] = "right"; nr += 1
    sides = {s: [p for p in norm if p["side"] == s] for s in ("left", "right", "top", "bottom")}
    nums = [p["number"] for p in norm]
    dup = sorted({n for n in nums if nums.count(n) > 1})
    if dup:
        raise ValueError(f"duplicate pin numbers: {dup}")

    cw = 0.85  # rough char width at 1.27 mm text
    lw = max([len(p["name"]) for p in sides["left"]] or [0]) * cw
    rw = max([len(p["name"]) for p in sides["right"]] or [0]) * cw
    tw = max(len(sides["top"]), len(sides["bottom"])) * GRID
    W = max(_snap(lw + rw + 2.54 + 2.54), _snap(tw + 2.54), 7.62)
    rows = max(len(sides["left"]), len(sides["right"]), 1)
    th = max([len(p["name"]) for p in sides["top"] + sides["bottom"]] or [0]) * cw
    H = max(_snap(rows * GRID + GRID), _snap(2 * th + 5.08) if (sides["top"] or sides["bottom"]) else 0, 5.08)
    top, bot, lft, rgt = H / 2, -H / 2, -W / 2, W / 2
    L = 2.54

    def column(n, start):
        return [start - i * GRID for i in range(n)]
    pin_lines = []
    ys_l = column(len(sides["left"]), _snap(top - GRID / 2, 1.27) - (1.27 if (len(sides["left"]) % 2 == 0) else 0))
    ys_r = column(len(sides["right"]), _snap(top - GRID / 2, 1.27) - (1.27 if (len(sides["right"]) % 2 == 0) else 0))
    # re-centre each column on the grid
    def centred(n):
        return [((n - 1) / 2 - i) * GRID for i in range(n)]
    ys_l, ys_r = centred(len(sides["left"])), centred(len(sides["right"]))
    xs_t, xs_b = centred(len(sides["top"])), centred(len(sides["bottom"]))
    placed = []
    for p, y in zip(sides["left"], ys_l):
        placed.append((p, lft - L, y, 0))
    for p, y in zip(sides["right"], ys_r):
        placed.append((p, rgt + L, y, 180))
    for p, x in zip(sides["top"], [-v for v in xs_t]):
        placed.append((p, x, top + L, 270))
    for p, x in zip(sides["bottom"], [-v for v in xs_b]):
        placed.append((p, x, bot - L, 90))
    font = "(effects (font (size 1.27 1.27)))"
    for p, x, y, a in placed:
        pin_lines.append(f'      (pin {p["type"]} line (at {_f(x)} {_f(y)} {a}) (length {_f(L)}){" hide" if p["hidden"] else ""}\n'
                         f'        (name {_q(p["name"])} {font})\n        (number {_q(p["number"])} {font})\n      )')
    ry = top + (L + 1.27 if sides["top"] else 1.27)
    vy = bot - (L + 1.27 if sides["bottom"] else 1.27)
    props = [("Reference", reference, lft if sides["top"] else 0, ry, False), ("Value", value or name, lft if sides["bottom"] else 0, vy, False),
             ("Footprint", footprint, 0, vy - 2.54, True), ("Datasheet", datasheet or "~", 0, vy - 5.08, True),
             ("ki_description", description, 0, 0, True), ("ki_keywords", keywords, 0, 0, True)]
    if mpn:
        props.append(("MPN", mpn, 0, 0, True))
    if manufacturer:
        props.append(("Manufacturer", manufacturer, 0, 0, True))
    for k, v in (extra_fields or {}).items():
        if re.match(r"^[A-Za-z0-9_ ]+$", k):
            props.append((k, v, 0, 0, True))
    pl = "\n".join(f'    (property {_q(k)} {_q(v)} (id {i}) (at {_f(x)} {_f(y)} 0)\n      (effects (font (size 1.27 1.27)){" (justify left)" if (x < 0 and not h) else ""}{" hide" if h else ""}))'
                   for i, (k, v, x, y, h) in enumerate(props))
    sym = (f'  (symbol {_q(name)} (pin_names (offset 0.254)) (in_bom yes) (on_board yes)\n{pl}\n'
           f'    (symbol {_q(name + "_0_1")}\n      (rectangle (start {_f(lft)} {_f(top)}) (end {_f(rgt)} {_f(bot)})\n'
           f'        (stroke (width 0.254) (type default)) (fill (type background)))\n    )\n'
           f'    (symbol {_q(name + "_1_1")}\n' + "\n".join(pin_lines) + "\n    )\n  )")
    summary = {"name": name, "pins": len(placed), "body_mm": [round(W, 2), round(H, 2)],
               "sides": {s: [f'{p["number"]}:{p["name"]}({p["type"]})' for p in sides[s]] for s in sides if sides[s]}}
    return sym, summary


def wrap_symbol_lib(blocks):
    return '(kicad_symbol_lib (version 20220914) (generator clusterhub)\n' + "\n".join(blocks) + "\n)\n"


# ------------------------------------------------------------------ footprints
def make_footprint(name, pads, description="", tags="", body_w=None, body_h=None, smd=None, courtyard_margin=0.25):
    """pads: [{"number": "1", "x": -0.95, "y": 0, "w": 1.1, "h": 0.6, "type": "smd|thru_hole|np_thru_hole",
               "shape": "roundrect|rect|circle|oval", "drill": 0.8, "rotation": 0}]  (mm, origin = part centre)"""
    if not re.match(r"^[A-Za-z0-9_.+\-]+$", name or ""):
        raise ValueError("footprint name: letters, digits, _ . + - only")
    if not pads:
        raise ValueError("pads list is empty")
    P = []
    for i, p in enumerate(pads):
        t = (p.get("type") or ("thru_hole" if p.get("drill") else "smd")).lower().replace("tht", "thru_hole")
        if t not in ("smd", "thru_hole", "np_thru_hole"):
            raise ValueError(f"pad {p.get('number')}: type must be smd, thru_hole or np_thru_hole")
        w, h = float(p["w"]), float(p.get("h", p["w"]))
        if w <= 0 or h <= 0:
            raise ValueError(f"pad {p.get('number')}: w/h must be > 0")
        shape = (p.get("shape") or ("roundrect" if t == "smd" else "circle")).lower()
        if shape not in ("roundrect", "rect", "circle", "oval"):
            shape = "roundrect"
        d = p.get("drill")
        if t != "smd" and not d:
            raise ValueError(f"pad {p.get('number')}: thru_hole pads need drill (mm)")
        rot = float(p.get("rotation", 0) or 0)
        ew, eh = (h, w) if round(rot) % 180 == 90 else (w, h)
        P.append({"number": str(p.get("number", i + 1)) if t != "np_thru_hole" else "", "x": float(p["x"]), "y": float(p["y"]),
                  "w": w, "h": h, "ew": ew, "eh": eh, "type": t, "shape": shape, "drill": d, "rot": rot})
    # overlap check (different pad numbers only)
    problems = []
    for i, a in enumerate(P):
        for b in P[i + 1:]:
            if a["number"] and a["number"] == b["number"]:
                continue
            if abs(a["x"] - b["x"]) < (a["ew"] + b["ew"]) / 2 - 1e-6 and abs(a["y"] - b["y"]) < (a["eh"] + b["eh"]) / 2 - 1e-6:
                problems.append(f"pads {a['number'] or 'NPTH'} and {b['number'] or 'NPTH'} overlap")
    if smd is None:
        smd = all(p["type"] == "smd" for p in P)
    px0 = min(p["x"] - p["ew"] / 2 for p in P); px1 = max(p["x"] + p["ew"] / 2 for p in P)
    py0 = min(p["y"] - p["eh"] / 2 for p in P); py1 = max(p["y"] + p["eh"] / 2 for p in P)
    bw = float(body_w) if body_w else None; bh = float(body_h) if body_h else None
    bx0, bx1 = (-bw / 2, bw / 2) if bw else (px0, px1)
    by0, by1 = (-bh / 2, bh / 2) if bh else (py0, py1)
    m = float(courtyard_margin)
    cx0, cx1 = round(math.floor((min(px0, bx0) - m) * 100) / 100, 2), round(math.ceil((max(px1, bx1) + m) * 100) / 100, 2)
    cy0, cy1 = round(math.floor((min(py0, by0) - m) * 100) / 100, 2), round(math.ceil((max(py1, by1) + m) * 100) / 100, 2)

    def rect(layer, x0, y0, x1, y1, w):
        return "\n".join(f'  (fp_line (start {_f(a)} {_f(b)}) (end {_f(c)} {_f(d)}) (stroke (width {w}) (type solid)) (layer "{layer}"))'
                         for a, b, c, d in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)))
    # silkscreen: body outline pushed out 0.11 mm, keeping only segments >= 0.2 mm clear of every pad
    so = 0.11
    sx0, sx1, sy0, sy1 = bx0 - so, bx1 + so, by0 - so, by1 + so
    clear = 0.2 + 0.06

    def blocked(x, y):
        return any(abs(x - p["x"]) < p["ew"] / 2 + clear and abs(y - p["y"]) < p["eh"] / 2 + clear for p in P)
    silk = []
    for (a, b), (c, d) in (((sx0, sy0), (sx1, sy0)), ((sx1, sy0), (sx1, sy1)), ((sx1, sy1), (sx0, sy1)), ((sx0, sy1), (sx0, sy0))):
        n = max(2, int(math.hypot(c - a, d - b) / 0.05))
        run = None
        for k in range(n + 1):
            x, y = a + (c - a) * k / n, b + (d - b) * k / n
            if not blocked(x, y):
                run = run or (x, y); end = (x, y)
            elif run:
                if math.hypot(end[0] - run[0], end[1] - run[1]) >= 0.3:
                    silk.append((run, end))
                run = None
        if run and math.hypot(end[0] - run[0], end[1] - run[1]) >= 0.3:
            silk.append((run, end))
    p1 = next((p for p in P if p["number"] == "1"), None)
    pin1 = ""
    if p1:  # small silk dot outside the courtyard-side of pad 1
        dx = -1 if p1["x"] <= 0 else 1
        mx = p1["x"] + dx * (p1["ew"] / 2 + 0.45)
        my = p1["y"] if abs(p1["y"]) > 0.01 or True else 0
        pin1 = f'  (fp_circle (center {_f(mx)} {_f(my)}) (end {_f(mx + 0.12)} {_f(my)}) (stroke (width 0.24) (type solid)) (fill solid) (layer "F.SilkS"))'
        fab_chamfer = min(1.0, (bx1 - bx0) * 0.25, (by1 - by0) * 0.25)
    else:
        fab_chamfer = 0
    lines = [f'(footprint {_q(name)} (version 20221018) (generator clusterhub)', '  (layer "F.Cu")']
    if description:
        lines.append(f'  (descr {_q(description)})')
    if tags:
        lines.append(f'  (tags {_q(tags)})')
    lines.append(f'  (attr {"smd" if smd else "through_hole"})')
    lines.append(f'  (fp_text reference "REF**" (at 0 {_f(cy0 - 0.9)}) (layer "F.SilkS")\n    (effects (font (size 1 1) (thickness 0.15))))')
    lines.append(f'  (fp_text value {_q(name)} (at 0 {_f(cy1 + 0.9)}) (layer "F.Fab")\n    (effects (font (size 1 1) (thickness 0.15))))')
    lines.append(f'  (fp_text user "${{REFERENCE}}" (at 0 0) (layer "F.Fab")\n    (effects (font (size {_f(min(1, max(0.3, (bx1 - bx0) * 0.25)))} {_f(min(1, max(0.3, (bx1 - bx0) * 0.25)))}) (thickness 0.08))))')
    lines += [f'  (fp_line (start {_f(a[0])} {_f(a[1])}) (end {_f(b[0])} {_f(b[1])}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))' for a, b in silk]
    if pin1:
        lines.append(pin1)
    lines.append(rect("F.CrtYd", cx0, cy0, cx1, cy1, 0.05))
    lines.append(rect("F.Fab", bx0, by0, bx1, by1, 0.1))
    for p in P:
        at = f'(at {_f(p["x"])} {_f(p["y"])}{" " + _f(p["rot"]) if p["rot"] else ""})'
        if p["type"] == "smd":
            layers = '(layers "F.Cu" "F.Paste" "F.Mask")'
            extra = " (roundrect_rratio 0.25)" if p["shape"] == "roundrect" else ""
            lines.append(f'  (pad {_q(p["number"])} smd {p["shape"]} {at} (size {_f(p["w"])} {_f(p["h"])}) {layers}{extra})')
        else:
            shape = "rect" if (p["number"] == "1" and p["type"] == "thru_hole" and p["shape"] in ("circle", "roundrect")) else p["shape"]
            shape = "circle" if shape == "roundrect" and p["type"] == "np_thru_hole" else shape
            layers = '(layers "*.Cu" "*.Mask")' if p["type"] == "thru_hole" else '(layers "*.Cu" "*.Mask")'
            lines.append(f'  (pad {_q(p["number"])} {p["type"]} {shape} {at} (size {_f(p["w"])} {_f(p["h"])}) (drill {_f(float(p["drill"]))}) {layers})')
    lines.append(")")
    summary = {"name": name, "pads": len(P), "smd": smd, "pad_numbers": sorted({p["number"] for p in P if p["number"]},
                                                                               key=lambda s: (len(s), s)),
               "courtyard_mm": [cx0, cy0, cx1, cy1], "body_mm": [round(bx1 - bx0, 3), round(by1 - by0, 3)],
               "problems": problems}
    return "\n".join(lines) + "\n", summary
