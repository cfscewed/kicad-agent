"""Write a KiCad 9 schematic (.kicad_sch) from a spec, using library symbols.

Pages
  * Sheets are US sizes only: ANSI A (8.5x11 in) or ANSI B (11x17 in), landscape.
    One A sheet if the whole design fits under the fill limit, otherwise B sheets.
    All sheets of a design are the same size.
  * Parts are packed page by page, kept together by their spec "module" group.
    A page takes groups until its parts would cover more than FILL_LIMIT (85 %)
    of the usable drawing area (inside the border, outside the title block),
    or until the next group no longer fits; then the next page starts.
    A group is only split when it is larger than a whole page.
  * Page 1 is the root sheet; pages 2+ are sub-sheets linked from page 1.

Nets (styles from classify_nets)
  * Labels sit exactly on the pins, pointing away from the symbol body.
  * power nets and nets used on more than one page -> global labels
  * other nets -> local labels
  * Power-looking nets with no power output get one PWR_FLAG.
ERC runs later on the cluster runner, so any remaining problems show up there.
"""
import json
import math
import os
import re
import sys
import uuid
from functools import lru_cache
from pathlib import Path

from .core import classify_nets
from .parts_mcp import call_parts_tool

PIN_RE = re.compile(
    r'\(pin\s+\S+\s+\S+\s+\(at\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\)'
    r'(?:(?!\(pin\s).)*?\(number\s+"([^"]+)"',
    re.S,
)
TYPE_RE = re.compile(
    r'\(pin\s+(\S+)\s+\S+\s+\(at\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\)'
    r'(?:(?!\(pin\s).)*?\(number\s+"([^"]+)"',
    re.S,
)
EXTENDS_RE = re.compile(r'\(extends\s+"([^"]+)"\)')
HEADER_RE = re.compile(r'\(symbol\s+"([^"]+)"')
GRAPHIC_PT_RE = re.compile(r'\((?:start|end|xy|mid|center)\s+(-?[\d.]+)\s+(-?[\d.]+)\)')
PROPERTY_RE = re.compile(r'\(property\s+"[^"]*"\s+"(?:[^"\\]|\\.)*"\s+\(at[^)]*\)')
FLAG_SYMBOL = "power:PWR_FLAG"
# Nets that get a PWR_FLAG even when no power output drives them: ground, rails, and inputs.
FLAG_RE = re.compile(r"^(GND\w*|V[A-Z0-9_]*|\d+V\d*)$")

GRID = 2.54
FILL_LIMIT = 0.85            # fraction of the usable page area parts may cover
MARGIN = 12.7                # mm, border keep-out on every edge
TITLE_W, TITLE_H = 116.84, 38.1   # mm, title-block keep-out in the bottom-right corner
GAP = 5.08                   # mm, space between parts
SHEET_BAND = 20.32           # mm, band at the top of page 1 for the page-2+ sheet boxes
CHAR_W = 1.27 * 0.9          # mm, approx. width of one label character at 1.27 mm font
# KiCad paper name -> (width, height) in mm, landscape
PAPERS = [("A", 279.4, 215.9), ("B", 431.8, 279.4)]


def _uid() -> str:
    return str(uuid.uuid4())


def _q(text: str) -> str:
    """Quote a string for the S-expression format."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _snap(v: float) -> float:
    return round(round(v / GRID) * GRID, 2)


def _snap_up(v: float) -> float:
    return round(math.ceil(round(v / GRID, 6)) * GRID, 2)


def fetch_symbol(lib_id: str) -> str:
    lib, _, name = lib_id.partition(":")
    data = json.loads(call_parts_tool("get_part_source", {"kind": "symbol", "lib": lib, "name": name, "full": True}))
    src = data.get("source") or ""
    if not src:
        raise ValueError(f"no library source for {lib_id}")
    return src


@lru_cache(maxsize=None)
def _symbol_chain_cached(lib_id: str, depth: int = 0):
    text = fetch_symbol(lib_id)
    chain = [(lib_id, text)]
    m = EXTENDS_RE.search(text)
    if m and depth < 3:
        chain += list(_symbol_chain_cached(f"{lib_id.partition(':')[0]}:{m.group(1)}", depth + 1))
    return tuple(chain)


def symbol_chain(lib_id: str, depth: int = 0):
    """The symbol's source plus any base symbols it extends: [(lib_id, text), ...]."""
    return list(_symbol_chain_cached(lib_id, depth))


@lru_cache(maxsize=None)
def pin_types(lib_id: str) -> dict:
    """Pin number -> electrical type (power_in, power_out, passive, ...)."""
    types = {}
    for _, text in symbol_chain(lib_id):
        for typ, _x, _y, _angle, num in TYPE_RE.findall(text):
            types.setdefault(num, typ)
    return types


def pin_map(lib_id: str) -> dict:
    """Pin number -> connection point (x, y) in symbol coordinates."""
    return {n: (x, y) for n, (x, y, _a) in pin_geom(lib_id).items()}


@lru_cache(maxsize=None)
def pin_geom(lib_id: str) -> dict:
    """Pin number -> (x, y, angle) in symbol coordinates (y up; angle points from the pin end to the body)."""
    pins = {}
    for _, text in symbol_chain(lib_id):
        for x, y, angle, num in PIN_RE.findall(text):
            pins.setdefault(num, (float(x), float(y), int(float(angle)) % 360))
    return pins


@lru_cache(maxsize=None)
def body_box(lib_id: str):
    """(minx, miny, maxx, maxy) of the symbol's pins and graphics, symbol coordinates (y up)."""
    xs, ys = [], []
    for x, y, _a in pin_geom(lib_id).values():
        xs.append(x)
        ys.append(y)
    for _, text in symbol_chain(lib_id):
        for x, y in GRAPHIC_PT_RE.findall(PROPERTY_RE.sub("", text)):
            xs.append(float(x))
            ys.append(float(y))
    if not xs:
        return (-2.54, -2.54, 2.54, 2.54)
    return (min(xs), min(ys), max(xs), max(ys))


def _balanced(text: str, start: int) -> str:
    """The parenthesised expression starting at text[start] (string-aware)."""
    depth, i, in_str = 0, start, False
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
        i += 1
    return text[start:]


@lru_cache(maxsize=None)
def prop_layout(lib_id: str, prop: str):
    """(x, y, angle, effects) of a symbol's Reference/Value text in symbol coordinates (y up), or None."""
    for _, text in symbol_chain(lib_id):
        m = re.search(r'\(property\s+"%s"\s+"(?:[^"\\]|\\.)*"\s+\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+(-?[\d.]+))?\)'
                      % re.escape(prop), text)
        if not m:
            continue
        rest = text[m.end():]
        e = rest.find("(effects")
        nxt = rest.find("(property")
        effects = _balanced(rest, e) if e >= 0 and (nxt < 0 or e < nxt) else "(effects (font (size 1.27 1.27)))"
        effects = re.sub(r"\s*\(hide\s+yes\)|\s+hide(?=[\s)])", "", effects)
        return float(m.group(1)), float(m.group(2)), int(float(m.group(3) or 0)) % 360, effects
    return None


def _text_box(lay, text, ox=0.0, oy=0.0):
    """Approximate sheet-space box (x0, y0, x1, y1) of a property text placed with lay at origin (ox, oy)."""
    x, y, a, effects = lay
    sx, sy = ox + x, oy - y
    ln = max(1, len(text)) * CHAR_W
    hh = 1.6
    vertical = a in (90, 270)
    just_l, just_r = "left" in effects, "right" in effects
    if not vertical:
        x0 = sx if just_l else sx - ln if just_r else sx - ln / 2
        return (x0, sy - hh, x0 + ln, sy + hh)
    y0 = sy - ln if just_l else sy if just_r else sy - ln / 2
    return (sx - hh, y0, sx + hh, y0 + ln)


def flatten(lib_id: str, chain: list) -> str:
    """Return the symbol's full text with inherited pins written out, no extends.

    KiCad rejects an extends inside a schematic's lib_symbols block, so the root
    symbol's text is copied under the derived name, with its sub-symbol names renamed.
    """
    root_text = chain[-1][1]
    root_name = HEADER_RE.search(root_text).group(1)
    derived = lib_id.partition(":")[2]
    text = root_text.replace(f'(symbol "{root_name}_', f'(symbol "{derived}_')
    return HEADER_RE.sub(lambda m: f'(symbol "{derived}"', text, count=1)


def embed(lib_id: str, text: str) -> str:
    """Rename a library symbol so it can sit inside the schematic's lib_symbols block."""
    lib = lib_id.partition(":")[0]
    text = HEADER_RE.sub(lambda m: f'(symbol "{lib}:{m.group(1)}"', text, count=1)
    return EXTENDS_RE.sub(lambda m: f'(extends "{lib}:{m.group(1)}")', text)


def _lib_block(sid: str) -> str:
    chain = symbol_chain(sid)
    return embed(sid, flatten(sid, chain) if len(chain) > 1 else chain[0][1])


# ---------------------------------------------------------------- layout

def _footprint(part: dict, label_len: dict):
    """Part's drawing box with room for its labels: (minx, miny, maxx, maxy) in sheet offsets from
    the symbol origin (y down), so the part covers origin+(minx..maxx, miny..maxy)."""
    sid = part["symbol"]
    bx0, by0, bx1, by1 = body_box(sid)
    # sheet coordinates: y is flipped
    minx, maxx, miny, maxy = bx0, bx1, -by1, -by0
    used = {str(k): v for k, v in (part.get("pins") or {}).items()}
    pad = {"l": GAP, "r": GAP, "t": GAP + GRID, "b": GAP + GRID}  # ref/value text above/below
    lays = [(prop_layout(sid, "Reference"), part.get("ref", "")), (prop_layout(sid, "Value"), part.get("value", ""))]
    if all(lay for lay, _t in lays):
        pad["t"] = pad["b"] = GAP          # texts sit where the library puts them, added below
    for num, (_x, _y, a) in pin_geom(sid).items():
        net = used.get(str(num))
        ln = (label_len.get(net, 0) + 3) * CHAR_W if net else GRID
        side = {0: "l", 180: "r", 90: "b", 270: "t"}.get(a, "l")
        pad[side] = max(pad[side], ln + GAP)
    box = [minx - pad["l"], miny - pad["t"], maxx + pad["r"], maxy + pad["b"]]
    for lay, text in lays:
        if lay:
            tx0, ty0, tx1, ty1 = _text_box(lay, text)
            box = [min(box[0], tx0 - 1.27), min(box[1], ty0 - 1.27), max(box[2], tx1 + 1.27), max(box[3], ty1 + 1.27)]
    return tuple(box)


def _usable(paper):
    _n, w, h = paper
    return (w - 2 * MARGIN) * (h - 2 * MARGIN) - TITLE_W * TITLE_H


ANCHOR_PINS = 5   # parts with at least this many pins are ICs/connectors that passives attach to


def _module_of(spec):
    """ref -> module group. A small part (R, C, L, crystal, U.FL...) joins the IC it shares its most
    private net with (e.g. the capacitor on RFA_VDCC joins U2), so it is drawn next to that IC.
    Parts that only touch shared rails (3V3, GND...) keep their own module."""
    parts = spec["parts"]
    mod = {p["ref"]: ((p.get("module") or "Main").strip() or "Main") for p in parts}
    npins = {p["ref"]: len(pin_geom(p["symbol"])) for p in parts}
    anchors = [p for p in parts if npins[p["ref"]] >= ANCHOR_PINS]
    on_net = {}
    for p in parts:
        for net in set((p.get("pins") or {}).values()):
            on_net.setdefault(net, set()).add(p["ref"])
    anchor_refs = {p["ref"] for p in anchors}
    for p in parts:
        if p["ref"] in anchor_refs:
            continue
        best = None
        for net in set((p.get("pins") or {}).values()):
            if not net or FLAG_RE.match(net) and len(on_net.get(net, ())) > 4:
                continue                       # skip ground and shared rails
            owners = on_net.get(net, set()) & anchor_refs
            if len(owners) == 1 and (best is None or len(on_net[net]) < best[0]):
                best = (len(on_net[net]), next(iter(owners)))
        if best:
            mod[p["ref"]] = mod[best[1]]
    return mod


def _groups(spec):
    """Parts grouped by module (ICs first inside each group), groups in first-appearance order."""
    mod = _module_of(spec)
    npins = {p["ref"]: len(pin_geom(p["symbol"])) for p in spec["parts"]}
    order, groups = [], {}
    for part in spec["parts"]:
        g = mod[part["ref"]]
        if g not in groups:
            groups[g] = []
            order.append(g)
        groups[g].append(part)
    return [(g, sorted(groups[g], key=lambda p: -npins[p["ref"]])) for g in order]


class _Page:
    """One sheet, packed bottom-left with a skyline (keeps fill high when part sizes differ)."""

    def __init__(self, paper, top_band=0.0):
        self.paper = paper
        _n, self.w, self.h = paper
        self.x0, self.y0 = MARGIN, MARGIN + top_band
        self.sky = [[self.x0, self.y0, self.w - MARGIN - self.x0]]   # [x, y, width] segments, left to right
        self.area = 0.0
        self.cap = FILL_LIMIT * _usable(paper)
        self.items = []      # (part, origin_x, origin_y)
        self.modules = []

    def _blocked(self, left, top, right, bottom):
        if right > self.w - MARGIN + 1e-6 or bottom > self.h - MARGIN + 1e-6:
            return True
        # title block keep-out, bottom-right corner
        return right > self.w - MARGIN - TITLE_W and bottom > self.h - MARGIN - TITLE_H

    def _spot(self, box):
        """Lowest, then leftmost, grid-snapped origin where the box fits; None if nowhere."""
        minx, miny, maxx, maxy = box
        best = None
        for i, (sx, _sy, _sw) in enumerate(self.sky):
            ox = _snap_up(sx - minx)
            left, right = ox + minx, ox + maxx
            top = max((y for x, y, w in self.sky if x < right - 1e-6 and x + w > left + 1e-6), default=None)
            if top is None:                       # grid snapping pushed the box past the last segment
                continue
            oy = _snap_up(top - miny)
            if self._blocked(left, oy + miny, right, oy + maxy):
                continue
            key = (oy + miny, ox)
            if best is None or key < best[0]:
                best = (key, ox, oy)
        return None if best is None else (best[1], best[2])

    def _raise(self, left, right, new_y):
        out = []
        for x, y, w in self.sky:
            a, b = x, x + w
            if b <= left + 1e-6 or a >= right - 1e-6:
                out.append([x, y, w])
                continue
            if a < left:
                out.append([a, y, left - a])
            if b > right:
                out.append([right, y, b - right])
        out.append([left, new_y, right - left])
        out.sort()
        merged = []
        for seg in out:
            if merged and abs(merged[-1][1] - seg[1]) < 1e-6 and abs(merged[-1][0] + merged[-1][2] - seg[0]) < 1e-6:
                merged[-1][2] += seg[2]
            else:
                merged.append(seg)
        self.sky = merged

    def try_place(self, part, box, commit=True):
        """Place one part if it fits on this page; an empty page takes anything."""
        spot = self._spot(box)
        if spot is None:
            if self.items:
                return False
            spot = (_snap_up(self.x0 - box[0]), _snap_up(self.y0 - box[1]))   # oversize part on an empty page
        if commit:
            ox, oy = spot
            minx, miny, maxx, maxy = box
            self.items.append((part, ox, oy))
            self._raise(max(ox + minx, self.x0), min(ox + maxx, self.w - MARGIN), oy + maxy)
            self.area += (maxx - minx) * (maxy - miny)
        return True

    def snapshot(self):
        return ([seg[:] for seg in self.sky], self.area, len(self.items))

    def restore(self, snap):
        sky, self.area, n = snap
        self.sky = [seg[:] for seg in sky]
        del self.items[n:]


def _area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def _clusters(parts, boxes, paper):
    """A few packings of one module group (narrow/tall to wide/flat), duplicates removed."""
    _n, w, _h = paper
    widest = max(boxes[p["ref"]][2] - boxes[p["ref"]][0] for p in parts)
    side = math.sqrt(sum(_area(boxes[p["ref"]]) for p in parts))
    out, seen = [], set()
    for f in (0.0, 1.0, 1.4, 2.0, 3.0):
        width = min(w - 2 * MARGIN, max(widest, side * f))
        c = _cluster(parts, boxes, width)
        key = (round(c[0][2] - c[0][0], 1), round(c[0][3] - c[0][1], 1))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _cluster(parts, boxes, width):
    """Pack one module group into a compact block: (block box, [(part, dx, dy)]) relative to a grid origin."""
    tmp = _Page(("tmp", width + 2 * MARGIN + 2 * GRID, 1e5))   # slack for grid snapping
    tmp.cap = float("inf")
    for p in parts:
        if not tmp.try_place(p, boxes[p["ref"]]):
            tmp.w = max(tmp.w, tmp.w + boxes[p["ref"]][2] - boxes[p["ref"]][0])   # never drop a part
            tmp.sky.append([tmp.sky[-1][0] + tmp.sky[-1][2], tmp.y0, tmp.w - MARGIN - tmp.sky[-1][0] - tmp.sky[-1][2]])
            if not tmp.try_place(p, boxes[p["ref"]]):
                raise ValueError(f"could not lay out {p['ref']}")
    xs0, ys0, xs1, ys1 = [], [], [], []
    for p, ox, oy in tmp.items:
        b = boxes[p["ref"]]
        xs0.append(ox + b[0]); ys0.append(oy + b[1]); xs1.append(ox + b[2]); ys1.append(oy + b[3])
    o = MARGIN  # grid-aligned origin of the temporary page
    block = (min(xs0) - o, min(ys0) - o, max(xs1) - o, max(ys1) - o)
    return block, [(p, ox - o, oy - o) for p, ox, oy in tmp.items]


def _place_cluster(page, variants):
    """Place the variant that sits highest (then leftmost) on the page; False if none fits."""
    best = None
    for block, members in variants:
        spot = page._spot(block)
        if spot is not None:
            key = (spot[1] + block[1], spot[0] + block[0])
            if best is None or key < best[0]:
                best = (key, spot, block, members)
    if best is None:
        return False
    _k, (px, py), block, members = best
    for part, dx, dy in members:
        page.items.append((part, round(px + dx, 2), round(py + dy, 2)))
    page._raise(max(px + block[0], page.x0), min(px + block[2], page.w - MARGIN), py + block[3])
    return True


def _pack(spec, paper, boxes, band_on_first):
    pages = [_Page(paper, SHEET_BAND if band_on_first else 0.0)]
    for gname, parts in _groups(spec):
        g_area = sum(_area(boxes[p["ref"]]) for p in parts)
        variants = _clusters(parts, boxes, paper)
        page = pages[-1]
        placed = False
        for attempt in range(2):           # this page, then a fresh one
            if (not page.items or page.area + g_area <= page.cap) and _place_cluster(page, variants):
                page.area += g_area
                page.modules.append(gname)
                placed = True
                break
            if not page.items:
                break                      # does not fit even on an empty page
            page = _Page(paper)
            pages.append(page)
        if placed:
            continue
        # A group bigger than a whole page spills over part by part.
        page.modules.append(gname)
        for p in parts:
            box = boxes[p["ref"]]
            if page.items and (page.area + _area(box) > page.cap or not page.try_place(p, box, commit=False)):
                page = _Page(paper)
                pages.append(page)
                page.modules.append(gname)
            page.try_place(p, box)
    pages = [pg for pg in pages if pg.items]
    placed = {p["ref"] for pg in pages for p, _x, _y in pg.items}
    missing = [p["ref"] for p in spec["parts"] if p["ref"] not in placed]
    if missing:
        raise ValueError(f"schematic layout left out {missing}")
    return pages


def layout(spec, label_len):
    """Choose the paper and pack all parts: returns (paper, pages)."""
    boxes = {p["ref"]: _footprint(p, label_len) for p in spec["parts"]}
    total = sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes.values())
    small, big = PAPERS
    if total <= FILL_LIMIT * _usable(small):
        pages = _pack(spec, small, boxes, False)
        if len(pages) == 1:
            return small, pages
    pages = _pack(spec, big, boxes, False)
    if len(pages) > 1:                     # leave room on page 1 for the sheet boxes
        pages = _pack(spec, big, boxes, True)
    return big, pages


# ---------------------------------------------------------------- writing

def _label(kind, net, x, y, pin_angle):
    """A label on a pin, pointing away from the symbol body."""
    angle = {0: 180, 180: 0, 90: 270, 270: 90}.get(pin_angle, 0)
    if kind == "global_label":
        just = "right" if angle in (180, 270) else "left"
        return (f"  (global_label {_q(net)} (shape passive) (at {x} {y} {angle}) "
                f"(effects (font (size 1.27 1.27)) (justify {just})) (uuid {_q(_uid())}))")
    just = "right bottom" if angle in (180, 270) else "left bottom"
    return (f"  (label {_q(net)} (at {x} {y} {angle}) "
            f"(effects (font (size 1.27 1.27)) (justify {just})) (uuid {_q(_uid())}))")


def _symbol_instance(lib_id, ref, value, fp, x0, y0, pins, project, path, in_bom=True, extra=None, unfitted=False):
    dnp = "yes" if unfitted or re.match(r"(DNP|DNF|not fitted)\b", str(value), re.I) else "no"      # plan-fix v1.7: not fitted, not in the BOM
    bom = "yes" if in_bom and dnp == "no" else "no"
    hide = " (hide yes)" if ref.startswith("#") else ""

    def prop(name, text, dy):
        lay = None if ref.startswith("#") else prop_layout(lib_id, name)
        if lay:
            x, y, a, effects = lay
            return (f'    (property "{name}" {_q(text)} (at {round(x0 + x, 2)} {round(y0 - y, 2)} {a}) {effects})')
        return f'    (property "{name}" {_q(text)} (at {x0} {round(y0 + dy, 2)} 0) (effects (font (size 1.27 1.27)){hide}))'

    out = [
        f'  (symbol (lib_id {_q(lib_id)}) (at {x0} {y0} 0) (unit 1)',
        f"    (exclude_from_sim no) (in_bom {bom}) (on_board yes) (dnp {dnp})",
        f"    (uuid {_q(_uid())})",
        prop("Reference", ref, -5.08),
        prop("Value", value, 5.08),
        f'    (property "Footprint" {_q(fp)} (at {x0} {y0} 0) (effects (font (size 1.27 1.27)) (hide yes)))',
    ]
    out += [f'    (property "{k}" {_q(str(v))} (at {x0} {y0} 0) (effects (font (size 1.27 1.27)) (hide yes)))'
            for k, v in (extra or {}).items() if v]   # bom_pn v1: MPN / Manufacturer / DigiKey / LCSC fields
    out += [f"    (pin {_q(num)} (uuid {_q(_uid())}))" for num in sorted(pins, key=lambda k: (not k.isdigit(), k))]
    out += [f"    (instances (project {_q(project)} (path {_q(path)} (reference {_q(ref)}) (unit 1))))", "  )"]
    return out


def build_pages(spec: dict) -> dict:
    """Return {file name: schematic text}; the first entry is the root sheet (page 1).

    schematic_draw draws it with wires, supply symbols and a titled frame per module, and checks its own netlist.
    If it cannot draw a design, the plain drawing below (a net name on every pin) is used instead.
    KICAD_AGENT_PLAIN_SCHEMATIC=1 asks for the plain drawing."""
    if os.environ.get("KICAD_AGENT_PLAIN_SCHEMATIC") != "1":
        try:
            from .schematic_draw import build as draw
            return draw(spec)
        except Exception as e:  # a plain schematic is better than none
            print(f"[schematic] drawn the plain way, with a net name on every pin: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    return plain_pages(spec)


def plain_pages(spec: dict) -> dict:
    """Every pin gets its net name, nothing is wired."""
    name = spec["name"]
    cls = classify_nets(spec)
    sid_by_ref = {p["ref"]: p["symbol"] for p in spec["parts"]}
    label_len = {net: len(net) for net in cls}
    paper, pages = layout(spec, label_len)

    root_uuid = _uid()
    sheet_uuids = [None] + [_uid() for _ in pages[1:]]
    files = [f"{name}.kicad_sch"] + [f"{name}_p{i + 1}.kicad_sch" for i in range(1, len(pages))]
    paths = ["/" + root_uuid] + [f"/{root_uuid}/{u}" for u in sheet_uuids[1:]]

    page_of = {}
    origin = {}
    for i, page in enumerate(pages):
        for part, ox, oy in page.items:
            page_of[part["ref"]] = i
            origin[part["ref"]] = (ox, oy)

    def endpoint(ref, pin):
        if ref not in origin:
            raise ValueError(f"{ref} missing from the placed parts")
        geom = pin_geom(sid_by_ref[ref])
        if pin not in geom:
            raise ValueError(f"{ref} pin {pin} is not on the symbol")
        px, py, a = geom[pin]
        ox, oy = origin[ref]
        return round(ox + px, 2), round(oy - py, 2), a

    def wants_flag(net, info):
        """Power-looking nets get a PWR_FLAG unless a power output pin already drives them."""
        if not (info["style"] == "power" or FLAG_RE.match(net)):
            return False
        return not any(pin_types(sid_by_ref[p["ref"]]).get(str(p["pin"])) == "power_out" for p in info["pins"])

    flag_pin = None
    if any(wants_flag(n, i) for n, i in cls.items()):
        fp = pin_map(FLAG_SYMBOL)
        if "1" not in fp:
            raise ValueError(f"{FLAG_SYMBOL} has no pin 1 in the library")
        flag_pin = fp["1"]

    body = [[] for _ in pages]           # per-page items after lib_symbols
    libs = [dict() for _ in pages]       # per-page lib_symbols

    for i, page in enumerate(pages):
        for part, ox, oy in page.items:
            sid = part["symbol"]
            libs[i].setdefault(sid, _lib_block(sid))
            pins = pin_geom(sid)
            body[i] += _symbol_instance(sid, part["ref"], part.get("value", ""), part.get("footprint", ""),
                                        ox, oy, pins, name, paths[i],
                                        extra={"MPN": part.get("mpn"), "Manufacturer": part.get("manufacturer"),
                                               "DigiKey": part.get("digikey"), "LCSC": part.get("lcsc")},
                                        unfitted=bool(part.get("dnp")))
            used = {str(k) for k in part.get("pins", {})}
            for num, (px, py, _a) in pins.items():
                if str(num) not in used:
                    body[i].append(f"  (no_connect (at {round(ox + px, 2)} {round(oy - py, 2)}) (uuid {_q(_uid())}))")

    flag_n = 0
    for net, info in sorted(cls.items()):
        pts = [(page_of[p["ref"]],) + endpoint(p["ref"], str(p["pin"])) for p in info["pins"]]
        on_pages = {pg for pg, *_ in pts}
        kind = "global_label" if info["style"] == "power" or len(on_pages) > 1 else "label"
        for pg, x, y, a in pts:
            body[pg].append(_label(kind, net, x, y, a))
        if wants_flag(net, info) and pts:
            # Flag the last pin: the first pin of a rail is often the regulator's output,
            # and a PWR_FLAG on an output pin makes ERC report a conflict.
            flag_n += 1
            pg, ex, ey, _a = pts[-1]
            libs[pg].setdefault(FLAG_SYMBOL, _lib_block(FLAG_SYMBOL))
            fx, fy = round(ex - flag_pin[0], 2), round(ey + flag_pin[1], 2)
            body[pg] += _symbol_instance(FLAG_SYMBOL, f"#FLG{flag_n:04d}", "PWR_FLAG", "", fx, fy,
                                         {"1": None}, name, paths[pg], in_bom=False)

    # page 1: boxes linking to pages 2+
    for i in range(1, len(pages)):
        x, y, w, h = _snap(MARGIN + (i - 1) * 60.96), _snap(MARGIN + 2.54), 50.8, 12.7
        mods = ", ".join(pages[i].modules)[:60]
        body[0] += [
            f"  (sheet (at {x} {y}) (size {w} {h}) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no)",
            "    (stroke (width 0.1524) (type solid)) (fill (color 0 0 0 0.0000))",
            f"    (uuid {_q(sheet_uuids[i])})",
            f'    (property "Sheetname" {_q(f"Page {i + 1}: {mods}")} (at {x} {round(y - 0.71, 2)} 0) '
            "(effects (font (size 1.27 1.27)) (justify left bottom)))",
            f'    (property "Sheetfile" {_q(files[i])} (at {x} {round(y + h + 0.59, 2)} 0) '
            "(effects (font (size 1.27 1.27)) (justify left top)))",
            f'    (instances (project {_q(name)} (path {_q(paths[0])} (page {_q(str(i + 1))}))))',
            "  )",
        ]

    texts = {}
    for i in range(len(pages)):
        mods = ", ".join(pages[i].modules)
        head = [
            "(kicad_sch",
            "  (version 20250114)",
            '  (generator "kicad-agent")',
            '  (generator_version "0.2")',
            f"  (uuid {_q(root_uuid if i == 0 else _uid())})",
            f'  (paper "{paper[0]}")',
            f"  (title_block (title {_q(name)}) (comment 1 {_q(f'Page {i + 1} of {len(pages)}: {mods}')}))",
            "  (lib_symbols",
        ]
        head += ["    " + line for block in libs[i].values() for line in block.splitlines()]
        head.append("  )")
        tail = ['  (sheet_instances', '    (path "/" (page "1"))', "  )"] if i == 0 else []
        texts[files[i]] = "\n".join(head + body[i] + tail + [")"]) + "\n"
    return texts


def build(spec: dict) -> str:
    """Return the root sheet's text (page 1). Multi-page designs: use build_pages / write_schematic."""
    return next(iter(build_pages(spec).values()))


def write_schematic(spec: dict, folder: Path) -> Path:
    """Write <name>.kicad_sch (page 1) plus <name>_p2.. sub-sheets into the folder; return page 1's path."""
    folder.mkdir(parents=True, exist_ok=True)
    texts = build_pages(spec)
    for stale in folder.glob(f"{spec['name']}_p*.kicad_sch"):   # pages from an earlier, longer layout
        if stale.name not in texts:
            stale.unlink()
    for fname, text in texts.items():
        (folder / fname).write_text(text, encoding="utf-8")
    return folder / next(iter(texts))
