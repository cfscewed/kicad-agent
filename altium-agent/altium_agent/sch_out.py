"""KiCad schematic pages -> Altium SchDoc pages and one SchLib.

Lengths: KiCad mm, y down on the page and y up in a symbol; Altium mils, y up. KiCad's 1.27 mm grid is exactly 50 mils.
Connections are made as Altium makes them: global labels become ports, supply symbols become power ports, labels become net labels,
and the project is set to "ports are global, net labels belong to their page", which is KiCad's rule too."""
import math
import re
from pathlib import Path

import altium_monkey as am
from altium_monkey import (ColorValue, LineWidth, PinElectrical, PortStyle, PowerObjectStyle, Rotation90, SchFontSpec, SchPointMils,
                           SchRectMils, TextJustification, TextOrientation)

from .sexpr import Q, all_, flag, load, num, nums, one, pts, val

MIL = 1 / 0.0254
PAPER = {"A5": (210, 148), "A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841),
         "A": (279.4, 215.9), "B": (431.8, 279.4), "C": (558.8, 431.8), "D": (863.6, 558.8), "E": (1117.6, 863.6),
         "USLetter": (279.4, 215.9), "USLegal": (355.6, 215.9), "USLedger": (431.8, 279.4)}
KIND = {"input": "INPUT", "output": "OUTPUT", "bidirectional": "IO", "tri_state": "HIZ", "passive": "PASSIVE", "free": "PASSIVE",
        "unspecified": "PASSIVE", "power_in": "POWER", "power_out": "POWER", "open_collector": "OPEN_COLLECTOR",
        "open_emitter": "OPEN_EMITTER", "no_connect": "PASSIVE"}
DARK, WIRE, RED, BODY, FRAME = (ColorValue.from_hex(c) for c in ("#000080", "#000080", "#800000", "#FFFFB0", "#7F7F7F"))
TURN = {0: TextOrientation.DEGREES_0, 90: TextOrientation.DEGREES_90, 180: TextOrientation.DEGREES_180, 270: TextOrientation.DEGREES_270}
GROUND = re.compile(r"^(GND\w*|\w*GND|VSS\w*|VEE|0V|EARTH)$", re.I)
JUST = {(-1, -1): "BOTTOM_LEFT", (0, -1): "BOTTOM_CENTER", (1, -1): "BOTTOM_RIGHT", (-1, 0): "CENTER_LEFT", (0, 0): "CENTER_CENTER",
        (1, 0): "CENTER_RIGHT", (-1, 1): "TOP_LEFT", (0, 1): "TOP_CENTER", (1, 1): "TOP_RIGHT"}


def mil(v):
    return round(v * MIL, 3)


def P(x, y):
    return SchPointMils.from_mils(x, y)


def font_of(node, default=1.27):
    f = one(one(node, "effects") or [], "font") or []
    size = (nums(f, "size") or [default, default])[0]
    return SchFontSpec(name="Arial", size=max(4, round(size / 1.27 * 7)), bold=flag(f, "bold"), italic=flag(f, "italic"))


def text_width(text, size):
    """Width in mils of Arial text in a schematic, a little on the safe side."""
    return size * 10 * sum(0.3 if c in "iljtI.,:;|!'()/ " else 0.86 if c in "MW@%" else 0.7 if c.isupper() else 0.57 for c in text)


def justify(node):
    """(-1 left / 0 / 1 right, -1 bottom / 0 / 1 top): where the anchor is in the text."""
    j = one(one(node, "effects") or [], "justify") or []
    return (-1 if "left" in j else 1 if "right" in j else 0, -1 if "bottom" in j else 1 if "top" in j else 0)


def clean(text):
    """KiCad's ~{X} is a bar over X, in Altium a backslash after every letter; {slash} stands for /."""
    text = text.replace("{slash}", "/").replace("{backslash}", "\\").replace("{space}", " ").replace("${REFERENCE}", "")
    return re.sub(r"~\{([^}]*)\}", lambda m: "".join(c + "\\" for c in m[1]), text)


def width_of(stroke):
    w = num(one(stroke, "stroke") or [], "width")
    return LineWidth.SMALLEST if w < 0.16 else LineWidth.SMALL if w < 0.4 else LineWidth.MEDIUM


class Turn:
    """Direction of a placed symbol: 2 x 2 matrix in y-up coordinates, and Altium's rotation and mirror for it."""

    def __init__(self, angle, mirror):
        a = int(round(angle)) % 360
        c, s = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[a]
        m = [[c, -s], [s, c]]
        if mirror == "x":
            m[1] = [-v for v in m[1]]
        if mirror == "y":
            m[0] = [-v for v in m[0]]
        self.m = m
        # Altium: mirror left-right first, then rotate
        for mirrored in (False, True):
            for r in (0, 1, 2, 3):
                c, s = ((1, 0), (0, 1), (-1, 0), (0, -1))[r]
                k = -1 if mirrored else 1
                if [[c * k, -s], [s * k, c]] == m:
                    self.rotation, self.mirrored = r, mirrored

    def __call__(self, x, y):
        return self.m[0][0] * x + self.m[0][1] * y, self.m[1][0] * x + self.m[1][1] * y


def text_place(turn, angle, just):
    """The direction and anchor of a field of a placed symbol, always readable from below or from the right."""
    a = math.radians(angle)
    dx, dy = turn(round(math.cos(a)), round(math.sin(a)))
    ux, uy = turn(round(-math.sin(a)), round(math.cos(a)))
    h, v = just
    if (dx, dy) in ((-1, 0), (0, -1)):
        dx, dy, h = -dx, -dy, -h
    if (ux, uy) != (-dy, dx):
        v = -v
    return (0 if dx else 90), (h, v)


class Symbols:
    """The library: one Altium symbol per KiCad symbol and footprint, so that a part placed from it has its footprint."""

    def __init__(self, name):
        self.lib = am.AltiumSchLib()
        self.name, self.done, self.defs, self.keys = name, {}, {}, {}

    def define(self, blocks):
        for b in blocks:
            self.defs.setdefault(str(b[1]), b)

    def add(self, lib_id, fp, ref):
        if (lib_id, fp) in self.done:
            return self.done[lib_id, fp]
        d = self.defs[lib_id]
        short, fps = lib_id.split(":")[-1], fp.split(":")[-1]
        name = re.sub(r"[/\\:|%*?\"<>]", "_", short if not fps or fps == short else f"{short}_{fps}")
        taken = {n.lower() for n in self.done.values()}
        base, k = name, 2
        while name.lower() in taken:
            name, k = f"{base}_{k}", k + 1
        store = name if len(name) <= 31 else f"{name[:26]}~{len(self.done)}"      # the file's own key, at most 31 characters
        self.keys[name] = store
        s = self.lib.add_symbol(store, original_name=name)
        desc = next((str(p[2]) for p in all_(d, "property") if p[1] == "Description"), "")
        s.description = (desc or short)[:250]
        units = {}
        for u in all_(d, "symbol"):
            m = re.search(r"_(\d+)_(\d+)$", str(u[1]))
            if m and int(m[2]) in (0, 1):
                units.setdefault(int(m[1]), []).append(u)
        parts = max([u for u in units] + [1])
        if parts > 1:
            s.part_count = parts
        pn, pd = one(d, "pin_names") or [], one(d, "pin_numbers") or []
        seen = set()
        for unit, blocks in sorted(units.items()):
            owner = unit if unit else (0 if parts > 1 else 1)
            for back in (True, False):           # filled bodies first, or they would cover the lines inside them
                for b in blocks:
                    self.graphics(s, [b[0], b[1]] + [g for g in b[2:] if isinstance(g, list) and (val(one(g, "fill") or [], "type") == "background") == back], owner)
            for b in blocks:
                for p in all_(b, "pin"):
                    self.pin(s, p, owner, flag(pn, "hide"), flag(pd, "hide"), seen)
        s.add_designator(re.sub(r"\d+$", "", ref) + "?", 0, 0)
        if fps:
            s.add_footprint(fps, library_name=f"{self.name}.PcbLib")
        self.done[lib_id, fp] = name
        return name

    @staticmethod
    def graphics(s, b, owner):
        def put(o):
            o.owner_part_id = owner
            s.add_object(o)

        def look(g):
            f = val(one(g, "fill") or [], "type", "none")
            return width_of(g), (BODY if f == "background" else RED if f in ("outline", "color") else None)

        for g in all_(b, "rectangle"):
            w, f = look(g)
            (x1, y1), (x2, y2) = nums(g, "start")[:2], nums(g, "end")[:2]
            put(am.make_sch_rectangle(bounds_mils=SchRectMils.from_corners_mils(mil(min(x1, x2)), mil(min(y1, y2)), mil(max(x1, x2)), mil(max(y1, y2))),
                                      color=RED, fill_color=f or BODY, line_width=w, fill_background=bool(f)))
        for g in all_(b, "polyline", "bezier"):
            w, f = look(g)
            q = [P(mil(x), mil(y)) for x, y in pts(g)]
            if f and len(q) > 3 and pts(g)[0] == pts(g)[-1]:
                q = q[:-1]
            if f and len(q) > 2:
                put(am.make_sch_polygon(points_mils=q, color=RED, fill_color=f, line_width=w))
            elif len(q) > 1:
                put(am.make_sch_polyline(points_mils=q, color=RED, line_width=w))
        for g in all_(b, "circle"):
            w, f = look(g)
            (x, y), r = nums(g, "center")[:2], num(g, "radius")
            if r < 0.02:                        # KiCad draws a dot as a tiny circle with a thick line
                r, f = max(num(one(g, "stroke") or [], "width") / 2, 0.15), RED
            put(am.make_sch_ellipse(center_mils=P(mil(x), mil(y)), radius_mils=mil(r), secondary_radius_mils=mil(r), color=RED,
                                    fill_color=f or BODY, line_width=w, fill_background=bool(f)))
        for g in all_(b, "arc"):
            c = circle3(nums(g, "start")[:2], nums(g, "mid")[:2], nums(g, "end")[:2])
            if c:
                x, y, r, a1, a2 = c
                put(am.make_sch_arc(center_mils=P(mil(x), mil(y)), radius_mils=mil(r), start_angle_degrees=a1, end_angle_degrees=a2, color=RED, line_width=width_of(g)))
        for g in all_(b, "text"):
            x, y, *a = nums(g, "at")
            h, v = justify(g)
            turn = 90 if a and round(a[0] / (10 if abs(a[0]) > 360 else 1)) % 180 == 90 else 0
            put(am.make_sch_text_string(location_mils=P(mil(x), mil(y)), text=clean(str(g[1])), font=font_of(g), color=DARK, orientation=TURN[turn],
                                        justification=TextJustification[JUST[h, v]]))

    @staticmethod
    def pin(s, p, owner, no_names, no_numbers, seen):
        x, y, *a = nums(p, "at")
        a = int(round(a[0])) % 360 if a else 0
        length = num(p, "length")
        c, t = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[a]
        name, number = clean(str(val(p, "name", ""))), str(val(p, "number", ""))
        stacked = (round(x, 3), round(y, 3), owner) in seen      # several pins on one spot: only the first shows its texts
        seen.add((round(x, 3), round(y, 3), owner))
        quiet = flag(p, "hide") or stacked
        o = am.make_sch_pin(designator=number, name="" if name == "~" else name, location_mils=P(mil(x + length * c), mil(y + length * t)),
                            orientation=Rotation90(((a + 180) % 360) // 90), length_mils=mil(length), electrical_type=PinElectrical[KIND.get(p[1], "PASSIVE")],
                            name_visible=not (no_names or quiet or name in ("", "~")), designator_visible=not (no_numbers or quiet),
                            name_font=SchFontSpec(name="Arial", size=7), designator_font=SchFontSpec(name="Arial", size=7), owner_part_id=owner)
        s.add_object(o)


def circle3(a, b, c):
    """Centre, radius and the two angles (counter-clockwise, y up) of the arc from a over b to c."""
    (ax, ay), (bx, by), (cx, cy) = a, b, c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-9:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    ang = lambda px, py: math.degrees(math.atan2(py - uy, px - ux)) % 360       # noqa: E731
    s, m, e = ang(ax, ay), ang(bx, by), ang(cx, cy)
    if (m - s) % 360 > (e - s) % 360:
        s, e = e, s
    return ux, uy, math.hypot(ax - ux, ay - uy), s, e


def pages_of(folder, name):
    """All pages from the root page on: [(file stem, parsed page, title, id of the sheet symbol, name of the sheet symbol)]."""
    out, todo = [], [(f"{name}.kicad_sch", "", "", "")]
    seen = set()
    while todo:
        file, title, uid, sheet = todo.pop(0)
        if file in seen:
            raise ValueError(f"{file} is used more than once in the schematic. Repeated pages are not supported yet")
        seen.add(file)
        t = load((folder / file).read_text(encoding="utf-8"))
        out.append([Path(file).stem, t, title, uid, sheet])
        for s in all_(t, "sheet"):
            props = {str(p[1]): str(p[2]) for p in all_(s, "property")}
            if all_(s, "pin"):
                raise ValueError("a sheet with sheet pins is in the schematic. Only pages joined by global labels and supply symbols are supported yet")
            todo.append((props.get("Sheetfile") or props.get("Sheet file"), props.get("Sheetname") or props.get("Sheet name"), str(val(s, "uuid", "")), ""))
    return out


def power_names(pages):
    """Nets with a supply symbol somewhere: their global labels become power ports too, Altium joins these by name on all pages."""
    names = set()
    for _, t, *_ in pages:
        power = {str(d[1]) for d in all_(one(t, "lib_symbols") or [], "symbol") if one(d, "power") or str(d[1]).startswith("power:")}
        for s in all_(t, "symbol"):
            if str(val(s, "lib_id")) in power and "PWR_FLAG" not in str(val(s, "lib_id")):
                names |= {str(p[2]) for p in all_(s, "property") if p[1] == "Value"}
    return names


def convert(folder, name, out, log=print):
    """Writes the pages and the library. Returns {"pages": [...], "parts": {ref: {...}}, "notes": [...]}."""
    folder, out = Path(folder), Path(out)
    pages, notes, parts = pages_of(folder, name), [], {}
    lib = Symbols(name)
    for _, t, *_ in pages:
        lib.define(all_(one(t, "lib_symbols") or [], "symbol"))
    supply = power_names(pages)
    placed = []
    for stem, t, *_ in pages:
        for s in all_(t, "symbol"):
            d = lib.defs[str(val(s, "lib_name") or val(s, "lib_id"))]
            if one(d, "power") or str(d[1]).startswith("power:"):
                continue
            props = {str(p[1]): str(p[2]) for p in all_(s, "property")}
            lib.add(str(d[1]), props.get("Footprint", ""), props.get("Reference", "U"))
    lib_path = out / f"{name}.SchLib"
    lib.lib.save(lib_path)
    files, sheet_ids = [], {}
    for i, (stem, t, title, uid, _) in enumerate(pages):
        doc, count = page(t, lib, lib_path, supply, parts, notes, stem, sheet_ids, i + 1, len(pages), name)
        doc.save(out / f"{stem}.SchDoc")
        files.append(f"{stem}.SchDoc")
        placed.append(count)
        log(f"schematic page {i + 1} of {len(pages)}: {count} parts")
    top = pages[0][0]
    for ref, p in parts.items():                 # how Altium ties a part on the board to its symbol
        p["path"] = (f"\\{sheet_ids[p['page']]}" if p["page"] != top else "") + f"\\{p['uid']}"
        p["where"] = top + (f"\\U_{p['page']}" if p["page"] != top else "")
    return {"pages": files, "parts": parts, "notes": notes, "supply": sorted(supply)}


def page(t, lib, lib_path, supply, parts, notes, stem, sheet_ids, nr, total, project):
    doc = am.AltiumSchDoc()
    paper = one(t, "paper") or ["paper", "A4"]
    w, h = (float(paper[2]), float(paper[3])) if paper[1] == "User" else PAPER.get(str(paper[1]), (297, 210))
    if "portrait" in paper:
        w, h = h, w
    W, H = math.ceil(w * MIL / 50) * 50, math.ceil(h * MIL / 50) * 50
    sh = doc.sheet
    sh.use_custom_sheet, sh.custom_x, sh.custom_y = True, W // 10, H // 10
    sh.custom_x_zones, sh.custom_y_zones = max(2, W // 2500), max(2, H // 2500)
    sh.snap_grid_size = sh.visible_grid_size = 5
    sh.hot_spot_grid_size = 3
    XY = lambda x, y: (mil(x), round(H - y * MIL, 3))                             # noqa: E731
    at = lambda n: XY(*nums(n, "at")[:2])                                         # noqa: E731
    tb = one(t, "title_block") or []
    comments = [str(c[2]) for c in all_(tb, "comment") if len(c) > 2]
    for key, text in (("Title", str(val(tb, "title", "") or project)), ("SheetNumber", str(nr)), ("SheetTotal", str(total)),
                      ("Revision", str(val(tb, "rev", ""))), ("Date", str(val(tb, "date", ""))), ("CompanyName", str(val(tb, "company", ""))),
                      ("DocumentName", stem)):
        doc.add_object(am.make_sch_parameter(location_mils=P(0, 0), name=key, text=text, hidden=True))
    head = f"{val(tb, 'title', '') or project}    " + (comments[0] if comments else f"Page {nr} of {total}")
    doc.add_object(am.make_sch_text_string(location_mils=P(W - 250, 230), text=head, font=SchFontSpec(name="Arial", size=9, bold=True), color=DARK,
                                           justification=TextJustification.BOTTOM_RIGHT))
    for g in all_(t, "polyline", "rectangle", "arc", "circle"):
        col, wid = FRAME, width_of(g)
        if g[0] == "polyline":
            doc.add_object(am.make_sch_polyline(points_mils=[P(*XY(*q)) for q in pts(g)], color=col, line_width=wid))
        elif g[0] == "rectangle":
            (x1, y1), (x2, y2) = XY(*nums(g, "start")[:2]), XY(*nums(g, "end")[:2])
            doc.add_object(am.make_sch_polyline(points_mils=[P(x1, y1), P(x2, y1), P(x2, y2), P(x1, y2), P(x1, y1)], color=col, line_width=wid))
        elif g[0] == "circle":
            doc.add_object(am.make_sch_full_circle(center_mils=P(*XY(*nums(g, "center")[:2])), radius_mils=mil(num(g, "radius")), color=col, line_width=wid))
        else:
            c = circle3(*(XY(*nums(g, k)[:2]) for k in ("start", "mid", "end")))
            if c:
                doc.add_object(am.make_sch_arc(center_mils=P(c[0], c[1]), radius_mils=c[2], start_angle_degrees=c[3], end_angle_degrees=c[4], color=col, line_width=wid))
    for g in all_(t, "text"):
        x, y = at(g)
        a = (nums(g, "at") + [0])[2]
        for k, line in enumerate(clean(str(g[1])).split("\n")):
            f = font_of(g)
            doc.add_object(am.make_sch_text_string(location_mils=P(x, y - k * f.size * 14), text=line or " ", font=f, color=DARK,
                                                   orientation=TURN[90 if round(a) % 180 == 90 else 0], justification=TextJustification[JUST[justify(g)]]))
    for b in all_(t, "text_box", "image", "bus", "bus_entry", "table", "netclass_flag", "rule_area", "hierarchical_label", "directive_label"):
        if b[0] in ("bus", "bus_entry", "hierarchical_label"):
            raise ValueError(f"{stem}: the schematic has a {b[0].replace('_', ' ')}, which is not supported yet")
        notes.append(f"{stem}: a {b[0].replace('_', ' ')} was left out (no electrical meaning)")
    runs = [(XY(*a), XY(*b)) for g in all_(t, "wire") for a, b in zip(pts(g), pts(g)[1:])]

    def touches(px, py):
        return any(min(a[0], b[0]) - 6 < px < max(a[0], b[0]) + 6 and min(a[1], b[1]) - 6 < py < max(a[1], b[1]) + 6 for a, b in runs)
    for g in all_(t, "wire"):
        doc.add_object(am.make_sch_wire(points_mils=[P(*XY(*q)) for q in pts(g)], color=WIRE))
    for g in all_(t, "junction"):
        doc.add_object(am.make_sch_junction(location_mils=P(*at(g)), color=WIRE))
    for g in all_(t, "no_connect"):
        doc.add_object(am.make_sch_no_erc(location_mils=P(*at(g))))
    for g in all_(t, "label"):
        h_, v_ = justify(g)
        a = int((nums(g, "at") + [0])[2]) % 360
        doc.add_object(am.make_sch_net_label(location_mils=P(*at(g)), text=clean(str(g[1])), font=font_of(g), color=RED, orientation=TURN[a % 180],
                                             justification=TextJustification[JUST[1 if a >= 180 else -1, -1]]))
    for g in all_(t, "global_label"):
        net, a = clean(str(g[1])), int((nums(g, "at") + [0])[2]) % 360
        x, y = at(g)
        if str(g[1]) in supply:
            power(doc, net, x, y, a)
            continue
        size = font_of(g).size
        wide = math.ceil(text_width(net.replace("\\", ""), size) / 10 + 5) * 10
        ux, uy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[a]
        while wide > 60 and (wide % 50 == 0 or touches(x + ux * wide, y + uy * wide)):      # a port connects at both ends: the far one must touch nothing
            wide -= 10
        x0, y0 = (x - wide if a == 180 else x), (y - wide if a == 270 else y)
        doc.add_object(am.make_sch_port(location_mils=P(x0, y0), name=net, width_mils=wide, height_mils=100, font=SchFontSpec(name="Arial", size=size),
                                        style=PortStyle.NONE_HORIZONTAL if a % 180 == 0 else PortStyle.NONE_VERTICAL, border_color=RED,
                                        fill_color=ColorValue.from_hex("#FFFFC0"), text_color=RED, auto_size=False, alignment=am.SchHorizontalAlign.CENTER))
    n = 0
    for s in all_(t, "symbol"):
        n += symbol(doc, s, lib, lib_path, XY, parts, stem, notes)
    for k, s in enumerate(all_(t, "sheet")):
        x, y = at(s)
        sx, sy = (mil(v) for v in nums(s, "size"))
        props = {str(p[1]): str(p[2]) for p in all_(s, "property")}
        file = Path(props.get("Sheetfile") or props.get("Sheet file")).stem
        o = am.make_sch_sheet_symbol(bounds_mils=SchRectMils.from_corners_mils(x, y - sy, x + sx, y))
        o.set_sheet_name(am.make_sch_sheet_name(text=f"U_{file}", location_mils=P(x, y + 20), font=SchFontSpec(name="Arial", size=7, bold=True)))
        o.set_file_name(am.make_sch_file_name(text=f"{file}.SchDoc", location_mils=P(x, y - sy - 90), font=SchFontSpec(name="Arial", size=7)))
        doc.add_object(o)
        sheet_ids[file] = o.unique_id
        doc.add_object(am.make_sch_text_string(location_mils=P(x + 40, y - sy / 2), text=props.get("Sheetname") or "", font=SchFontSpec(name="Arial", size=7), color=DARK,
                                               justification=TextJustification.CENTER_LEFT))
    return doc, n


def power(doc, net, x, y, a):
    style = PowerObjectStyle.GND_POWER if GROUND.match(net) else PowerObjectStyle.BAR
    doc.add_object(am.make_sch_power_port(location_mils=P(x, y), text=net, style=style, orientation=TURN[a], font=SchFontSpec(name="Arial", size=7), color=RED))


def symbol(doc, s, lib, lib_path, XY, parts, stem, notes):
    d = lib.defs[str(val(s, "lib_name") or val(s, "lib_id"))]
    sx, sy, *a = nums(s, "at")
    turn = Turn(a[0] if a else 0, val(s, "mirror"))
    x, y = XY(sx, sy)
    props = [(str(p[1]), str(p[2]), p) for p in all_(s, "property")]
    get = {k: v for k, v, _ in props}
    unit = int(val(s, "unit", 1))
    if one(d, "power") or str(d[1]).startswith("power:"):
        if "PWR_FLAG" in str(d[1]):
            return 0
        pin = next(p for u in all_(d, "symbol") for p in all_(u, "pin"))
        px, py = nums(pin, "at")[:2]
        q = [v for u in all_(d, "symbol") for g in u if isinstance(g, list) for v in (pts(g) or [nums(g, k)[:2] for k in ("start", "end", "center") if one(g, k)])]
        my = sum(v[1] for v in q) / len(q) - py if q else (-1 if GROUND.match(get["Value"]) else 1)
        mx = sum(v[0] for v in q) / len(q) - px if q else 0
        vx, vy = turn(mx, my)
        ang = (0 if vx > 0 else 180) if abs(vx) > abs(vy) else (90 if vy > 0 else 270)
        ox, oy = turn(px * MIL, py * MIL)
        power(doc, clean(get["Value"]), round(x + ox, 3), round(y + oy, 3), ang)
        return 0
    ref, fp = get.get("Reference", "?"), get.get("Footprint", "")
    sym = lib.done[str(d[1]), fp]
    c = doc.add_component_from_library(lib_path, lib.keys[sym], ref, x, y, orientation=turn.rotation, is_mirrored=turn.mirrored, part_id=unit)
    c.library_path, c.source_library_name = lib_path.name, lib_path.name
    c.lib_reference = c.design_item_id = sym
    for k, v, p in props:
        px, py, *pa = nums(p, "at")
        ang, just = text_place(turn, pa[0] if pa else 0, justify(p))
        spot, hide = P(*XY(px, py)), flag(p, "hide") or flag(one(p, "effects") or [], "hide")
        place = dict(orientation=TURN[ang], justification=TextJustification[JUST[just]])
        if k == "Reference":
            for o in c.parameters:
                if type(o).__name__ == "AltiumSchDesignator":
                    f = am.make_sch_parameter(location_mils=spot, name="Designator", text=ref, font=font_of(p), color=DARK, **place)
                    o.location, o.orientation, o.justification, o.color = f.location, f.orientation, f.justification, f.color
                    o.font = font_of(p)
                    o.is_hidden = hide
        elif k not in ("Footprint", "ki_keywords", "ki_fp_filters", "ki_description", "Description") and v not in ("", "~"):
            doc.add_object(am.make_sch_parameter(location_mils=spot, name={"Value": "Comment"}.get(k, k), text=clean(v) if k == "Value" else v,
                                                 font=font_of(p), color=DARK, hidden=hide, **place), owner=c)
    if flag(s, "dnp"):
        doc.add_object(am.make_sch_parameter(location_mils=P(x, y), name="Fitted", text="Not fitted", hidden=True), owner=c)
    if unit == 1 or ref not in parts:
        parts[ref] = {"uid": c.unique_id, "page": stem, "symbol": sym, "value": get.get("Value", ""), "footprint": fp.split(":")[-1],
                      "params": {k: v for k, v, _ in props if k not in ("Reference", "Value", "Footprint") and not k.startswith("ki_") and v not in ("", "~")}}
    return 1 if unit == 1 else 0
