"""Round boards (plan-fix v1.21): the brief's "## Board outline" and "## Silkscreen table".

Runs on the agent's machine (given, size) and beside pcb_build.py inside KiCad (everything that takes P, the pcb_build module).
A circle with straight notches cut into its edge. Copper and vias are kept inside by keep-out areas, which the router obeys too.

  | Item | Value |                              | Text | X mm | Y mm | Rotation | Height mm | Side |
  | Shape | circle |
  | Diameter | 40 mm |
  | Notch | right, 10 mm long, 1.0 mm deep, 0.5 mm radius |
  | Copper to edge | 0.7 mm |
"""
import math
import re

SIDES = {"right": 0, "bottom": 90, "left": 180, "top": 270}      # degrees on the screen, y down
SHAPE = {}
ROUTER = 0.1               # mm; tracks keep at least this gap to a keep-out area anyway, so the area itself starts that much further out


# ------------------------------------------------------------ on the agent's machine
def _rows(text, heading):
    m = re.search(rf"(?mi)^#+[^\n]*\b{heading}\b[^\n]*\n(.*?)(?=^#+\s|\Z)", text or "", re.S)
    rows = [[c.strip().strip("`") for c in l.strip().strip("|").split("|")] for l in (m[1] if m else "").splitlines() if l.lstrip().startswith("|")]
    return [r for r in rows[1:] if len(r) > 1 and not all(re.fullmatch(r":?-+:?", c) for c in r)]


def _mm(cell, what):
    m = re.search(r"\d+(?:\.\d+)?", cell)
    if not m:
        raise ValueError(f"the board outline table of the brief has no number for: {what}")
    return float(m[0])


def given(text):
    """{"d", "edge", "notches": [[angle, length, depth, radius]], "silk": [...]} or None for a board with straight sides."""
    rows, out = _rows(text, "board outline"), {"notches": [], "edge": None, "silk": []}
    for r in rows:
        name, v = r[0].lower(), r[1].lower()
        if name == "shape":
            if v in ("rectangle", "square"):
                return None
            if v not in ("circle", "round"):
                raise ValueError(f"the board outline table asks for the shape '{r[1]}'. Only circle and rectangle can be drawn")
            out["round"] = True
        elif name == "diameter":
            out["d"] = _mm(v, name)
        elif name.startswith("notch"):
            side = next((s for s in SIDES if re.search(rf"\b{s}\b", v)), None)
            got = {k: re.search(rf"(\d+(?:\.\d+)?)\s*mm\s*{w}", v) for k, w in (("l", "long"), ("d", "deep"), ("r", "radius"))}
            if not side or not got["l"] or not got["d"]:
                raise ValueError("write the notch of the board outline table as: right, 10 mm long, 1.0 mm deep, 0.5 mm radius")
            out["notches"].append([SIDES[side], float(got["l"][1]), float(got["d"][1]), float(got["r"][1]) if got["r"] else 0.5])
        elif "edge" in name:
            out["edge"] = _mm(v, name)
        else:
            raise ValueError(f"the board outline table of the brief has an item that can't be used: {r[0]}")
    if not rows:
        return None
    if not out.pop("round", False) or not out.get("d"):
        raise ValueError("the board outline table of the brief needs a shape and a diameter")
    if not 10 <= out["d"] <= 400:
        raise ValueError(f"a round board of {out['d']:g} mm can't be made here (10 to 400 mm)")
    for a, l, d, r in out["notches"]:
        if not (0 < d < out["d"] / 4 and 2 * r < l < out["d"] * 0.7 and 0.5 <= r <= d + 0.01):
            raise ValueError("a notch of the board outline table can't be made: its radius must be 0.5 mm or more and not above its depth")
    for r in _rows(text, "silkscreen table"):
        try:
            out["silk"].append([r[0], float(r[1]), float(r[2]), float(r[3]), max(0.8, float(r[4])), "B" if r[5][:1].lower() == "b" else "F"])
        except (IndexError, ValueError):
            raise ValueError("this row of the silkscreen table can't be read: " + " | ".join(r)[:80])
    return out


def use(spec, text):
    """Puts the outline into the design. Returns a line for the log, or None for a board with straight sides."""
    s = given(text)
    board = spec["board"]
    lay = board.setdefault("layout", {})
    if not s:
        lay.pop("round", None)
        return None
    place = (lay.get("hints") or {}).get("place") or {}
    open_ = [p["ref"] for p in spec.get("parts") or [] if p["ref"] not in place]
    if open_:
        raise ValueError("a round board needs a position for every part in the brief's placement table. Missing: " + ", ".join(open_[:12]))
    lay["round"] = s
    board["width_mm"] = board["height_mm"] = s["d"]
    return f"round board, {s['d']:g} mm across" + (f", {len(s['notches'])} notch" + ("es" if len(s["notches"]) > 1 else "") if s["notches"] else "")


# ------------------------------------------------------------ geometry, mm, origin = upper left corner of the square round the board
def _turn(x, y, a):
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return x * c - y * s, x * s + y * c


def path(s):
    """The outline as [("seg", a, b) | ("arc", a, middle, b)], clockwise on the screen, closed."""
    R, out, cuts = s["d"] / 2, [], []
    for a, l, d, r in sorted(s["notches"]):
        cx, cy = R - d + r, l / 2 - r                                  # the cutter's centre at the end of its way
        dist = math.hypot(cx, cy)
        if abs(R - r) < dist < R + r:                                # the cutter leaves through the round edge
            t = math.acos((dist * dist + R * R - r * r) / (2 * dist * R))
            e = math.atan2(cy, cx) + t
            end, side = (R * math.cos(e), R * math.sin(e)), None
        else:                                                         # a deep notch: round corner, straight side, edge
            side, end = (cx, l / 2), (math.sqrt(R * R - l * l / 4), l / 2)
        cuts.append((a, math.degrees(math.atan2(end[1], end[0])), (cx, cy), r, side, end, R - d))
    def rim(a0, a1):
        """The round edge from a0 to a1 degrees, in pieces that end at 0, 90, 180 and 270, so that every end-point box is right."""
        pts = [a0] + [q for q in range(-360, 721, 90) if a0 + 1e-6 < q < a1 - 1e-6] + [a1]
        for p, q in zip(pts, pts[1:]):
            out.append(("arc",) + tuple((R * math.cos(math.radians(w)), R * math.sin(math.radians(w))) for w in (p, (p + q) / 2, q)))
    if not cuts:
        rim(0, 360)
    for i, (a, half, c, r, side, end, flat) in enumerate(cuts):
        def corner(sign):
            start = math.pi                                           # the cutter touches the flat of the notch here
            stop = math.atan2((side or end)[1] - c[1], (side or end)[0] - c[0]) % (2 * math.pi)
            pts = [(c[0] + r * math.cos(w), sign * (c[1] + r * math.sin(w))) for w in (start, (start + stop) / 2, stop)]
            got = [("arc", *pts)] + ([("seg", side and (side[0], sign * side[1]), (end[0], sign * end[1]))] if side else [])
            return got
        down = [("seg", (flat, -c[1]), (flat, c[1]))] + corner(1)
        up = [(k[0], *reversed(k[1:])) for k in reversed(corner(-1))]
        out += [(k[0], *(_turn(*p, a) for p in k[1:])) for k in up + down]
        b = cuts[(i + 1) % len(cuts)]
        to = b[0] - b[1] + (360 if i + 1 == len(cuts) else 0)
        if to <= a + half:
            raise ValueError("two notches of the board outline table overlap")
        rim(a + half, to)
    return [(k[0], *((x + R, y + R) for x, y in k[1:])) for k in out]


def inside(x, y, r=0.0):
    """True when a round spot of radius r keeps the distance to the edge of the round board."""
    s = SHAPE
    if not s:
        return True
    R = s["d"] / 2
    u, v = x - R, y - R
    if math.hypot(u, v) + r > R - s["edge"] + 1e-6:
        return False
    for a, l, d, _ in s["notches"]:
        p, q = _turn(u, v, -a)
        if p + r > R - d - s["edge"] and abs(q) - r < l / 2 + s["edge"]:
            return False
    return True


# ------------------------------------------------------------ inside KiCad
def start(layout, edge):
    SHAPE.clear()
    SHAPE.update(layout.get("round") or {})
    if SHAPE:
        SHAPE["edge"] = max(float(SHAPE.get("edge") or 0), edge)
    return bool(SHAPE)


def draw(P, board):
    """The outline on Edge.Cuts, and the keep-outs that hold tracks, vias and pours off the edge."""
    k = P.pcbnew
    for what, *pts in path(SHAPE):
        s = k.PCB_SHAPE(board)
        s.SetLayer(k.Edge_Cuts)
        s.SetWidth(P.mm(P.EDGE_WIDTH))
        if what == "seg":
            s.SetShape(k.SHAPE_T_SEGMENT)
            s.SetStart(P.at(*pts[0]))
            s.SetEnd(P.at(*pts[1]))
        else:
            s.SetShape(k.SHAPE_T_ARC)
            s.SetArcGeometry(*(P.at(*p) for p in pts))
        board.Add(s)
    R, e = SHAPE["d"] / 2, SHAPE["edge"]
    n, polys = 6, []
    for i in range(8):                                                # eight pieces without holes: the router splits them by itself
        w = [math.radians(45 * i + 45 * j / n) for j in range(n + 1)]
        g = R - e + ROUTER                                            # the router adds its own gap to a keep-out
        polys.append([(R + (R + 1) * math.cos(a), R + (R + 1) * math.sin(a)) for a in w] + [(R + g * math.cos(a), R + g * math.sin(a)) for a in reversed(w)])
    for a, l, d, _ in SHAPE["notches"]:
        x0, h = R - d - e + ROUTER, l / 2 + e - ROUTER
        polys.append([tuple(c + R for c in _turn(x, y, a)) for x, y in ((x0, -h), (R + 1, -h), (R + 1, h), (x0, h))])
    made = []
    for q in polys:
        z = k.ZONE(board)
        z.SetIsRuleArea(True)
        z.SetDoNotAllowTracks(True)
        z.SetDoNotAllowVias(True)
        for fn in ("SetDoNotAllowZoneFills", "SetDoNotAllowCopperPour"):
            if hasattr(z, fn):
                getattr(z, fn)(True)
                break
        z.SetDoNotAllowPads(False)
        z.SetDoNotAllowFootprints(False)
        z.SetLayerSet(k.LSET.AllCuMask(board.GetCopperLayerCount()))
        try:
            z.SetZoneName(f"board edge {len(made)}" if len(made) < 8 else "board notch")
        except AttributeError:
            pass
        ol = z.Outline()
        ol.NewOutline()
        for x, y in q:
            p = P.at(x, y)
            ol.Append(p.x, p.y)
        board.Add(z)
        made.append(z)


_STRIPS = []


def boxes(P, zone):
    """The rectangles (page units) that a path search has to close for a keep-out area: its bounding box, but thin strips for the
    curved ones along the round edge, whose boxes would reach far into the board."""
    name = zone.GetZoneName() if hasattr(zone, "GetZoneName") else ""
    if not SHAPE or not name.startswith("board edge "):
        b = zone.GetBoundingBox()
        return [(b.GetX(), b.GetY(), b.GetRight(), b.GetBottom())]
    if name != "board edge 0":                                        # the first one stands for the whole edge
        return []
    if not _STRIPS:
        R, h = SHAPE["d"] / 2, 0.1
        g, ox, oy = R - SHAPE["edge"] + ROUTER, P.ORIGIN[0], P.ORIGIN[1]
        for i in range(int(round(SHAPE["d"] / h))):
            y = i * h
            far = max(abs(y - R), abs(y + h - R))
            x = math.sqrt(g * g - far * far) if far < g else 0.0
            for x0, x1 in ((-1.0, R - x), (R + x, 2 * R + 1.0)):
                _STRIPS.append(tuple(P.mm(v) for v in (ox + x0, oy + y, ox + x1, oy + y + h)))
    return _STRIPS


def pour_outline(P, zone):
    """A copper area over the whole board, inside the edge distance."""
    R = SHAPE["d"] / 2
    g, ol = R - SHAPE["edge"], zone.Outline()
    ol.NewOutline()
    for i in range(120):
        u, v = g * math.cos(math.radians(3 * i)), g * math.sin(math.radians(3 * i))
        for a, l, d, _ in SHAPE["notches"]:
            p, q = _turn(u, v, -a)
            if abs(q) < l / 2 + SHAPE["edge"] and p > 0:
                u, v = _turn(min(p, R - d - SHAPE["edge"]), q, a)
        p = P.at(R + u, R + v)
        ol.Append(p.x, p.y)


def outside_boxes():
    """Boxes over everything outside the circle, so that labels and fiducials are not put there."""
    R, out = SHAPE["d"] / 2, []
    for i in range(int(SHAPE["d"])):
        y = i + 0.5 - R
        x = math.sqrt(max(0.0, (R - 0.5) ** 2 - max(abs(y) + 0.5, 0) ** 2)) if abs(y) + 0.5 < R - 0.5 else 0.0
        out += [(-5.0, i, R - x, i + 1.0), (R + x, i, 2 * R + 5.0, i + 1.0)]
    return out


def silk(P, board):
    """The texts of the silkscreen table."""
    k = P.pcbnew
    for text, x, y, rot, h, side in SHAPE.get("silk") or []:
        t = k.PCB_TEXT(board)
        t.SetText(text)
        t.SetLayer(k.B_SilkS if side == "B" else k.F_SilkS)
        t.SetTextSize(k.VECTOR2I(P.mm(h), P.mm(h)))
        t.SetTextThickness(P.mm(max(0.15, 0.15 * h)))
        t.SetMirrored(side == "B")
        t.SetPosition(P.at(x, y))
        t.SetTextAngleDegrees(rot)
        board.Add(t)
    return len(SHAPE.get("silk") or [])


def check(P, board):
    """Parts whose pads come closer to the round edge than the brief allows."""
    out = []
    for fp in board.GetFootprints():
        for p in fp.Pads():
            b = p.GetBoundingBox()
            c = [(P.pcbnew.ToMM(x) - P.ORIGIN[0], P.pcbnew.ToMM(y) - P.ORIGIN[1]) for x in (b.GetX(), b.GetRight()) for y in (b.GetY(), b.GetBottom())]
            if not all(inside(*q) for q in c):
                out.append(fp.GetReference())
                break
    return sorted(set(out))
