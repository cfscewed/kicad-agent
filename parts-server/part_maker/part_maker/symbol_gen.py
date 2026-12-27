"""Generate a KiCad 9 symbol block from a pin list. Layout is code, not model:

  power (power_in / power_out)       top,    names inside the body, same-name pins stacked
  ground                             bottom, same-name pins stacked
  inputs, analog/passive, NC         left
  outputs, bidirectional, OD         right
Within a side, pins keep datasheet order but bus members (DIO5..DIO11, D0..D7) stay together.
Pin ends sit on a 2.54 mm grid. Stacked extras are hidden passive pins (KiCad library convention).
"""
import datetime
import re

from .sexpr import q
from . import VERSION

GRID = 2.54
PIN_LEN = 2.54
CHAR_W = 1.0           # approx width of a 1.27 mm font character
LEFT_ROLES = ("input", "passive", "nc", "other")
RIGHT_ROLES = ("output", "bidir")


def _natkey(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(s))]


def _snap_up(v):
    return GRID * -(-v // GRID)


def _bus_order(pins):
    """Datasheet order, but pins sharing a base name (DIO5, DIO6...) are pulled together and sorted."""
    base = lambda n: re.sub(r"\d+$", "", n.upper()) or n.upper()  # noqa: E731
    first = {}
    for i, p in enumerate(pins):
        first.setdefault(base(p.name), i)
    return sorted(pins, key=lambda p: (first[base(p.name)], _natkey(p.name), _natkey(p.number)))


def _stack(pins):
    """[(visible_pin, [stacked extras])] grouping same-name pins (not NC)."""
    groups, order = {}, []
    for p in pins:
        k = p.name.upper()
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(p)
    out = []
    for k in order:
        g = sorted(groups[k], key=lambda p: _natkey(p.number))
        out.append((g[0], g[1:]))
    return out


def layout(pins):
    by_num_order = sorted(pins, key=lambda p: _natkey(p.number))
    top = [p for p in by_num_order if p.role == "power"]
    bottom = [p for p in by_num_order if p.role == "ground"]
    left = _bus_order([p for p in by_num_order if p.role in LEFT_ROLES])
    right = _bus_order([p for p in by_num_order if p.role in RIGHT_ROLES])
    # power_in before power_out on top, then by name
    top = sorted(top, key=lambda p: (p.type != "power_in", by_num_order.index(p)))
    top_g, bot_g = _stack(top), _stack(bottom)
    left_order = {"input": 0, "other": 1, "passive": 2, "nc": 3}
    right_order = {"output": 0, "bidir": 1}
    left = sorted(left, key=lambda p: (left_order.get(p.role, 9), left.index(p)))
    right = sorted(right, key=lambda p: (right_order.get(p.role, 9), right.index(p)))
    # only balance a badly lopsided symbol, and move whole same-prefix blocks of analog pins
    while len(left) - len(right) > 8 and left[-1].role in ("passive", "nc"):
        pre = left[-1].name[:2].upper()
        block = [p for p in left if p.role == left[-1].role and p.name[:2].upper() == pre]
        if len(left) - len(block) < len(right) + len(block) - 2:
            break
        left = [p for p in left if p not in block]
        right += block

    # MCUs: dozens of bidirectional port pins all land on the right - move whole ports (PA, PB...) to the left
    def port(p):
        m = re.match(r"^P([A-Z])\d", p.name.upper())
        return m.group(1) if m else None
    ports = sorted({port(p) for p in right if port(p)})
    if len(right) - len(left) > 8 and len(ports) >= 2:
        groups = {pt: [p for p in right if port(p) == pt] for pt in ports}
        right = [p for p in right if not port(p)]
        for pt in sorted(ports, key=lambda x: (-len(groups[x]), x)):     # biggest port to the shorter side
            (left if len(left) <= len(right) else right).extend(groups[pt])
        if abs(len(left) - len(right)) > 8:                               # still lopsided: split one port in half
            big, small = (left, right) if len(left) > len(right) else (right, left)
            pt = max({port(p) for p in big if port(p)}, key=lambda x: len(groups[x]))
            half = sorted(groups[pt], key=lambda p: _natkey(p.name))[len(groups[pt]) // 2:]
            big[:] = [p for p in big if p not in half]
            small.extend(half)
        key = lambda p: (0 if port(p) else 1, port(p) or "", _natkey(p.name))  # noqa: E731
        left, right = sorted(left, key=key), sorted(right, key=key)
    lname = max([len(p.name) for p in left] + [0])
    rname = max([len(p.name) for p in right] + [0])
    tname = max([len(v.name) for v, _ in top_g] + [0])
    bname = max([len(v.name) for v, _ in bot_g] + [0])
    # wide enough that the top/bottom pin row fits between the left and right pin names
    span = max(len(top_g), len(bot_g)) * GRID
    width = max(_snap_up((lname + rname) * CHAR_W + span + 2 * GRID), 4 * GRID)
    if (width / GRID) % 2:
        width += GRID
    rows = max(len(left), len(right), 1)
    height = max(_snap_up((rows + 1) * GRID), _snap_up((tname + bname) * CHAR_W + 2 * GRID), 4 * GRID)
    if (height / GRID) % 2:
        height += GRID
    x0, x1 = -width / 2, width / 2
    y_top, y_bot = height / 2, -height / 2
    placed = []

    def col(group, y_edge, rot, hidden_extras=True):
        n = len(group)
        start = -((n - 1) * GRID) / 2
        start = GRID * round(start / GRID)
        for i, (vis, extras) in enumerate(group):
            x = start + i * GRID
            y = y_edge + (PIN_LEN if rot == 270 else -PIN_LEN)
            placed.append((vis, x, y, rot, False))
            for e in extras:
                placed.append((e, x, y, rot, True))

    col(top_g, y_top, 270)
    col(bot_g, y_bot, 90)
    y_first = y_top - GRID
    for i, p in enumerate(left):
        placed.append((p, x0 - PIN_LEN, y_first - i * GRID, 0, False))
    for i, p in enumerate(right):
        placed.append((p, x1 + PIN_LEN, y_first - i * GRID, 180, False))
    return {"placed": placed, "box": (x0, y_top, x1, y_bot),
            "sides": {"top": len(top), "bottom": len(bottom), "left": len(left), "right": len(right)}}


def _fmt(v):
    v = round(v, 4)
    return str(int(v)) if v == int(v) else f"{v:g}"


def _prop(key, val, x, y, hide=False):
    return (f'\t\t(property {q(key)} {q(val)}\n\t\t\t(at {_fmt(x)} {_fmt(y)} 0)\n'
            f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t)\n'
            + ("\t\t\t\t(hide yes)\n" if hide else "") + "\t\t\t)\n\t\t)\n")


def make_symbol(name, pins, footprint="", datasheet="", description="", keywords="", mpn="", manufacturer="",
                reference="U", status="auto-generated, unverified"):
    """Return (symbol_block_text, layout_info). `pins` are pintable.Pin (already classified)."""
    if not re.fullmatch(r"[A-Za-z0-9_.+\-]+", name):
        raise ValueError(f"symbol name {name!r}: letters, digits, _ . + - only")
    lay = layout(pins)
    x0, yt, x1, yb = lay["box"]
    stamp = datetime.date.today().isoformat()
    # labels sit above the top pins (pin length + their numbers), not on them
    above = yt + (PIN_LEN + 1.27 if lay["sides"]["top"] else 0)
    props = [("Reference", reference, 0, above + 2 * GRID, False), ("Value", name, 0, above + GRID, False),
             ("Footprint", footprint, 0, yb - 2 * GRID, True), ("Datasheet", datasheet or "~", 0, yb - 3 * GRID, True),
             ("Description", description, 0, 0, True), ("ki_keywords", keywords, 0, 0, True)]
    if mpn:
        props.append(("MPN", mpn, 0, 0, True))
    if manufacturer:
        props.append(("Manufacturer", manufacturer, 0, 0, True))
    props.append(("Status", f"{status} (part_maker {VERSION}, {stamp})", 0, 0, True))
    out = [f"\t(symbol {q(name)}\n\t\t(pin_names\n\t\t\t(offset 1.016)\n\t\t)\n\t\t(exclude_from_sim no)\n"
           f"\t\t(in_bom yes)\n\t\t(on_board yes)\n"]
    out += [_prop(*p) for p in props]
    out.append(f"\t\t(symbol {q(name + '_0_1')}\n\t\t\t(rectangle\n\t\t\t\t(start {_fmt(x0)} {_fmt(yt)})\n"
               f"\t\t\t\t(end {_fmt(x1)} {_fmt(yb)})\n\t\t\t\t(stroke\n\t\t\t\t\t(width 0.254)\n\t\t\t\t\t(type default)\n"
               f"\t\t\t\t)\n\t\t\t\t(fill\n\t\t\t\t\t(type background)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n")
    out.append(f"\t\t(symbol {q(name + '_1_1')}\n")
    for p, x, y, rot, hidden in lay["placed"]:
        typ = "passive" if hidden else p.type
        style = "inverted" if p.name.startswith(("~{", "/")) else "line"
        out.append(f"\t\t\t(pin {typ} {style}\n\t\t\t\t(at {_fmt(x)} {_fmt(y)} {int(rot)})\n\t\t\t\t(length {_fmt(PIN_LEN)})\n"
                   + ("\t\t\t\t(hide yes)\n" if hidden else "")
                   + f"\t\t\t\t(name {q(p.name)}\n\t\t\t\t\t(effects\n\t\t\t\t\t\t(font\n\t\t\t\t\t\t\t(size 1.27 1.27)\n"
                   f"\t\t\t\t\t\t)\n\t\t\t\t\t)\n\t\t\t\t)\n\t\t\t\t(number {q(p.number)}\n\t\t\t\t\t(effects\n"
                   f"\t\t\t\t\t\t(font\n\t\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t\t)\n\t\t\t\t\t)\n\t\t\t\t)\n\t\t\t)\n")
    out.append("\t\t)\n\t\t(embedded_fonts no)\n\t)")
    return "".join(out), {"sides": lay["sides"], "box_mm": [round(x1 - x0, 2), round(yt - yb, 2)]}


def wrap_lib(blocks):
    return "(kicad_symbol_lib\n\t(version 20241209)\n\t(generator \"part_maker\")\n\t(generator_version \"" + VERSION + \
        "\")\n" + "\n".join(blocks) + "\n)\n"
