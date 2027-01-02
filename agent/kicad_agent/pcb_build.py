"""Builds <name>.kicad_pcb from spec.json. Runs INSIDE the KiCad 9 container on the Pi.

Usage: python3 pcb_build.py spec.json WIDTH_MM HEIGHT_MM LAYERS OUT_DIR [place|finish|all]

place   loads every footprint, assigns nets, places the parts (agent-rules v1 layout below),
        adds the keep-out and GND pour zones, saves the board and, when routing is on, writes
        OUT_DIR/route.dsn for Freerouting (pcb.py runs Freerouting in its own container).
finish  imports OUT_DIR/route.ses if Freerouting wrote one, fills the zones, saves, reloads to
        prove the file opens, runs kicad-cli DRC and writes OUT_DIR/pcb_report.json.
all     (default) place + finish without routing (the old behaviour, plus the layout rules).

Layout (spec["board"]["layout"], made by board_rules.layout()):
  holes        refs placed in the board corners, hole_inset mm in
  pico         {"row1": ref of the socket for Pico pins 1-20, "row2": pins 21-40, "antenna": bool}
               Pico 51 x 21 mm along the top-left, antenna end at the left edge, rows 17.78 mm apart,
               pin 1 and 40 at the USB end; antenna keep-out (no tracks, vias or pour) between the rows
  edge_parts   connectors placed side by side along the edge ("bottom"), mating side facing out
  pour         {"net": "GND", "layer": "B.Cu"} copper pour over the whole board
  power_nets   nets routed 0.5 mm wide (the rest 0.25 mm)
  corner_radius  rounded board corners, mm (default 3; 0 = square)
Every other part is placed next to the parts of its own module, nearest its connector.
"""
import functools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

import bga   # plan-fix v1.18
import extra_rules
import fab_rules
import round_board   # plan-fix v1.21
import pcbnew

FP_ROOTS = ["/nas-libs", "/opt/kicad-libs/footprints", "/usr/share/kicad/footprints"]
ORIGIN = (100.0, 50.0)   # mm; where the board's top-left corner sits on the page
MARGIN = 2.0             # mm between parts and the board edge
TINY_MM = 25.0           # special exemption, never the standard rule: only a 6-layer board of at most 25 x 25 mm gets fine tracks, small holes and tight spacing
TINY = False
GIVEN = {}                # ref -> (x, y, rotation, "T" or "B"): the placement table of the brief; these parts stay exactly there
GIVEN_TRACKS = []         # [net, layer, [width] or [via, hole], [[x, y], ...]]: the track table of the brief
EXEMPT = {}               # exemptions the brief asks for, for this board only: edge, corner, ...
GAP = 1.5                # mm between parts (minimum)
GAP_DEFAULT = GAP
ROUTE_GAP = 2.5          # mm between parts when the board is routed (room for traces and vias)
EDGE_WIDTH = 0.1         # mm, Edge.Cuts line width
CORNER_RADIUS = 3.0      # mm, rounded board corners (layout "corner_radius" overrides; 0 = square)
EDGE_SET_BACK = 0.3      # mm from an edge connector's body to the board edge
PICO_L, PICO_W, PICO_ROWS, PICO_PITCH = 51.0, 21.0, 17.78, 2.54
PICO_END = (PICO_L - 19 * PICO_PITCH) / 2          # 1.37 mm from the Pico's short edge to pin 1 / 20
TRACK, POWER_TRACK, CLEARANCE = 0.25, 0.5, 0.2      # mm
LIMITS = None             # what the board house can make (plan-fix v1.15, fab_rules.py); None = the rules from before
EDGE_COPPER = 0.5         # mm from tracks to the board edge


def mm(v):
    return pcbnew.FromMM(float(v))


def at(x, y):
    return pcbnew.VECTOR2I(mm(ORIGIN[0] + x), mm(ORIGIN[1] + y))


@functools.lru_cache(maxsize=None)
def find_pretty(lib):
    want = lib + ".pretty"
    for root in FP_ROOTS:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, _ in os.walk(root):
            if want in dirnames:
                return os.path.join(dirpath, want)
            if dirpath.count(os.sep) - root.count(os.sep) >= 3:
                dirnames[:] = []
    return None



def load_footprint(pretty, name):
    """The footprint, loaded from a folder that holds only this one. KiCad reads a whole library for every part and never frees
    it: 414 parts took 3 GB, more than the Pi has to spare."""
    src = os.path.join(pretty, name + ".kicad_mod")
    if not os.path.isfile(src):
        return pcbnew.FootprintLoad(pretty, name)
    with tempfile.TemporaryDirectory() as tmp:
        one = os.path.join(tmp, os.path.basename(pretty))
        os.mkdir(one)
        shutil.copyfile(src, os.path.join(one, name + ".kicad_mod"))
        return pcbnew.FootprintLoad(one, name)


def ref_key(ref):
    m = re.match(r"([A-Za-z]+)(\d*)", ref)
    return (m.group(1), int(m.group(2) or 0)) if m else (ref, 0)


_BOXES = {}      # plan-fix v1.6: filled while no part moves (ground_vias), so the courtyards are read once


def box(fp):
    if _BOXES:
        k = _uid(fp)
        if k not in _BOXES:
            _BOXES[k] = _box(fp)
        return _BOXES[k]
    return _box(fp)


def _box(fp):
    """(x0, y0, x1, y1) in board mm: the courtyard if the footprint has one, else its body box."""
    try:
        fp.BuildCourtyardCaches()
        cy = fp.GetCourtyard(pcbnew.F_CrtYd)
        if cy.OutlineCount() == 0:
            cy = fp.GetCourtyard(pcbnew.B_CrtYd)
        if cy.OutlineCount() > 0:
            bb = cy.BBox()
            return (pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1],
                    pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1])
    except Exception:
        pass
    try:
        bb = fp.GetBoundingBox(False, False)
    except TypeError:
        try:
            bb = fp.GetBoundingBox(False)
        except TypeError:
            bb = fp.GetBoundingBox()
    return (pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1],
            pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1])


def put(fp, x, y, rot=0.0):
    try:
        fp.SetOrientationDegrees(float(rot))
    except AttributeError:
        fp.SetOrientation(pcbnew.EDA_ANGLE(float(rot), pcbnew.DEGREES_T))
    fp.SetPosition(at(x, y))


def pad_centroid(fp):
    pts = [p.GetPosition() for p in fp.Pads()]
    if not pts:
        p = fp.GetPosition()
        return pcbnew.ToMM(p.x) - ORIGIN[0], pcbnew.ToMM(p.y) - ORIGIN[1]
    return (sum(pcbnew.ToMM(p.x) for p in pts) / len(pts) - ORIGIN[0],
            sum(pcbnew.ToMM(p.y) for p in pts) / len(pts) - ORIGIN[1])


def face_rotation(fp, side="bottom"):
    """Rotation that turns the connector's mating side (the body side away from its pins) towards
    the given board edge: bottom, left, right or top."""
    want = {"bottom": (0, 1), "top": (0, -1), "left": (-1, 0), "right": (1, 0)}[side]
    best = None
    for rot in (0, 90, 180, 270):
        put(fp, 0, 0, rot)
        x0, y0, x1, y1 = box(fp)
        px, py = pad_centroid(fp)
        dx, dy = (x0 + x1) / 2 - px, (y0 + y1) / 2 - py
        score = dx * want[0] + dy * want[1]
        if best is None or score > best[0] + 1e-6:
            best = (score, rot)
    return best[1]


def overlaps(a, b, gap=0.0):
    return a[0] < b[2] + gap and b[0] < a[2] + gap and a[1] < b[3] + gap and b[1] < a[3] + gap


# ---------------------------------------------------------------- placement (pure geometry)

def find_spot(size, occupied, width, height, anchor=None, gap=None, region=None):
    """Top-left corner for a w x h box inside the margins that clears every occupied box by gap.
    Candidates sit next to occupied boxes (and on a 1 mm grid round the anchor); the one nearest
    the anchor (or the top-left one) wins."""
    w, h = size
    GAP = GAP_DEFAULT if gap is None else gap
    xs = {MARGIN} | {r[2] + GAP for r in occupied} | {r[0] - GAP - w for r in occupied}
    ys = {MARGIN} | {r[3] + GAP for r in occupied} | {r[1] - GAP - h for r in occupied}
    if anchor:
        xs |= {anchor[0] - w / 2 + d * 0.5 for d in range(-30, 31)}
        ys |= {anchor[1] - h / 2 + d * 0.5 for d in range(-30, 31)}
    lo_x, lo_y, hi_x, hi_y = MARGIN, MARGIN, width - MARGIN, height - MARGIN
    if region:
        lo_x, lo_y = max(lo_x, region[0]), max(lo_y, region[1])
        hi_x, hi_y = min(hi_x, region[2]), min(hi_y, region[3])
        xs |= {lo_x, hi_x - w}
        ys |= {lo_y, hi_y - h}
    best = None
    if anchor:
        import bisect   # plan-fix v1: nearest first, so a board with 300+ parts places in minutes, same result
        xo = sorted(((abs(x + w / 2 - anchor[0]), i, x) for i, x in enumerate(xs)
                     if not (x < lo_x - 1e-6 or x + w > hi_x + 1e-6)))
        yo = sorted(((abs(y + h / 2 - anchor[1]), i, y) for i, y in enumerate(ys)
                     if not (y < lo_y - 1e-6 or y + h > hi_y + 1e-6)))
        g = GAP - 1e-6
        for dx, ix, x in xo:
            if best is not None and dx > best[0][0]:
                break
            spans = sorted((o[1] - g - h, o[3] + g) for o in occupied if x < o[2] + g and o[0] < x + w + g)
            los, his = [], []                          # y ranges that are taken in this column, merged
            for a, b in spans:
                if his and a < his[-1]:
                    his[-1] = max(his[-1], b)
                else:
                    los.append(a)
                    his.append(b)
            for dy, iy, y in yo:
                if best is not None and dy > best[0][0]:
                    break
                key = (math.hypot(x + w / 2 - anchor[0], y + h / 2 - anchor[1]), ix, iy)
                if best is not None and key[0] > best[0][0]:
                    break
                if best is not None and key >= best[0]:
                    continue
                k = bisect.bisect_left(los, y) - 1
                if k < 0 or y >= his[k]:
                    best = (key, x, y)
        return None if best is None else (best[1], best[2])
    for x in xs:
        if x < lo_x - 1e-6 or x + w > hi_x + 1e-6:
            continue
        for y in ys:
            if y < lo_y - 1e-6 or y + h > hi_y + 1e-6:
                continue
            r = (x, y, x + w, y + h)
            if any(overlaps(r, o, GAP - 1e-6) for o in occupied):
                continue
            if anchor:
                score = math.hypot(x + w / 2 - anchor[0], y + h / 2 - anchor[1])
            else:
                score = y * 1000 + x
            if best is None or score < best[0]:
                best = (score, x, y)
    return None if best is None else (best[1], best[2])


def pico_positions(width, height, inset, usb_edge="right"):
    """Socket positions for the Pico and the areas it takes. The USB end sits flush with the right
    board edge (usb_edge "right") so a cable can be plugged in with the Pico fitted; the antenna end
    points into the board and gets a keep-out. usb_edge "left" is the old layout (antenna at the edge)."""
    x0 = 0.5 if usb_edge == "left" else width - PICO_L - 0.8     # Pico USB plug overhangs ~1.3 mm
    yc = max(2 * inset + 0.5 + PICO_W / 2, MARGIN + PICO_W / 2)
    if x0 < MARGIN or x0 + PICO_L > width + 1e-6 or yc + PICO_W / 2 > height - MARGIN:
        return None
    row1 = (x0 + PICO_END + 19 * PICO_PITCH, yc - PICO_ROWS / 2, 270)   # pin 1 at the USB end (right)
    row2 = (x0 + PICO_END, yc + PICO_ROWS / 2, 90)                       # pin 1 = Pico 21, antenna end
    outline = (x0, yc - PICO_W / 2, x0 + PICO_L, yc + PICO_W / 2)
    keepout = (max(0.0, x0 - 3.0), yc - PICO_ROWS / 2 + 1.3, x0 + 5.5, yc + PICO_ROWS / 2 - 1.3)
    return row1, row2, outline, keepout


# ---------------------------------------------------------------- zones

def _lset(names):
    ls = pcbnew.LSET()
    for n in names:
        ls.AddLayer({"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu}[n])
    return ls


def _outline(zone, rect):
    ol = zone.Outline()
    ol.NewOutline()
    for x, y in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
        p = at(x, y)
        ol.Append(p.x, p.y)


def keepout_zone(board, rect, name):
    z = pcbnew.ZONE(board)
    z.SetIsRuleArea(True)
    z.SetDoNotAllowTracks(True)
    z.SetDoNotAllowVias(True)
    for fn in ("SetDoNotAllowZoneFills", "SetDoNotAllowCopperPour"):
        if hasattr(z, fn):
            getattr(z, fn)(True)
            break
    z.SetDoNotAllowPads(False)
    z.SetDoNotAllowFootprints(False)
    z.SetLayerSet(_lset(["F.Cu", "B.Cu"]))
    try:
        z.SetZoneName(name)
    except AttributeError:
        pass
    _outline(z, rect)
    board.Add(z)
    return z


def pour_zone(board, net, layer, width, height):
    z = pcbnew.ZONE(board)
    z.SetLayer(board.GetLayerID(layer))   # plan-fix v1: inner layers too
    z.SetNet(net)
    try:
        z.SetLocalClearance(mm(max(0.3, extra_rules.widest(EXTRA))))   # plan-fix v1.18
    except Exception:
        pass
    try:
        z.SetMinThickness(mm(0.5))    # no thin wedges (acid traps)
        z.SetThermalReliefGap(mm(0.5))
        z.SetThermalReliefSpokeWidth(mm(0.5))
    except Exception:
        pass
    if EXEMPT.get("under_parts"):         # a tiny board: the planes must reach between vias that stand close together
        z.SetLocalClearance(mm(0.15))
        z.SetMinThickness(mm(0.1))
        z.SetThermalReliefGap(mm(0.15))
        z.SetThermalReliefSpokeWidth(mm(0.15))
    if BALLS and layer.startswith("In"):   # plan-fix v1.18: the planes must reach between the vias under a ball grid
        z.SetLocalClearance(mm(max(FINE[2], 0.127 if FINE[2] >= 0.12 else 0.1)))
        z.SetMinThickness(mm(max(0.1, LIMITS["track"] if LIMITS else 0.127)))
    try:
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
    except Exception:
        pass
    if round_board.SHAPE:   # plan-fix v1.21
        round_board.pour_outline(sys.modules[__name__], z)
    else:
        _outline(z, (0.0, 0.0, width, height))
    board.Add(z)
    return z



def _hull(pts):
    """Convex hull (counter-clockwise) of points."""
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts
    def half(ps):
        out = []
        for p in ps:
            while len(out) > 1 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out
    a, b = half(pts), half(pts[::-1])
    return a[:-1] + b[:-1]


def _poly_add(poly, pts):
    one = pcbnew.SHAPE_POLY_SET()
    one.NewOutline()
    for x, y in pts:
        one.Append(int(x), int(y))
    poly.BooleanAdd(one)


def power_pours(board, nets, switch=(), planes=(), width=2.0, reach=9.0, skip=(), need=None):
    """Copper areas for the nets that carry current (after routing). Each area follows the net's tracks at `width` mm, covers its pads
    and closes the gap between pads of one net that stand close together, so there are no thin necks and no U-turns at a chip's
    pins. The filler keeps the clearance to everything else. planes = nets with a plane of their own: only the areas at their
    pads. skip = pads of sense lines. need = {net: mm} for nets whose current wants more than `width` (plan-fix v1.11). Returns the area per net in mm2."""
    out, prio = {}, 20
    order = sorted(set(nets) | set(switch), key=lambda n: (n not in switch, n))
    done = []
    for net in order:
        info = board.FindNet(net)
        if info is None:
            continue
        for layer in (pcbnew.F_Cu, pcbnew.B_Cu, *_inner(board)):
            poly = pcbnew.SHAPE_POLY_SET()
            half = mm(min(8.0, max(width if net not in switch else 1.6, 1.3 * (need or {}).get(net, 0)))) / 2
            for t in _net_tracks(board, info.GetNetCode()):
                if t.GetLayer() != layer or t.GetClass() == "PCB_VIA" or t.GetWidth() <= mm(0.21) and net in WIDTHS and WIDTHS[net] > 0.3 \
                        and pcbnew.ToMM(t.GetLength()) > 1.5:
                    continue
                a, b = t.GetStart(), t.GetEnd()
                c = []
                for q in (a, b):
                    for i in range(8):
                        w = math.pi * (i + 0.5) / 4
                        c.append((int(q.x + half * 1.08 * math.cos(w)), int(q.y + half * 1.08 * math.sin(w))))
                _poly_add(poly, _hull(c))
            pads = []
            if layer not in _inner(board):
                for fp in board.GetFootprints():
                    if fp.GetReference().startswith("TP"):
                        continue
                    for q in fp.Pads():
                        if q.GetNetname() == net and q.IsOnLayer(layer) and (fp.GetReference(), str(q.GetNumber())) not in skip:
                            pads.append(_pad_rect_abs(q))
            g = mm(0.25)
            for i, a in enumerate(pads):
                ca = [(a[0] - g, a[1] - g), (a[2] + g, a[1] - g), (a[2] + g, a[3] + g), (a[0] - g, a[3] + g)]
                if poly.OutlineCount() or len(pads) > 1:
                    _poly_add(poly, ca)
                for b in pads[i + 1:]:
                    d = math.hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3]))
                    if d <= mm(reach if net not in planes else 2.0):
                        _poly_add(poly, _hull(ca + [(b[0] - g, b[1] - g), (b[2] + g, b[1] - g), (b[2] + g, b[3] + g), (b[0] - g, b[3] + g)]))
            if not poly.OutlineCount():
                continue
            prio += 1
            for i in range(poly.OutlineCount()):
                ol = poly.Outline(i)
                z = pcbnew.ZONE(board)
                z.SetLayer(layer)
                z.SetNet(info)
                z.SetLocalClearance(mm(max(0.2, extra_rules.widest(EXTRA))))   # plan-fix v1.18
                z.SetMinThickness(mm(0.25))
                z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
                z.SetAssignedPriority(prio)
                z.SetIslandRemovalMode(getattr(pcbnew, "ISLAND_REMOVAL_MODE_ALWAYS", 0))
                sh = z.Outline()
                sh.NewOutline()
                for k in range(ol.PointCount()):
                    p = ol.CPoint(k)
                    sh.Append(p.x, p.y)
                board.Add(z)
                done.append((net, z))
    fill_zones(board)
    for net, z in done:
        out[net] = out.get(net, 0) + z.GetFilledArea() / 1e12
    return {n: round(a, 1) for n, a in out.items()}


def _pad_rect_abs(pad):
    b = pad.GetBoundingBox()
    return (b.GetX(), b.GetY(), b.GetRight(), b.GetBottom())


def solid_pads(board, rf, power, ground="GND"):
    """Ground pads without thermal spokes where heat or RF needs the copper: exposed pads, RF parts, and big power parts."""
    n = 0
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        ps = [p for p in fp.Pads()]
        nets = {p.GetNetname() for p in ps}
        for p in ps:
            if p.GetNetname() != ground or p.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
                continue
            b = p.GetBoundingBox()
            area = pcbnew.ToMM(b.GetWidth()) * pcbnew.ToMM(b.GetHeight())
            if len(ps) > 3 and area > 1.5 or nets & rf and re.match(r"(C|L|R|D|J)\d", ref) or len(ps) == 2 and nets & power and area > 1.4 \
                    or re.match(r"U\d", ref) and nets & power and len(ps) < 24:
                p.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
                n += 1
    return n


def rf_fence(board, rf, ground="GND", pitch=2.0, keep=()):
    """Ground vias along both sides of the RF tracks on the top layer, every `pitch` mm where there is room."""
    info = board.FindNet(ground)
    n = 0
    for t in list(_tracks(board)):
        if t.GetNetname() not in rf or t.GetLayer() != pcbnew.F_Cu:
            continue
        L = pcbnew.ToMM(t.GetLength())
        if L < 0.8:
            continue
        a, b = t.GetStart(), t.GetEnd()
        ux, uy = (b.x - a.x) / t.GetLength(), (b.y - a.y) / t.GetLength()
        off = pcbnew.ToMM(t.GetWidth()) / 2 + 0.3 + 0.35
        k = max(1, int(L / pitch))
        for i in range(k):
            s = (i + 0.5) * L / k
            for side in (1, -1):
                x = pcbnew.ToMM(a.x) + ux * s - uy * off * side - ORIGIN[0]
                y = pcbnew.ToMM(a.y) + uy * s + ux * off * side - ORIGIN[1]
                if _pad_clear(board, x, y, _via_r(0.5), info.GetNetCode(), keep=keep, clearance=0.25):
                    _new_via(board, x, y, info, 0.5, 0.3)
                    n += 1
    return n


def _zones(board):
    """Board zones as ZONE objects. KiCad 9's Python hands back bare SWIG pointers when iterating
    board.Zones(), so use GetArea(i) there."""
    try:
        zs = list(board.Zones())
        if all(hasattr(z, "GetIsRuleArea") for z in zs):
            return zs
    except Exception:
        pass
    return [board.GetArea(i) for i in range(board.GetAreaCount())]


def fill_zones(board):
    try:
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        return None
    except Exception as e:
        return f"zone fill failed: {e}"


# ---------------------------------------------------------------- DSN tweaks

def current_nets(spec):
    """Nets that carry the board's current although no name says so (plan-fix v1.6): both ends of power inductors, fuses and
    sense resistors, and the drain and source nets of the MOSFETs in the supply path."""
    out = set()
    for p in spec.get("parts") or []:
        fp, pins, ref = p.get("footprint", ""), p.get("pins") or {}, p.get("ref", "")
        big = re.search(r"_(2512|2010|1210|1218|2520)_|XAL|SRN|IHLP|SRP|L_Bourns|L_Coilcraft|L_Wuerth_HC", fp)
        if re.match(r"(L|R|F)\d", ref) and (big or ref[0] == "F"):
            out |= set(pins.values())
        elif re.match(r"Q\d", ref):
            count = {}
            for n in pins.values():
                count[n] = count.get(n, 0) + 1
            gate = {pins.get("4")} if len(pins) >= 5 else {pins.get("1")}
            out |= set(count) - gate
    return {n for n in out if n and not re.match(r"^(GND|AGND|PGND)\w*$", n)}


LOAD_SWITCH = re.compile(r"^(TPS22|TPS259|AP22|AP2[12]\d|SIP32|MIC20|MIC9[04]|LTC44|LM66)", re.I)


def supply_nets(spec, power):
    """The rest of the supply path (plan-fix v1.7): from the named supplies on through fuses, beads, jumpers, diodes, MOSFETs and
    load switches. {net: track width}: 0.5 mm in the main path, 0.25 mm behind the small beads (0402 and less) of one chip."""
    gnd = re.compile(r"^(GND|AGND|PGND|DGND)\w*$")
    bulk, plugs = set(), set()
    for p in spec.get("parts") or []:
        nets = set((p.get("pins") or {}).values())
        if re.match(r"C\d", p["ref"]) and any(gnd.match(n) for n in nets) and re.match(r"\s*(100\s*n|[\d.]+\s*[uµμ])F", str(p.get("value", "")), re.I):
            bulk |= {n for n in nets if not gnd.match(n)}
        if p["ref"][0] == "J":
            plugs |= nets
    named = lambda n: n in bulk or n in plugs and re.match(r"^V[A-Z]|.*_V[A-Z]|.*\d+V", n)
    out = {n: POWER_TRACK for n in power if not gnd.match(n)}
    for p in spec.get("parts") or []:                       # a supply with a pin on a connector
        if p["ref"][0] == "J":
            out.update({n: POWER_TRACK for n in (p.get("pins") or {}).values() if re.match(r"^V(BUS|EXT|BAT|BAY|IN|CC|DD|SYS|MOT)|.*_V(BUS|CC|DD|IN)$", n)})
    grown = True
    while grown:
        grown = False
        for p in spec.get("parts") or []:
            ref, val, fp, pins = p["ref"], str(p.get("value", "")), p.get("footprint", ""), p.get("pins") or {}
            nets = [n for n in pins.values() if not gnd.match(n)]
            small = bool(re.search(r"_(0201|0402)_", fp))
            if re.match(r"(FB|F)\d", ref) or re.match(r"JP\d", ref) or re.match(r"D\d", ref) and re.match(r"(SS|B|MBR|SK|PMEG|1N58)\d", val) \
                    or re.match(r"R\d", ref) and re.match(r"0(\.0\d*)?\s*(R|Ω|ohm)?$|\d+\s*m(R|Ω|ohm)?$", val) or re.match(r"U\d", ref) and LOAD_SWITCH.match(val):
                here = [out[n] for n in nets if n in out]
                if not here:
                    continue
                w = 0.25 if small else max(here)
                for n in nets:
                    if n not in out and (named(n) or re.match(r"(FB|F)\d", ref) or p["ref"][:2] == "JP" and re.search(r"FEED|^V|_V|\dV", n)):
                        out[n], grown = w, True
    return out


def fatten(board, widths, clearance):
    """Tracks that the router made narrow get their full width back, or as much of it as fits (plan-fix v1.7). The last step at a
    small pad stays no wider than the pad. Returns the number of tracks made wider."""
    n, pads = 0, {}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetname() in widths:
                r = _pad_rect_abs(p)
                pads.setdefault(p.GetNetCode(), []).append((r, min(r[2] - r[0], r[3] - r[1])))
    for t in list(_tracks(board)):
        want = widths.get(t.GetNetname())
        if not want or t.GetClass() == "PCB_VIA" or t.GetWidth() >= mm(want) - 1000 or t.IsLocked() and t.GetLength() < mm(0.3):
            continue
        old, top = t.GetWidth(), mm(want)
        for q in (t.GetStart(), t.GetEnd()):
            for r, least in pads.get(t.GetNetCode(), ()):
                if r[0] <= q.x <= r[2] and r[1] <= q.y <= r[3]:
                    top = min(top, max(least, old))
        w = top
        while w > old + 10000:
            t.SetWidth(int(w))
            if not _collides(board, t, t.GetLayer(), clearance):
                n += 1
                break
            w -= mm(0.05)
        else:
            t.SetWidth(old)
    return n


def switch_nets(spec):
    """The net between a converter chip and its power inductor: short, wide, on the top layer only."""
    out, ends = set(), {}
    for p in spec.get("parts") or []:
        if re.match(r"L\d", p.get("ref", "")) and re.search(r"XAL|SRN|IHLP|SRP|L_Bourns|L_Coilcraft|L_Wuerth", p.get("footprint", "")):
            for n in (p.get("pins") or {}).values():
                ends[n] = 1
    for p in spec.get("parts") or []:
        if re.match(r"(U|IC)\d", p.get("ref", "")):
            for num, n in (p.get("pins") or {}).items():
                if n in ends:
                    ends[n] = 2 if ends[n] == 1 else ends[n]
                    out.add(n)
    supply = set(((spec.get("board") or {}).get("layout") or {}).get("power_nets") or [])
    return out - supply


def supply_plane(spec, power, ground):
    """The supply net with the most pins; it gets the plane on layer 3. None when no net has 12 pins or more."""
    count = {}
    for p in spec.get("parts") or []:
        for n in (p.get("pins") or {}).values():
            if n in power and n != ground:
                count[n] = count.get(n, 0) + 1
    best = max(count, key=lambda n: (count[n], n), default=None)
    return best if best and count[best] >= 12 else None


def shunts(spec):
    """[(resistor, {net: (chip, pin)})]: current-sense resistors (50 mOhm or less) and the amplifier that reads both ends."""
    out = []
    parts = spec.get("parts") or []
    for p in parts:
        m = re.match(r"\s*([\d.]+)\s*(m|mohm|milliohm|R|ohm)?\b", str(p.get("value", "")), re.I)
        pins = p.get("pins") or {}
        if not re.match(r"R\d", p.get("ref", "")) or len(pins) != 2 or not m:
            continue
        ohm = float(m.group(1)) * (1e-3 if (m.group(2) or "").startswith("m") else 1)
        raw = re.match(r"0?\.0\d+|\d+m|0", str(p.get("value", "")).strip())
        if not raw or not 0 < ohm <= 0.05:
            continue
        ends = set(pins.values())
        for u in parts:
            if re.match(r"(U|IC)\d", u.get("ref", "")):
                got = {}
                for num, n in (u.get("pins") or {}).items():
                    if n in ends:
                        got.setdefault(n, num)
                if set(got) == ends:
                    out.append((p["ref"], {n: (u["ref"], num) for n, num in got.items()}))
    return out


def kelvin(board, spec):
    """Sense lines of current-sense amplifiers: a thin track of their own from the chip's pin to the resistor's pad (Kelvin)."""
    n = 0
    for ref, ends in shunts(spec):
        r = board.FindFootprintByReference(ref)
        for net, (chip, num) in ends.items():
            u = board.FindFootprintByReference(chip)
            a = next((q for q in u.Pads() if str(q.GetNumber()) == str(num)), None) if u else None
            b = next((q for q in r.Pads() if q.GetNetname() == net), None) if r else None
            if a is None or b is None or u.GetLayer() != r.GetLayer():
                continue
            o = r.GetPosition()
            c, bb = b.GetPosition(), b.GetBoundingBox()
            # aim at the inner edge of the resistor pad, where no load current flows
            dx, dy = o.x - c.x, o.y - c.y
            if abs(dx) > abs(dy):
                inner = (c.x + (1 if dx > 0 else -1) * (bb.GetWidth() // 2 - mm(0.3)), c.y)
            else:
                inner = (c.x, c.y + (1 if dy > 0 else -1) * (bb.GetHeight() // 2 - mm(0.3)))
            p = a.GetPosition()
            for goal in (inner, (c.x, c.y)):
                done = False
                for pts in _stub_paths(u, a, (p.x, p.y), goal):
                    made = [_new_track(board, pcbnew.VECTOR2I(int(x[0]), int(x[1])), pcbnew.VECTOR2I(int(y[0]), int(y[1])),
                                       a.GetNet(), 0.2, u.GetLayer()) for x, y in zip(pts, pts[1:])]
                    if any(_collides(board, t, u.GetLayer(), CLEARANCE) for t in made):
                        for t in made:
                            _rm(board, t)
                        continue
                    done = True
                    n += 1
                    break
                if done:
                    break
    return n


RF_TRACK = 0.35          # mm; about 50 ohm over a plane 0.2 mm below (4-layer stack). 2 layers: see place()


def widen_power(dsn_path, power_nets, name="Power", track=None, layers=None):
    """Give the power nets their own 0.5 mm class in the DSN so Freerouting routes them wide."""
    if not power_nets:
        return 0
    t = open(dsn_path, encoding="utf-8").read()
    m = re.search(r"\(class\s+(\"?kicad_default\"?|\"?Default\"?)\s", t)
    if not m:
        return 0
    start = m.start()
    depth, i = 0, start
    while i < len(t):
        depth += t[i] == "("
        depth -= t[i] == ")"
        i += 1
        if depth == 0:
            break
    block = t[start:i]
    head = re.match(r"\(class\s+\S+\s+(\"\"\s+)?", block)
    body_end = block.find("(circuit")
    if body_end < 0:
        body_end = block.find("(rule")
    if not head or body_end < 0:
        return 0
    names = re.findall(r'"[^"]*"|[^\s()]+', block[head.end():body_end])
    want = {n.strip('"') for n in names} & set(power_nets)
    if not want:
        return 0
    keep = [n for n in names if n.strip('"') not in want]
    unit = 1000 if re.search(r"\(unit\s+um\)|\(resolution\s+um", t) else 1
    q = lambda n: f'"{n}"' if re.search(r'[\s()"]', n) or n == "" else n
    new_default = block[:head.end()] + " ".join(keep) + "\n      " + block[body_end:]
    rest = block[body_end:]
    rest = re.sub(r"\(width\s+[\d.]+\)", f"(width {(track or POWER_TRACK) * unit:g})", rest, count=1)
    if layers and "(circuit" in rest:                     # RF and switch nets: on these layers only
        rest = rest.replace("(circuit", f"(circuit\n        (use_layer {layers})", 1)
    power = f"(class {name} " + " ".join(q(n) for n in sorted(want)) + "\n      " + rest
    t = t[:start] + new_default + "\n    " + power + t[i:]
    open(dsn_path, "w", encoding="utf-8").write(t)
    return len(want)


# ---------------------------------------------------------------- SES import fallback

def _sexp(text):
    """Tiny s-expression reader: nested lists of strings."""
    toks = re.findall(r'\(|\)|"[^"]*"|[^\s()]+', text)
    stack, cur = [], []
    for t in toks:
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            done, cur = cur, stack.pop()
            cur.append(done)
        else:
            cur.append(t.strip('"'))
    return cur[0] if cur else []


def import_ses_python(board, ses_path):
    """Adds the wires and vias of a Freerouting session to the board (used when pcbnew's own
    ImportSpecctraSES is not available, e.g. KiCad 7). Returns (tracks, vias)."""
    tree = _sexp(open(ses_path, encoding="utf-8").read())

    def find(node, key):
        for n in node:
            if isinstance(n, list) and n and n[0] == key:
                yield n
    res = 10.0
    for pl in find(tree, "placement"):
        for r in find(pl, "resolution"):
            res = float(r[2])
    for ro in find(tree, "routes"):
        for r in find(ro, "resolution"):
            res = float(r[2])
    scale = 1.0 / res / 1000.0          # file units -> mm (resolution um N)
    layers = {"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu}
    for i in range(1, 31):
        layers[f"In{i}.Cu"] = getattr(pcbnew, f"In{i}_Cu", pcbnew.F_Cu)
    vias_sz = {}
    for ro in find(tree, "routes"):
        for lib in find(ro, "library_out"):
            for ps in find(lib, "padstack"):
                m = re.search(r"_(\d+):(\d+)_um", ps[1])
                if m:
                    vias_sz[ps[1]] = (int(m.group(1)) / 1000.0, int(m.group(2)) / 1000.0)
    nt, nv = 0, 0

    def pt(x, y):
        return pcbnew.VECTOR2I(mm(float(x) * scale), mm(-float(y) * scale))
    for ro in find(tree, "routes"):
        for no in find(ro, "network_out"):
            for net in find(no, "net"):
                ni = board.FindNet(net[1])
                for w in find(net, "wire"):
                    for path in find(w, "path"):
                        layer, width = path[1], float(path[2]) * scale
                        xy = path[3:]
                        pts = [pt(xy[k], xy[k + 1]) for k in range(0, len(xy) - 1, 2)]
                        for a, b in zip(pts, pts[1:]):
                            t = pcbnew.PCB_TRACK(board)
                            t.SetStart(a)
                            t.SetEnd(b)
                            t.SetWidth(mm(width))
                            t.SetLayer(layers.get(layer, pcbnew.F_Cu))
                            if ni:
                                t.SetNet(ni)
                            board.Add(t)
                            nt += 1
                for v in find(net, "via"):
                    d, drill = vias_sz.get(v[1], (0.6, 0.3))
                    via = pcbnew.PCB_VIA(board)
                    via.SetPosition(pt(v[2], v[3]))
                    via.SetWidth(mm(d))
                    via.SetDrill(mm(drill))
                    try:
                        via.SetViaType(pcbnew.VIATYPE_THROUGH)
                        via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
                    except Exception:
                        pass
                    if ni:
                        via.SetNet(ni)
                    board.Add(via)
                    nv += 1
    return nt, nv


def via_keepouts(board, extra_rects=(), margin=0.25):
    """Areas where the router may not put a via: under every part (courtyard + 0.25 mm), round every
    through-hole pad and hole (+0.5 mm), and any extra areas (the Pico's body). DSN units: um, y up."""
    out = []
    for fp in board.GetFootprints():
        x0, y0, x1, y1 = box(fp)
        if fp.GetReference() in BALLS or fp.GetReference().startswith("TP") and len(list(fp.Pads())) == 1 and margin <= 0:   # plan-fix v1.18: vias may stand between balls
            continue
        out.append((x0 - margin, y0 - margin, x1 + margin, y1 + margin))
        for p in fp.Pads():
            if p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH):
                bb = p.GetBoundingBox()
                out.append((pcbnew.ToMM(bb.GetX()) - ORIGIN[0] - 0.5, pcbnew.ToMM(bb.GetY()) - ORIGIN[1] - 0.5,
                            pcbnew.ToMM(bb.GetRight()) - ORIGIN[0] + 0.5, pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1] + 0.5))
    out += list(extra_rects)
    return out


def add_wire_keepouts(dsn_path, rects, layers=("F.Cu", "B.Cu")):
    """No copper at all in these areas (screw keep-outs, the Pico antenna): DSN keepouts."""
    t = open(dsn_path, encoding="utf-8").read()
    m = re.search(r"\n(\s*)\(via(?:\s+\"[^\"]*\")+\s*\)", t)
    if not m or not rects:
        return 0
    ind = m.group(1)
    lines = []
    for x0, y0, x1, y1 in rects:
        X0, X1 = (ORIGIN[0] + x0) * 1000, (ORIGIN[0] + x1) * 1000
        Y0, Y1 = -(ORIGIN[1] + y0) * 1000, -(ORIGIN[1] + y1) * 1000
        for L in layers:
            lines.append(f"{ind}(keepout \"\" (polygon {L} 0  {X0:.0f} {Y0:.0f}  {X1:.0f} {Y0:.0f}  "
                         f"{X1:.0f} {Y1:.0f}  {X0:.0f} {Y1:.0f}  {X0:.0f} {Y0:.0f}))")
    t = t[:m.start()] + "\n" + "\n".join(lines) + t[m.start():]
    open(dsn_path, "w", encoding="utf-8").write(t)
    return len(rects)


def add_via_keepouts(dsn_path, rects, layers=("F.Cu", "B.Cu")):
    t = open(dsn_path, encoding="utf-8").read()
    m = re.search(r"\n(\s*)\(via(?:\s+\"[^\"]*\")+\s*\)", t)
    if not m or not rects:
        return 0
    ind = m.group(1)
    lines = []
    for x0, y0, x1, y1 in rects:
        X0, X1 = (ORIGIN[0] + x0) * 1000, (ORIGIN[0] + x1) * 1000
        Y0, Y1 = -(ORIGIN[1] + y0) * 1000, -(ORIGIN[1] + y1) * 1000
        for L in layers:
            lines.append(f"{ind}(via_keepout \"\" (polygon {L} 0  {X0:.0f} {Y0:.0f}  {X1:.0f} {Y0:.0f}  "
                         f"{X1:.0f} {Y1:.0f}  {X0:.0f} {Y1:.0f}  {X0:.0f} {Y0:.0f}))")
    t = t[:m.start()] + "\n" + "\n".join(lines) + t[m.start():]
    open(dsn_path, "w", encoding="utf-8").write(t)
    return len(rects)


AUTOROUTE = """{ind}(autoroute_settings
{ind}  (fanout off) (autoroute on) (postroute on) (vias on)
{ind}  (via_costs 80) (plane_via_costs 5) (start_ripup_costs 100) (start_pass_no 1)
{ind}  (layer_rule F.Cu (active on) (preferred_direction horizontal)
{ind}    (preferred_direction_trace_costs 1.0) (against_preferred_direction_trace_costs 1.5))
{ind}  (layer_rule B.Cu (active on) (preferred_direction vertical)
{ind}    (preferred_direction_trace_costs {bc:g}) (against_preferred_direction_trace_costs {bc2:g}))
{ind})"""
AUTOROUTE_IN2 = """
{ind}  (layer_rule In2.Cu (active on) (preferred_direction vertical)
{ind}    (preferred_direction_trace_costs 1.2) (against_preferred_direction_trace_costs 2.0))"""
AUTOROUTE_IN3 = """
{ind}  (layer_rule In3.Cu (active on) (preferred_direction horizontal)
{ind}    (preferred_direction_trace_costs 1.1) (against_preferred_direction_trace_costs 1.8))"""
FINE = (0.15, (0.5, 0.3), 0.15)      # mm: signal track, via and clearance on boards placed by module (0.5 mm pitch chips)
BOTTOM_COST = 4.0          # B.Cu trace cost vs 1.0 on F.Cu: the bottom stays a ground plane with short jumpers


def drop_outlines(dsn_path):   # plan-fix v1
    """Take the part body drawings out of the DSN. The router does not route by them (body keep-outs are added
    separately), and one badly shaped outline makes Freerouting 2.6.0 stop (NegativeArraySizeException)."""
    text = open(dsn_path, encoding="utf-8").read()
    out, i, n = [], 0, 0
    while True:
        m = re.search(r"\n[ \t]*\(outline ", text[i:])
        if not m:
            out.append(text[i:])
            break
        k = text.index("(", i + m.start())
        out.append(text[i:i + m.start()])
        depth, quoted = 0, False
        while True:
            c = text[k]
            if c == '"':
                quoted = not quoted
            elif not quoted:
                depth += (c == "(") - (c == ")")
            k += 1
            if depth == 0:
                break
        i, n = k, n + 1
    with open(dsn_path, "w", encoding="utf-8") as f:
        f.write("".join(out))
    return n


def dsn_rules(dsn_path, clearance_mm=0.25, bottom_cost=BOTTOM_COST):
    """Router rules KiCad does not write into the DSN: no vias on SMD pads, 45-degree traces, and a
    little more clearance than the 0.2 mm minimum so traces do not squeeze between pins."""
    t = open(dsn_path, encoding="utf-8").read()
    unit = 1000 if re.search(r"\(unit\s+um\)|\(resolution\s+um", t) else 1
    m = re.search(r"\n(\s*)\(via(?:\s+\"[^\"]*\")+\s*\)", t)              # the structure's via line
    if m and "(via_at_smd" not in t:
        ind = m.group(1)
        add = f"\n{ind}(control\n{ind}  (via_at_smd off)\n{ind})"
        if "(snap_angle" not in t:
            add += f"\n{ind}(snap_angle fortyfive_degree)"
        if "(autoroute_settings" not in t and "(layer B.Cu" in t:
            a = AUTOROUTE
            if "(layer In2.Cu" in t:
                a = a.replace("\n{ind}  (layer_rule B.Cu", AUTOROUTE_IN2 + (AUTOROUTE_IN3 if "(layer In3.Cu" in t else "") + "\n{ind}  (layer_rule B.Cu")
            add += "\n" + a.format(ind=ind, bc=bottom_cost, bc2=bottom_cost * 2)
        t = t[:m.end()] + add + t[m.end():]
    want = clearance_mm * unit
    t = re.sub(r"\(clearance\s+([\d.]+)\)", lambda c: f"(clearance {max(float(c.group(1)), want):g})", t)
    t = re.sub(r"\(clearance\s+([\d.]+)(\s+\(type\s+default_smd\))",
               lambda c: f"(clearance {max(float(c.group(1)), want):g}{c.group(2)}", t)
    open(dsn_path, "w", encoding="utf-8").write(t)


def dsn_vias_in_pads(dsn_path):
    """The brief allows vias in pads (filled and capped by the board maker)."""
    t = open(dsn_path, encoding="utf-8").read()
    open(dsn_path, "w", encoding="utf-8").write(t.replace("(via_at_smd off)", "(via_at_smd on)"))


def given_tracks(board):
    """Draws the track table of the brief. Returns (tracks, vias, connections still open)."""
    n = v = 0
    for name, layer, size, pts in GIVEN_TRACKS:
        net = board.FindNet(name)
        if net is None:
            raise ValueError(f"the track table names net {name}, which this design does not have")
        if layer == "via":
            for x, y in pts:
                one = _new_via(board, x, y, net)
                one.SetWidth(mm(size[0]))
                one.SetDrill(mm(size[1]))
                one.SetLocked(True)
                v += 1
        else:
            for a, b in zip(pts, pts[1:]):
                _new_track(board, at(*a), at(*b), net, size[0], board.GetLayerID(layer)).SetLocked(True)
                n += 1
    fill_zones(board)
    board.BuildConnectivity()
    return n, v, board.GetConnectivity().GetUnconnectedCount(False)


def _copy(v):
    """pcbnew hands back points by reference: copy one before the track it belongs to changes."""
    return pcbnew.VECTOR2I(int(v.x), int(v.y))


def _seg_dist(p1, p2, q1, q2):
    """Shortest distance between segments p1-p2 and q1-q2 (any units)."""
    def pt_seg(p, a, b):
        ax, ay, bx, by = a[0], a[1], b[0], b[1]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
        return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    d1, d2 = cross(q1, q2, p1), cross(q1, q2, p2)
    d3, d4 = cross(p1, p2, q1), cross(p1, p2, q2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 and d2 and d3 and d4:
        return 0.0
    return min(pt_seg(p1, q1, q2), pt_seg(p2, q1, q2), pt_seg(q1, p1, p2), pt_seg(q2, p1, p2))


def _rect_seg_dist(r, a, b):
    """Distance from segment a-b to the rectangle r = (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = r
    if x0 <= a[0] <= x1 and y0 <= a[1] <= y1:
        return 0.0
    edges = [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]
    return min(_seg_dist(a, b, e0, e1) for e0, e1 in edges)


def _via_width(v):
    """KiCad 9 wants a layer here, and writes a warning every time without one."""
    try:
        return v.GetWidth(pcbnew.F_Cu)
    except TypeError:
        return v.GetWidth()


_PADS = {}


def _pad_rect_kept(p):
    """The pad's box, grown when the part itself asks for more than the usual 0.2 mm around it (a fiducial wants 0.6 mm)."""
    bb = p.GetBoundingBox()
    fp, own = p.GetParentFootprint(), 0
    for o in (p, fp):
        try:
            own = own or o.GetLocalClearance() or 0
        except Exception:
            pass
    g = max(0, int(own) - mm(0.2))
    return bb.GetX() - g, bb.GetY() - g, bb.GetRight() + g, bb.GetBottom() + g


def _pad_boxes(board, layer):
    """[(net code, box)] of the pads on this layer. Kept, because parts no longer move once tracks are drawn."""
    n = len(board.GetFootprints())
    if _PADS.get("key") != n:
        _PADS.clear()
        _PADS["key"] = n
    if layer not in _PADS:
        _PADS[layer] = []
        for fp in board.GetFootprints():
            for p in fp.Pads():
                if p.IsOnLayer(layer):
                    _PADS[layer].append((p.GetNetCode(), _pad_rect_kept(p)))
    return _PADS[layer]


def _collides(board, track, layer, clearance=0.2):
    """True if the track comes closer than clearance mm to copper of another net on its layer
    (pads as their bounding boxes, so the check errs on the safe side)."""
    cl = mm(clearance)
    a, b = track.GetStart(), track.GetEnd()
    a, b = (a.x, a.y), (b.x, b.y)
    hw = track.GetWidth() / 2
    net = track.GetNetCode()
    if BOARD_WH[0]:                                    # board edge: keep 0.5 mm + half the track width
        e = mm(EDGE_COPPER) + hw + mm(0.05)
        for x, y in (a, b):
            if (x < mm(ORIGIN[0]) + e or y < mm(ORIGIN[1]) + e or
                    x > mm(ORIGIN[0] + BOARD_WH[0]) - e or y > mm(ORIGIN[1] + BOARD_WH[1]) - e):
                return True
    n = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / mm(0.25)))
    for z in _zones(board):                            # keep-out areas (antenna, screw heads)
        try:
            if not z.GetIsRuleArea() or not z.GetDoNotAllowTracks() or not z.IsOnLayer(layer):
                continue
            ol = z.Outline()
            r = int(hw + mm(0.1))
            for i in range(n + 1):
                x, y = a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n
                for ox, oy in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r)):
                    if ol.Contains(pcbnew.VECTOR2I(int(x + ox), int(y + oy))):
                        return True
        except Exception:
            continue
    X0, X1, Y0, Y1 = min(a[0], b[0]) - hw - cl, max(a[0], b[0]) + hw + cl, min(a[1], b[1]) - hw - cl, max(a[1], b[1]) + hw + cl
    for code, r in _pad_boxes(board, layer):
        if code != net and r[0] < X1 and r[2] > X0 and r[1] < Y1 and r[3] > Y0 and _rect_seg_dist(r, a, b) < hw + cl:
            return True
    for o, code, lay in _items(board)["flat"].values():
        if code == net or o is track or lay is not None and lay != layer:
            continue
        if lay is None:
            c = o.GetPosition()
            if _seg_dist(a, b, (c.x, c.y), (c.x, c.y)) < hw + _via_width(o) / 2 + cl:
                return True
        else:
            s0, s1 = o.GetStart(), o.GetEnd()
            if _seg_dist(a, b, (s0.x, s0.y), (s1.x, s1.y)) < hw + o.GetWidth() / 2 + cl:
                return True
    return False


def fix_thin(board, floor, clearance):   # plan-fix v1.6.10
    """The router narrows a track to squeeze past a tight spot, also below what the board maker can make. Such pieces get the
    smallest allowed width back where the clearance stays, and are taken out where it does not (the connection is then drawn
    again or reported as open). Returns (widened, taken out)."""
    wide, out = 0, 0
    for t in _tracks(board):
        old = t.GetWidth()
        if old >= mm(floor) - 1000:
            continue
        t.SetWidth(mm(floor))
        if _collides(board, t, t.GetLayer(), clearance - 0.002):
            _rm(board, t)
            out += 1
        else:
            wide += 1
    return wide, out


def too_thin(board, floor):
    """Nets with a track narrower than the board maker's limit, for the report."""
    return sorted({t.GetNetname() for t in _tracks(board) if t.GetWidth() < mm(floor) - 1000})


def center_on_pads(board):
    """Acid-trap clean-up: a track that ends on a pad but off its centre is moved to end exactly at the pad
    centre (with any other track ends at the same point), so every trace enters its pad straight at the
    centre instead of clipping the pad's side at an angle. Returns how many ends were moved."""
    tracks = _tracks(board)
    by_pt = {}
    for t in tracks:
        for which in ("s", "e"):
            p = t.GetStart() if which == "s" else t.GetEnd()
            by_pt.setdefault((t.GetNetCode(), t.GetLayer(), p.x, p.y), []).append((t, which))
    moved = 0
    tol = mm(0.02)
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            if pad.GetNetCode() <= 0:
                continue
            c = _copy(pad.GetPosition())
            for (net, layer, x, y), ends in list(by_pt.items()):
                if net != pad.GetNetCode() or not pad.IsOnLayer(layer):
                    continue
                if abs(x - c.x) <= tol and abs(y - c.y) <= tol:
                    continue
                pt = pcbnew.VECTOR2I(int(x), int(y))
                try:
                    inside = pad.HitTest(pt)
                except Exception:
                    bb = pad.GetBoundingBox()
                    inside = bb.GetX() <= x <= bb.GetRight() and bb.GetY() <= y <= bb.GetBottom()
                if not inside:
                    continue
                old = [(t, which, _copy(t.GetStart() if which == "s" else t.GetEnd())) for t, which in ends]
                for t, which, _ in old:
                    (t.SetStart if which == "s" else t.SetEnd)(c)
                if any(_collides(board, t, layer) for t, _w, _p in old):
                    for t, which, p0 in old:      # no room to go straight to the centre: leave it
                        (t.SetStart if which == "s" else t.SetEnd)(p0)
                    continue
                moved += len(old)
                del by_pt[(net, layer, x, y)]
    for t in tracks:                                   # drop segments that shrank to nothing
        a, b = t.GetStart(), t.GetEnd()
        if a.x == b.x and a.y == b.y:
            _rm(board, t)
    return moved


def straight_exits(board):
    """Every trace leaves its pad straight out of the centre along the pad's axis and only then turns 45
    degrees: a track that leaves a pad centre at an odd angle gets a short straight stub first, sized so the
    rest of it runs at exactly 45 degrees where there is room. Returns how many exits were straightened."""
    fixed = 0
    tol = mm(0.02)
    spots = []                                         # (net, centre, half sizes, layer test)
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            if pad.GetNetCode() > 0:
                bb = pad.GetBoundingBox()
                spots.append((pad.GetNetCode(), _copy(pad.GetPosition()), (bb.GetWidth() / 2, bb.GetHeight() / 2), pad.IsOnLayer))
    for v in _vias(board):
        spots.append((v.GetNetCode(), _copy(v.GetPosition()), (_via_width(v) / 2, _via_width(v) / 2), lambda L: True))
    class _P:                                          # pad-like view of a spot
        def __init__(self, n, isl): self.n, self.isl = n, isl
        def GetNetCode(self): return self.n
        def IsOnLayer(self, L): return self.isl(L)
    for net, c, half, isl in spots:
        pad = _P(net, isl)
        if True:
            for t in [t for t in _net_tracks(board, pad.GetNetCode()) if pad.IsOnLayer(t.GetLayer())]:
                a, b = t.GetStart(), t.GetEnd()
                if abs(a.x - c.x) <= tol and abs(a.y - c.y) <= tol:
                    far, start_is_pad = b, True
                elif abs(b.x - c.x) <= tol and abs(b.y - c.y) <= tol:
                    far, start_is_pad = a, False
                else:
                    continue
                dx, dy = far.x - c.x, far.y - c.y
                if dx == 0 or dy == 0:
                    continue                                  # already straight out
                horiz = abs(dx) >= abs(dy)
                major, minor = (abs(dx), abs(dy)) if horiz else (abs(dy), abs(dx))
                edge = (half[0] if horiz else half[1]) + mm(0.3)    # at least clear of the pad / via
                stub = max(major - minor, edge)
                if stub >= major - mm(0.05):
                    continue                                  # no room for a stub plus a bend
                k = (stub / abs(dx)) if horiz else (stub / abs(dy))
                knee = pcbnew.VECTOR2I(int(c.x + (dx if horiz else 0) * (k if horiz else 0) + (0 if horiz else 0)),
                                       int(c.y + (0 if horiz else dy * k)))
                if horiz:
                    knee = pcbnew.VECTOR2I(int(c.x + (stub if dx > 0 else -stub)), int(c.y))
                else:
                    knee = pcbnew.VECTOR2I(int(c.x), int(c.y + (stub if dy > 0 else -stub)))
                s2 = pcbnew.PCB_TRACK(board)
                s2.SetWidth(t.GetWidth())
                s2.SetLayer(t.GetLayer())
                s2.SetNet(t.GetNet())
                s2.SetStart(c)
                s2.SetEnd(knee)
                old = (_copy(t.GetStart()), _copy(t.GetEnd()))
                if start_is_pad:
                    t.SetStart(knee)
                else:
                    t.SetEnd(knee)
                board.Add(s2)
                _changed(board, s2)
                if _collides(board, s2, s2.GetLayer()) or _collides(board, t, t.GetLayer()):
                    _rm(board, s2)
                    t.SetStart(old[0])
                    t.SetEnd(old[1])
                    continue
                fixed += 1
    return fixed



REMOVED = set()


def _uid(item):
    try:
        return item.m_Uuid.AsString()
    except Exception:
        return id(item)


def _rm(board, item):
    """Remove an item once, and never let Python free it afterwards: in KiCad 9 Remove() hands ownership to the
    Python wrapper, so a second wrapper of the same track (from another GetTracks() call) would free it twice."""
    k = _uid(item)
    if k in REMOVED:
        return False
    board.Remove(item)
    try:
        item.thisown = 0
    except Exception:
        pass
    REMOVED.add(k)
    _changed(board, gone=k)
    _KEEP.append(item)
    return True


_KEEP = []


_ITEMS = {}


def _items(board):
    """The board's tracks and vias by id, kept up to date by _new_track, _new_via and _rm: going through all tracks of a big
    board is slow, and the clean-up does it for every pad."""
    if _ITEMS.get("board") is not board:
        _ITEMS.update(board=board, tracks={}, vias={}, nets={}, flat={})
        for t in board.GetTracks():
            _enter(t)
    return _ITEMS


def _enter(t):
    k, code = _uid(t), t.GetNetCode()
    via = t.GetClass() in ("PCB_VIA", "VIA")
    _ITEMS["flat"][k] = (t, code, None if via else t.GetLayer())
    if via:
        _ITEMS["vias"][k] = t
    elif t.GetClass() in ("PCB_TRACK", "TRACK"):
        _ITEMS["tracks"][k] = t
        _ITEMS["nets"].setdefault(code, {})[k] = t


def _changed(board, new=None, gone=None):
    """One item was added or removed."""
    if new is not None:
        REMOVED.discard(_uid(new))              # a track that was taken out and put back can be removed again (plan-fix v1.7)
    if _ITEMS.get("board") is not board:
        return
    if new is not None:
        _enter(new)
    elif gone in _ITEMS["flat"]:
        code = _ITEMS["flat"].pop(gone)[1]
        _ITEMS["vias"].pop(gone, None)
        _ITEMS["tracks"].pop(gone, None)
        _ITEMS["nets"].get(code, {}).pop(gone, None)


FANS = []                 # plan-fix v1.18: areas of the ball grids; their locked fan-out is not touched by the clean-up
BALLS = set()             # references of the ball grids
EXTRA = {}                # voltages above 30 V, colour of the solder mask (extra_rules.py)


PAIR_NETS = set()         # plan-fix v1.17: nets of the differential pairs; their locked tracks are not touched by the clean-up


def _held(t):   # plan-fix v1.17
    return bool(PAIR_NETS) and t.IsLocked() and t.GetNetname() in PAIR_NETS or bool(FANS) and bga.near(t, FANS)   # plan-fix v1.18


def _tracks(board):
    return [t for t in _items(board)["tracks"].values() if not _held(t)]


def _net_tracks(board, code, every=False):
    return [t for t in _items(board)["nets"].get(code, {}).values() if every or not _held(t)]


def _vias(board):
    return list(_items(board)["vias"].values())


def _anchors(board):
    """Pad and via centres, by net: {(net, x, y): (half_w, half_h)} in internal units."""
    out = {}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() > 0:
                c, bb = p.GetPosition(), p.GetBoundingBox()
                out[(p.GetNetCode(), c.x, c.y)] = (bb.GetWidth() / 2, bb.GetHeight() / 2)
    for v in _vias(board):
        c = v.GetPosition()
        out[(v.GetNetCode(), c.x, c.y)] = (_via_width(v) / 2, _via_width(v) / 2)
    if FANS:   # plan-fix v1.18
        out.update(bga.borders(_items(board)["tracks"].values(), FANS))
    return out


def _octo(dx, dy, tol):
    return abs(dx) <= tol or abs(dy) <= tol or abs(abs(dx) - abs(dy)) <= tol


def align_vias(board, max_offset=1.0):
    """No needless dog-legs: when a via is reached from a pad centre by a bent path but sits within
    max_offset mm of being in line with the pad, the via moves into line and the path becomes one
    straight track (the via's tracks on the other side follow it)."""
    fixed, lim = 0, mm(max_offset)
    tracks = _tracks(board)
    pads = {}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() > 0 and p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD:
                c = p.GetPosition()
                pads[(p.GetNetCode(), p.GetLayer(), c.x, c.y)] = p
    def ends_at(pt, net, layer=None):
        return [(t, w) for t in tracks for w in ("s", "e")
                if t.GetNetCode() == net and (layer is None or t.GetLayer() == layer)
                and (t.GetStart() if w == "s" else t.GetEnd()) == pt]
    for v in _vias(board):
        if any(r[0] <= v.GetPosition().x <= r[2] and r[1] <= v.GetPosition().y <= r[3] for r in FANS):   # plan-fix v1.18
            continue
        vp, net = _copy(v.GetPosition()), v.GetNetCode()
        for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
            here = ends_at(vp, net, layer)
            if len(here) != 1:
                continue
            chain, cur, (t, w) = [], vp, here[0]
            while len(chain) < 3:                   # walk up to 3 segments to a pad centre
                chain.append(t)
                cur = _copy(t.GetEnd() if w == "s" else t.GetStart())
                if (net, layer, cur.x, cur.y) in pads:
                    break
                nxt = [e for e in ends_at(cur, net, layer) if e[0] is not t]
                if len(nxt) != 1:
                    cur = None
                    break
                t, w = nxt[0]
            if cur is None or (net, layer, cur.x, cur.y) not in pads or len(chain) < 2:
                continue
            dx, dy = vp.x - cur.x, vp.y - cur.y
            if abs(dx) <= lim and abs(dy) > 2 * lim:
                newv = pcbnew.VECTOR2I(cur.x, vp.y)
            elif abs(dy) <= lim and abs(dx) > 2 * lim:
                newv = pcbnew.VECTOR2I(vp.x, cur.y)
            else:
                continue
            other = [e for e in ends_at(vp, net) if e[0].GetLayer() != layer]
            saved = [(e[0], _copy(e[0].GetStart()), _copy(e[0].GetEnd())) for e in other]
            for c in chain:
                _rm(board, c)
            st = _new_track(board, _copy(cur), newv, board.FindNet(v.GetNetname()), pcbnew.ToMM(chain[0].GetWidth()), layer)
            v.SetPosition(newv)
            for o, ww in other:
                (o.SetStart if ww == "s" else o.SetEnd)(newv)
            bad = _collides(board, st, layer) or any(_collides(board, o, o.GetLayer()) for o, _ in other) \
                or not _pad_clear(board, pcbnew.ToMM(newv.x) - ORIGIN[0], pcbnew.ToMM(newv.y) - ORIGIN[1],
                                  pcbnew.ToMM(_via_width(v)) / 2, net, skip_fp=None, clearance=0.2, skip_via=v)
            if bad:
                _rm(board, st)
                for c in chain:
                    board.Add(c)
                    _changed(board, c)
                v.SetPosition(vp)
                for o, a, b in saved:
                    o.SetStart(a)
                    o.SetEnd(b)
                continue
            tracks = _tracks(board)
            fixed += 1
            break
    return fixed


def drop_tiny(board, limit=0.05):
    """Remove track slivers shorter than limit mm (left by the clean-ups), joining their neighbours."""
    n = 0
    for t in _tracks(board):
        a, b = _copy(t.GetStart()), _copy(t.GetEnd())
        if math.hypot(b.x - a.x, b.y - a.y) >= mm(limit):
            continue
        for o in _tracks(board):
            if o is t or o.GetNetCode() != t.GetNetCode() or o.GetLayer() != t.GetLayer():
                continue
            if o.GetStart() == b:
                o.SetStart(a)
            if o.GetEnd() == b:
                o.SetEnd(a)
        _rm(board, t)
        n += 1
    return n


def octilinear(board):
    """Every track segment at 0, 45 or 90 degrees: an odd-angle segment becomes a straight run plus
    a 45-degree run (straight part at the pad or via end). Returns (fixed, left)."""
    tol = mm(0.01)
    anchors = _anchors(board)
    fixed = left = 0
    for t in _tracks(board):
        a, b = _copy(t.GetStart()), _copy(t.GetEnd())
        dx, dy = b.x - a.x, b.y - a.y
        if _octo(dx, dy, tol):
            continue
        net = t.GetNetCode()
        a_anchor = (net, a.x, a.y) in anchors
        sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
        horiz = abs(dx) >= abs(dy)
        major, minor = (abs(dx), abs(dy)) if horiz else (abs(dy), abs(dx))
        straight = major - minor
        k_straight = pcbnew.VECTOR2I(int(a.x + (sx * straight if horiz else 0)), int(a.y + (0 if horiz else sy * straight)))
        k_diag = pcbnew.VECTOR2I(int(a.x + sx * minor), int(a.y + sy * minor))
        order = [k_straight, k_diag] if a_anchor or (net, b.x, b.y) not in anchors else [k_diag, k_straight]
        done = False
        for knee in order:
            t.SetEnd(knee)
            t2 = _new_track(board, knee, b, t.GetNet(), pcbnew.ToMM(t.GetWidth()), t.GetLayer())
            if _collides(board, t, t.GetLayer()) or _collides(board, t2, t.GetLayer()):
                _rm(board, t2)
                t.SetEnd(b)
                continue
            done = True
            break
        fixed += done
        left += not done
    return fixed, left


def fix_acute(board):
    """Acid traps: where a branch joins a track at under 90 degrees (or two segments meet at a sharp
    V), the joint moves so the branch meets the track square. Returns (fixed, left)."""
    tol = mm(0.01)
    anchors = _anchors(board)
    fixed = left = 0
    def ang(u, v):
        nu, nv = math.hypot(*u), math.hypot(*v)
        if not nu or not nv:
            return 180.0
        c = max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (nu * nv)))
        return math.degrees(math.acos(c))
    def foot(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = dx * dx + dy * dy
        tt = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L if L else -1
        return tt, (a[0] + tt * dx, a[1] + tt * dy)
    for _pass in range(2):
        tracks = _tracks(board)
        pts = {}
        for t in tracks:
            for w in ("s", "e"):
                p = t.GetStart() if w == "s" else t.GetEnd()
                pts.setdefault((t.GetNetCode(), t.GetLayer(), p.x, p.y), []).append((t, w))
        # T-joins onto the middle of another track count as points too
        for t in tracks:
            a, b = t.GetStart(), t.GetEnd()
            for (net, layer, x, y), ends in list(pts.items()):
                if net != t.GetNetCode() or layer != t.GetLayer() or any(e[0] is t for e in ends):
                    continue
                tt, f = foot((x, y), (a.x, a.y), (b.x, b.y))
                if 0.02 < tt < 0.98 and math.hypot(f[0] - x, f[1] - y) <= tol * 5:
                    ends.append((t, "mid"))
        for (net, layer, x, y), ends in pts.items():
            if (net, x, y) in anchors or len(ends) < 2:
                continue
            P = (x, y)
            dirs = []
            for t, w in ends:
                if w == "mid":
                    a, b = t.GetStart(), t.GetEnd()
                    dirs += [(t, w, (a.x - x, a.y - y), (a.x, a.y)), (t, w, (b.x - x, b.y - y), (b.x, b.y))]
                else:
                    o = t.GetEnd() if w == "s" else t.GetStart()
                    dirs.append((t, w, (o.x - x, o.y - y), (o.x, o.y)))
            for i, (t1, w1, d1, far1) in enumerate(dirs):
                if w1 == "mid":
                    continue
                for t2, w2, d2, far2 in dirs:
                    if t2 is t1 or ang(d1, d2) >= 89.0:
                        continue
                    # move t1's joint to the foot of its far end on the line P -> far2
                    tt, f = foot(far1, P, far2)
                    if not (0.05 < tt < 0.95):
                        continue
                    newp = pcbnew.VECTOR2I(int(round(f[0])), int(round(f[1])))
                    others = [e for e in ends if e[0] is not t1 and e[0] is not t2 and e[1] != "mid"]
                    old = (_copy(t1.GetStart()), _copy(t1.GetEnd()))
                    (t1.SetStart if w1 == "s" else t1.SetEnd)(newp)
                    if _collides(board, t1, layer):
                        t1.SetStart(old[0])
                        t1.SetEnd(old[1])
                        left += 1
                        continue
                    if w2 != "mid" and not others and len(ends) == 2:
                        # plain V: shorten the other arm to start at the new joint
                        o2 = (_copy(t2.GetStart()), _copy(t2.GetEnd()))
                        (t2.SetStart if w2 == "s" else t2.SetEnd)(newp)
                        if _collides(board, t2, layer):
                            t2.SetStart(o2[0])
                            t2.SetEnd(o2[1])
                            t1.SetStart(old[0])
                            t1.SetEnd(old[1])
                            left += 1
                            continue
                    fixed += 1
                    break
                else:
                    continue
                break
    return fixed, left



# ---------------------------------------------------------------- v4 rules: bodies, exits, chains, refs

def _pad_rect(p):
    bb = p.GetBoundingBox()
    return (pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1],
            pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1])


def body_keepouts(board, skip=(), quads=False, side=None, m=0.15):
    """Never route under a part: for every SMD part the area between its pad rows (2-pin parts: the gap
    between the two pads; SOT/SOIC: between the two rows) is closed to tracks on both layers."""
    out = []
    for fp in board.GetFootprints():
        if fp.GetReference() in skip or fp.GetReference() in BALLS or side is not None and fp.GetLayer() != side:   # plan-fix v1.18
            continue
        pads = [p for p in fp.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
        if len(pads) < 2 or len(pads) != len(list(fp.Pads())):
            continue
        rs = [_pad_rect(p) for p in pads]
        X0, Y0 = min(r[0] for r in rs), min(r[1] for r in rs)
        X1, Y1 = max(r[2] for r in rs), max(r[3] for r in rs)
        # plan-fix v1.6: chips with pins on all four sides: nothing under the body, the pins fan out outward
        sides = {}
        for r in rs:
            cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
            for k, d in (("l", cx - X0), ("r", X1 - cx), ("t", cy - Y0), ("b", Y1 - cy)):
                if d < 1.2:
                    sides.setdefault(k, []).append(r)
        if quads and len(rs) >= 12 and all(len(sides.get(k, ())) >= 3 for k in "lrtb"):
            q = [r for r in rs if not any(r in v for v in sides.values())]
            in_l, in_r = max(r[2] for r in sides["l"] if r[2] - X0 < 3), min(r[0] for r in sides["r"] if X1 - r[0] < 3)
            in_t, in_b = max(r[3] for r in sides["t"] if r[3] - Y0 < 3), min(r[1] for r in sides["b"] if Y1 - r[1] < 3)
            if not q and in_r - in_l > 1 and in_b - in_t > 1:
                out.append((in_l + m, in_t + m, in_r - m, in_b - m))
            continue
        for ax in (0, 1):                       # split the pads into two groups along x (0) or y (1)
            cs = sorted(((r[ax] + r[ax + 2]) / 2, r) for r in rs)
            gaps = [(cs[i + 1][0] - cs[i][0], i) for i in range(len(cs) - 1)]
            g, i = max(gaps)
            lo = max(r[ax + 2] for _, r in cs[:i + 1])
            hi = min(r[ax] for _, r in cs[i + 1:])
            if hi - lo < 0.3:
                continue
            rect = (lo + m, Y0, hi - m, Y1) if ax == 0 else (X0, lo + m, X1, hi - m)
            if rect[2] - rect[0] > 0.2 and rect[3] - rect[1] > 0.2:
                out.append(rect)
            break
    return out


def between_rows(board, ref_a, ref_b, margin=0.4):
    """Area between two socket rows (the module body that sits over them)."""
    fa, fb = board.FindFootprintByReference(ref_a), board.FindFootprintByReference(ref_b)
    if not fa or not fb:
        return None
    ra = [_pad_rect(p) for p in fa.Pads()]
    rb = [_pad_rect(p) for p in fb.Pads()]
    ya = (min(r[1] for r in ra), max(r[3] for r in ra))
    yb = (min(r[1] for r in rb), max(r[3] for r in rb))
    lo, hi = (ya, yb) if ya[0] < yb[0] else (yb, ya)
    x0 = min(r[0] for r in ra + rb)
    x1 = max(r[2] for r in ra + rb)
    if hi[0] - lo[1] < 2 * margin + 0.5:
        return None
    return (x0, lo[1] + margin, x1, hi[0] - margin)


def _exit_dirs(fp, pad):
    """Directions a track may leave this pad in, straight out: pads in one row (headers, sockets, screw
    terminals) fan out at right angles to the row; other pads leave outward, away from the part body."""
    pads = list(fp.Pads())
    if len(pads) < 2 or fp.GetReference() in BALLS:   # plan-fix v1.18: a ball may be left in any direction
        return None
    xs = [pcbnew.ToMM(p.GetPosition().x) for p in pads]
    ys = [pcbnew.ToMM(p.GetPosition().y) for p in pads]
    if len(pads) >= 3 and max(ys) - min(ys) < 0.3:
        return [(0, 1), (0, -1)]
    if len(pads) >= 3 and max(xs) - min(xs) < 0.3:
        return [(1, 0), (-1, 0)]
    if pad.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
        return None
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    q = pad.GetPosition()
    dx, dy = pcbnew.ToMM(q.x) - cx, pcbnew.ToMM(q.y) - cy
    if abs(dx) < 0.05 and abs(dy) < 0.05:
        return None                              # centre pad (e.g. exposed pad): any way
    if abs(dx) >= abs(dy):
        return [(1 if dx > 0 else -1, 0)]
    return [(0, 1 if dy > 0 else -1)]


def _octo_paths(p, q):
    """Two-leg 0/45/90 paths from p to q: 45 first then straight, and straight first then 45."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    sx, sy = (1 if dx > 0 else -1 if dx < 0 else 0), (1 if dy > 0 else -1 if dy < 0 else 0)
    d = min(abs(dx), abs(dy))
    m1 = (p[0] + sx * d, p[1] + sy * d)
    m2 = (q[0] - sx * d, q[1] - sy * d)
    out = []
    for m in (m1, m2):
        pts = [p, m, q]
        pts = [pts[0]] + [pt for i, pt in enumerate(pts[1:]) if pt != pts[i]]
        out.append(pts)
    return out


def _not_acute(pts, tail=None):
    """No bend sharper than 90 degrees along pts (tail: direction the route carries on in after the last point)."""
    vs = [(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
    if tail:
        vs.append(tail)
    for u, v in zip(vs, vs[1:]):
        if u[0] * v[0] + u[1] * v[1] < -1e-6 * (abs(u[0]) + abs(u[1])) * (abs(v[0]) + abs(v[1])):
            return False
    return all(_octo(v[0], v[1], mm(0.01)) for v in vs[:len(pts) - 1])


def pad_exit_dirs(board, avoid=()):
    """Every track leaves its pad straight out in an allowed direction (outward from the part, or square to a
    pin row) for a stub, and only then turns 45: a track that runs toward the next pin or into its own part is
    re-laid over its first few mm (stub, then at most two 0/45/90 legs back onto the old route, no sharp
    bends). Returns (fixed, left as is)."""
    fixed, left = 0, 0
    tol = mm(0.02)
    anchors = _anchors(board)
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            if pad.GetNetCode() <= 0:
                continue
            dirs = _exit_dirs(fp, pad)
            if not dirs:
                continue
            c = _copy(pad.GetPosition())
            bb = pad.GetBoundingBox()
            net = pad.GetNetCode()
            for t in [t for t in _net_tracks(board, net) if pad.IsOnLayer(t.GetLayer())]:
                if _uid(t) in REMOVED:
                    continue
                a, b = t.GetStart(), t.GetEnd()
                if abs(a.x - c.x) <= tol and abs(a.y - c.y) <= tol:
                    far = _copy(b)
                elif abs(b.x - c.x) <= tol and abs(b.y - c.y) <= tol:
                    far = _copy(a)
                else:
                    continue
                dx, dy = far.x - c.x, far.y - c.y
                L = math.hypot(dx, dy)
                if L == 0:
                    continue
                if any(abs(dx / L - ux) < 1e-3 and abs(dy / L - uy) < 1e-3 for ux, uy in dirs):
                    continue                     # already straight out the right way
                lay = t.GetLayer()
                # the route's next few points after the pad: (point, track that reaches it)
                chain, node, cur = [(far, t)], far, t
                while len(chain) < 4 and (net, node.x, node.y) not in anchors:
                    nxt = [u for u in _net_tracks(board, net) if u is not cur and u.GetLayer() == lay
                           and ((u.GetStart().x, u.GetStart().y) == (node.x, node.y) or (u.GetEnd().x, u.GetEnd().y) == (node.x, node.y))]
                    if len(nxt) != 1:
                        break
                    u = nxt[0]
                    node = _copy(u.GetEnd() if (u.GetStart().x, u.GetStart().y) == (node.x, node.y) else u.GetStart())
                    chain.append((node, u))
                    cur = u
                done = False
                for ux, uy in sorted(dirs, key=lambda u: -(u[0] * dx + u[1] * dy)):
                    half = bb.GetWidth() / 2 if ux else bb.GetHeight() / 2
                    for k in range(len(chain)):
                        g, last = chain[k]
                        tail = None
                        if (net, g.x, g.y) not in anchors and k + 1 < len(chain):
                            h = chain[k + 1][0]
                            tail = (h.x - g.x, h.y - g.y)
                        along = ux * (g.x - c.x) + uy * (g.y - c.y)
                        side = abs(uy * (g.x - c.x) - ux * (g.y - c.y))
                        stubs = [half + mm(0.4)]
                        if along - side > stubs[0]:
                            stubs.insert(0, along - side)        # stub then one clean 45 onto the target
                        for stub in stubs:
                            knee = (c.x + ux * stub, c.y + uy * stub)
                            kx, ky = pcbnew.ToMM(knee[0]) - ORIGIN[0], pcbnew.ToMM(knee[1]) - ORIGIN[1]
                            if any(r[0] <= kx <= r[2] and r[1] <= ky <= r[3] for r in avoid):
                                continue
                            for path in _octo_paths(knee, (g.x, g.y)):
                                pts = [(c.x, c.y)] + path
                                if not _not_acute(pts, tail):
                                    continue
                                w_mm = pcbnew.ToMM(t.GetWidth())
                                new = [_new_track(board, pcbnew.VECTOR2I(int(pts[i][0]), int(pts[i][1])),
                                                  pcbnew.VECTOR2I(int(pts[i + 1][0]), int(pts[i + 1][1])), t.GetNet(), w_mm, lay)
                                       for i in range(len(pts) - 1)]
                                if any(_collides(board, n, lay) for n in new):
                                    for n in new:
                                        _rm(board, n)
                                    continue
                                for _, u in chain[:k + 1]:
                                    _rm(board, u)
                                done = True
                                break
                            if done:
                                break
                        if done:
                            break
                    if done:
                        break
                if done:
                    fixed += 1
                else:
                    left += 1
    return fixed, left


def _graph(board):
    """Track ends by (net, layer, x, y)."""
    g = {}
    for t in _tracks(board):
        for p in (t.GetStart(), t.GetEnd()):
            g.setdefault((t.GetNetCode(), t.GetLayer(), p.x, p.y), []).append(t)
    return g


def single_segments(board):
    """Two pads (or a pad and a via) that one straight or one 45-degree track can join are joined by that one
    track: a bent chain between them (stub + 45, dog-legs) is replaced when the single track is clear."""
    fixed = 0
    tol = mm(0.02)
    anchors = _anchors(board)
    blocked = set()                                  # tried and not free: trying these again after every change took minutes (plan-fix v1.7)
    changed = True
    while changed:
        changed = False
        g = _graph(board)
        for (net, layer, x, y), ts in list(g.items()):
            if (net, x, y) not in anchors:
                continue
            for t0 in ts:
                chain, node, t = [], (x, y), t0
                while True:
                    chain.append(t)
                    a, b = t.GetStart(), t.GetEnd()
                    nxt = (b.x, b.y) if (a.x, a.y) == node else (a.x, a.y)
                    if (net, nxt[0], nxt[1]) in anchors:
                        end = nxt
                        break
                    more = [u for u in g.get((net, layer, nxt[0], nxt[1]), []) if u is not t]
                    if len(more) != 1 or len(chain) > 6:
                        end = None
                        break
                    node, t = nxt, more[0]
                if end is None or len(chain) < 2 or end == (x, y) or (net, layer, (x, y), end) in blocked:
                    continue
                dx, dy = end[0] - x, end[1] - y
                if not _octo(dx, dy, tol):
                    continue
                ids = {id(c) for c in chain}
                segs = [((c.GetStart().x, c.GetStart().y), (c.GetEnd().x, c.GetEnd().y)) for c in chain]
                tee = False                          # another branch joins the chain part-way: keep it
                for u in _net_tracks(board, net):
                    if u.GetLayer() != layer or any(_uid(u) == _uid(c) for c in chain):
                        continue
                    for q in ((u.GetStart().x, u.GetStart().y), (u.GetEnd().x, u.GetEnd().y)):
                        if q in ((x, y), end):
                            continue
                        if any(_seg_dist(a2, b2, q, q) <= tol for a2, b2 in segs):
                            tee = True
                if tee:
                    blocked.add((net, layer, (x, y), end))
                    continue
                s = _new_track(board, pcbnew.VECTOR2I(int(x), int(y)), pcbnew.VECTOR2I(int(end[0]), int(end[1])),
                               t0.GetNet(), pcbnew.ToMM(max(c.GetWidth() for c in chain)), layer)
                if _collides(board, s, layer):
                    _rm(board, s)
                    blocked |= {(net, layer, (x, y), end), (net, layer, end, (x, y))}
                    continue
                for c in chain:
                    _rm(board, c)
                blocked |= {(net, layer, (x, y), end), (net, layer, end, (x, y))}      # each pair once: a slightly skew one comes back in two pieces, for ever
                fixed += 1
                changed = True
                break
            if changed:
                break
    return fixed


def unjag(board, clearance=0.15):
    """No jagged tracks: a run with needless corners between two fixed ends is redrawn with fewer bends (straight, or one 45-degree
    leg), piece by piece, where the way is clear. A track keeps leaving a chip's pin straight out. Returns the corners removed."""
    pads = {}
    for fp in board.GetFootprints():
        many = len(list(fp.Pads())) > 3
        for p in fp.Pads():
            c = p.GetPosition()
            pads[(p.GetNetCode(), c.x, c.y)] = (fp, p) if many else None
    anchors, gone = _anchors(board), 0
    g = _graph(board)
    ends = {}
    for (net, layer, x, y) in g:
        ends.setdefault((net, layer), []).append((x, y))
    for (net, x, y) in anchors:                             # a pad or via that a track only passes over is joined there too
        for (n2, layer) in list(ends):
            if n2 == net:
                ends[(n2, layer)].append((x, y))
    seen, runs = set(), []
    for (net, layer, x, y), ts in list(g.items()):
        if len(ts) == 2 and (net, x, y) not in anchors:
            continue
        for t in ts:
            if _uid(t) in seen:
                continue
            pts, chain, node = [(x, y)], [], (x, y)
            while True:
                chain.append(t)
                seen.add(_uid(t))
                a, b = t.GetStart(), t.GetEnd()
                node = (b.x, b.y) if (a.x, a.y) == node else (a.x, a.y)
                pts.append(node)
                more = [u for u in g.get((net, layer, node[0], node[1]), []) if _uid(u) != _uid(t)]
                if len(more) != 1 or (net, node[0], node[1]) in anchors or _uid(more[0]) in seen:
                    break
                t = more[0]
            if len(chain) >= 3 and len({c.GetWidth() for c in chain}) <= 3:
                runs.append((net, layer, pts, chain))

    def way(p, q, i, j, pts, net):
        """Possible new ways from p to q: straight or with one corner, with proper ends."""
        out = [[p, q]] if _octo(q[0] - p[0], q[1] - p[1], mm(0.005)) else [w for w in _octo_paths(p, q) if len(w) == 3]
        good = []
        for w in out:
            u, v = (w[1][0] - w[0][0], w[1][1] - w[0][1]), (w[-2][0] - w[-1][0], w[-2][1] - w[-1][1])
            ok = True
            for at_end, d, pt in ((i == 0, u, p), (j == len(pts) - 1, v, q)):
                hold = pads.get((net, pt[0], pt[1])) if at_end else None
                if hold:
                    dirs = _exit_dirs(*hold)
                    if dirs and not any(d[0] * ux + d[1] * uy > 0 and abs(d[0] * uy - d[1] * ux) < 2000 for ux, uy in dirs):
                        ok = False
            if ok and i > 0:
                ok = _not_acute([pts[i - 1]] + w)
            if ok and j < len(pts) - 1:
                ok = _not_acute(w + [pts[j + 1]])
            if ok:
                good.append(w)
        return good
    for net, layer, pts, chain in runs:
        info, width = chain[0].GetNet(), chain[0].GetWidth()
        again = True
        while again and len(chain) >= 3:
            again = False
            for span in range(len(chain), 1, -1):
                for i in range(0, len(chain) - span + 1):
                    j = i + span
                    p, q = pts[i], pts[j]
                    old = chain[i:j]
                    ways = [w for w in way(p, q, i, j, pts, net) if len(w) - 1 < span]
                    if not ways or any(_seg_dist(pts[k], pts[k + 1], e, e) < mm(0.02) for e in ends.get((net, layer), ())
                                       if e not in pts[i:j + 1] for k in range(i, j)):
                        continue
                    for w in sorted(ways, key=len):
                        made = [_new_track(board, pcbnew.VECTOR2I(int(a[0]), int(a[1])), pcbnew.VECTOR2I(int(b[0]), int(b[1])), info,
                                           pcbnew.ToMM(min(c.GetWidth() for c in old)), layer) for a, b in zip(w, w[1:])]
                        if any(_collides(board, t, layer, clearance) or _crosses_body(board, t, ()) for t in made):
                            for t in made:
                                _rm(board, t)
                            continue
                        for t in old:
                            _rm(board, t)
                        gone += span - len(made)
                        chain[i:j], pts[i:j + 1] = made, list(w)
                        again = True
                        break
                    if again:
                        break
                if again:
                    break
    return gone


def _inner(board):
    """The inner layers that carry tracks: layer 3 of 4, layers 3 and 4 of 6 (2 and 5 are ground planes)."""
    n = board.GetCopperLayerCount()
    return [] if n < 4 else [pcbnew.In2_Cu] if n < 6 else [pcbnew.In2_Cu, pcbnew.In3_Cu]


def _home(board, name):
    """The outer layer a net's parts stand on: the bottom only when all of them do."""
    sides = {fp.GetLayer() for fp in board.GetFootprints() if not fp.GetReference().startswith("TP") for p in fp.Pads() if p.GetNetname() == name}
    return pcbnew.B_Cu if sides == {pcbnew.B_Cu} else pcbnew.F_Cu


def _islands(board, net, filled=None):
    """Copper of a net in connected groups: [[("pad" | "track" | "via", item)]]. Pours and planes are not counted, except the
    filled copper on the layer given as filled: what stands in the same piece of it belongs together."""
    items = []
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() == net:
                items.append(("pad", p, {L for L in (pcbnew.F_Cu, *_inner(board), pcbnew.B_Cu) if p.IsOnLayer(L)}, _pad_rect_abs(p)))
    for t in _net_tracks(board, net, True):
        a, b = t.GetStart(), t.GetEnd()
        items.append(("track", t, {t.GetLayer()}, ((a.x, a.y), (b.x, b.y), t.GetWidth() / 2)))
    for v in _vias(board):
        if v.GetNetCode() == net:
            c = v.GetPosition()
            items.append(("via", v, {pcbnew.F_Cu, *_inner(board), pcbnew.B_Cu}, ((c.x, c.y), (c.x, c.y), _via_width(v) / 2)))
    room = [g if k == "pad" else (min(g[0][0], g[1][0]) - g[2], min(g[0][1], g[1][1]) - g[2], max(g[0][0], g[1][0]) + g[2], max(g[0][1], g[1][1]) + g[2])
            for k, _, _, g in items]
    root = list(range(len(items)))
    def find(i):
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i
    for i, a in enumerate(items):
        for j in range(i):
            b, p, q = items[j], room[i], room[j]
            if p[0] > q[2] or q[0] > p[2] or p[1] > q[3] or q[1] > p[3] or not a[2] & b[2] or find(i) == find(j):
                continue
            x, y = (a, b) if a[0] == "pad" else (b, a)
            if x[0] == "pad" and y[0] == "pad":
                hit = x[3][0] <= y[3][2] and y[3][0] <= x[3][2] and x[3][1] <= y[3][3] and y[3][1] <= x[3][3]
            elif x[0] == "pad":
                hit = _rect_seg_dist(x[3], y[3][0], y[3][1]) < y[3][2] - 1000
            else:
                hit = _seg_dist(x[3][0], x[3][1], y[3][0], y[3][1]) < max(x[3][2], y[3][2]) - 1000
            if hit:
                root[find(i)] = find(j)
    for z in _zones(board) if filled is not None else ():
        if z.GetIsRuleArea() or z.GetNetCode() != net or not z.IsOnLayer(filled):
            continue
        poly = z.GetFilledPolysList(filled)
        for k in range(poly.OutlineCount()):
            here = []
            for i, (kind, it, lay, g) in enumerate(items):
                if filled not in lay:
                    continue
                if kind == "pad":                          # on thermal spokes: look just outside the pad
                    e, cx, cy = mm(0.6), (g[0] + g[2]) / 2, (g[1] + g[3]) / 2
                    pts = [(g[0] - e, cy), (g[2] + e, cy), (cx, g[1] - e), (cx, g[3] + e)]
                else:
                    pts = [g[0], g[1]]
                if any(poly.Contains(pcbnew.VECTOR2I(int(x), int(y)), k) for x, y in pts):
                    here.append(i)
            for i in here[1:]:
                root[find(i)] = find(here[0])
    out = {}
    for i, a in enumerate(items):
        out.setdefault(find(i), []).append(a)
    return list(out.values())


def beside(board, clock, pins=1.7, reach=8.0):
    """Two-pad nets of the pins right beside a chip's clock pins whose other end is close by."""
    out, pads = set(), {}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            pads.setdefault(p.GetNetname(), []).append((fp, p))
    far = lambda a, b: math.hypot(a.GetPosition().x - b.GetPosition().x, a.GetPosition().y - b.GetPosition().y)
    for fp in board.GetFootprints():
        ps = list(fp.Pads())
        if len(ps) < 16:
            continue
        for c in [p for p in ps if p.GetNetname() in clock]:
            for p in ps:
                n = p.GetNetname()
                if n and n not in clock and len(pads[n]) == 2 and far(c, p) <= mm(pins) and max(far(p, q) for _, q in pads[n]) <= mm(reach):
                    out.add(n)
    return out


def close_open(board, skip=(), top_only=(), planes=(), clearance=0.15, seconds=150.0, grid=0.1, margin=8.0, fixed=None, cut=(), ghost=(), explain=None, only=None):
    """The router's last open connections, one by one: a shortest-path search on a fine grid round the gap, on the top, layer 3
    and the bottom. planes = nets with a plane on an inner layer: a via into it is enough. fixed = nets whose tracks stay as they
    are; when it is given, a connection with no free way may push other tracks aside: they are taken out and drawn again another
    way, and all of it is undone when one of them finds no new way. cut = nets whose plane on layer 3 may be cut into pieces by
    tracks: the pieces are joined (the planes must be filled). Returns (closed, still open).
    plan-fix v1.11: ghost = references of small parts that may be moved. For a connection that stays open, explain gets
    {"net", "way": the shortest way if those parts and the movable tracks were not there, "ends"}; nothing is drawn for it.
    only = pad ids: of a net with a plane, only the groups with one of these pads."""
    import heapq
    import time
    t0, done, left = time.time(), 0, []
    has_in2 = board.GetCopperLayerCount() >= 4
    layers = [pcbnew.F_Cu, pcbnew.B_Cu] + _inner(board)
    codes = {}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() > 0:
                codes[p.GetNetCode()] = p.GetNetname()
    def spots(group):
        """Points where a track may start or end: (x, y, layers)."""
        pts = []
        for k, it, lay, g in group:
            if k == "pad":
                c = it.GetPosition()
                pts.append((c.x, c.y, lay))
            else:
                pts += [(g[0][0], g[0][1], lay), (g[1][0], g[1][1], lay)]
        return pts
    def gaps(code, name):
        todo = []
        gs = _islands(board, code, pcbnew.In2_Cu if name in cut else None)
        gs = [g for g in gs if any(k == "pad" for k, *_ in g)]
        if name in planes:
            gs = [g for g in gs if not any(k == "via" or len(lay) == len(layers) for k, _, lay, _ in g)]
            if only is not None:
                gs = [g for g in gs if any(k == "pad" and _uid(it) in only for k, it, _, _ in g)]
            todo += [(0.0, code, name, g, None) for g in gs]
            return todo
        while len(gs) > 1:
            best = None
            for i, a in enumerate(gs):
                for b in gs[i + 1:]:
                    d, p, q = min(((math.hypot(p[0] - q[0], p[1] - q[1]), p, q) for p in spots(a) for q in spots(b)), key=lambda t: t[0])
                    if best is None or d < best[0]:
                        best = (d, a, b)
            d, a, b = best
            todo.append((d, code, name, a, b))
            gs = [g for g in gs if g is not a and g is not b] + [a + b]
        return todo

    G, seeing = mm(grid), [False]
    def search(code, name, A, B, soft=False, ban=()):
        """At the net's own width first; when there is no way, with a fine track (fatten() widens it later where it can)."""
        wide = min(WIDTHS.get(name, FINE[0] if FINE else TRACK), 0.25)
        got = _search(code, name, A, B, soft, ban, wide)
        return got if got is not None or wide <= FINE[0] + 0.01 else _search(code, name, A, B, soft, ban, FINE[0])

    def _search(code, name, A, B, soft, ban, width):
        use = [_home(board, name)] if name in top_only else layers
        sa = spots(A)
        sb = spots(B) if B else []
        sizes = [min(p[3][2] - p[3][0], p[3][3] - p[3][1]) for p in A + (B or []) if p[0] == "pad"]
        width = max(FINE[0], min([width] + [pcbnew.ToMM(z) for z in sizes]))
        if B:
            _, pa, pb = min(((math.hypot(p[0] - q[0], p[1] - q[1]), p, q) for p in sa for q in sb), key=lambda t: t[0])
        else:
            pa = pb = sa[0]
        X0, Y0 = min(pa[0], pb[0]) - mm(margin), min(pa[1], pb[1]) - mm(margin)
        X1, Y1 = max(pa[0], pb[0]) + mm(margin), max(pa[1], pb[1]) + mm(margin)
        e = mm(EDGE_COPPER + 0.05) + mm(width) / 2
        X0, Y0 = max(X0, mm(ORIGIN[0]) + e), max(Y0, mm(ORIGIN[1]) + e)
        X1, Y1 = min(X1, mm(ORIGIN[0] + BOARD_WH[0]) - e), min(Y1, mm(ORIGIN[1] + BOARD_WH[1]) - e)
        ox, oy = pa[0] - int((pa[0] - X0) // G) * G, pa[1] - int((pa[1] - Y0) // G) * G
        W, H = int((X1 - ox) // G) + 1, int((Y1 - oy) // G) + 1
        if W * H > 700000 or W < 2 or H < 2:
            return None
        free = {L: bytearray(b"\x01") * (W * H) for L in use}
        via = bytearray(b"\x01") * (W * H)
        hard = {L: bytearray(b"\x01") * (W * H) for L in use} if soft else None      # 0 = another track that may be moved
        def block(maps, box_, dist, shape):
            """Closes the grid points nearer than dist to a rectangle (4 numbers) or a line (2 points), row by row (plan-fix v1.11)."""
            rect = len(shape) == 4
            if not rect:
                (ax, ay), (bx, by) = shape
                dx, dy = bx - ax, by - ay
                n = dx * dx + dy * dy
            for iy in range(max(0, int((box_[1] - dist - oy) // G)), min(H, int((box_[3] + dist - oy) // G) + 2)):
                y = oy + iy * G
                if rect:
                    d = max(shape[1] - y, y - shape[3], 0)
                    if d >= dist:
                        continue
                    e = math.sqrt(dist * dist - d * d)
                    lo, hi = shape[0] - e, shape[2] + e
                else:
                    lo, hi = 1e18, -1e18
                    for cx, cy in shape:                    # the round ends
                        if abs(y - cy) < dist:
                            e = math.sqrt(dist * dist - (y - cy) ** 2)
                            lo, hi = min(lo, cx - e), max(hi, cx + e)
                    if n:                                   # and the strip between them
                        l, h = -1e18, 1e18
                        w = dist * math.sqrt(n)
                        for k, m, p, q in ((dx, dy * (y - ay), 0.0, n), (-dy, dx * (y - ay), -w, w)):       # p < k * (x - ax) + m < q
                            if k:
                                u, v = sorted(((p - m) / k, (q - m) / k))
                                l, h = max(l, u), min(h, v)
                            elif not p <= m <= q:
                                l, h = 1.0, 0.0
                        if l < h:
                            lo, hi = min(lo, ax + l), max(hi, ax + h)
                i, j = max(0, int((lo - ox) // G) + 1), min(W - 1, int(math.ceil((hi - ox) / G)) - 1)
                if i <= j:
                    for m in maps:
                        m[iy * W + i:iy * W + j + 1] = bytes(j - i + 1)
        hw, cl, vr = mm(width) / 2, mm(clearance) + 2000, mm(FINE[1][0]) / 2
        for fp in board.GetFootprints():
            loose = seeing[0] and fp.GetReference() in ghost
            for p in fp.Pads():
                rr = _pad_rect_abs(p) if p.GetNetCode() else _pad_rect_kept(p)
                if rr[2] < X0 - cl or rr[0] > X1 + cl or rr[3] < Y0 - cl or rr[1] > Y1 + cl:
                    continue
                other = p.GetNetCode() != code
                hole = p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
                f = rr
                if other:
                    for L in use:
                        if p.IsOnLayer(L) or hole:
                            block([hard[L] if loose else free[L]], rr, hw + (mm(0.25) if hole else cl), f)
                if not (loose and other):
                    block([via], rr, vr + (mm(0.3) if hole else cl if other else mm(0.05)), f)
        for o, c2, lay in list(_items(board)["flat"].values()):
            if lay is None:
                c = o.GetPosition()
                seg, w2 = ((c.x, c.y), (c.x, c.y)), _via_width(o) / 2
            else:
                a, b = o.GetStart(), o.GetEnd()
                seg, w2 = ((a.x, a.y), (b.x, b.y)), o.GetWidth() / 2
            bb = (min(seg[0][0], seg[1][0]), min(seg[0][1], seg[1][1]), max(seg[0][0], seg[1][0]), max(seg[0][1], seg[1][1]))
            if bb[2] < X0 - cl - w2 or bb[0] > X1 + cl + w2 or bb[3] < Y0 - cl - w2 or bb[1] > Y1 + cl + w2:
                continue
            f = seg
            if c2 != code:
                give = soft and codes.get(c2) not in fixed and codes.get(c2) not in ban and (lay is None or o.GetWidth() <= mm(0.21))
                for L in use:
                    if lay is None or lay == L:
                        block([hard[L] if give else free[L]], bb, hw + w2 + cl, f)
                block([via], bb, vr + w2 + cl, f)
            elif lay is None:
                block([via], bb, vr + w2 + mm(0.25), f)
        for z in list(_zones(board)) + [z for f in board.GetFootprints() for z in f.Zones()]:      # also the no-track areas inside footprints
            if z.GetIsRuleArea() and (z.GetDoNotAllowTracks() or z.GetDoNotAllowVias()):
                for rr in round_board.boxes(sys.modules[__name__], z):   # plan-fix v1.21
                    for L in use:
                        if z.IsOnLayer(L) and z.GetDoNotAllowTracks():   # an area without vias still takes tracks
                            block([free[L]], rr, hw + mm(0.1), rr)
                    block([via], rr, vr + mm(0.1), rr)
        for L in use:                                       # never under a chip
            if L in _inner(board):
                continue
            for q in body_keepouts(board, quads=True, side=L):
                rr = tuple(mm(v) + (mm(ORIGIN[i % 2])) for i, v in enumerate(q[:4])) if len(q) == 4 and not isinstance(q[0], (tuple, list)) else None
                if rr:
                    block([free[L]] + ([via] if L == pcbnew.F_Cu else []), rr, hw, rr)
        def cell(x, y):
            return int(round((x - ox) / G)), int(round((y - oy) / G))
        goal, start = {}, {}
        for store, sp in ((start, sa), (goal, sb)):
            for x, y, lay in sp:
                ix, iy = cell(x, y)
                if 0 <= ix < W and 0 <= iy < H:
                    for L in lay:
                        if L in use:
                            store.setdefault((ix, iy, L), (x, y))
        if not start or B and not goal:
            return None
        gx, gy = cell(pb[0], pb[1])
        cost = {L: 1.0 if L == pcbnew.F_Cu else 1.1 for L in use}
        dist, prev, heap = {}, {}, []
        for n in start:
            dist[n] = 0.0
            heapq.heappush(heap, (0.0, 0.0, n, None))
        found = None
        while heap:
            _, g0, n, way = heapq.heappop(heap)
            if g0 > dist.get(n, 1e9) + 1e-9:
                continue
            x, y, L = n
            if B and n in goal or not B and L == pcbnew.In2_Cu:
                found = n
                break
            if len(dist) > 900000:
                break
            for dx, dy, st in ((1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)):
                u, v = x + dx, y + dy
                m = (u, v, L)
                if not (0 <= u < W and 0 <= v < H) or not free[L][v * W + u] and m not in goal:
                    continue
                g1 = g0 + st * cost[L] + (0.0 if way in (None, (dx, dy)) else 1.5) + (12.0 if soft and not hard[L][v * W + u] else 0.0)
                if g1 < dist.get(m, 1e9):
                    dist[m], prev[m] = g1, n
                    h = max(abs(u - gx), abs(v - gy)) + 0.414 * min(abs(u - gx), abs(v - gy)) if B else 0.0
                    heapq.heappush(heap, (g1 + h, g1, m, (dx, dy)))
            if via[y * W + x] and len(use) > 1:
                for M in use:
                    m = (x, y, M)
                    if M != L and free[M][y * W + x] and (not soft or hard[M][y * W + x]):
                        g1 = g0 + 25.0
                        if g1 < dist.get(m, 1e9):
                            dist[m], prev[m] = g1, n
                            h = max(abs(x - gx), abs(y - gy)) if B else 0.0
                            heapq.heappush(heap, (g1 + h, g1, m, None))
        if not found:
            return None
        path = [found]
        while path[-1] in prev:
            path.append(prev[path[-1]])
        path.reverse()
        info = board.FindNet(name)
        xy = [(int(ox + p[0] * G), int(oy + p[1] * G)) for p in path]
        xy[0] = tuple(int(v) for v in start[path[0]])
        if B:
            xy[-1] = tuple(int(v) for v in goal[path[-1]])
        i, made = 0, []
        while i < len(path) - 1:
            if path[i][2] != path[i + 1][2]:
                made.append(_new_via(board, pcbnew.ToMM(xy[i][0]) - ORIGIN[0], pcbnew.ToMM(xy[i][1]) - ORIGIN[1], info, *FINE[1]))
                i += 1
                continue
            j = i + 1
            st = (path[j][0] - path[i][0], path[j][1] - path[i][1])
            while j + 1 < len(path) and path[j + 1][2] == path[i][2] and (path[j + 1][0] - path[j][0], path[j + 1][1] - path[j][1]) == st:
                j += 1
            made.append(_new_track(board, pcbnew.VECTOR2I(*xy[i]), pcbnew.VECTOR2I(*xy[j]), info, width, path[i][2]))
            i = j
        return made

    def hits(items):
        """Tracks and vias of other nets that the new items come too close to."""
        out = {}
        for t in items:
            if t.GetClass() == "PCB_VIA":
                continue
            a, b = t.GetStart(), t.GetEnd()
            for u, c2, lay in list(_items(board)["flat"].values()):
                if lay in (None, t.GetLayer()) and c2 != t.GetNetCode():
                    c, d = (u.GetPosition(),) * 2 if lay is None else (u.GetStart(), u.GetEnd())
                    w = _via_width(u) if lay is None else u.GetWidth()
                    if _seg_dist((a.x, a.y), (b.x, b.y), (c.x, c.y), (d.x, d.y)) < (t.GetWidth() + w) / 2 + mm(clearance) - 1000:
                        out[_uid(u)] = u
        return list(out.values())

    def push(code, name, A, B, ban=(), depth=0):
        """Route through movable tracks and give those a new way (which may push others in turn, two levels deep).
        Returns the list of steps taken, for undoing, or None when nothing was changed."""
        made = search(code, name, A, B, True, ban)
        if made is None:
            return None
        log = [("new", t) for t in made]
        out = hits(made)
        nets = sorted({(u.GetNetCode(), u.GetNetname()) for u in out})
        before = {c: len(gaps(c, n)) for c, n in nets}
        ok = len(nets) <= 4 and time.time() - t0 < seconds
        for u in out if ok else ():
            if u.GetClass() == "PCB_VIA":
                q = u.GetPosition()
                log.append(("via", u.GetNetname(), (q.x, q.y), _uid(u)))
            else:
                a, b = u.GetStart(), u.GetEnd()
                log.append(("track", u.GetNetname(), (a.x, a.y), (b.x, b.y), pcbnew.ToMM(u.GetWidth()), u.GetLayer(), _uid(u)))
            _rm(board, u)
        ban = set(ban) | {name}
        for c, n in nets if ok else ():
            missed = 0
            while True:
                now = sorted(gaps(c, n), key=lambda t: t[0])[missed:]
                if not now:
                    break
                _, c1, n1, a, b = now[0]
                got = search(c1, n1, a, b)
                more = [("new", t) for t in got] if got else depth < 2 and push(c1, n1, a, b, ban, depth + 1) or []
                log += more
                missed += not more
            if len(gaps(c, n)) > before[c]:
                ok = False
                break
        if ok:
            return log
        undo(log)
        return None

    again = {}                                              # id of a track taken out -> the same track, put back

    def undo(log):
        for step in reversed(log):
            if step[0] == "new":
                t = step[1]
                while _uid(t) in again:
                    t = again[_uid(t)]
                _rm(board, t)
            elif step[0] == "via":
                again[step[3]] = _new_via(board, pcbnew.ToMM(step[2][0]) - ORIGIN[0], pcbnew.ToMM(step[2][1]) - ORIGIN[1], board.FindNet(step[1]), *FINE[1])
            else:
                again[step[6]] = _new_track(board, pcbnew.VECTOR2I(*step[2]), pcbnew.VECTOR2I(*step[3]), board.FindNet(step[1]), step[4], step[5])

    todo, missed = sorted((t for c, n in codes.items() if n not in skip for t in gaps(c, n)), key=lambda t: (t[0], t[1])), {}
    for _, code, name, _, _ in todo:
        if time.time() - t0 > seconds:
            left.append(name)
            continue
        now = sorted(gaps(code, name), key=lambda t: t[0])[missed.get(name, 0):]
        if not now:
            done += 1
            continue
        A, B = now[0][3:]
        if search(code, name, A, B) is not None or fixed is not None and push(code, name, A, B) is not None:
            done += 1
        else:
            left.append(name)
            missed[name] = missed.get(name, 0) + 1
            if explain is not None and time.time() - t0 < seconds:
                seeing[0] = True
                try:
                    made = search(code, name, A, B, True)
                finally:
                    seeing[0] = False
                way = []
                for t in made or ():
                    a, b = (t.GetPosition(),) * 2 if t.GetClass() == "PCB_VIA" else (t.GetStart(), t.GetEnd())
                    way.append((None if t.GetClass() == "PCB_VIA" else t.GetLayer(), (a.x, a.y), (b.x, b.y),
                                _via_width(t) if t.GetClass() == "PCB_VIA" else t.GetWidth()))
                    _rm(board, t)
                explain.append({"net": name, "way": way, "ends": [[it for k, it, _, _ in g if k == "pad"] for g in (A, B) if g]})
    return done, left


def crowded_pads(board, limit=2):
    """Pads with more than limit tracks arriving on one layer: the extra branches join the first stub of the
    pad's main track instead of the pad itself (one entry per pad). Returns (merged, still crowded refs)."""
    merged, crowded = 0, []
    tol = mm(0.02)
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            if pad.GetNetCode() <= 0:
                continue
            c = _copy(pad.GetPosition())
            by_layer = {}
            for t in _net_tracks(board, pad.GetNetCode()):
                if not pad.IsOnLayer(t.GetLayer()):
                    continue
                a, b = t.GetStart(), t.GetEnd()
                if abs(a.x - c.x) <= tol and abs(a.y - c.y) <= tol:
                    by_layer.setdefault(t.GetLayer(), []).append((t, True))
                elif abs(b.x - c.x) <= tol and abs(b.y - c.y) <= tol:
                    by_layer.setdefault(t.GetLayer(), []).append((t, False))
            for layer, ts in by_layer.items():
                if len(ts) <= limit:
                    continue
                def far(e):
                    t, s = e
                    return t.GetEnd() if s else t.GetStart()
                trunk = max(ts, key=lambda e: math.hypot(far(e).x - c.x, far(e).y - c.y))
                q = _copy(far(trunk))
                for e in ts:
                    if e is trunk or len(ts) <= limit:
                        continue
                    t, s = e
                    p = _copy(far(e))
                    if not _octo(p.x - q.x, p.y - q.y, tol):
                        continue
                    old = (_copy(t.GetStart()), _copy(t.GetEnd()))
                    if s:
                        t.SetStart(q)
                    else:
                        t.SetEnd(q)
                    if _collides(board, t, layer):
                        t.SetStart(old[0])
                        t.SetEnd(old[1])
                        continue
                    merged += 1
                    ts = [x for x in ts if x is not e]
                if len(ts) > limit:
                    crowded.append(f"{fp.GetReference()}.{pad.GetNumber()}")
    return merged, sorted(set(crowded))


def _text_rect(t):
    bb = t.GetBoundingBox()
    return (pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1],
            pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1])


def readable_refs(board, width, height, dense=False):
    """dense (boards placed by module): both sides, down to 0.7 mm, and a reference of a small part that still does not fit is
    hidden on the silkscreen (it stays on the Fab layer and in the placement file)."""
    if not dense:
        return _readable_refs(board, width, height, pcbnew.F_Cu, (None, 0.8), None)
    HIDDEN.clear()
    a = _readable_refs(board, width, height, pcbnew.F_Cu, (None, 0.8, 0.7), HIDDEN)
    b = _readable_refs(board, width, height, pcbnew.B_Cu, (None, 0.8, 0.7), HIDDEN)
    return tuple(x + y for x, y in zip(a, b))


HIDDEN = []


def _readable_refs(board, width, height, side, sizes, hidden):
    """Silkscreen must be readable: a reference that overlaps another text, a pad or a via moves to the first
    free spot round its part (above, below, left, right; turned 90 degrees at the sides), else shrinks."""
    obst, silk = [], pcbnew.F_SilkS if side == pcbnew.F_Cu else pcbnew.B_SilkS
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if hidden is not None and not p.IsOnLayer(side):
                continue
            obst.append(("pad", fp.GetReference(), _pad_rect(p)))
    for v in _vias(board):
        c, r = v.GetPosition(), pcbnew.ToMM(_via_width(v)) / 2
        x, y = pcbnew.ToMM(c.x) - ORIGIN[0], pcbnew.ToMM(c.y) - ORIGIN[1]
        obst.append(("via", "", (x - r, y - r, x + r, y + r)))
    for d in board.GetDrawings():
        if d.GetClass() in ("PCB_TEXT", "PTEXT") and d.GetLayer() == silk:
            obst.append(("text", "", _text_rect(d)))
    for fp in board.GetFootprints():                   # part outlines on the silkscreen
        try:
            for g in fp.GraphicalItems():
                if g.GetLayer() == silk and "TEXT" not in g.GetClass():
                    obst.append(("silk", fp.GetReference(), _text_rect(g)))
        except Exception:
            pass
    allrefs = [fp for fp in board.GetFootprints() if fp.Reference().IsVisible() and fp.GetLayer() == side]
    for fp in allrefs:
        obst.append(("ref", fp.GetReference(), _text_rect(fp.Reference())))
    refs = [fp for fp in allrefs if not _is_connector(fp)]   # connector refs stay with their pin labels
    def clash(r, me):
        return any(overlaps(r, o, 0.1) for kind, who, o in obst if not (kind == "ref" and who == me))
    moved, shrunk = [], []
    for fp in sorted(refs, key=lambda f: ref_key(f.GetReference())):
        me = fp.GetReference()
        t = fp.Reference()
        r = _text_rect(t)
        if not clash(r, me) and r[0] > 0.5 and r[1] > 0.5 and r[2] < width - 0.5 and r[3] < height - 0.5:
            continue
        b = box(fp)
        done = False
        for size in sizes:
            if size:
                t.SetTextSize(pcbnew.VECTOR2I(mm(size), mm(size)))
                t.SetTextThickness(mm(fab_rules.SILK))
            for ang in (0.0, 90.0):
                try:
                    t.SetTextAngle(pcbnew.EDA_ANGLE(ang, pcbnew.DEGREES_T))
                except Exception:
                    t.SetTextAngle(ang * 10)
                t.SetPosition(at((b[0] + b[2]) / 2, (b[1] + b[3]) / 2))
                tr = _text_rect(t)
                w, h = tr[2] - tr[0], tr[3] - tr[1]
                cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                spots = ([(cx, b[1] - 0.25 - h / 2), (cx, b[3] + 0.25 + h / 2)] if ang == 0 else
                         [(b[0] - 0.25 - w / 2, cy), (b[2] + 0.25 + w / 2, cy)])
                for sx, sy in spots:
                    cand = (sx - w / 2, sy - h / 2, sx + w / 2, sy + h / 2)
                    if cand[0] < 0.5 or cand[1] < 0.5 or cand[2] > width - 0.5 or cand[3] > height - 0.5:
                        continue
                    if not clash(cand, me):
                        t.SetPosition(at(sx, sy))
                        done = True
                        break
                if done:
                    break
            if done:
                (shrunk if size else moved).append(me)
                break
        if not done:
            t.SetTextSize(pcbnew.VECTOR2I(mm(1.0), mm(1.0)))
            t.SetPosition(at(*((r[0] + r[2]) / 2, (r[1] + r[3]) / 2)))
            try:
                t.SetTextAngle(pcbnew.EDA_ANGLE(0.0, pcbnew.DEGREES_T))
            except Exception:
                pass
            if hidden is not None and re.match(r"(C|R|L|FB|TP|D)\d", me):
                t.SetVisible(False)
                hidden.append(me)
                obst = [o for o in obst if not (o[0] == "ref" and o[1] == me)]
        for i, (kind, who, o) in enumerate(obst):
            if kind == "ref" and who == me:
                obst[i] = ("ref", me, _text_rect(t))
    left = [fp.GetReference() for fp in refs
            if fp.Reference().IsVisible() and clash(_text_rect(fp.Reference()), fp.GetReference())]
    return moved, shrunk, left


def dedupe_tracks(board):
    """Remove doubled tracks and fold legs that run over each other in the same direction from one point
    (two branches given the same stub): the longer one then starts where the shorter one ends."""
    fixed = 0
    for _ in range(200):
        changed = False
        seen = {}
        for t in _tracks(board):
            a, b = t.GetStart(), t.GetEnd()
            k = (t.GetNetCode(), t.GetLayer()) + tuple(sorted(((a.x, a.y), (b.x, b.y))))
            if k in seen:
                _rm(board, t)
                fixed += 1
                changed = True
            else:
                seen[k] = t
        if changed:
            continue
        legs = {}
        for t in _tracks(board):
            a, b = t.GetStart(), t.GetEnd()
            for p, q, is_start in ((a, b, True), (b, a, False)):
                legs.setdefault((t.GetNetCode(), t.GetLayer(), p.x, p.y), []).append((t, q.x - p.x, q.y - p.y, is_start))
        for (net, lay, x, y), ls in legs.items():
            for i in range(len(ls)):
                for j in range(len(ls)):
                    if i == j:
                        continue
                    t1, ax, ay, _s1 = ls[i]
                    t2, bx, by, s2 = ls[j]
                    la, lb = math.hypot(ax, ay), math.hypot(bx, by)
                    if not la or not lb or la > lb:
                        continue
                    if (ax * bx + ay * by) / (la * lb) < 0.9999:
                        continue
                    if la == lb:
                        continue                         # identical: removed by the first pass
                    far1 = pcbnew.VECTOR2I(int(x + ax), int(y + ay))
                    if s2:
                        t2.SetStart(far1)
                    else:
                        t2.SetEnd(far1)
                    fixed += 1
                    changed = True
                    break
                if changed:
                    break
            if changed:
                break
        if not changed:
            break
    return fixed


def prune_dangling(board):
    """Remove zero-length tracks and track stubs with an end that touches nothing (left by the clean-ups)."""
    removed = 0
    tol = mm(0.02)
    pads = []
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() > 0:
                pads.append(p)
    poured = {z.GetNetCode() for z in _zones(board) if not z.GetIsRuleArea()}
    while True:
        ts = [t for t in _tracks(board) if t.GetNetCode() not in poured]
        ends = {}
        for t in ts:
            for q in (t.GetStart(), t.GetEnd()):
                ends.setdefault((t.GetNetCode(), t.GetLayer(), q.x, q.y), []).append(t)
        vias = {(v.GetNetCode(), v.GetPosition().x, v.GetPosition().y) for v in _vias(board)}
        gone = []
        for t in ts:
            a, b = t.GetStart(), t.GetEnd()
            if abs(a.x - b.x) <= tol and abs(a.y - b.y) <= tol:
                gone.append(t)
                continue
            if t.GetLength() > mm(1.6):
                continue                               # only the short stubs the clean-ups leave
            for q in (a, b):
                if len(ends[(t.GetNetCode(), t.GetLayer(), q.x, q.y)]) > 1 or (t.GetNetCode(), q.x, q.y) in vias:
                    continue
                if any(p.GetNetCode() == t.GetNetCode() and p.IsOnLayer(t.GetLayer()) and p.HitTest(q) for p in pads):
                    continue
                if any(u is not t and u.GetNetCode() == t.GetNetCode() and u.GetLayer() == t.GetLayer() and
                       _seg_dist((u.GetStart().x, u.GetStart().y), (u.GetEnd().x, u.GetEnd().y), (q.x, q.y), (q.x, q.y)) <= tol
                       for u in ts):
                    continue                           # T-join onto another track
                gone.append(t)
                break
        if not gone:
            return removed
        for t in gone:
            _rm(board, t)
            removed += 1


def joins_on_diagonals(board):
    """Branches that join a track part-way along a 45-degree run (not at a pad, via or square corner)."""
    n = 0
    tol = mm(0.02)
    ts = _tracks(board)
    for t in ts:
        a, b = t.GetStart(), t.GetEnd()
        if abs(a.x - b.x) <= tol or abs(a.y - b.y) <= tol:
            continue
        for u in ts:
            if u is t or u.GetNetCode() != t.GetNetCode() or u.GetLayer() != t.GetLayer():
                continue
            for p in (u.GetStart(), u.GetEnd()):
                if (p.x, p.y) in ((a.x, a.y), (b.x, b.y)):
                    continue
                if _seg_dist((a.x, a.y), (b.x, b.y), (p.x, p.y), (p.x, p.y)) <= tol:
                    n += 1
    return n


ALIGN_TOL = 0.05


def _pads_mm(fp):
    out = []
    for p in fp.Pads():
        q = p.GetPosition()
        out.append((p.GetNetname(), pcbnew.ToMM(q.x) - ORIGIN[0], pcbnew.ToMM(q.y) - ORIGIN[1]))
    return out


def align_score(fp, pad_at, reach=20.0):
    """How well the part lines up with what it connects to: a pad exactly in line (same x or same y) with a
    placed pad of its net scores 1, 2.5 when the part's own axis points along that line away from the part
    (the track is one straight run out of the end of the part), 0.5 for an exact 45."""
    pads = _pads_mm(fp)
    sig = [(n, x, y) for n, x, y in pads if n and n != "GND"]
    axis = None
    if len(pads) == 2:
        axis = "h" if abs(pads[0][1] - pads[1][1]) > abs(pads[0][2] - pads[1][2]) else "v"
    s = 0.0
    for n, x, y in sig:
        other = [(ox, oy) for nn, ox, oy in pads if (ox, oy) != (x, y)]
        for px, py in pad_at.get(n, []):
            d = math.hypot(px - x, py - y)
            if d < 0.1 or d > reach:
                continue
            if abs(px - x) < ALIGN_TOL:
                out = axis == "v" and all((py - y) * (oy - y) < 0 for ox, oy in other)
                s += 2.5 if out else 1.0
            elif abs(py - y) < ALIGN_TOL:
                out = axis == "h" and all((px - x) * (ox - x) < 0 for ox, oy in other)
                s += 2.5 if out else 1.0
            elif abs(abs(px - x) - abs(py - y)) < ALIGN_TOL:
                s += 0.5
    return s


def aligned_spots(fp, rot, b, occupied, width, height, gap, pad_at, reach=12.0):
    """Free positions (part origin, mm) that put one of the part's signal pads exactly in line with a placed
    pad of the same net, nearest first along each of the four directions."""
    put(fp, 0, 0, rot)
    offs = [(n, x, y) for n, x, y in _pads_mm(fp) if n and n != "GND"]
    out = []
    for n, ox, oy in offs:
        for px, py in pad_at.get(n, []):
            for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                for k in range(2, int(reach / 0.5) + 1):
                    d = k * 0.5
                    fx, fy = px + dx * d - ox, py + dy * d - oy
                    r = (fx + b[0], fy + b[1], fx + b[2], fy + b[3])
                    if r[0] < MARGIN or r[1] < MARGIN or r[2] > width - MARGIN or r[3] > height - MARGIN:
                        continue
                    if any(overlaps(r, o, gap - 1e-6) for o in occupied):
                        continue
                    out.append((fx, fy))
                    break
    return out


def route_checks(board):
    """Counts what the router should never leave: vias on or touching pads, and sharp (< 90 degree)
    bends between two track segments of the same net."""
    pads = []
    for fp in board.GetFootprints():
        for p in fp.Pads():
            bb = p.GetBoundingBox()
            if fp.GetReference() in BALLS:   # plan-fix v1.18: round pads, KiCad's check measures the vias between them
                continue
            pads.append((p.GetNetname(), bb.GetX(), bb.GetY(), bb.GetRight(), bb.GetBottom(),
                         f"{fp.GetReference()}.{p.GetNumber()}"))
    vias_in_pads, sharp = [], 0
    ends = {}
    for t in board.GetTracks():
        cls = t.GetClass()
        if cls in ("PCB_VIA", "VIA"):
            r = _via_width(t) // 2 if hasattr(t, "GetWidth") else mm(0.3)
            c = t.GetPosition()
            for net, x0, y0, x1, y1, name in pads:
                if c.x + r > x0 and c.x - r < x1 and c.y + r > y0 and c.y - r < y1:
                    if net == t.GetNetname() and (name.startswith("TP") or min(x1 - x0, y1 - y0) > mm(1.2) and name.startswith("U")):
                        continue                        # a test pad by its via, the ground vias in a chip's thermal pad
                    vias_in_pads.append(name)
                    break
        elif cls in ("PCB_TRACK", "TRACK"):
            a, b = t.GetStart(), t.GetEnd()
            for p, q in ((a, b), (b, a)):
                ends.setdefault((t.GetNetname(), t.GetLayer(), p.x, p.y), []).append((q.x - p.x, q.y - p.y))
    anchors = _anchors(board)
    nets = {board.FindNet(n).GetNetCode() if board.FindNet(n) else -1: n for n in {k[0] for k in ends}}
    codes = {v: k for k, v in nets.items()}
    for (nn, _l, x, y), vs in ends.items():
        if (codes.get(nn, -1), x, y) in anchors:
            continue                                   # several tracks leaving one pad / via centre is fine
        for i in range(len(vs)):
            for j in range(i + 1, len(vs)):
                (ax, ay), (bx, by) = vs[i], vs[j]
                la, lb = math.hypot(ax, ay), math.hypot(bx, by)
                if la and lb and (ax * bx + ay * by) / (la * lb) > 0.01:   # angle between legs < ~89 degrees
                    sharp += 1
    return {"vias_on_pads": sorted(set(vias_in_pads)), "sharp_bends": sharp}


# ---------------------------------------------------------------- DRC

def drc(path, out_dir):
    report = os.path.join(out_dir, "drc.json")
    try:
        extra_rules.write_rules(path, EXTRA)   # plan-fix v1.18
        subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--output", report, path],
                       capture_output=True, text=True, timeout=300)
        data = json.load(open(report, encoding="utf-8"))
    except Exception as e:
        return drc_text(path, out_dir) or {"error": str(e)[:200]}
    kinds = {}
    for v in data.get("violations", []):
        kinds[v.get("type", "?")] = kinds.get(v.get("type", "?"), 0) + 1
    return {"unrouted_connections": len(data.get("unconnected_items", [])), "violations": kinds}


HARD = ("shorting_items", "tracks_crossing")
SOFT = ("clearance", "hole_clearance", "hole_to_hole")


def no_shorts(path, out_dir, close, keep_nets=(), rounds=3):
    """The last guard, with KiCad's own DRC: no two nets may touch on the finished board. The tracks that do are taken out and drawn again
    by close(board, nets). When there is no free way, the connection stays open: an open one is on the list, a short kills the board.
    Returns {"shorts_before", "shorts_left", ...} for the report."""
    import shutil
    work = os.path.join(out_dir, "guard")
    os.makedirs(work, exist_ok=True)
    trial = os.path.join(work, os.path.basename(path))
    pro = os.path.splitext(path)[0] + ".kicad_pro"
    if os.path.exists(pro):
        shutil.copy(pro, os.path.join(work, os.path.basename(pro)))

    def look(p):
        """(cost, hard violations, all violations that a track or via takes part in, open connections)"""
        got = drc(p, work)
        if "error" in got or not os.path.exists(os.path.join(work, "drc.json")):
            return None
        data = json.load(open(os.path.join(work, "drc.json"), encoding="utf-8"))
        ids = {t.m_Uuid.AsString(): t for t in pcbnew.LoadBoard(p).GetTracks()}
        def kind(v):                                         # under 0.1 mm the board maker may join the two
            m = re.search(r"actual (-?[\d.]+) mm", v.get("description", ""))
            return "hard" if v["type"] in HARD or v["type"] == "clearance" and m and float(m[1]) < 0.1 else "soft"
        hits = [(kind(v), [i["uuid"] for i in v.get("items", []) if i.get("uuid") in ids]) for v in data.get("violations", []) if v["type"] in HARD + SOFT]
        hard = sum(1 for h in hits if h[0] == "hard")
        hits = [h for h in hits if h[1]]
        still = len(data.get("unconnected_items", []))
        return 1000 * hard + 12 * still + 4 * sum(1 for h in hits if h[0] == "soft"), hard, hits, still
    now = look(path)
    if now is None:
        return {"shorts_check": "DRC did not run"}
    first = now
    shutil.copy(path, trial)
    for k in range(rounds + 5):
        redraw = k < rounds
        todo = [h for h in now[2] if h[0] == ("hard" if now[1] else "soft")]
        if not todo:
            break
        board = pcbnew.LoadBoard(path)
        REMOVED.clear()
        _PADS.clear()
        ids = {t.m_Uuid.AsString(): t for t in board.GetTracks()}
        nets = set()
        while todo:                                          # the track that is in most of them goes first
            n = {}
            for _, us in todo:
                for u in us:
                    n[u] = n.get(u, 0) + 1
            u = max(n, key=lambda u: (ids[u].GetNetname() not in keep_nets, n[u], -ids[u].GetLength(), u))
            nets.add(ids[u].GetNetname())
            _rm(board, ids[u])
            todo = [h for h in todo if u not in h[1]]
        if redraw:
            try:
                close(board, nets)
            except Exception as e:
                print(f"guard: {str(e)[:160]}", file=sys.stderr)
        fill_zones(board)
        pcbnew.SaveBoard(trial, board)
        new = look(trial)
        if new is None:
            break
        if new[0] < now[0]:
            shutil.copy(trial, path)
            now = new
        elif redraw and k + 1 < rounds:
            if not now[1]:                                   # drawing it again did not help, and nothing touches
                break
        elif not redraw:
            break
    shutil.rmtree(work, ignore_errors=True)
    return {"shorts_before": first[1], "shorts_left": now[1], "open_before_guard": first[3]}


def drc_text(path, out_dir):
    """DRC through pcbnew.WriteDRCReport (older KiCad without kicad-cli pcb drc)."""
    rpt = os.path.join(out_dir, "drc.rpt")
    try:
        b = pcbnew.LoadBoard(path)
        pcbnew.WriteDRCReport(b, rpt, pcbnew.EDA_UNITS_MILLIMETRES, False)
        t = open(rpt, encoding="utf-8", errors="replace").read()
    except Exception:
        return None
    kinds = {}
    for m in re.finditer(r"^\[(\w+)\]:", t, re.M):
        kinds[m.group(1)] = kinds.get(m.group(1), 0) + 1
    unrouted = kinds.pop("unconnected_items", 0)
    return {"unrouted_connections": unrouted, "violations": kinds}


def outline(board, w, h, r=0.0):
    """Edge.Cuts rectangle; with r > 0 every corner is rounded with radius r mm."""
    r = max(0.0, min(float(r or 0), w / 2 - 0.01, h / 2 - 0.01))

    def seg(x1, y1, x2, y2):
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(at(x1, y1))
        s.SetEnd(at(x2, y2))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(mm(EDGE_WIDTH))
        board.Add(s)

    def arc(cx, cy, a0):
        """Quarter arc around (cx, cy) from angle a0 to a0 + 90 degrees (screen angles, y down)."""
        pts = [(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in (a0, a0 + 45, a0 + 90)]
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_ARC)
        s.SetArcGeometry(at(*pts[0]), at(*pts[1]), at(*pts[2]))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(mm(EDGE_WIDTH))
        board.Add(s)
    seg(r, 0, w - r, 0)
    seg(w, r, w, h - r)
    seg(w - r, h, r, h)
    seg(0, h - r, 0, r)
    if r > 0:
        arc(w - r, r, 270)       # top right
        arc(w - r, h - r, 0)     # bottom right
        arc(r, h - r, 90)        # bottom left
        arc(r, r, 180)           # top left


# ---------------------------------------------------------------- stages

# ---------------------------------------------------------------- v3 board clean-ups

def keepout_circle(board, cx, cy, r, name, sides=16):
    """Copper keep-out (no tracks, vias or pour) round a mounting hole, for screw heads and washers."""
    z = pcbnew.ZONE(board)
    z.SetIsRuleArea(True)
    z.SetDoNotAllowTracks(True)
    z.SetDoNotAllowVias(True)
    for fn in ("SetDoNotAllowZoneFills", "SetDoNotAllowCopperPour"):
        if hasattr(z, fn):
            getattr(z, fn)(True)
            break
    z.SetDoNotAllowPads(False)
    z.SetDoNotAllowFootprints(False)
    z.SetLayerSet(_lset(["F.Cu", "B.Cu"]))
    try:
        z.SetZoneName(name)
    except AttributeError:
        pass
    ol = z.Outline()
    ol.NewOutline()
    for i in range(sides):
        a = 2 * math.pi * i / sides
        p = at(cx + r * math.cos(a), cy + r * math.sin(a))
        ol.Append(p.x, p.y)
    board.Add(z)
    return z


def _is_connector(fp):
    lib = str(fp.GetFPID().GetLibNickname())
    return lib.startswith("Connector") or lib.startswith("TerminalBlock") or lib.startswith("Socket")


def _pad_clear(board, x, y, r, net, skip_fp=None, clearance=0.25, keep=(), skip_via=None):
    """True if a round copper spot of radius r (mm, board coords) clears other-net copper, holes,
    other parts' courtyards and the keep-out rectangles."""
    for k in keep:
        if k[0] - r <= x <= k[2] + r and k[1] - r <= y <= k[3] + r:
            return False
    e = r + float(EXEMPT.get("edge") or (0.3 if TINY else EDGE_COPPER))        # plan-fix v1.7: the router of the board house cuts here
    if BOARD_WH[0] and not (e <= x <= BOARD_WH[0] - e and e <= y <= BOARD_WH[1] - e) or not round_board.inside(x, y, r):   # plan-fix v1.21
        return False
    P = (mm(x + ORIGIN[0]), mm(y + ORIGIN[1]))
    R = mm(r)
    for fp in board.GetFootprints():
        if fp is not skip_fp:
            b = box(fp)
            if not EXEMPT.get("under_parts") and b[0] - r < x < b[2] + r and b[1] - r < y < b[3] + r:
                return False
            if _BOXES and not (b[0] - 6 < x < b[2] + 6 and b[1] - 6 < y < b[3] + 6):
                continue                     # far away: none of its pads can be near
        for p in fp.Pads():
            bb = p.GetBoundingBox()
            rect = (bb.GetX(), bb.GetY(), bb.GetRight(), bb.GetBottom())
            hole = p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
            if p.GetNetCode() == net and not hole:
                continue
            need = R + mm(clearance if not hole else 0.5)
            if _rect_seg_dist(rect, P, P) < need:
                return False
    for t in board.GetTracks():
        if t.GetClass() in ("PCB_VIA", "VIA"):           # any via, same net too: holes stay apart
            if skip_via is not None and _uid(t) == _uid(skip_via):
                continue
            c = t.GetPosition()
            if math.hypot(c.x - P[0], c.y - P[1]) < max(R + _via_width(t) / 2 + mm(clearance),
                                                       0 if TINY or EXEMPT else R - mm(0.1) + t.GetDrillValue() / 2 + mm(extra_rules.HOLES)):   # plan-fix v1.18
                return False
            continue
        if t.GetNetCode() == net:
            continue
        if False:
            pass
        else:
            a, b = t.GetStart(), t.GetEnd()
            if _seg_dist(P, P, (a.x, a.y), (b.x, b.y)) < R + t.GetWidth() / 2 + mm(clearance):
                return False
    return True


def _via_r(size):   # plan-fix v1.15
    """Radius of the via that is really drawn when this size is asked for."""
    return fab_rules.via(LIMITS, size, 0.3)[0] / 2


def _new_via(board, x, y, net, size=0.6, drill=0.3):
    if FINE[1][1] < 0.3 and TINY:
        size, drill = FINE[1]
    size, drill = fab_rules.via(LIMITS, size, drill)   # plan-fix v1.15
    v = pcbnew.PCB_VIA(board)
    v.SetPosition(at(x, y))
    v.SetWidth(mm(size))
    v.SetDrill(mm(drill))
    v.SetNet(net)
    board.Add(v)
    _changed(board, v)
    return v


def _new_track(board, a, b, net, width, layer):
    t = pcbnew.PCB_TRACK(board)
    t.SetStart(a)
    t.SetEnd(b)
    t.SetWidth(mm(width))
    t.SetLayer(layer)
    t.SetNet(net)
    board.Add(t)
    _changed(board, t)
    return t


def ground_vias(board, net_name="GND", keep=(), joined=(), chips=None):
    """A ground via beside every SMD ground pad (decoupling caps, TVS diodes, dividers...), joined
    by a short track that leaves the pad centre straight out. The via sits outside the part, away
    from holes and other copper. Skips connectors (no vias under them). Locked so the router keeps it."""
    netinfo = board.FindNet(net_name)
    if netinfo is None:
        return 0, []
    net = netinfo.GetNetCode()
    done, missed, fine = 0, [], bool(joined)
    _BOXES[None] = None
    for fp in board.GetFootprints():
        if _is_connector(fp) or fp.GetReference() in BALLS or chips and len(list(fp.Pads())) < 5 or chips is False and _uid(fp) in _DONE:   # plan-fix v1.18
            continue
        if chips:
            _DONE.add(_uid(fp))
        fc = fp.GetPosition()
        for pad in fp.Pads():
            if pad.GetNetCode() != net or pad.GetAttribute() != pcbnew.PAD_ATTRIB_SMD or joined and _uid(pad) in joined:
                continue
            c = pad.GetPosition()
            cx, cy = pcbnew.ToMM(c.x) - ORIGIN[0], pcbnew.ToMM(c.y) - ORIGIN[1]
            bb = pad.GetBoundingBox()
            hw, hh = pcbnew.ToMM(bb.GetWidth()) / 2, pcbnew.ToMM(bb.GetHeight()) / 2
            side = pcbnew.B_Cu if pad.IsOnLayer(pcbnew.B_Cu) and not pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.F_Cu
            ox, oy = pcbnew.ToMM(c.x - fc.x), pcbnew.ToMM(c.y - fc.y)
            dirs = []
            if abs(ox) >= abs(oy) and ox:
                dirs.append((1 if ox > 0 else -1, 0))
            elif oy:
                dirs.append((0, 1 if oy > 0 else -1))
            dirs += [d for d in ((1, 0), (-1, 0), (0, 1), (0, -1)) if d not in dirs]
            placed, tight = False, bool(EXEMPT.get("under_parts"))
            if tight:                                          # small vias, close to the pad or, as the last resort, in it
                dirs += [(a, b) for a, b in ((1, 1), (1, -1), (-1, 1), (-1, -1))] + [(0, 0)]
            for dx, dy in dirs:
                half = hw if dx else hh
                for extra in ((0.0,) if not (dx or dy) else (FINE[1][0] / 2 + 0.02, 0.3, 0.45, 0.6, 0.75) if tight else (0.3, 0.45, 0.6, 0.75, 0.95, 1.2, 1.6, 2.0) if fine else (0.95, 1.2, 1.6)):
                    vx, vy = cx + dx * (half + extra), cy + dy * (half + extra)
                    if tight and dx and dy:
                        vx, vy = cx + dx * (hw + extra * 0.7), cy + dy * (hh + extra * 0.7)
                    if not _pad_clear(board, vx, vy, FINE[1][0] / 2 if tight else _via_r(0.5) if fine else _via_r(0.6), net, skip_fp=None, keep=() if tight else keep,
                                      clearance=FINE[2] + 0.02 if tight else 0.2 if fine else 0.25):
                        continue
                    # the joining track must clear other copper too
                    tr = _new_track(board, _copy(c), at(vx, vy), netinfo, min(0.2 if tight else 0.4, 2 * hw, 2 * hh) if fine else 0.4, side)
                    if _collides(board, tr, side, FINE[2] if tight else 0.2):
                        _rm(board, tr)
                        continue
                    v = _new_via(board, vx, vy, netinfo, 0.5, 0.3) if fine else _new_via(board, vx, vy, netinfo)
                    for it in (tr, v):
                        try:
                            it.SetLocked(True)
                        except Exception:
                            pass
                    placed, done = True, done + 1
                    break
                if placed:
                    break
            if not placed:
                missed.append(f"{fp.GetReference()}.{pad.GetNumber()}")
    _BOXES.clear()
    return done, missed


def stitch_vias(board, width, height, net_name="GND", pitch=8.0, keep=(), offset=0.0):
    """Ground stitching vias on a grid where both ground pours are filled, clear of everything."""
    netinfo = board.FindNet(net_name)
    if netinfo is None:
        return 0
    zones = [z for z in _zones(board) if not z.GetIsRuleArea() and z.GetNetname() == net_name]
    layers = {z.GetLayer() for z in zones}
    if not {pcbnew.F_Cu, pcbnew.B_Cu} <= layers:
        return 0
    n = 0
    y = MARGIN + 2.0 + offset
    while y < height - MARGIN - 1.0:
        x = MARGIN + 2.0 + offset
        while x < width - MARGIN - 1.0:
            P = at(x, y)
            inside = all(any(z.GetLayer() == L and z.HitTestFilledArea(L, P, mm(0.6)) for z in zones)
                         for L in (pcbnew.F_Cu, pcbnew.B_Cu))
            if inside and _pad_clear(board, x, y, 0.3, netinfo.GetNetCode(), keep=keep, clearance=0.4):
                _new_via(board, x, y, netinfo)
                n += 1
            x += pitch
        y += pitch
    return n


def tent_vias(board):
    """Cover every via with solder mask (KiCad 9 board setting; older KiCad: plot option)."""
    done = False
    ds = board.GetDesignSettings()
    for attr in ("m_TentViasFront", "m_TentViasBack"):
        if hasattr(ds, attr):
            setattr(ds, attr, True)
            done = True
    for v in board.GetTracks():
        if v.GetClass() in ("PCB_VIA", "VIA"):
            for fn in ("SetFrontTentingMode", "SetBackTentingMode"):
                if hasattr(v, fn) and hasattr(pcbnew, "TENTING_MODE_TENTED"):
                    getattr(v, fn)(pcbnew.TENTING_MODE_TENTED)
                    done = True
    try:
        pp = board.GetPlotOptions()
        if hasattr(pp, "SetPlotViaOnMaskLayer"):
            pp.SetPlotViaOnMaskLayer(False)
            board.SetPlotOptions(pp)
            done = True
    except Exception:
        pass
    return done


FID_SIDE = []                       # not empty: the fiducials stand on the left and right edge (pcb_placer)


def _fid_corner(targets, occupied, width, height, d):
    """Free places near the three corners that still make an L (plan-fix v1.7). The usual places when they are free or nothing else fits."""
    half, spots = d / 2 + 0.3, []
    for x, y in targets:
        got = []
        for a in range(-16, 17):
            for b in range(-16, 17):
                u, v = x + a * 0.5, y + b * 0.5
                if half + 0.8 <= u <= width - half - 0.8 and half + 0.8 <= v <= height - half - 0.8 \
                        and not any(overlaps((u - half, v - half, u + half, v + half), o, 1.0) for o in occupied):
                    got.append((math.hypot(a, b) * 0.5, u, v))
        spots.append(sorted(got)[:250])
    best = None
    for dc, cx, cy in spots[2]:                       # the corner of the L: above it the first one, beside it the second
        p = next((s for s in spots[0] if abs(s[1] - cx) < 3), None)
        q = next((s for s in spots[1] if abs(s[2] - cy) < 3), None)
        if p and q and (best is None or dc + p[0] + q[0] < best[0]):
            best = dc + p[0] + q[0], [p[1:], q[1:], (cx, cy)]
    return best[1] if best else targets


def add_fiducials(board, occupied, width, height, count=3, bottom=False, first=1):
    """Three 1 mm fiducials near three corners: an L when you look at that side of the board (corner of the L at the lower left).
    The bottom ones are mirrored in board coordinates, so they form the same L seen from below."""
    pretty = find_pretty("Fiducial")
    if not pretty or count <= 0:
        return []
    out = []
    mine = [(r, p) for r, p in sorted(GIVEN.items(), key=lambda t: ref_key(t[0])) if r.startswith("FID") and (p[3] == "B") == bottom]
    targets = [(MARGIN + 9, MARGIN + 1.5), (width - MARGIN - 9, height - MARGIN - 1.5), (MARGIN + 9, height - MARGIN - 1.5)]
    if FID_SIDE:
        targets = [(MARGIN + 1.5, MARGIN + 9), (width - MARGIN - 1.5, height - MARGIN - 9), (MARGIN + 1.5, height - MARGIN - 9)]
    size = "Fiducial_1mm_Mask2mm"
    if TINY:
        c, size = MARGIN + 0.7, "Fiducial_0.5mm_Mask1mm"
        targets = [(c, c), (width - c, height - c), (c, height - c)]
    if bottom:
        targets = [(width - x, y) for x, y in targets]
    if mine:                                          # the placement table of the brief gives the fiducials too
        targets, count = [p[:2] for r, p in mine], len(mine)
    if not mine and count == 3:
        targets = _fid_corner(targets, occupied, width, height, 1.0 if TINY else 2.0)
    for i, anchor in enumerate(targets[:count], first):
        fp = load_footprint(pretty, size)
        if fp is None:
            return out
        fp.SetFPID(pcbnew.LIB_ID("Fiducial", size))
        fp.SetReference(f"FID{i}")
        fp.SetValue("Fiducial")
        for txt in (fp.Reference(), fp.Value()):
            try:
                txt.SetVisible(False)
            except Exception:
                pass
        board.Add(fp)
        put(fp, 0, 0)
        b = box(fp)
        spot = (anchor[0] + b[0], anchor[1] + b[1]) if mine else find_spot((b[2] - b[0], b[3] - b[1]), occupied, width, height, anchor, 1.0)
        if spot is None:
            _rm(board, fp)
            continue
        put(fp, spot[0] - b[0], spot[1] - b[1])
        if bottom:
            _flip(fp)
        if mine:                                      # copper stays off the 1 mm mask opening, no more: there is no room
            for q in fp.Pads():
                q.SetLocalClearance(mm(0.55 if round_board.SHAPE else 0.25))   # plan-fix v1.21: a round board has the room
        occupied.append(box(fp))
        out.append(fp.GetReference())
    return out


_USB_P = re.compile(r"(^|[_/])(USB_?)?D(P|\+)$|USB_?DP$|USB_?P$", re.I)
_USB_N = re.compile(r"(^|[_/])(USB_?)?D(M|N|-)$|USB_?DM$|USB_?N$", re.I)


def usb_pairs(nets):
    """[(D+, D-)] net-name pairs found among the nets."""
    ps = sorted(n for n in nets if _USB_P.search(n))
    ms = sorted(n for n in nets if _USB_N.search(n))
    pairs = []
    for p in ps:
        stem = re.sub(r"D(P|\+)$|P$", "", p, flags=re.I)
        for m in ms:
            if re.sub(r"D(M|N|-)$|N$", "", m, flags=re.I) == stem:
                pairs.append((p, m))
                break
    return pairs


def pairs_in_line(board, layout, notes, power, fixed, gap, size):   # plan-fix v1.17
    """ESD chips and series parts of the differential pairs into one line with the parts they join."""
    todo = [c for c in (layout.get("impedance") or {}).get("pairs") or [] if not {c["p"], c["n"]} & power]
    if not todo:
        return []
    try:
        import pair_route
        BOARD_WH[0], BOARD_WH[1] = size
        got = pair_route.arrange(sys.modules[__name__], board, todo, fixed, gap)
        if got:
            notes.append("moved into line with their differential pair: " + ", ".join(got))
        return got
    except Exception as e:
        notes.append(f"WARNING parts of the differential pairs not put in line: {str(e)[:120]}")
        return []


def pairs_first(board, layout, routing, power, taken):   # plan-fix v1.17
    """Draws the differential pairs as pairs. Returns the nets that are done."""
    todo = [{**c, "width": max(c["width"], FINE[0]), "gap": max(c["gap"], FINE[2])} for c in (layout.get("impedance") or {}).get("pairs") or []
            if not {c["p"], c["n"]} & (set(power) | taken)]
    if not todo:
        return set()
    try:
        import pair_route
        step(f"drawing {len(todo)} differential pairs side by side")
        got = routing["pairs_drawn"] = pair_route.draw(sys.modules[__name__], board, todo)
        for d in got:
            step(f"pair {d['p']}/{d['n']}: {d['drawn']} of {d['legs']} pieces drawn as a pair" + ("; " + "; ".join(d["open"]) if d["open"] else ""))
        return {n for d in got if d["drawn"] for n in (d["p"], d["n"])}
    except Exception as e:
        routing["pairs_error"] = str(e)[:200]
        return set()


def usb_dsn_class(dsn_path, pairs, layers="F.Cu", width=0.3, name="USB_DATA"):
    """USB data lines: their own class, top layer only (so no vias), 0.3 mm wide."""
    if not pairs:
        return 0
    t = open(dsn_path, encoding="utf-8").read()
    names = [n for pr in pairs for n in pr]
    for n in names:                                   # take them out of the other classes
        q = re.escape(f'"{n}"') + "|" + r"(?<=\s)" + re.escape(n) + r"(?=[\s)])"
        t = re.sub(r"(\(class\s+\S+)([^()]*)", lambda m: m.group(1) + re.sub(q, "", m.group(2)), t)
    k = t.find("(class ")
    if k < 0:
        return 0
    ind = t[t.rfind("\n", 0, k) + 1:k]
    wid = f"{width * 1000:g}" if re.search(r"\(resolution\s+um", t) else width
    cls = (f"(class {name} {' '.join(chr(34) + n + chr(34) for n in names)}\n{ind}  (circuit\n{ind}    (use_layer {layers})\n"
           f"{ind}  )\n{ind}  (rule\n{ind}    (width {wid})\n{ind}  )\n{ind})\n{ind}")
    t = t[:k] + cls + t[k:]
    open(dsn_path, "w", encoding="utf-8").write(t)
    return len(pairs)


def usb_lengths(board, pairs):
    """Routed length and via count of each USB pair; flags mismatch over 2 mm or any via."""
    out = []
    for p, m in pairs:
        L, V = {}, {}
        for t in board.GetTracks():
            n = t.GetNetname()
            if n in (p, m):
                if t.GetClass() in ("PCB_VIA", "VIA"):
                    V[n] = V.get(n, 0) + 1
                else:
                    L[n] = L.get(n, 0.0) + pcbnew.ToMM(t.GetLength())
        lp, lm = L.get(p, 0.0), L.get(m, 0.0)
        bad = abs(lp - lm) > 2.0 or V
        out.append(f"USB pair {p}/{m}: {lp:.1f} / {lm:.1f} mm, {sum(V.values())} vias" + (" - CHECK" if bad else " - ok"))
    return out


def decap_checks(board, power):
    """Distance from each decoupling cap to the nearest IC or Pico pin of its rail (want under 3 mm)."""
    out = []
    for fp in board.GetFootprints():
        if not fp.GetReference().startswith("C"):
            continue
        nets = {p.GetNetname() for p in fp.Pads()}
        rail = [n for n in nets if n != "GND" and n in power]
        if "GND" not in nets or not rail:
            continue
        best = None
        for other in board.GetFootprints():
            r = other.GetReference()
            if other is fp or not (r.startswith("U") or r in power.get("_pico", ())):
                continue
            for q in other.Pads():
                if q.GetNetname() == rail[0]:
                    for p in fp.Pads():
                        if p.GetNetname() == rail[0]:
                            d = pcbnew.ToMM((q.GetPosition() - p.GetPosition()).EuclideanNorm())
                            if best is None or d < best[0]:
                                best = (d, f"{r}.{q.GetNumber()}")
        if best:
            out.append((fp.GetReference(), rail[0], best[1], round(best[0], 1)))
    return out


def _pin_label(n):
    if re.match(r"^(A|D|P)?GND\w*$", n, re.I):
        return "GND"
    m = re.match(r"^\+?(\d+)V(\d*)", n) or re.search(r"(?<![A-Z0-9])(\d+)V(\d*)(?![A-Z])", n.replace("_", " "), re.I) \
        or re.search(r"[A-Z](\d+)V(\d*)(?:_|$)", n)        # SENS5V_F1 -> 5V
    if m:
        return m.group(1) + "V" + (m.group(2) if m.group(2).strip("0") else "")
    if re.match(r"^VBUS", n, re.I):
        return "VBUS"
    return "SIG"


def _value_label(v):
    """A connector value that names its channel: 'WELL' -> WELL, 'PRESSURE P1' -> PRESS1."""
    v = (v or "").strip()
    if re.fullmatch(r"[A-Za-z][A-Za-z ]{1,7}", v) and not re.search(r"conn|term|block|head|pin", v, re.I):
        return v.upper().replace(" ", "")
    w = v.split()
    ids = [x for x in w[1:] if re.fullmatch(r"[A-Za-z]{0,3}\d+", x)]
    if len(w) >= 2 and ids and re.fullmatch(r"[A-Za-z]+", w[0]) and not re.search(r"conn|term|block|head", w[0], re.I):
        return (w[0][:5] + re.sub(r"\D", "", ids[0])).upper()
    return ""


def _channel_label(fp):
    vl = _value_label(fp.GetValue())
    if vl and not str(fp.GetFPID().GetLibNickname()).startswith("Connector_USB"):
        return vl
    sig = sorted({p.GetNetname() for p in fp.Pads() if p.GetNetname() and _pin_label(p.GetNetname()) == "SIG"})
    if str(fp.GetFPID().GetLibNickname()).startswith("Connector_USB"):
        return "USB"
    if not sig:
        return "SHIELD" if {p.GetNetname() for p in fp.Pads() if p.GetNetname()} == {"GND"} else ""
    toks = [re.sub(r"_(RAW|IN|OUT)$", "", n).split("_") for n in sig]
    if len(sig) > 1 and len({t[0] for t in toks}) == 1:
        return toks[0][0][:8]
    t = toks[0]
    if t[-1].isdigit() and len(t) > 1:
        return (t[0][:4] + t[-1])[:8]
    return t[-1][:8]


LABEL_BAND = 3.2          # mm kept free above (bottom edge) or beside (left edge) a connector for its labels


def _silk_text(board, text, x, y, size=0.8, angle=0.0):
    t = pcbnew.PCB_TEXT(board)
    t.SetText(text)
    t.SetLayer(pcbnew.F_SilkS)
    t.SetTextSize(pcbnew.VECTOR2I(mm(size), mm(size)))
    t.SetTextThickness(mm(0.15))
    if angle:
        t.SetTextAngle(pcbnew.EDA_ANGLE(float(angle), pcbnew.DEGREES_T))
    t.SetPosition(at(x, y))
    board.Add(t)
    return t


def silk_labels(board, bottom_refs, side_refs):
    """Silkscreen labels in the band kept free by each edge connector: pin function over each pin
    (5V / SIG / GND...) when the pitch allows it, and the channel name (WELL, PRES1, I2C, USB...)."""
    n = 0
    for ref in list(bottom_refs) + list(side_refs):
        fp = board.FindFootprintByReference(ref)
        if fp is None:
            continue
        b = box(fp)
        pads = [(pcbnew.ToMM(p.GetPosition().x) - ORIGIN[0], pcbnew.ToMM(p.GetPosition().y) - ORIGIN[1], p.GetNetname())
                for p in fp.Pads() if p.GetNetname() and p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH]
        bottom = ref in bottom_refs
        seen, uniq = set(), []                  # one label per pin position (shield tabs repeat)
        for q in pads:
            k = round(q[0] if bottom else q[1], 1)
            if k not in seen:
                seen.add(k)
                uniq.append(q)
        pads = uniq
        coords = sorted(q[0] if bottom else q[1] for q in pads)
        pitch = min((b2 - a2 for a2, b2 in zip(coords, coords[1:]) if b2 - a2 > 0.1), default=0)
        chan = _channel_label(fp)
        if bottom:
            line2 = b[1] - (2.4 if pitch >= 2.5 else 1.0)
            if pitch >= 2.5:
                for x, _, net in pads:
                    _silk_text(board, _pin_label(net), x, b[1] - 1.1, 0.8)
                    n += 1
            rt = fp.Reference()                  # the reference goes on the channel line, left; name right
            rt.SetTextAngle(pcbnew.EDA_ANGLE(0.0, pcbnew.DEGREES_T))
            rt.SetPosition(at(b[0] + 0.3 + 0.45 * len(ref), line2))
            if chan:
                _silk_text(board, chan, b[2] - 0.3 - 0.45 * len(chan), line2, 0.9)
                n += 1
        elif pads and max(q[0] for q in pads) - min(q[0] for q in pads) > max(q[1] for q in pads) - min(q[1] for q in pads):
            if chan:                             # header lying along the edge: name to its right
                _silk_text(board, chan, b[2] + 0.5 + 0.4 * len(chan), (b[1] + b[3]) / 2, 0.8)
                n += 1
        else:
            col2 = b[2] + (2.5 if pitch >= 2.5 else 0.9)
            if pitch >= 2.5:
                for _, y, net in pads:
                    _silk_text(board, _pin_label(net), b[2] + 1.2, y, 0.8)
                    n += 1
            rt = fp.Reference()                  # reference at the top of the label column, name below
            if b[3] - b[1] >= 0.8 * (len(ref) + len(chan)) + 1.2:
                rt.SetTextAngle(pcbnew.EDA_ANGLE(90.0, pcbnew.DEGREES_T))
                rt.SetPosition(at(col2, b[3] - 0.3 - 0.45 * len(ref)))
            else:                                # too short for both: reference above the part
                rt.SetTextAngle(pcbnew.EDA_ANGLE(0.0, pcbnew.DEGREES_T))
                rt.SetPosition(at((b[0] + b[2]) / 2, b[1] - 0.8))
            if chan:
                _silk_text(board, chan, col2, b[1] + 0.3 + 0.45 * len(chan), 0.9, 90)
                n += 1
    return n


def board_label(board, text, occupied, width, height):
    """Board name and version on the silkscreen in a free spot."""
    w = 0.8 * len(text) + 1
    taken = list(occupied)
    for fp in board.GetFootprints():             # stay clear of every part's own silkscreen and text
        try:
            bb = fp.GetBoundingBox(True, False)      # KiCad 7: (include text, include hidden text)
        except TypeError:
            bb = fp.GetBoundingBox(True)             # KiCad 9: (include text)
        taken.append((pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1],
                      pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1]))
    for d in board.GetDrawings():
        if d.GetLayer() == pcbnew.F_SilkS:
            bb = d.GetBoundingBox()
            taken.append((pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1],
                          pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1]))
    spot = find_spot((w, 1.6), taken, width, height, (width / 2, height / 2), 1.0)
    if spot is None:
        return False
    t = pcbnew.PCB_TEXT(board)
    t.SetText(text)
    t.SetLayer(pcbnew.F_SilkS)
    t.SetTextSize(pcbnew.VECTOR2I(mm(1.0), mm(1.0)))
    t.SetTextThickness(mm(0.15))
    t.SetPosition(at(spot[0] + w / 2, spot[1] + 0.8))
    board.Add(t)
    occupied.append((spot[0], spot[1], spot[0] + w, spot[1] + 1.6))
    return True


def wire_cost(fp, pad_at):
    """Sum, over the part's pads, of the distance to the nearest placed pad on the same net (GND left
    out: those pads get their own ground via)."""
    cost = 0.0
    for pad in fp.Pads():
        n = pad.GetNetname()
        if not n or n == "GND" or n not in pad_at:
            continue
        q = pad.GetPosition()
        x, y = pcbnew.ToMM(q.x) - ORIGIN[0], pcbnew.ToMM(q.y) - ORIGIN[1]
        cost += min(math.hypot(x - px, y - py) for px, py in pad_at[n])
    return cost


def best_rotation(fp, occupied, width, height, anchor, gap, pad_at):
    """Try the part at 0/90/180/270 degrees, each at its best free spot near the anchor; keep the
    one whose pads land nearest the pads they connect to (cleaner, shorter routing)."""
    best = None
    for rot in (0, 90, 180, 270):
        put(fp, 0, 0, rot)
        b = box(fp)
        w, h = b[2] - b[0], b[3] - b[1]
        spot = find_spot((w, h), occupied, width, height, anchor, gap) or \
            find_spot((w, h), occupied, width, height, anchor, GAP)
        if spot is None:
            continue
        cands = [spot] + [(fx + b[0], fy + b[1]) for fx, fy in aligned_spots(fp, rot, b, occupied, width, height, gap, pad_at)]
        for sp in cands:
            put(fp, sp[0] - b[0], sp[1] - b[1], rot)
            c = wire_cost(fp, pad_at) - 2.0 * align_score(fp, pad_at)   # in line with its pin / via: no dog-leg
            if anchor:
                c += 0.3 * math.hypot(sp[0] + w / 2 - anchor[0], sp[1] + h / 2 - anchor[1])
            if best is None or c < best[0] - 0.2:
                best = (c, rot, sp, b)
    return best


def refs_inside(board, width, height, inset=0.6):
    """Move any reference text that hangs off the board to the inside of its part."""
    moved = []
    for fp in board.GetFootprints():
        t = fp.Reference()
        if not t.IsVisible():
            continue
        bb = t.GetBoundingBox()
        x0, y0 = pcbnew.ToMM(bb.GetX()) - ORIGIN[0], pcbnew.ToMM(bb.GetY()) - ORIGIN[1]
        x1, y1 = pcbnew.ToMM(bb.GetRight()) - ORIGIN[0], pcbnew.ToMM(bb.GetBottom()) - ORIGIN[1]
        if x0 >= inset and y0 >= inset and x1 <= width - inset and y1 <= height - inset:
            continue
        b = box(fp)
        w, h = x1 - x0, y1 - y0
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if x0 < inset:
            cx = b[2] + 0.3 + w / 2
        elif x1 > width - inset:
            cx = b[0] - 0.3 - w / 2
        if y0 < inset:
            cy = b[3] + 0.3 + h / 2
        elif y1 > height - inset:
            cy = b[1] - 0.3 - h / 2
        t.SetPosition(at(cx, cy))
        moved.append(fp.GetReference())
    return moved


def channel_cells(spec, connectors, fixed, power, big=6):
    """Multi-source walk from each edge connector through its own (local) nets: returns
    {ref: (connector, depth)}. Local nets: not GND, not a power rail, at most `big` pads.
    The walk stops at nets that reach the Pico or an IC, after taking the parts on them."""
    count = {}
    for p in spec["parts"]:
        for n in (p.get("pins") or {}).values():
            count[n] = count.get(n, 0) + 1
    on_net = {}
    for p in spec["parts"]:
        for n in set((p.get("pins") or {}).values()):
            on_net.setdefault(n, []).append(p)
    stop_refs = {p["ref"] for p in spec["parts"] if p["ref"] in fixed}
    def local(n):     # a power net only counts as local when it is short (VBUS_IN -> fuse -> diode)
        return n != "GND" and count.get(n, 0) <= (3 if n in power else big)
    cell, frontier = {}, []
    for c in connectors:
        part = next(p for p in spec["parts"] if p["ref"] == c)
        frontier.append((c, set(n for n in (part.get("pins") or {}).values() if local(n))))
    seen_nets = set()
    for depth in (1, 2, 3):
        nxt = []
        for c, nets in frontier:
            new = set()
            for n in sorted(nets - seen_nets):
                seen_nets.add(n)
                for q in on_net.get(n, []):
                    r = q["ref"]
                    if r in stop_refs or r in cell or r in connectors:
                        continue
                    cell[r] = (c, depth)
                    hits_ic = any(x["ref"] in stop_refs or x["ref"].startswith("U")
                                  for m in (q.get("pins") or {}).values() if local(m) for x in on_net.get(m, []))
                    new |= {m for m in (q.get("pins") or {}).values() if local(m)}
            nxt.append((c, new))
        frontier = nxt
    return cell


def _reachable(board, x, y, r):
    """True if a probe reaches a round test pad here: no bottom-side part's body over it, no pad of any net on it."""
    P = pcbnew.VECTOR2I(mm(x + ORIGIN[0]), mm(y + ORIGIN[1]))
    for fp in board.GetFootprints():
        if not fp.IsFlipped() or fp.GetReference().startswith("TP"):
            continue
        for p in fp.Pads():
            bb = p.GetBoundingBox()
            if _rect_seg_dist((bb.GetX(), bb.GetY(), bb.GetRight(), bb.GetBottom()), (P.x, P.y), (P.x, P.y)) < mm(r + 0.15):
                return False
        yard = fp.GetCourtyard(pcbnew.B_CrtYd)
        if yard.OutlineCount() and yard.Collide(P, mm(max(0.0, r - 0.2))):
            return False
    return True


def _bottom_clear(board, x, y, r, net, keep=(), clearance=0.25):
    """True if a round spot of radius r on B.Cu clears other-net copper on B.Cu, every hole and via
    of another net, and the keep-out rectangles."""
    for k in keep:
        if k[0] - r <= x <= k[2] + r and k[1] - r <= y <= k[3] + r:
            return False
    if not (MARGIN <= x - r and x + r <= BOARD_WH[0] - MARGIN and MARGIN <= y - r and y + r <= BOARD_WH[1] - MARGIN) or not round_board.inside(x, y, r):   # plan-fix v1.21
        return False
    P = (mm(x + ORIGIN[0]), mm(y + ORIGIN[1]))
    R = mm(r)
    for fp in board.GetFootprints():
        for p in fp.Pads():
            hole = p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
            if not (hole or p.IsOnLayer(pcbnew.B_Cu)):
                continue
            is_tp = fp.GetReference().startswith("TP")
            if p.GetNetCode() == net and not hole and not is_tp:
                continue
            bb = p.GetBoundingBox()
            gap = 0.5 if hole else (1.0 if is_tp else clearance)   # probes need room between test pads
            if _rect_seg_dist((bb.GetX(), bb.GetY(), bb.GetRight(), bb.GetBottom()), P, P) < R + mm(gap):
                return False
    for t in board.GetTracks():
        if t.GetNetCode() == net:
            continue                                     # the pad touches its own net's via
        if t.GetClass() in ("PCB_VIA", "VIA"):
            c = t.GetPosition()
            if math.hypot(c.x - P[0], c.y - P[1]) < R + _via_width(t) / 2 + mm(clearance):
                return False
        elif t.GetLayer() == pcbnew.B_Cu:
            a, b = t.GetStart(), t.GetEnd()
            if _seg_dist(P, P, (a.x, a.y), (b.x, b.y)) < R + t.GetWidth() / 2 + mm(clearance):
                return False
    return True


BOARD_WH = [0.0, 0.0]


def test_points(board, nets, keep=(), pad_d=1.5):
    """Bottom-side test pads, one per net, each touching (tangent to) a via of that net. A net with
    no usable via gets a new via on one of its top-layer tracks first. Returns (added, missed)."""
    pretty = find_pretty("TestPoint")
    added, missed = [], []
    used = 0
    for name in nets:
        ni = board.FindNet(name)
        if ni is None:
            continue
        code = ni.GetNetCode()
        vias = [t for t in board.GetTracks() if t.GetClass() in ("PCB_VIA", "VIA") and t.GetNetCode() == code]
        spots = [(pcbnew.ToMM(v.GetPosition().x) - ORIGIN[0], pcbnew.ToMM(v.GetPosition().y) - ORIGIN[1],
                  pcbnew.ToMM(_via_width(v)) / 2, v) for v in vias]
        if not spots:                                     # no via: put one on a top track of the net
            for t in board.GetTracks():
                if t.GetClass() in ("PCB_TRACK", "TRACK") and t.GetNetCode() == code and t.GetLayer() == pcbnew.F_Cu \
                        and pcbnew.ToMM(t.GetLength()) > 2.0:
                    a, b = t.GetStart(), t.GetEnd()
                    mx, my = pcbnew.ToMM((a.x + b.x) / 2) - ORIGIN[0], pcbnew.ToMM((a.y + b.y) / 2) - ORIGIN[1]
                    if _bottom_clear(board, mx, my, 0.3, code, keep, 0.3) and \
                            _pad_clear(board, mx, my, 0.3, code, skip_fp=None, keep=keep, clearance=0.25):
                        spots.append((mx, my, 0.3, None))
                        break
        done = False
        for vx, vy, vr, v in spots:
            d = vr + pad_d / 2 - 0.1                      # pad edge meets the via edge (0.1 mm overlap to connect)
            for k in range(8):
                a = math.pi / 4 * k
                x, y = vx + d * math.cos(a), vy + d * math.sin(a)
                if not (_bottom_clear(board, x, y, pad_d / 2, code, keep) and _reachable(board, x, y, pad_d / 2)):
                    continue
                if v is None:
                    v = _new_via(board, vx, vy, ni)
                fp = load_footprint(pretty, f"TestPoint_Pad_D{pad_d:g}mm") if pretty else None
                if fp is None:
                    missed.append(f"{name}: TestPoint footprint library not found")
                    return added, missed
                used += 1
                while board.FindFootprintByReference(f"TP{used}"):   # plan-fix v1.21: the design has test pads of its own
                    used += 1
                fp.SetFPID(pcbnew.LIB_ID("TestPoint", f"TestPoint_Pad_D{pad_d:g}mm"))
                fp.SetReference(f"TP{used}")
                fp.SetValue(name)
                board.Add(fp)
                fp.SetPosition(at(x, y))
                _flip(fp)
                for pad in fp.Pads():
                    pad.SetNet(ni)
                added.append(f"TP{used} {name}")
                done = True
                break
            if done:
                break
        if not done:
            missed.append(f"{name}: no room for a bottom test pad next to a via")
    return added, missed


def _flip(fp):
    """Move a footprint to the bottom side (KiCad 7 takes a bool, KiCad 9 a FLIP_DIRECTION)."""
    pos = fp.GetPosition()
    try:
        fp.Flip(pos, pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
    except Exception:
        fp.Flip(pos, False)


def test_point_nets(board, power):
    """Nets worth a test point: every power rail, GND, and analog nets (ADC / MON / VREF)."""
    names = {n for n in board.GetNetsByName().keys()} if hasattr(board, "GetNetsByName") else set()
    names = {str(n) for n in names if str(n)}
    want = [n for n in sorted(power) if n in names]
    want += [n for n in sorted(names) if re.search(r"ADC|MON|VREF", n) and n not in want]
    if "GND" in names and "GND" not in want:
        want.insert(0, "GND")
    return want


# ---------------------------------------------------------------- plan-fix v1.6: boards with several modules

def use_modules(spec, layout):
    """The module placer is for bigger boards without Pico sockets; the others keep the placement above."""
    parts = spec.get("parts") or []
    return os.environ.get("KICAD_AGENT_PLACER", "1") != "0" and not layout.get("pico") and (len(parts) >= 80 or bool(GIVEN)) \
        and os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pcb_placer.py"))


def edge_datum(fp):
    """mm from the part's position to the board edge its maker drew ("PCB Edge" line on Dwgs.User), or for a
    connector soldered to both sides of the board edge the outer end of its pads + 0.5 mm. None = no such mark."""
    put(fp, 0, 0, 0)
    o = fp.GetPosition()
    text, lines = None, []
    for g in fp.GraphicalItems():
        try:
            if hasattr(g, "GetText"):
                if re.search(r"(pcb|board)\s*edge", g.GetText(), re.I):
                    text = g.GetPosition()
            elif g.GetLayer() == pcbnew.Dwgs_User and hasattr(g, "GetStart"):
                a, b = g.GetStart(), g.GetEnd()
                if abs(a.x - b.x) < 1000 or abs(a.y - b.y) < 1000:
                    lines.append((a, b))
        except Exception:
            pass
    if text is not None and lines:
        def far(l):
            return _seg_dist((text.x, text.y), (text.x, text.y), (l[0].x, l[0].y), (l[1].x, l[1].y))
        a, b = min(lines, key=far)
        return pcbnew.ToMM(abs(a.y - o.y) if abs(a.y - b.y) < 1000 else abs(a.x - o.x))
    if "edgemount" in str(fp.GetFPID().GetLibItemName()).lower().replace("_", "").replace("-", ""):
        b = box(fp)
        out = max((b[2], (1, 0)), (b[3], (0, 1)), (-b[0], (-1, 0)), (-b[1], (0, -1)))[1]
        ends = [max(r[0] * out[0], r[2] * out[0]) + max(r[1] * out[1], r[3] * out[1])
                for r in (_pad_rect(p) for p in fp.Pads())]
        return max(ends) + 0.5
    return None


def module_place(by_ref, width, height, layout, keep, notes):
    """Place every part with pcb_placer.py. Returns (refs that did not fit, test points for the bottom)."""
    import time
    import pcb_placer
    parts, tps = [], []
    for ref, (part, fp) in by_ref.items():
        given = GIVEN.get(ref)
        if ref.startswith("TP") and len(list(fp.Pads())) == 1 and not given:
            tps.append(ref)                       # on the bottom, after the ground vias
            continue
        fixed = None
        if ref in layout.get("holes", []):
            q = fp.GetPosition()
            fixed = (pcbnew.ToMM(q.x) - ORIGIN[0], pcbnew.ToMM(q.y) - ORIGIN[1], 0)
        elif given:
            fixed = given[:3]
        turns = [0, 90, 180, 270] + ([given[2]] if given and given[2] not in (0, 90, 180, 270) else [])

        def turned():
            geo = {}
            for rot in turns:
                put(fp, 0, 0, rot)
                geo[rot] = (box(fp), [(str(q.GetNumber()), q.GetNetname(), pcbnew.ToMM(q.GetPosition().x) - ORIGIN[0],
                                       pcbnew.ToMM(q.GetPosition().y) - ORIGIN[1], pcbnew.ToMM(q.GetBoundingBox().GetWidth()),
                                       pcbnew.ToMM(q.GetBoundingBox().GetHeight())) for q in fp.Pads()])
            return geo
        conn = _is_connector(fp)
        low = None
        if not fixed and not conn and re.match(r"(C|R|FB)\d", ref) and len(list(fp.Pads())) == 2 \
                and all(q.GetAttribute() == pcbnew.PAD_ATTRIB_SMD for q in fp.Pads()):
            put(fp, 0, 0, 0)
            _flip(fp)
            low = turned()
            put(fp, 0, 0, 0)
            _flip(fp)
        geo = turned()
        both = bool((layout.get("hints") or {}).get("flip")) or any(p[3] == "B" for p in GIVEN.values())     # chips on both sides: only pads and vias that go through count for the other side
        flip = given[3] == "B" if given else not fixed and not conn and part.get("module") in ((layout.get("hints") or {}).get("flip") or ()) \
            and all(q.GetAttribute() == pcbnew.PAD_ATTRIB_SMD or pcbnew.ToMM(q.GetDrillSize().x) < 0.45 for q in fp.Pads())   # thermal vias are fine
        if flip:                                    # the user wants this circuit on the bottom, chips too
            put(fp, 0, 0, 0)
            _flip(fp)
            low = turned()
        through = {}
        for rot in turns:                           # what this part takes up on the other side too
            put(fp, 0, 0, rot)
            net_gnd = [q for q in fp.Pads() if q.GetNetname() == "GND" and q.GetAttribute() == pcbnew.PAD_ATTRIB_SMD
                       and min(_pad_rect(q)[2] - _pad_rect(q)[0], _pad_rect(q)[3] - _pad_rect(q)[1]) >= 1.2]
            ep = [max(net_gnd, key=lambda q: q.GetBoundingBox().GetWidth() * q.GetBoundingBox().GetHeight())] \
                if net_gnd and not conn and len(list(fp.Pads())) >= 5 else []
            through[rot] = [_pad_rect(q) for q in fp.Pads()
                            if q.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH) or q.IsOnLayer(pcbnew.B_Cu) != flip] \
                + [_pad_rect(q) for q in ep] + ([box(fp)] if fixed and not given else [])
            for z in fp.Zones():                    # a coax socket's no-copper area goes through all layers
                if z.GetIsRuleArea() and z.IsOnLayer(pcbnew.B_Cu) and (z.GetDoNotAllowTracks() or z.GetDoNotAllowPads()):
                    q = z.GetBoundingBox()
                    through[rot].append((pcbnew.ToMM(q.GetLeft()) - ORIGIN[0], pcbnew.ToMM(q.GetTop()) - ORIGIN[1],
                                         pcbnew.ToMM(q.GetRight()) - ORIGIN[0], pcbnew.ToMM(q.GetBottom()) - ORIGIN[1]))
            if not conn and not fixed and not both and (len(list(fp.Pads())) > 3 or (geo[rot][0][2] - geo[rot][0][0]) * (geo[rot][0][3] - geo[rot][0][1]) > 12):
                through[rot] = [geo[rot][0]]        # no bottom parts under a chip or big part: their vias would sit under it
        if flip:
            put(fp, 0, 0, 0)
            _flip(fp)
        parts.append({"ref": ref, "seq": part.get("_seq", len(parts)), "flip": flip, "module": part.get("module", ""), "value": part.get("value", ""),
                      "lib": str(fp.GetFPID().GetLibNickname()), "fp": str(fp.GetFPID().GetLibItemName()), "geo": geo, "low": low, "through": through,
                      "face": [face_rotation(fp, s) for s in ("bottom", "right", "top", "left")] if conn else None,
                      "datum": edge_datum(fp) if conn else None, "fixed": fixed})
        if fixed and (not given or ref in layout.get("holes", [])):
            put(fp, *fixed)
    t = time.time()
    pl = pcb_placer.Placer(parts, width, height, layout.get("power_nets") or [], keep, hints=layout.get("hints"),
                           heavy=[n for n, w in supply_nets({"parts": [p for p, _ in by_ref.values()]}, set(layout.get("power_nets") or [])).items() if w >= POWER_TRACK],
                           log=lambda s: print(f"placer {time.time() - t:5.1f} s: {s}", file=sys.stderr, flush=True))
    TWINS.clear()
    TWINS.update(pl.twins())
    FID_SIDE[:] = [True] if pl.fid_side else []
    if parts and all(p["fixed"] for p in parts):      # the brief places every part: nothing to search for
        pos, failed, pl.count = {p["ref"]: p["fixed"] for p in parts}, [], len({p["module"] for p in parts})
    else:
        pos, failed = pl.run()
    if GIVEN:
        notes.append(f"{sum(r in GIVEN for r in pos)} parts placed by the placement table of the brief")
    for ref, (x, y, rot) in pos.items():
        if ref not in layout.get("holes", []):
            if ref in pl.low:
                put(by_ref[ref][1], 0, 0, 0)
                _flip(by_ref[ref][1])
            put(by_ref[ref][1], x, y, rot)
    if pl.low and all(p["fixed"] for p in parts):
        notes.append(f"{len(pl.low)} parts on the bottom, as the placement table says")
    elif pl.low:
        notes.append(f"{len(pl.low)} parts on the bottom" + (f", with the whole of {', '.join(sorted({p['module'] for p in parts if p['flip'] and not p['fixed']}))}, as asked" if any(p["flip"] and not p["fixed"] for p in parts)
                                                            else ": decoupling and support parts; chips, connectors, RF, clock and converter parts on top"))
    notes.append(f"placed by module: {pl.count} groups, each IC with its own parts; edge connectors: "
                 + ", ".join(r for r in pl.order if pl.is_edge(r)))
    print("wires: " + json.dumps(sorted(pl.rf))[:300], file=sys.stderr, flush=True)
    return failed, tps, set(pl.rf), set(pl.clock)


def thermal_vias(board, net_name="GND", pitch=1.0):
    """Ground vias inside exposed pads (0.3 mm drill, 1 mm pitch) and straight tracks from the ground pins of the
    same chip to that pad. Returns (vias, pads joined as {(ref, x, y)})."""
    net = board.FindNet(net_name)
    if net is None:
        return 0, set()
    n, joined = 0, set()
    for fp in board.GetFootprints():
        if _is_connector(fp) or len(list(fp.Pads())) < 5:
            continue
        pads = [p for p in fp.Pads() if p.GetNetCode() == net.GetNetCode() and p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD
                and p.IsOnLayer(fp.GetLayer())]
        rects = {_uid(p): _pad_rect(p) for p in pads}
        big = [p for p in pads if min(rects[_uid(p)][2] - rects[_uid(p)][0], rects[_uid(p)][3] - rects[_uid(p)][1]) >= 0.9]
        if not big:
            continue
        ep = max(big, key=lambda p: (rects[_uid(p)][2] - rects[_uid(p)][0]) * (rects[_uid(p)][3] - rects[_uid(p)][1]))
        x0, y0, x1, y1 = rects[_uid(ep)]
        own = [(pcbnew.ToMM(p.GetPosition().x) - ORIGIN[0], pcbnew.ToMM(p.GetPosition().y) - ORIGIN[1])
               for p in fp.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH]
        if min(x1 - x0, y1 - y0) < 2.4:                                   # small pads: closer together, so more than one or two fit
            pitch_ = min(pitch, 0.8)
        else:
            pitch_ = pitch
        nx, ny = max(1, int((x1 - x0 - 0.7) / pitch_ + 1.02)), max(1, int((y1 - y0 - 0.7) / pitch_ + 1.02))
        if not any(x0 < x < x1 and y0 < y < y1 for x, y in own):          # the footprint has no vias of its own
            for i in range(nx):
                for j in range(ny):
                    vx, vy = (x0 + x1) / 2 + (i - (nx - 1) / 2) * pitch_, (y0 + y1) / 2 + (j - (ny - 1) / 2) * pitch_
                    if EXEMPT.get("under_parts") and not _pad_clear(board, vx, vy, FINE[1][0] / 2, net.GetNetCode(), clearance=FINE[2] + 0.02):
                        continue                              # a part on the other side is in the way
                    v = _new_via(board, vx, vy, net)
                    v.SetLocked(True)
                    n += 1
        joined.add(_uid(ep))
        for p in pads:
            if _uid(p) == _uid(ep):
                continue
            r = rects[_uid(p)]
            c = p.GetPosition()
            cx, cy = pcbnew.ToMM(c.x) - ORIGIN[0], pcbnew.ToMM(c.y) - ORIGIN[1]
            if x0 + 0.1 <= cx <= x1 - 0.1:
                end = (cx, y0 + 0.3 if cy < y0 else y1 - 0.3)
            elif y0 + 0.1 <= cy <= y1 - 0.1:
                end = (x0 + 0.3 if cx < x0 else x1 - 0.3, cy)
            else:                                          # corner pin: straight in, then 45 degrees to the pad's corner
                sx, sy = (1 if cx > x1 - 0.1 else -1), (1 if cy > y1 - 0.1 else -1)
                end = (x1 - 0.2 if sx > 0 else x0 + 0.2, y1 - 0.2 if sy > 0 else y0 + 0.2)
            mid = None
            if x0 + 0.1 > cx or cx > x1 - 0.1:
                if y0 + 0.1 > cy or cy > y1 - 0.1:
                    dx, dy = abs(cx - end[0]), abs(cy - end[1])
                    mid = (cx, cy - (dy - dx) * sy) if dy > dx else (cx - (dx - dy) * sx, cy)
            wide = min(0.25, r[2] - r[0], r[3] - r[1])
            trs = [_new_track(board, _copy(c), at(*(mid or end)), net, wide, fp.GetLayer())]
            if mid:
                trs.append(_new_track(board, at(*mid), at(*end), net, wide, fp.GetLayer()))
            if any(_collides(board, tr, fp.GetLayer(), min(0.15, CLEARANCE)) for tr in trs):
                for tr in trs:
                    _rm(board, tr)
                continue
            for tr in trs:
                tr.SetLocked(True)
            joined.add(_uid(p))
    return n, joined


def _stub_paths(fp, pad, p, q):
    """Paths from pad centre p to q: one straight or one 45-degree track, else straight out of the pad first."""
    dirs = _exit_dirs(fp, pad)
    out = []
    dx, dy = q[0] - p[0], q[1] - p[1]
    many = len(list(fp.Pads())) > 3
    straight = abs(dx) < 1000 or abs(dy) < 1000
    bb = pad.GetBoundingBox()
    if straight and (not many or not dirs or any(dx * ux + dy * uy > 0 and abs(dx * uy) + abs(dy * ux) < 1000 for ux, uy in dirs)
                     or any(o.GetPosition().x == q[0] and o.GetPosition().y == q[1] for o in fp.Pads())):
        out.append([p, q])                               # from a chip only straight out of the pin, or to its own next pin
    if not many and abs(abs(dx) - abs(dy)) < 1000:
        out.append([p, q])
    for ux, uy in dirs or [(1, 0), (-1, 0), (0, 1), (0, -1)]:
        run = dx * ux + dy * uy                          # how far q lies in the exit direction
        side = abs(dx) if uy else abs(dy)
        if run <= 0:
            continue
        if run >= side:                                   # out, then 45 into the target
            clear = (bb.GetWidth() if ux else bb.GetHeight()) / 2 + 100000 if many else 0
            for first in (run - side, (run - side) / 2):
                if first < clear and side > 1000:         # never at 45 degrees out of a chip's pad
                    continue
                m = (p[0] + ux * first, p[1] + uy * first)
                sx, sy = (0 if ux else (1 if dx > 0 else -1)), (0 if uy else (1 if dy > 0 else -1))
                n = (m[0] + (ux or sx) * side, m[1] + (uy or sy) * side)
                out.append([p, m, n, q])
        out.append([p, (q[0], p[1]) if ux else (p[0], q[1]), q])   # out, then square into the target
    clean = []
    for pts in out:
        c = [pts[0]]
        for pt in pts[1:]:
            if abs(pt[0] - c[-1][0]) + abs(pt[1] - c[-1][1]) > 1000:
                c.append(pt)
        c[-1] = q
        if len(c) > 1 and c not in clean:
            clean.append(c)
    return clean


_DONE = set()
WIDTHS = {}              # net -> track width (mm) where it is not TRACK
TWINS = {}                          # parts of a copied module: {copy: original}


def prewire(board, power, reach=9.0, group=None, only=None, skip=()):
    """Short connections are drawn before the autorouter starts, straight from pad to pad (or straight out of an IC pin and
    then one bend): shortest first, only where nothing is in the way. The router may still move them. Returns the count."""
    pads = {}
    for fp in board.GetFootprints():
        if fp.GetReference().startswith("TP"):
            continue
        for pad in fp.Pads():
            for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
                if pad.GetNetname() and pad.GetNetname() != "GND" and pad.IsOnLayer(layer) and pad.GetNetname() not in skip \
                        and (only is None or pad.GetNetname() in only):
                    pads.setdefault((pad.GetNetname(), layer), []).append((fp, pad))
    todo = []
    for (net, layer), ps in pads.items():
        for i, (fa, a) in enumerate(ps):
            for fb, b in ps[i + 1:]:
                d = pcbnew.ToMM((a.GetPosition() - b.GetPosition()).EuclideanNorm())
                if d <= reach:
                    todo.append((d, net, fa, a, fb, b, layer))
    todo.sort(key=lambda t: (t[0], t[1], t[2].GetReference(), str(t[3].GetNumber())))
    group = {} if group is None else group
    def root(k):
        while group.get(k, k) != k:
            k = group[k]
        return k
    n = 0
    for d, net, fa, a, fb, b, layer in todo:
        ka, kb = root(_uid(a)), root(_uid(b))
        if ka == kb:
            continue
        pa, pb = a.GetPosition(), b.GetPosition()
        pa, pb = (pa.x, pa.y), (pb.x, pb.y)
        if len(list(fb.Pads())) > len(list(fa.Pads())):      # start at the IC
            fa, a, pa, fb, b, pb = fb, b, pb, fa, a, pa
        size = [min(p.GetBoundingBox().GetWidth(), p.GetBoundingBox().GetHeight()) for p in (a, b)]
        width = min(WIDTHS.get(net, float(EXEMPT.get("signal_track") or 0.2)), pcbnew.ToMM(min(size)))
        for pts in _stub_paths(fa, a, pa, pb):
            back = _exit_dirs(fb, b) if len(list(fb.Pads())) > 3 else None
            v = (pts[-2][0] - pts[-1][0], pts[-2][1] - pts[-1][1])
            if back and not any(v[0] * ux + v[1] * uy > 0 and abs(v[0] * uy - v[1] * ux) < 2000 for ux, uy in back):
                continue                                       # the other end is an IC pin: straight in as well
            if any(u[0] * w[0] + u[1] * w[1] < 0 for u, w in zip([(y[0] - x[0], y[1] - x[1]) for x, y in zip(pts, pts[1:])],
                                                                 [(y[0] - x[0], y[1] - x[1]) for x, y in zip(pts[1:], pts[2:])])):
                continue
            made = [_new_track(board, pcbnew.VECTOR2I(int(x[0]), int(x[1])), pcbnew.VECTOR2I(int(y[0]), int(y[1])), a.GetNet(),
                               width, layer) for x, y in zip(pts, pts[1:])]
            if any(_collides(board, t, layer, CLEARANCE) or _crosses_body(board, t, (fa, fb)) for t in made):
                for t in made:
                    _rm(board, t)
                continue
            group[ka] = kb
            n += 1
            break
    return n


def pin_vias(board, power, keep=(), group=None, reach=5.0):
    """A bottom-side part gets a via right next to the chip pin it serves: a straight track out of the pin on top, the via just
    outside both parts, a short track to the part's pad on the bottom. Nearest pairs first. Returns the count."""
    tops, lows = {}, []
    for fp in board.GetFootprints():
        if fp.GetReference().startswith("TP") or fp.GetReference() in BALLS:   # plan-fix v1.18
            continue
        for pad in fp.Pads():
            n = pad.GetNetname()
            if not n or n == "GND" or pad.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
                continue
            if fp.GetLayer() == pcbnew.B_Cu:
                if len(list(fp.Pads())) == 2:
                    lows.append((fp, pad))
            else:
                tops.setdefault(n, []).append((fp, pad))
    todo = []
    for fl, b in lows:
        for ft, a in tops.get(b.GetNetname(), ()):
            d = pcbnew.ToMM((a.GetPosition() - b.GetPosition()).EuclideanNorm())
            if d <= reach:
                todo.append((d, _uid(b), _uid(a), ft, a, fl, b))
    todo.sort(key=lambda t: (t[0], t[3].GetReference(), t[5].GetReference()))
    done, used, n = set(), {}, 0
    _BOXES[None] = None
    for d, kb, ka, ft, a, fl, b in todo:
        if kb in done:
            continue
        net = a.GetNet()
        pa, pb = a.GetPosition(), b.GetPosition()
        pw = WIDTHS.get(a.GetNetname(), float(EXEMPT.get("signal_track") or TRACK))
        bb = a.GetBoundingBox()
        wa = min(pw, pcbnew.ToMM(min(bb.GetWidth(), bb.GetHeight())))
        half = pcbnew.ToMM(max(bb.GetWidth(), bb.GetHeight())) / 2
        spots = [used[ka]] if ka in used else []
        if not spots:
            for ux, uy in _exit_dirs(ft, a) or [(1, 0), (-1, 0), (0, 1), (0, -1)]:
                spots += [(pcbnew.ToMM(pa.x) - ORIGIN[0] + ux * r / 10, pcbnew.ToMM(pa.y) - ORIGIN[1] + uy * r / 10)
                          for r in range(int(half * 10) + 3, int(half * 10) + 22)]
        spots.sort(key=lambda s: math.hypot(s[0] - pcbnew.ToMM(pb.x) + ORIGIN[0], s[1] - pcbnew.ToMM(pb.y) + ORIGIN[1]))
        for vx, vy in spots:
            old = ka in used
            if not old and not _pad_clear(board, vx, vy, min(_via_r(0.5), FINE[1][0] / 2), net.GetNetCode(), clearance=CLEARANCE, keep=() if EXEMPT.get("under_parts") else keep):
                continue
            made = [] if old else [_new_track(board, _copy(pa), at(vx, vy), net, wa, pcbnew.F_Cu)]
            v = at(vx, vy)
            good = None
            if not any(_collides(board, t, pcbnew.F_Cu, CLEARANCE) for t in made):
                for pts in _octo_paths((pb.x, pb.y), (v.x, v.y)):
                    low = [_new_track(board, pcbnew.VECTOR2I(int(x[0]), int(x[1])), pcbnew.VECTOR2I(int(y[0]), int(y[1])), net,
                                      min(pw, 0.4), pcbnew.B_Cu) for x, y in zip(pts, pts[1:])]
                    if not any(_collides(board, t, pcbnew.B_Cu, CLEARANCE) or _crosses_body(board, t, ()) for t in low):
                        good = low
                        break
                    for t in low:
                        _rm(board, t)
            if good is None:
                for t in made:
                    _rm(board, t)
                continue
            if not old:
                _new_via(board, vx, vy, net, 0.5, 0.3)
                used[ka] = (vx, vy)
            done.add(kb)
            if group is not None:
                ra, rb = ka, kb
                while group.get(ra, ra) != ra:
                    ra = group[ra]
                while group.get(rb, rb) != rb:
                    rb = group[rb]
                if ra != rb:
                    group[ra] = rb
            n += 1
            break
    _BOXES.clear()
    return n


_BODIES = {}


def _crosses_body(board, t, ends):
    """The track would run under a part (between its pad rows)."""
    if EXEMPT.get("under_parts"):
        return False
    L = t.GetLayer()
    if L not in _BODIES:
        _BODIES[L] = body_keepouts(board, quads=True, side=L)
    a, b = t.GetStart(), t.GetEnd()
    A, B = ((pcbnew.ToMM(p.x) - ORIGIN[0], pcbnew.ToMM(p.y) - ORIGIN[1]) for p in (a, b))
    return any(_rect_seg_dist(r, A, B) <= 0.01 for r in _BODIES[L])


def bottom_test_points(board, by_ref, tps, keep, width, height):
    """The design's own test points go on the bottom, as near as possible to a pad of their net. Returns the
    ones with no room."""
    lost = []
    for ref in tps:
        fp = by_ref[ref][1]
        pad = list(fp.Pads())[0]
        code, r = pad.GetNetCode(), pcbnew.ToMM(pad.GetBoundingBox().GetWidth()) / 2
        _flip(fp)
        mod = by_ref[ref][0].get("module")
        goals = [(pcbnew.ToMM(q.GetPosition().x) - ORIGIN[0], pcbnew.ToMM(q.GetPosition().y) - ORIGIN[1])
                 for same in (True, False) for o, (part, f) in by_ref.items() if o not in tps and (part.get("module") == mod) == same
                 for q in f.Pads() if q.GetNetCode() == code][:6]
        spot = None
        put(fp, -50, -50)
        for gx, gy in goals or [(width / 2, height / 2)]:
            ring = sorted((math.hypot(a, b), a, b) for a in range(-12, 13) for b in range(-12, 13) if a or b)   # not right under the pin: no way in for a via
            for _, a, b in ring:
                x, y = gx + a, gy + b
                if _bottom_clear(board, x, y, r + 0.2, code, keep, 0.4) and _reachable(board, x, y, r):
                    spot = (x, y)
                    break
            if spot:
                break
        if spot:
            put(fp, *spot)
        else:
            lost.append(ref)
    return lost


def place(spec, width, height, layers, out_dir, route, only_check=False):
    name = spec["name"]
    layout = (spec.get("board") or {}).get("layout") or {}
    path = os.path.join(out_dir, name + ".kicad_pcb")
    try:
        board = pcbnew.NewBoard(path)          # also creates the .kicad_pro project file
    except Exception:
        board = pcbnew.BOARD()
    board.SetCopperLayerCount(layers)
    try:
        ds = board.GetDesignSettings()
        ds.SetCopperEdgeClearance(mm(0.5))
    except Exception:
        pass
    try:
        if use_modules(spec, layout) or LIMITS and LIMITS["finer"]:   # plan-fix v1.15
            nc = ds.m_NetSettings.GetDefaultNetclass()
            nc.SetTrackWidth(mm(FINE[0]))
            nc.SetClearance(mm(FINE[2]))
            nc.SetViaDiameter(mm(FINE[1][0]))
            nc.SetViaDrill(mm(FINE[1][1]))
            ds.m_MinClearance = mm(FINE[2])
            ds.m_TrackMinWidth = mm(FINE[0])
            ds.m_ViasMinSize = mm(min(0.45, FINE[1][0]))
            ds.m_MinThroughDrill = mm(min(0.3, FINE[1][1]))
            if FINE[1][0] - FINE[1][1] < 0.2 or FINE[1][1] < 0.3:
                ds.m_ViasMinAnnularWidth = mm(0.07)
                if EXEMPT:
                    ds.m_HoleToHoleMin = mm(0.2)
                ds.m_HoleClearance = mm(0.2)               # KiCad's own 0.25 is stricter than the makers' 0.2 for a via hole to copper
            ds.m_CopperEdgeClearance = mm(float(EXEMPT.get("edge") or (0.3 if TINY or round_board.SHAPE else 0.5)))   # plan-fix v1.21: round boards: the keep-outs hold the tracks off, this is for pads
    except Exception:
        pass
    fab_rules.settings(pcbnew, ds, LIMITS)   # plan-fix v1.15
    if LIMITS:   # plan-fix v1.18
        ds.m_SolderMaskMinWidth = mm(extra_rules.mask_web(EXTRA, LIMITS["oz"]))
        bga.settings(sys.modules[__name__], ds, spec, LIMITS)
    fab_pads = []

    nets = {}
    for net in sorted({n for p in spec["parts"] for n in (p.get("pins") or {}).values()}):
        item = pcbnew.NETINFO_ITEM(board, net)
        board.Add(item)
        nets[net] = item

    problems, notes, placed = [], [], []
    for i, part in enumerate(spec["parts"]):      # plan-fix v1.7: the order of the brief says which chip a capacitor belongs to
        part["_seq"] = i
    parts = sorted(spec["parts"], key=lambda p: (p.get("module", ""), ref_key(p["ref"])))
    for part in parts:
        ref = part["ref"]
        lib, _, fpname = part["footprint"].partition(":")
        pretty = find_pretty(lib)
        if not pretty:
            problems.append(f"{ref}: footprint library {lib} not found")
            continue
        fp = load_footprint(pretty, fpname)
        if fp is None:
            problems.append(f"{ref}: footprint {part['footprint']} not found in {pretty}")
            continue
        fp.SetFPID(pcbnew.LIB_ID(lib, fpname))
        fp.SetReference(ref)
        fp.SetValue(part.get("value", ""))
        if re.match(r"(DNP|DNF|not fitted)\b", str(part.get("value", "")), re.I) or part.get("dnp"):      # not fitted: not in the order files
            try:
                fp.SetDNP(True)
                fp.SetExcludedFromPosFiles(True)
                fp.SetExcludedFromBOM(True)
            except Exception:
                pass
        if lib == "MountingHole" or ref.upper().startswith("MH"):   # no silk text on mounting holes
            for txt in (fp.Reference(), fp.Value()):
                try:
                    txt.SetVisible(False)
                except Exception:
                    pass
        fab_pads += fab_rules.pads(pcbnew, fp, LIMITS)
        board.Add(fp)
        if EXEMPT.get("under_parts"):
            loosen(fp)
        pads = {}
        for pad in fp.Pads():
            pads.setdefault(str(pad.GetNumber()), []).append(pad)
        for pin, net in (part.get("pins") or {}).items():
            if str(pin) not in pads:
                problems.append(f"{ref}: pin {pin} ({net}) has no pad on {part['footprint']}")
                continue
            for pad in pads[str(pin)]:
                pad.SetNet(nets[net])
        loose = sorted(n for n, ps in pads.items() if n and str(n) not in {str(k) for k in (part.get("pins") or {})})
        if loose:
            notes.append(f"{ref}: pads with no net: {', '.join(loose)}")
        placed.append((part, fp))

    by_ref = {part["ref"]: (part, fp) for part, fp in placed}
    BALLS.update(bga.find(sys.modules[__name__], board))   # plan-fix v1.18
    extra_keep = []                           # via keep-outs beyond the courtyards (the Pico's body)
    occupied, fixed, outside = [], set(), []
    anchors = {}                              # module -> list of centres of its placed parts

    def remember(ref, rect):
        occupied.append(rect)
        fixed.add(ref)
        mod = by_ref[ref][0].get("module", "")
        anchors.setdefault(mod, []).append(((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2))

    # 1. mounting holes in the corners
    inset = float(layout.get("hole_inset", 3.5))
    corners = [(inset, inset), (width - inset, inset), (inset, height - inset), (width - inset, height - inset)]
    keep = []                                 # no vias / test pads here (holes, antenna, under the Pico)
    wire_keep = []                            # no copper at all here (screw heads, antenna)
    for ref, (x, y) in zip([r for r in layout.get("holes", []) if r in by_ref], corners):
        fp = by_ref[ref][1]
        x, y = GIVEN[ref][:2] if ref in GIVEN else (x, y)
        put(fp, x, y)
        remember(ref, box(fp))
        r = float(layout.get("hole_keepout", 3.5))      # screw head / washer: no copper within r
        try:
            keepout_circle(board, x, y, r, f"{ref} screw keep-out")
            keep.append((x - r, y - r, x + r, y + r))
            wire_keep.append((x - r * 0.92, y - r * 0.92, x + r * 0.92, y + r * 0.92))
        except Exception as e:
            problems.append(f"{ref}: keep-out not added: {e}")

    # 2. the Pico sockets
    pico = layout.get("pico") or {}
    if pico.get("row1") in by_ref and pico.get("row2") in by_ref:
        pos = pico_positions(width, height, inset if layout.get("holes") else 0.0, pico.get("usb_edge", "right"))
        if pos is None:
            problems.append("board too small for the Pico (51 x 21 mm): sockets placed with the other parts")
        else:
            row1, row2, pico_box, keep_ant = pos
            for ref, (x, y, rot) in ((pico["row1"], row1), (pico["row2"], row2)):
                put(by_ref[ref][1], x, y, rot)
                remember(ref, box(by_ref[ref][1]))
            occupied.append(pico_box)          # nothing under the Pico itself
            extra_keep.append(pico_box)        # and no vias under it
            keep.append(pico_box)
            if pico.get("antenna"):
                try:
                    keepout_zone(board, keep_ant, "Pico antenna keep-out")
                    occupied.append(keep_ant)          # no parts there either
                    keep.append(keep_ant)
                    wire_keep.append(keep_ant)
                    notes.append("antenna keep-out: no tracks, vias or pour at the Pico's antenna end")
                except Exception as e:
                    problems.append(f"antenna keep-out zone not added: {e}")

    # 3. connectors along one edge, mating side out
    modules = use_modules(spec, layout)           # plan-fix v1.6: every part placed by module
    tps = []
    if modules:
        failed, tps, rf, clock = module_place(by_ref, width, height, layout, keep, notes)
        pairs_in_line(board, layout, notes, set(layout.get("power_nets") or []) | set(rf) | set(clock), set(GIVEN), 0.15, (width, height))   # plan-fix v1.17
        heavy = (current_nets(spec) | {n for n, k in ((layout.get("hints") or {}).get("nets") or {}).items()
                                       if k == "high_current" and n in nets}) - rf
        kinds = {"rf": sorted(rf), "clock": sorted(clock), "high_current": sorted(heavy)}
        if layers < 4:
            rf = set()                                  # no plane close below: leave the width alone
        WIDTHS.clear()
        chain = {n: w for n, w in supply_nets(spec, set(layout.get("power_nets") or [])).items() if n in nets and n not in rf and n not in clock}
        heavy |= {n for n, w in chain.items() if w >= POWER_TRACK and n not in (layout.get("power_nets") or [])}
        kinds["high_current"] = sorted(heavy)
        WIDTHS.update(chain)
        WIDTHS.update({n: POWER_TRACK for n in heavy | set(layout.get("power_nets") or [])})
        WIDTHS.update({n: RF_TRACK for n in rf})
        amps = ampere_widths(layout, WIDTHS, rf | clock | set(switch_nets(spec)))       # plan-fix v1.11
        if only_check:                                  # the layout planner only wants the measurement
            state = {"notes": notes, "power": sorted(set(layout.get("power_nets") or []) | {"GND"}), "kinds": kinds, "skip": tps, "twins": dict(TWINS)}
            for ref in failed:
                put(by_ref[ref][1], width + 20, 0)
            pcbnew.SaveBoard(os.path.join(out_dir, "placement.kicad_pcb"), board)
            return layout_check(board, spec, state, width, height, out_dir)
        for ref in by_ref:
            if ref not in fixed and ref not in failed and ref not in tps:
                remember(ref, box(by_ref[ref][1]))
                if by_ref[ref][1].GetLayer() == pcbnew.B_Cu:
                    occupied.pop()
        fixed |= set(tps)
    edge = [r for r in layout.get("edge_parts", []) if r in by_ref and r not in fixed]
    x = 2 * inset + 0.5 if layout.get("holes") else MARGIN
    x_end = width - (2 * inset + 0.5 if layout.get("holes") else MARGIN)
    for ref in edge:
        fp = by_ref[ref][1]
        rot = face_rotation(fp)
        put(fp, 0, 0, rot)
        b = box(fp)
        w = b[2] - b[0]
        if x + w > x_end:
            notes.append(f"{ref}: no room left on the connector edge; placed with its module")
            continue
        put(fp, x - b[0], height - EDGE_SET_BACK - b[3], rot)
        remember(ref, box(fp))
        x += w + GAP
    bottom_refs = [r for r in edge if r in fixed]

    # 3b. the other connectors (headers, JST...) along the left edge, mating side out
    side = layout.get("side_parts")
    if side is None:
        side = [p["ref"] for p, fp in placed if p["ref"] not in fixed and _is_connector(fp)
                and not str(fp.GetFPID().GetLibNickname()).startswith("Connector_PinSocket")]
    side = [r for r in side if r in by_ref and r not in fixed]
    y = 2 * inset + 0.5 if layout.get("holes") else MARGIN
    bottom_top = min([box(by_ref[r][1])[1] for r in bottom_refs] or [height]) - GAP
    side_refs = []
    for ref in side:
        fp = by_ref[ref][1]
        rot = face_rotation(fp, "left")
        put(fp, 0, 0, rot)
        b = box(fp)
        h = b[3] - b[1]
        spot = find_spot((b[2] - b[0], h), occupied, width, height, (0, y + h / 2), GAP,
                         region=(0.0, y, 25.0, bottom_top))
        if spot is None or spot[0] > MARGIN + 0.5:
            notes.append(f"{ref}: no room on the left edge; placed with its module")
            continue
        put(fp, EDGE_SET_BACK - b[0], spot[1] - b[1], rot)
        remember(ref, box(fp))
        side_refs.append(ref)
        y = box(fp)[3] + ROUTE_GAP

    if layout.get("silk_labels"):                # keep a band free for the connector labels
        for r in bottom_refs:
            b = box(by_ref[r][1])
            occupied.append((b[0], b[1] - LABEL_BAND, b[2], b[1]))
        for r in side_refs:
            b = box(by_ref[r][1])
            occupied.append((b[2], b[1], b[2] + LABEL_BAND + 0.4, b[3]))

    # 3c. channel strips: the parts that belong to each connector (TVS, fuse, clamp, divider, filter)
    #     go in a strip straight behind it, nearest first, in signal order
    gap0 = ROUTE_GAP if route else GAP
    power0 = set(layout.get("power_nets") or []) | {"GND"}
    cells = {} if modules else channel_cells(spec, bottom_refs + side_refs, fixed, power0)
    def pads_mm(fp, nets=None):
        out = []
        for pad in fp.Pads():
            if nets is None or pad.GetNetname() in nets:
                q = pad.GetPosition()
                out.append((pcbnew.ToMM(q.x) - ORIGIN[0], pcbnew.ToMM(q.y) - ORIGIN[1]))
        return out
    for conn in bottom_refs + side_refs:
        members = sorted((d, ref_key(r), r) for r, (c, d) in cells.items() if c == conn and r in by_ref)
        cb = box(by_ref[conn][1])
        group = [conn]
        for d, _, ref in members:
            part, fp = by_ref[ref]
            put(fp, 0, 0, 0)
            pnets = set((part.get("pins") or {}).values()) - power0
            pts = [pt for g in group for pt in pads_mm(by_ref[g][1], pnets)] or pads_mm(by_ref[conn][1])
            ax, ay = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
            # try both orientations; keep the one that lands nearest the parts it connects to
            best = None
            cell_pads = {}
            for g in group:
                for pad in by_ref[g][1].Pads():
                    if pad.GetNetname():
                        q = pad.GetPosition()
                        cell_pads.setdefault(pad.GetNetname(), []).append((pcbnew.ToMM(q.x) - ORIGIN[0], pcbnew.ToMM(q.y) - ORIGIN[1]))
            for rot in (0, 90, 180, 270):
                put(fp, 0, 0, rot)
                b = box(fp)
                w, h = b[2] - b[0], b[3] - b[1]
                if conn in bottom_refs:
                    anchor, region = (ax, cb[1] - gap0 - h / 2), (cb[0] - 4, 0, cb[2] + 4, cb[1])
                else:
                    anchor, region = (cb[2] + gap0 + w / 2, ay), (cb[2], cb[1] - 4, width, cb[3] + 4)
                spot = find_spot((w, h), occupied, width, height, anchor, gap0, region)
                if spot:
                    put(fp, spot[0] - b[0], spot[1] - b[1], rot)
                    dist = wire_cost(fp, cell_pads) + 0.3 * math.hypot(spot[0] + w / 2 - ax, spot[1] + h / 2 - ay)
                    if best is None or dist < best[0] - 0.2:
                        best = (dist, rot, spot, b)
            if best is None:
                continue                       # placed later with the rest
            _, rot, spot, b = best
            put(fp, spot[0] - b[0], spot[1] - b[1], rot)
            remember(ref, box(fp))
            group.append(ref)
    if cells:
        notes.append("channel strips: " + "; ".join(
            f"{c}: " + " ".join(r for r, (cc, d) in sorted(cells.items(), key=lambda kv: kv[1][1]) if cc == c and r in fixed)
            for c in bottom_refs + side_refs if any(cc == c for cc, _ in cells.values())))

    # 3d. decoupling caps right at the IC pin they serve (within 3 mm)
    ic_pads = {}
    for ref, (part, fp) in by_ref.items():
        if ref.startswith("U") and ref in fixed or ref.startswith("U"):
            for n in set((part.get("pins") or {}).values()) & power0 - {"GND"}:
                ic_pads.setdefault(n, []).append(ref)
    for part, fp in placed:
        ref = part["ref"]
        pnets = set((part.get("pins") or {}).values())
        if ref in fixed or not ref.startswith("C") or "GND" not in pnets:
            continue
        rail = [n for n in pnets - {"GND"} if n in ic_pads]
        if not rail:
            continue
        ics = [r for r in ic_pads[rail[0]] if r in fixed]
        if not ics:
            continue
        ic = by_ref[ics[0]][1]
        pins = pads_mm(ic, {rail[0]})
        put(fp, 0, 0, 0)
        b = box(fp)
        spot = find_spot((b[2] - b[0], b[3] - b[1]), occupied, width, height, pins[0], 0.6)
        if spot:
            put(fp, spot[0] - b[0], spot[1] - b[1])
            remember(ref, box(fp))

    # 4. everything else: each part goes next to the placed pads it connects to (signal nets first,
    #    then power nets, then its module), most-connected part first; wider gaps when routing
    gap = ROUTE_GAP if route else GAP
    power = set(layout.get("power_nets") or []) | {"GND"}
    pad_at = {}                                   # net -> list of placed pad positions (mm)
    def add_pads(fp):
        for pad in fp.Pads():
            n = pad.GetNetname()
            if n:
                q = pad.GetPosition()
                pad_at.setdefault(n, []).append((pcbnew.ToMM(q.x) - ORIGIN[0], pcbnew.ToMM(q.y) - ORIGIN[1]))
    for ref in fixed:
        add_pads(by_ref[ref][1])
    rest = [(part, fp) for part, fp in placed if part["ref"] not in fixed]
    order = {m: i for i, m in enumerate(dict.fromkeys(p.get("module", "") for p in spec["parts"]))}

    def size_of(fp):
        put(fp, 0, 0, 0)
        b = box(fp)
        return b, (b[2] - b[0], b[3] - b[1])
    todo = [(part, fp) + size_of(fp) for part, fp in rest]

    def links(part):
        nets = set((part.get("pins") or {}).values())
        sig = [pt for n in nets - power for pt in pad_at.get(n, [])]
        pwr = [pt for n in nets & power - {"GND"} for pt in pad_at.get(n, [])]
        return sig, pwr
    spill_x = width + 10.0
    while todo:
        def rank(t):
            sig, pwr = links(t[0])
            return (-len(sig), -len(pwr), order.get(t[0].get("module", ""), 99), -(t[3][0] * t[3][1]), ref_key(t[0]["ref"]))
        todo.sort(key=rank)
        part, fp, b, (w, h) = todo.pop(0)
        sig, pwr = links(part)
        pts = sig or pwr or anchors.get(part.get("module", ""))
        anchor = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) if pts else None
        best = best_rotation(fp, occupied, width, height, anchor, gap, pad_at)
        if best is None:
            put(fp, 0, 0, 0)
            b = box(fp)
            put(fp, spill_x - b[0], MARGIN - b[1])
            spill_x += w + GAP
            outside.append(part["ref"])
            continue
        _, rot, spot, b = best
        put(fp, spot[0] - b[0], spot[1] - b[1], rot)
        remember(part["ref"], box(fp))
        add_pads(fp)

    if not modules:   # plan-fix v1.17
        for ref in pairs_in_line(board, layout, notes, set(layout.get("power_nets") or []), set(GIVEN), 0.6, (width, height)):
            occupied.append(box(by_ref[ref][1]))
    if round_board.SHAPE:   # plan-fix v1.21
        round_board.draw(sys.modules[__name__], board)
        occupied.extend(round_board.outside_boxes())
        near = round_board.check(sys.modules[__name__], board)
        notes.append(f"round board, {round_board.SHAPE['d']:g} mm across, {len(round_board.SHAPE['notches'])} notch(es), copper {round_board.SHAPE['edge']:g} mm inside the edge, "
                     f"{round_board.silk(sys.modules[__name__], board)} silkscreen texts of the brief" + ("; pads nearer to the edge than that: " + ", ".join(near) if near else ""))
    else:
        outline(board, width, height, float(EXEMPT.get("corner") or layout.get("corner_radius", 1.5 if TINY else CORNER_RADIUS)))
    BOARD_WH[0], BOARD_WH[1] = width, height
    moved = refs_inside(board, width, height)
    if moved:
        notes.append("reference text moved onto the board: " + ", ".join(moved))
    fids = add_fiducials(board, occupied, width, height, int(layout.get("fiducials", 3)))
    low = [box(f) for f in board.GetFootprints() if f.GetLayer() == pcbnew.B_Cu        # what is really in the way on the bottom
           or any(q.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH) for q in f.Pads())]
    low += round_board.outside_boxes() if round_board.SHAPE else []   # plan-fix v1.21
    fids += add_fiducials(board, low, width, height, int(layout.get("fiducials", 3)), True, len(fids) + 1)
    if not TINY and not GIVEN and LIMITS and layout.get("fiducials", 3):   # plan-fix v1.18: two more at ball grids and chips with very fine pins
        try:
            more, none = bga.local_fiducials(sys.modules[__name__], board, occupied, width, height, len(fids) + 1)
            fids += more
            if none:
                notes.append("no room for two fiducials beside: " + ", ".join(none))
        except Exception as e:
            notes.append(f"no fiducials beside fine chips: {str(e)[:120]}")
    for ref in fids:                              # fiducial: its 2 mm mask opening stays clear of tracks
        fb = box(board.FindFootprintByReference(ref))
        c = 0.0 if GIVEN else 0.3
        wire_keep.append((fb[0] - c, fb[1] - c, fb[2] + c, fb[3] + c))
    if fids:
        notes.append("fiducials: " + ", ".join(fids))
    if layout.get("silk_labels"):
        n = silk_labels(board, bottom_refs, side_refs)
        board_label(board, f"{name} {layout.get('version', 'v1')}", occupied, width, height)
        notes.append(f"silkscreen: {n} connector pin labels and the board name")
    else:
        notes.append("silkscreen pin labels: off (ask for them to add net names by each connector pin and the board name)")
    pour = layout.get("pour")
    if pour and pour.get("net") in nets and layers >= 2:
        try:
            pour_zone(board, nets[pour["net"]], pour.get("layer", "B.Cu"), width, height)
            notes.append(f"{pour['net']} pour on {pour.get('layer', 'B.Cu')}")
            if layers >= 4:   # plan-fix v1: layer 2 is a solid ground plane, no tracks on it
                board.SetLayerType(board.GetLayerID("In1.Cu"), pcbnew.LT_POWER)
                pour_zone(board, nets[pour["net"]], "In1.Cu", width, height)
                notes.append(f"{pour['net']} plane on layer 2 (In1.Cu)")
                if layers >= 6:                       # and so is layer 5: every signal layer has ground beside it
                    board.SetLayerType(board.GetLayerID("In4.Cu"), pcbnew.LT_POWER)
                    pour_zone(board, nets[pour["net"]], "In4.Cu", width, height)
                    notes.append(f"{pour['net']} plane on layer 5 (In4.Cu)")
                plane = supply_plane(spec, power, pour["net"]) if modules else None
                if plane in nets:                     # layer 3 carries the supply that feeds the most pins
                    pour_zone(board, nets[plane], "In2.Cu", width, height)
                    notes.append(f"{plane} plane on layer 3 (In2.Cu), other supplies as pours")
        except Exception as e:
            problems.append(f"{pour.get('net')} pour not added: {e}")
    try:
        pcbnew.SaveBoard(path, board)
    except Exception:
        pcbnew.SaveBoard(path, board, True)

    routing = {"asked": bool(route)}
    if route and not outside and GIVEN_TRACKS:
        n, v, left = given_tracks(board)
        routing["given_tracks"], routing["given_open"] = [n, v], left
        if layout.get("pour") and layers >= 4:
            pour_zone(board, nets[layout["pour"]["net"]], "F.Cu", width, height)
        pcbnew.SaveBoard(path, board)
    if route and not outside and layout.get("pour") and not GIVEN_TRACKS:
        try:
            joined = set()
            if BALLS:   # plan-fix v1.18
                BOARD_WH[0], BOARD_WH[1] = width, height
                routing["ball_grids"] = bga.fan_out(sys.modules[__name__], board, set(layout.get("power_nets") or []) | {"GND", layout["pour"].get("net", "GND")}, LIMITS, FINE)
                FANS[:] = [bga.area(sys.modules[__name__], board, r) for r in sorted(BALLS)]
                for r_, g_ in routing["ball_grids"].items():
                    step(f"{r_}: {g_['balls']} balls, {g_['vias']} vias between them" + (f", no room at {', '.join(g_['no_room'][:8])}" if g_["no_room"] else ""))
                    if g_["no_room"]:
                        notes.append(f"WARNING {r_}: no room for a via at {', '.join(g_['no_room'][:12])}")
            if modules:
                routing["thermal_vias"], joined = thermal_vias(board, layout["pour"].get("net", "GND"))
                joins, first = {}, set()
                every = {str(n) for n in board.GetNetsByName().keys()}
                # their tracks come first, on top, while there is room: crystals, then the radio lines (short now that their parts stand together, v1.7)
                for what, own in (("crystal", clock), ("rf", rf)):
                    if what == "rf":   # plan-fix v1.17
                        first |= pairs_first(board, layout, routing, power0, set(clock) | set(rf))
                    own = {n for n in own if n not in power0 and n != layout["pour"].get("net", "GND")}
                    had = {_uid(t) for t in board.GetTracks()}
                    a = prewire(board, power0, group={}, only=own)
                    b, still = close_open(board, every - own, own, (), margin=4.0, seconds=60.0)
                    routing[what + "_tracks_first"] = [a + b, len(still)]
                    first |= own - set(still)
                    if what == "rf":                             # the router must not move them; finish() lets go of them again
                        routing["rf_tracks_widened"] = fatten(board, {n: RF_TRACK for n in own}, FINE[2])
                        for t in board.GetTracks():
                            if _uid(t) not in had and t.GetNetname() in own:
                                t.SetLocked(True)
                near = beside(board, set(clock)) - set(power0) - first - {layout["pour"].get("net", "GND")}
                if near and layers >= 6:                    # pins next to the clock pins are boxed in by those tracks: they come next
                    a, still = close_open(board, every - near, (), (), FINE[2], margin=4.0, seconds=60.0)
                    routing["beside_crystal_first"] = [a, len(still)]
                    first |= near - set(still)
                again = {n for n in (layout.get("hints") or {}).get("first") or [] if n in every} - set(power0) - first
                if again:                                   # plan-fix v1.11: what the last round could not connect comes before the rest
                    a, still = close_open(board, every - again, set(rf) | switch_nets(spec), (), FINE[2], margin=6.0, seconds=120.0)
                    routing["blocked_last_time_first"] = [a, len(still)]
                    first |= again - set(still)
                gc, gm = ground_vias(board, layout["pour"].get("net", "GND"), keep, joined, True)     # the chips' ground pins first
                routing["kelvin_lines"] = kelvin(board, spec)
                routing["pin_vias"] = pin_vias(board, power0, keep, joins)
                routing["prewired"] = prewire(board, power0, group=joins, skip=first)
            else:   # plan-fix v1.17
                pairs_first(board, layout, routing, power0, set())
            gv, gmiss = ground_vias(board, layout["pour"].get("net", "GND"), keep, joined, False if modules else None)
            if modules:
                gv, gmiss = gv + gc, [m for m in gm if not m.startswith("TP")] + [m for m in gmiss if not m.startswith("TP")]
            routing["ground_vias"] = gv
            if gmiss:
                notes.append("no room for a ground via at: " + ", ".join(gmiss))
            pcbnew.SaveBoard(path, board)
        except Exception as e:
            routing["ground_via_error"] = str(e)[:160]
    if tps:
        lost = bottom_test_points(board, by_ref, tps, keep, width, height)
        notes.append(f"{len(tps) - len(lost)} test points on the bottom")
        if lost:
            problems.append("no room on the bottom for test points: " + ", ".join(lost))
        pcbnew.SaveBoard(path, board)
    z_plan = layout.get("impedance") or {}   # plan-fix v1.17
    pairs = [(c["p"], c["n"]) for c in z_plan.get("pairs") or []] if layout.get("impedance") is not None else usb_pairs(nets)
    if route and not outside and not (GIVEN_TRACKS and not routing["given_open"]):      # all drawn: the router has nothing to do
        dsn = os.path.join(out_dir, "route.dsn")
        try:
            ok = pcbnew.ExportSpecctraDSN(board, dsn)
            if ok is False or not os.path.exists(dsn):
                raise RuntimeError("ExportSpecctraDSN returned no file")
            for k, w in enumerate(sorted(set(amps.values())) if modules else ()):         # plan-fix v1.11: as wide as their current needs
                routing.setdefault("widths_from_current", {})[f"{w:g}"] = widen_power(dsn, sorted(n for n in amps if amps[n] == w), f"AMPS{k}", w)
            routing["power_nets_wide"] = widen_power(dsn, sorted((set(layout.get("power_nets") or []) | (heavy if modules else set()))
                                                                 - (switch_nets(spec) if modules else set())))
            if modules and rf:
                routing["rf_nets"] = widen_power(dsn, sorted(rf), "RF", RF_TRACK)
            if modules:
                routing["light_supplies"] = widen_power(dsn, sorted(n for n, w in chain.items() if w < POWER_TRACK), "SUPPLY", 0.25)
                sw = {n: _home(board, n) for n in switch_nets(spec) - rf}
                routing["switch_nets"] = widen_power(dsn, sorted(n for n in sw if sw[n] == pcbnew.F_Cu), "SWITCH", POWER_TRACK, "F.Cu")
                if any(L == pcbnew.B_Cu for L in sw.values()):
                    routing["switch_nets_bottom"] = widen_power(dsn, sorted(n for n in sw if sw[n] == pcbnew.B_Cu), "SWITCHB", POWER_TRACK, "B.Cu")
            finer = modules or bool(LIMITS and LIMITS["finer"])
            dsn_rules(dsn, FINE[2] if finer else 0.25, 1.5 if modules and layers >= 4 else BOTTOM_COST)     # layer 2 is the ground plane
            routing["outlines_dropped"] = drop_outlines(dsn)   # plan-fix v1
            if EXEMPT.get("under_parts"):                    # the brief allows vias and tracks under parts
                dsn_vias_in_pads(dsn)
            routing["via_keepouts"] = 0 if EXEMPT.get("under_parts") else add_via_keepouts(dsn, via_keepouts(board, extra_keep, -FINE[2] if modules else FINE[2] if finer else 0.25))
            if layout.get("impedance") is None:
                routing["usb_pairs_top_only"] = usb_dsn_class(dsn, pairs, *(("F.Cu B.Cu", 0.2) if modules else ()))
            else:   # plan-fix v1.17: every width its own class; a line with an impedance stays where the ground plane is right below
                for k, w in enumerate(sorted({c["width"] for c in z_plan.get("pairs") or []})):
                    usb_dsn_class(dsn, [(c["p"], c["n"]) for c in z_plan["pairs"] if c["width"] == w], "F.Cu B.Cu" if modules else "F.Cu", w, f"PAIR{k}")
                for k, w in enumerate(sorted({c["width"] for c in z_plan.get("singles") or []})):
                    usb_dsn_class(dsn, [[c["net"]] for c in z_plan["singles"] if c["width"] == w], "F.Cu B.Cu" if layers >= 6 else "F.Cu", w, f"LINE{k}")
            if LIMITS and not EXEMPT and not TINY:   # plan-fix v1.18
                routing["router_rules"] = extra_rules.dsn(dsn, EXTRA, FINE[1], 0.004 if BALLS and FINE[2] - LIMITS["gap"] < 0.004 else 0.0)
            e = EDGE_COPPER + 0.05                # board edge: tracks keep 0.5 mm + clearance off the edge
            routing["copper_keepouts"] = add_wire_keepouts(dsn, wire_keep + [(0, 0, width, e), (0, height - e, width, height),
                                                                            (0, 0, e, height), (width - e, 0, width, height)],
                                                           ("F.Cu", "B.Cu") + tuple(f"In{i}.Cu" for i in range(1, layers - 1)))   # plan-fix v1.18: inner layers too
            routing["no_tracks_under_parts"] = 0 if EXEMPT.get("under_parts") else (
                add_wire_keepouts(dsn, body_keepouts(board, quads=True, side=pcbnew.F_Cu, m=0.3), ("F.Cu",))
                + add_wire_keepouts(dsn, body_keepouts(board, quads=True, side=pcbnew.B_Cu, m=0.3), ("B.Cu",))
                ) if modules else add_wire_keepouts(dsn, body_keepouts(board))   # never under a part
            if pico.get("row1") and pico.get("row2"):
                under = between_rows(board, pico["row1"], pico["row2"])
                if under:
                    add_wire_keepouts(dsn, [under], ("F.Cu",))
            routing["dsn"] = True
        except Exception as e:
            routing["error"] = f"DSN export failed: {e}"
    elif route and outside:
        routing["error"] = "not routed: some parts did not fit on the board"
    state = {"problems": problems, "notes": notes, "outside_board": outside, "routing": routing,
             "nets": len(nets), "keep": keep, "usb_pairs": pairs, "edge_refs": bottom_refs + side_refs,
             "power": sorted(power0)}
    if modules:
        state["kinds"], state["widths"], state["twins"] = kinds, dict(WIDTHS), dict(TWINS)
        layout_check(board, spec, state, width, height, out_dir)
    json.dump(state, open(os.path.join(out_dir, "place_state.json"), "w"), indent=2)
    return state




def layout_check(board, spec, state, width, height, out_dir, tracks=False, unrouted=None):
    """Measures the board against the layout rules (pcb_check.py) and writes layout_check.json."""
    try:
        import pcb_check
        k = state["kinds"]
        c = pcb_check.Board(board, spec, ORIGIN, width, height, state["power"], k["rf"], k["high_current"], k["clock"])
        c.pairs = PAIR_NETS   # plan-fix v1.17
        c.placement(_is_connector, ((spec.get("board") or {}).get("layout") or {}).get("hints"), state.get("skip") or (),
                    state.get("twins"))
        if tracks:
            c.tracks(state.get("widths") or {}, {L: body_keepouts(board, quads=True, side=L) for L in (pcbnew.F_Cu, pcbnew.B_Cu)}, unrouted)
        res = c.result()
        res["stage"] = "routed" if tracks else "placed"
        json.dump(res, open(os.path.join(out_dir, "layout_check.json"), "w"), indent=1)
        return res
    except Exception as e:
        state["notes"].append(f"layout check skipped: {str(e)[:160]}")


BOM_NOTE = []

def pnp_files(board, name, out_dir, width, height, spec_parts=None):
    """BOM and PNP (pick-and-place) files, plan-fix v1.9: <name>-BOM and <name>-PNP, each as .xlsx and .csv.
    PNP: origin at the board's lower-left corner, X right, Y up, mm.
    Parts marked 'exclude from position files' or 'board only' (holes, logos) are left out, and fiducials too. Returns (files, counts)."""
    excl = getattr(pcbnew, "FP_EXCLUDE_FROM_POS_FILES", 0x0004)
    excl_bom = getattr(pcbnew, "FP_EXCLUDE_FROM_BOM", 0x0008)
    board_only = getattr(pcbnew, "FP_BOARD_ONLY", 0x0010)
    smd_flag = getattr(pcbnew, "FP_SMD", 0x0002)
    tht_flag = getattr(pcbnew, "FP_THROUGH_HOLE", 0x0001)
    rows = []
    for fp in board.GetFootprints():
        attr = fp.GetAttributes()
        ref = fp.GetReference()
        if attr & (excl | board_only) or not list(fp.Pads()) or ref.startswith("MH"):
            continue
        q = fp.GetPosition()
        x = pcbnew.ToMM(q.x) - ORIGIN[0]
        y = height - (pcbnew.ToMM(q.y) - ORIGIN[1])
        try:
            rot = fp.GetOrientationDegrees()
        except AttributeError:
            rot = fp.GetOrientation() / 10.0
        rot = round(rot % 360, 2)
        side = "bottom" if fp.GetLayer() == pcbnew.B_Cu else "top"
        kind = "SMD" if attr & smd_flag else ("THT" if attr & tht_flag else "other")
        try:
            pkg = str(fp.GetFPID().GetLibItemName())
        except Exception:
            pkg = ""
        rows.append((ref, fp.GetValue(), pkg, round(x, 4), round(y, 4), rot, side, kind))
    rows.sort(key=lambda r: ref_key(r[0]))
    files = []
    import fabfiles                              # shared with the CI
    p2 = os.path.join(out_dir, f"{name}-PNP.xlsx")
    fabfiles.write_cpl_xlsx([(ref, x, y, "Top" if side == "top" else "Bottom", rot)
                           for ref, val, pkg, x, y, rot, side, kind in rows if not fabfiles.skip_part(ref, val, pkg)], p2)
    files.append(os.path.basename(p2))
    if os.path.exists(p2[:-5] + ".csv"):   # v4.9: CSV twin
        files.append(os.path.basename(p2[:-5] + ".csv"))
    info = {}                                         # v5.0: MPN / manufacturer / LCSC from the spec parts
    for part in spec_parts or []:
        f = part.get("fields") or {}
        g = lambda *ks: next((str(d[k]) for d in (part, f) for k in ks if d.get(k)), "")
        if part.get("ref"):
            info[part["ref"]] = (g("manufacturer", "Manufacturer", "mfg", "MFG"), g("mpn", "MPN", "mfg_pn", "MFG PN"),
                                 g("lcsc", "LCSC"))
    p3 = os.path.join(out_dir, f"{name}-BOM.xlsx")
    bom_rows = fabfiles.group_bom([(fp.GetReference(), fp.GetValue(), str(fp.GetFPID().GetLibItemName()),
                                  *info.get(fp.GetReference(), ("", "", "")))
                                 for fp in board.GetFootprints()
                                 if not fp.GetAttributes() & (excl_bom | board_only)])
    _miss = fabfiles.release_bom(bom_rows, p3)   # plan-fix v1.12: no BOM at all while a line has no manufacturer or part number
    BOM_NOTE[:] = [_miss] if _miss else []
    if not _miss:
        files.append(os.path.basename(p3))
    if os.path.exists(p3[:-5] + ".csv"):   # v4.9: CSV twin
        files.append(os.path.basename(p3[:-5] + ".csv"))
    counts = {"top": sum(1 for r in rows if r[6] == "top"), "bottom": sum(1 for r in rows if r[6] == "bottom"),
              "smd": sum(1 for r in rows if r[7] == "SMD"), "tht": sum(1 for r in rows if r[7] == "THT")}
    return files, counts


def step(text):   # plan-fix v1.9: pcb.py shows these lines while the build runs
    print("step: " + text, file=sys.stderr, flush=True)


def finish(spec, width, height, layers, out_dir):
    name = spec["name"]
    path = os.path.join(out_dir, name + ".kicad_pcb")
    sp = os.path.join(out_dir, "place_state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else {"problems": [], "notes": [], "outside_board": [],
                                                           "routing": {}, "nets": 0}
    board = pcbnew.LoadBoard(path)
    routing = state.get("routing") or {}
    if EXEMPT:
        board.GetDesignSettings().m_HoleToHoleMin = mm(0.2)      # KiCad puts its own 0.25 back when it loads the board
    ses = os.path.join(out_dir, "route.ses")
    if os.path.exists(ses):
        ok = False
        try:
            ok = pcbnew.ImportSpecctraSES(board, ses) is not False
        except Exception as e:
            routing["note"] = f"pcbnew SES import unavailable ({str(e)[:80]}); used the built-in importer"
        if not ok:
            try:
                import_ses_python(board, ses)
                ok = True
            except Exception as e:
                routing["error"] = f"SES import failed: {e}"
        routing["imported"] = ok
    elif routing.get("dsn"):
        log = os.path.join(out_dir, "freerouting.log")
        tail = open(log, encoding="utf-8", errors="replace").read().strip().splitlines()[-3:] if os.path.exists(log) else []
        routing["error"] = "Freerouting wrote no result" + (": " + " | ".join(tail) if tail else "")
    _ITEMS.clear()                       # the router's tracks did not come through _new_track
    if routing.get("rf_tracks_first"):
        for t in board.GetTracks():
            if t.IsLocked() and t.GetNetname() in set((state.get("kinds") or {}).get("rf") or []):
                t.SetLocked(False)
    tracks = [t for t in board.GetTracks()]
    routing["tracks"] = sum(1 for t in tracks if t.GetClass() in ("PCB_TRACK", "TRACK", "PCB_ARC"))
    routing["vias"] = sum(1 for t in tracks if t.GetClass() in ("PCB_VIA", "VIA"))
    BOARD_WH[0], BOARD_WH[1] = width, height
    BALLS.update(bga.find(sys.modules[__name__], board))   # plan-fix v1.18
    FANS[:] = [bga.area(sys.modules[__name__], board, r) for r in sorted(BALLS)]
    step(f"{routing['tracks']} track pieces and {routing['vias']} vias on the board" + (": cleaning up widths, angles and pad entries" if routing.get("imported") else ""))
    if routing.get("imported"):
        try:
            routing["thin_tracks_widened"], routing["thin_tracks_removed"] = fix_thin(board, FINE[0], FINE[2])
        except Exception as e:
            routing["thin_error"] = str(e)[:120]
        try:
            if os.environ.get("PCB_NO_CENTRE") != "1":
                routing["ends_centred_on_pads"] = center_on_pads(board)
        except Exception as e:
            routing["centre_error"] = str(e)[:120]
        try:
            pk = ((spec.get("board") or {}).get("layout") or {}).get("pico") or {}
            under = between_rows(board, pk["row1"], pk["row2"], 0.0) if pk.get("row1") and pk.get("row2") else None
            routing["pad_exits_fixed"], routing["pad_exits_left"] = pad_exit_dirs(board, [under] if under else [])
            routing["doubled_tracks_folded"] = dedupe_tracks(board)
        except Exception as e:
            routing["pad_exit_error"] = str(e)[:160]
        try:
            if os.environ.get("PCB_NO_EXITS") != "1":
                routing["straight_pad_exits"] = straight_exits(board)
        except Exception as e:
            routing["exit_error"] = str(e)[:120]
        for key, fn in (("vias_aligned", align_vias), ("odd_angles_fixed", octilinear), ("acute_joins_fixed", fix_acute),
                        ("straight_exits_2", straight_exits), ("odd_angles_fixed_2", octilinear), ("slivers_removed", drop_tiny),
                        ("single_segments", single_segments), ("odd_angles_fixed_3", octilinear),
                        ("single_segments_2", single_segments), ("slivers_removed_2", drop_tiny)):
            try:
                routing[key] = fn(board)
            except Exception as e:
                routing[key + "_error"] = str(e)[:160]
        try:
            routing["branches_moved_off_pads"], crowd = crowded_pads(board)
            if crowd:
                state["notes"].append("more than 2 tracks still meet at: " + ", ".join(crowd))
            routing["odd_angles_fixed_4"] = octilinear(board)
            if state.get("kinds"):
                routing["corners_removed"] = unjag(board, FINE[2])
                pn = {z.GetNetname() for z in _zones(board) if not z.GetIsRuleArea() and z.GetLayer() == pcbnew.In2_Cu}
                g0 = ((spec.get("board") or {}).get("layout") or {}).get("pour", {}).get("net", "GND")
                step("closing connections the router left open")
                routing["closed_after_router"], still = close_open(board, () if layers >= 4 else {g0}, set(state["kinds"]["rf"]) | switch_nets(spec), pn | ({g0} if layers >= 4 else set()), FINE[2])
                if still:
                    more, still = close_open(board, {g0} | pn, set(state["kinds"]["rf"]) | switch_nets(spec), (), FINE[2], margin=12.0, seconds=240.0,
                                             fixed={g0} | set(state["kinds"]["rf"]) | set(state["kinds"]["clock"]) | {n for p in state.get("usb_pairs", []) for n in p})
                    routing["closed_after_router"] += more
                step(f"{routing['closed_after_router']} of them closed, {len(still)} still open")
                routing["odd_angles_fixed_4"] = octilinear(board)
                routing["corners_removed_2"] = unjag(board, FINE[2])
            routing["doubled_tracks_folded"] = routing.get("doubled_tracks_folded", 0) + dedupe_tracks(board)
            if state.get("widths"):
                routing["tracks_widened"] = fatten(board, {n: w for n, w in state["widths"].items() if n not in switch_nets(spec)}, FINE[2])
            lines_ = {c["net"]: c["width"] for c in ((((spec.get("board") or {}).get("layout") or {}).get("impedance") or {}).get("singles") or [])}
            if lines_:   # plan-fix v1.17
                routing["lines_widened"] = fatten(board, lines_, FINE[2])
            if LIMITS and (LIMITS["extended"] or LIMITS["drills"]) and not EXEMPT:   # plan-fix v1.18: fine tracks only where they are needed
                std_ = fab_rules.limits({"oz": LIMITS["oz"], "thick": LIMITS["thick"]}, layers)
                own_ = PAIR_NETS | set(lines_) | set(state.get("widths") or {})
                routing["fine_tracks_widened"] = fatten(board, {str(n): std_["track"] for n in board.GetNetsByName().keys() if str(n) and str(n) not in own_}, std_["gap"])
            routing["dangling_removed"] = drop_tiny(board)
            routing["joins_on_diagonals"] = joins_on_diagonals(board)
        except Exception as e:
            routing["crowd_error"] = str(e)[:160]
        try:
            routing.update(route_checks(board))
            if routing.get("vias_on_pads"):
                state["problems"].append("vias on pads: " + ", ".join(routing["vias_on_pads"]))
        except Exception as e:
            routing["check_error"] = str(e)[:120]
    BOARD_WH[0], BOARD_WH[1] = width, height
    keep = [tuple(k) for k in state.get("keep", [])]
    layout = (spec.get("board") or {}).get("layout") or {}
    pour = layout.get("pour") or {}
    if routing.get("imported") and pour.get("net") and layers >= 2:
        net = board.FindNet(pour["net"])
        top = "F.Cu" if pour.get("layer", "B.Cu") == "B.Cu" else "B.Cu"
        def _has_pour(L):
            for z in _zones(board):
                try:
                    if not z.GetIsRuleArea() and z.IsOnLayer(L):
                        return True
                except Exception:
                    continue
            return False
        if net is not None and not _has_pour({"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu}[top]):
            try:
                pour_zone(board, net, top, width, height)
                state["notes"].append(f"{pour['net']} pour on {top} too, stitched to the other side")
            except Exception as e:
                state["problems"].append(f"second ground pour not added: {e}")
        def islands(mode):
            for z in _zones(board):
                try:
                    if not z.GetIsRuleArea():
                        z.SetIslandRemovalMode(mode)
                except Exception:
                    pass
        step(f"{pour['net']} pours and stitching vias")
        islands(getattr(pcbnew, "ISLAND_REMOVAL_MODE_NEVER", 1))      # fill everything, stitch the islands,
        fill_zones(board)
        try:
            if state.get("kinds"):
                rfn = set(state["kinds"]["rf"])
                routing["rf_fence_vias"] = rf_fence(board, rfn, pour["net"], keep=keep)
                routing["solid_ground_pads"] = solid_pads(board, rfn, set(state.get("power", [])) - {pour["net"]}, pour["net"])
            routing["stitching_vias"] = stitch_vias(board, width, height, pour["net"], 8.0, keep)
            routing["stitching_vias"] += stitch_vias(board, width, height, pour["net"], 8.0, keep, offset=4.0)
        except Exception as e:
            routing["stitch_error"] = str(e)[:160]
        islands(getattr(pcbnew, "ISLAND_REMOVAL_MODE_ALWAYS", 0))     # then drop copper still floating
    if routing.get("imported"):
        try:
            tps, tmiss = test_points(board, test_point_nets(board, set(state.get("power", []))), keep)
            routing["test_points"] = tps
            if tmiss:
                state["notes"].append("WARNING test points missing: " + "; ".join(tmiss))
        except Exception as e:
            routing["test_point_error"] = str(e)[:160]
        try:
            for ref, rail, pin, d in decap_checks(board, {n: 1 for n in state.get("power", [])}):
                if d > 3.0:
                    state["notes"].append(f"{ref} ({rail}) is {d} mm from {pin}: want under 3 mm")
        except Exception as e:
            routing["decap_error"] = str(e)[:160]
        try:
            if layout.get("impedance") is None:   # plan-fix v1.17: else measured on the finished board
                state["notes"] += usb_lengths(board, [tuple(p) for p in state.get("usb_pairs", [])])
        except Exception as e:
            routing["usb_error"] = str(e)[:160]
        long_bottom = [t for t in board.GetTracks() if t.GetClass() in ("PCB_TRACK", "TRACK")
                       and t.GetLayer() == pcbnew.B_Cu and pcbnew.ToMM(t.GetLength()) > 10.0]
        routing["bottom_mm"] = round(sum(pcbnew.ToMM(t.GetLength()) for t in board.GetTracks()
                                         if t.GetClass() in ("PCB_TRACK", "TRACK") and t.GetLayer() == pcbnew.B_Cu))
        if long_bottom:
            state["notes"].append(f"{len(long_bottom)} bottom-layer tracks over 10 mm cut the ground plane: "
                                  + ", ".join(sorted({t.GetNetname() for t in long_bottom})))
    try:   # plan-fix v1.15
        routing["silk_lines_widened"], cut_ = fab_rules.silk(pcbnew, board, LIMITS), []
        if LIMITS:
            fab_rules.paste(pcbnew, board, True, cut_)
        routing["paste_openings_reduced"] = sorted(set(cut_))
    except Exception as e:
        state["problems"].append(f"silkscreen and stencil not adjusted to the board house: {str(e)[:160]}")
    try:
        mv, sh, bad = readable_refs(board, width, height, bool(state.get("kinds")))
        if state.get("kinds") and HIDDEN:
            state["notes"].append(f"{len(HIDDEN)} references of small parts have no room on the silkscreen: they are on the Fab layer")
        routing["refs_moved"] = len(mv) + len(sh)
        if TINY:                                          # no text across pads: these references go to the Fab layer too
            for ref in bad:
                f = board.FindFootprintByReference(ref)
                if f is not None:
                    f.Reference().SetLayer(pcbnew.B_Fab if f.GetLayer() == pcbnew.B_Cu else pcbnew.F_Fab)
            bad = []
        if bad:
            state["notes"].append("silkscreen still crowded at: " + ", ".join(bad))
    except Exception as e:
        routing["refs_error"] = str(e)[:160]
    routing["vias_tented"] = tent_vias(board)
    try:   # v4.7: drill/place origin at the board's lower-left corner, so kicad-cli and CI position files match ours
        board.GetDesignSettings().SetAuxOrigin(pcbnew.VECTOR2I(pcbnew.FromMM(ORIGIN[0]), pcbnew.FromMM(ORIGIN[1] + height)))
    except Exception:
        try:
            board.GetDesignSettings().SetAuxOrigin(pcbnew.wxPointMM(ORIGIN[0], ORIGIN[1] + height))
        except Exception:
            pass
    err = fill_zones(board)
    if err:
        state["problems"].append(err)
    if routing.get("imported") and state.get("kinds"):
        try:
            sw = switch_nets(spec)
            amps = {(u, str(num)) for _, ends in shunts(spec) for u, num in ends.values()}
            routing["power_pours_mm2"] = power_pours(board, (set(state["kinds"]["high_current"]) | set(state.get("power", [])))
                                                     - {pour.get("net")} - set(state["kinds"]["rf"]), sw,
                                                     {z.GetNetname() for z in _zones(board) if not z.GetIsRuleArea()}, skip=amps,
                                                     need=(layout.get("copper") or {}).get("pour"))
        except Exception as e:
            routing["pour_error"] = str(e)[:160]
    if (layout.get("impedance") or {}).get("pairs"):   # plan-fix v1.17
        try:
            import pair_route
            pair_route.net_classes(board, layout["impedance"])
        except Exception as e:
            routing["net_classes_error"] = str(e)[:160]
    try:
        pcbnew.SaveBoard(path, board)
    except Exception:
        pcbnew.SaveBoard(path, board, True)
    if routing.get("imported") and state.get("kinds") and layers >= 4:
        try:
            split = {z.GetNetname() for z in _zones(board) if not z.GetIsRuleArea() and z.GetLayer() == pcbnew.In2_Cu} - {pour.get("net")}
            rest = {str(n) for n in board.GetNetsByName().keys()} - split
            if split:
                _ITEMS.clear()
                joined, apart = close_open(board, rest, (), (), FINE[2], margin=12.0, seconds=120.0, cut=split)
                routing["plane_pieces_joined"] = [joined, len(apart)]
                if joined:
                    fill_zones(board)
                    pcbnew.SaveBoard(path, board)
        except Exception as e:
            routing["plane_error"] = str(e)[:160]
    if routing.get("imported") and state.get("kinds"):
        def close(b, nets):
            planes = {z.GetNetname() for z in _zones(b) if not z.GetIsRuleArea() and z.GetLayer() == pcbnew.In2_Cu}
            g0 = pour.get("net") or "GND"
            others = {str(n) for n in b.GetNetsByName().keys()} - set(nets)
            close_open(b, others, set(state["kinds"]["rf"]) | switch_nets(spec), planes | ({g0} if layers >= 4 else set()), FINE[2], margin=12.0, seconds=60.0,
                       fixed={g0} | planes | set(state["kinds"]["rf"]) | set(state["kinds"]["clock"]) | {n for p in state.get("usb_pairs", []) for n in p})
        step("looking for short circuits")
        try:
            routing.update(no_shorts(path, out_dir, close, set(state["kinds"]["rf"]) | set(state["kinds"]["high_current"]) | set(state.get("power", [])) | PAIR_NETS))
            if routing.get("shorts_left"):
                state["problems"].append(f"SHORT CIRCUITS on the board: {routing['shorts_left']}. Do not order it.")
        except Exception as e:
            state["problems"].append(f"the check for shorts did not run: {str(e)[:160]}")
    if routing.get("imported") and layers >= 2 and float(os.environ.get("KICAD_FIX_SECONDS") or 600) > 0:
        try:   # plan-fix v1.11: small parts make room for the connections that are still open
            import pcb_fix
            _ITEMS.clear()
            REMOVED.clear()
            fixed_ = pcb_fix.run(sys.modules[__name__], path, out_dir, spec, state, layers, float(os.environ.get("KICAD_FIX_SECONDS") or 600), step)
            again = fixed_.pop("next", None)
            if again:
                json.dump(again, open(os.path.join(out_dir, "next.json"), "w"))
            routing["made_room"] = fixed_
            for w in fixed_.get("would_help") or []:
                state["notes"].append(f"WARNING {w['net']} would connect if the brief's placement table had " + ", ".join(
                    f"{r} at {x:g}, {y:g}, rotation {a:g}" for r, (x, y, a) in w["parts"].items()))
        except Exception as e:
            routing["made_room_error"] = str(e)[:200]
    if LIMITS and not EXEMPT and routing.get("imported") and os.environ.get("KICAD_AGENT_EXTRA_RULES", "1") != "0" and layout.get("extra_rules", True):   # plan-fix v1.18
        try:
            step("vias for the current, ground beside fast signals, solder paste")
            routing["extra"] = extra_rules.improve(sys.modules[__name__], path, out_dir, spec, state, step)
            if routing["extra"].get("hot_vias"):
                state["notes"].append("WARNING too much current through single vias: " + "; ".join(routing["extra"]["hot_vias"][:4]))
            if routing["extra"].get("no_return_via"):
                state["notes"].append("no room for a ground via beside the layer change of: " + ", ".join(routing["extra"]["no_return_via"][:6]))
        except Exception as e:
            routing["extra"] = {"error": str(e)[:200]}
    if ((spec.get("board") or {}).get("layout") or {}).get("teardrops", True) and (routing.get("tracks") or routing.get("given_tracks")):
        try:   # plan-fix v1.10: last, when no track moves any more
            import teardrops
            routing["teardrops"] = teardrops.guarded(path, os.path.join(out_dir, "teardrop_check"), say=step)
            step(routing["teardrops"]["text"])
        except Exception as e:
            routing["teardrop_error"] = str(e)[:160]
            state["notes"].append(f"WARNING no teardrops: {str(e)[:160]}")
    check = pcbnew.LoadBoard(path)                 # proves the file opens
    zs = layout.get("impedance") or {}
    if zs.get("pairs") or zs.get("singles"):   # plan-fix v1.17
        try:
            import pair_route
            step("differential pairs and impedance lines")
            routing["impedance"] = pair_route.measure(sys.modules[__name__], check, zs, routing.get("pairs_drawn") or [], pour.get("net") or "GND")
            state["notes"] += routing["impedance"]["lines"]
            try:
                routing["net_classes"] = pair_route.net_classes(check, zs)
                pcbnew.SaveBoard(path, check)
                check = pcbnew.LoadBoard(path)
            except Exception as e:
                routing["net_classes_error"] = str(e)[:160]
        except Exception as e:
            routing["impedance_error"] = str(e)[:200]
            state["notes"].append(f"WARNING pairs and impedance lines not measured: {str(e)[:120]}")
    try:
        routing["pnp_files"], routing["pnp_counts"] = pnp_files(check, name, out_dir, width, height, spec.get("parts"))
        if BOM_NOTE:
            routing["bom_missing"] = BOM_NOTE[-1]
            step(f"no BOM written: {len(BOM_NOTE[-1])} lines have no manufacturer or part number")
    except Exception as e:
        state["problems"].append(f"pick-and-place files not written: {str(e)[:160]}")
    if (layout.get("copper") or {}).get("flow") and routing.get("imported"):
        try:   # plan-fix v1.11: the currents of the power tree through the real copper
            import copper
            step("voltage drop on the supply copper")
            routing["voltage_drop"] = copper.run(check, layout["copper"], say=step)
            state["notes"] += ["WARNING " + w for w in routing["voltage_drop"]["warnings"]]
        except Exception as e:
            routing["voltage_drop_error"] = str(e)[:200]
    for f in ("route.dsn", "route.ses", "place_state.json"):
        try:
            os.remove(os.path.join(out_dir, f))
        except OSError:
            pass
    if LIMITS and os.environ.get("KICAD_AGENT_EXTRA_RULES", "1") != "0" and layout.get("extra_rules", True):   # plan-fix v1.18
        got_, more_ = extra_rules.measure(sys.modules[__name__], check, spec, state, width, height, BALLS, LIMITS)
        routing.setdefault("extra", {}).update(got_)
        state["notes"] += more_
    step("KiCad's rule check")
    checked = drc(path, out_dir)
    lay_fab = ((spec.get("board") or {}).get("layout") or {}).get("fab") or {}   # plan-fix v1.15
    routing["fab"] = {"text": fab_rules.text(LIMITS), "cannot_make": fab_rules.check(pcbnew, check, LIMITS), "limits": LIMITS}
    try:
        with open(os.path.join(out_dir, "drc.json"), encoding="utf-8") as f_:
            routing["fab"]["cannot_make"].update(fab_rules.gaps(json.load(f_), LIMITS))
    except Exception as e:
        state["notes"].append(f"WARNING gaps not compared with the board house's limits: {str(e)[:120]}")
    if lay_fab.get("note"):
        state["notes"].append("WARNING " + lay_fab["note"])
    thin = too_thin(check, FINE[0]) if routing.get("imported") else []
    if thin:
        state.setdefault("problems", []).append(f"tracks thinner than {FINE[0]:g} mm: " + ", ".join(thin))
    score = layout_check(check, spec, state, width, height, out_dir, True, checked.get("unrouted_connections")) if state.get("kinds") else None
    report = {
        "board": f"{width:g} x {height:g} mm, {layers} layers",
        "footprints": len(check.GetFootprints()),
        "nets": state.get("nets", 0),
        "outside_board": state.get("outside_board", []),
        "problems": state.get("problems", []),
        "notes": state.get("notes", []),
        "routing": routing,
        "drc": checked,
    }
    if score:
        report["layout_score"], report["layout_findings"] = score["score"], score["count"]
    report["ready"], report["not_ready"] = verdict(report, score)
    step("ready for your review" if report["ready"] else "NOT READY: " + "; ".join(report["not_ready"]))
    json.dump(report, open(os.path.join(out_dir, "pcb_report.json"), "w"), indent=2)
    print(json.dumps(report))
    return report


def another(spec_path, out_dir):   # plan-fix v1.11
    """Writes the plan of the next round (the parts moved, the blocked nets first) into the spec, when the last board left one."""
    note = os.path.join(out_dir, "next.json")
    if not os.path.exists(note):
        return False
    new = json.load(open(note, encoding="utf-8"))
    spec = json.load(open(spec_path, encoding="utf-8"))
    hints = spec["board"].setdefault("layout", {}).setdefault("hints", {})
    if not new["moved"] and set(new["first"]) <= set(hints.get("first") or []):
        step("another round would do the same again: this is the board")
        return False
    new["place"] = {**{r: p for r, p in (hints.get("place") or {}).items() if r not in new["place"]}, **new["place"]}   # plan-fix v1.21: fiducials of the table too
    hints.update(place=new["place"], free=new["free"], first=sorted(set(hints.get("first") or []) | set(new["first"])))
    json.dump(spec, open(spec_path, "w"))
    step(f"another round: {len(new['moved'])} parts a little further away from the blocked pins, {len(new['first'])} connections drawn first")
    return True


def better(old_dir, new_dir):   # plan-fix v1.11
    """Is the board in new_dir better than the one in old_dir? Shorts count most, then open connections, then other blocking faults, then the score."""
    def key(d):
        try:
            r = json.load(open(os.path.join(d, "pcb_report.json"), encoding="utf-8"))
        except Exception:
            return (9e9,)
        c = r.get("drc") or {}
        v = c.get("violations") or {}
        if "error" in c or not (r.get("routing") or {}).get("imported"):
            return (9e8,)
        return (v.get("shorting_items", 0) + v.get("tracks_crossing", 0), c.get("unrouted_connections", 0), len(r.get("not_ready") or []),
                v.get("clearance", 0) + v.get("hole_clearance", 0) + len((r.get("routing") or {}).get("vias_on_pads") or []), r.get("layout_score") or 0)
    a, b = key(old_dir), key(new_dir)
    step(f"this round: {b[1] if len(b) > 1 else 'no board'} open, best so far: {a[1] if len(a) > 1 else 'no board'} open" + (", kept" if b < a else ", the earlier board stays"))
    return b < a


def verdict(report, score):
    """Can this board be ordered? (yes or no, the reasons against it). An open connection is never a pass (plan-fix v1.7)."""
    d, why = report.get("drc") or {}, []
    if report.get("outside_board"):
        why.append(f"{len(report['outside_board'])} parts did not fit on the board")
    if d.get("error"):
        why.append("KiCad's rule check did not run")
    if d.get("unrouted_connections"):
        why.append(f"{d['unrouted_connections']} connections are not routed")
    miss = (report.get("routing") or {}).get("bom_missing") or []
    if miss:   # plan-fix v1.12
        why.append(f"the BOM is not released, {len(miss)} lines have no manufacturer or part number")
    for k, at_ in ((((report.get("routing") or {}).get("fab") or {}).get("cannot_make")) or {}).items():   # plan-fix v1.15
        why.append(f"the board house can't make {len(at_)} x {k} ({', '.join(at_[:4])}{', ...' if len(at_) > 4 else ''})")
    why += (((report.get("routing") or {}).get("impedance") or {}).get("faults") or [])[:6]   # plan-fix v1.17
    kinds = d.get("violations") or {}
    for k, text in (("shorting_items", "short circuits"), ("tracks_crossing", "crossing tracks"), ("items_not_allowed", "tracks or vias in a keep-out area"),
                    ("copper_edge_clearance", "copper too close to the board edge"), ("track_width", "tracks below the smallest width")):
        if kinds.get(k):
            why.append(f"{kinds[k]} x {text}")
    hard = {"polarity": "", "input_cap": "", "outside": "", "edge_via": ""}
    why += [f["text"] for f in (score or {}).get("findings") or [] if f["rule"] in hard][:8]
    return not why, why


def loosen(fp):
    """The brief allows tracks under parts: a coax socket's no-copper area counts on the part's own side only, and a footprint's own
    wider clearance gives way to the board's. The ground plane on layer 2 lies between the socket and everything below."""
    for z in fp.Zones():
        if z.GetIsRuleArea() and z.IsOnLayer(pcbnew.F_Cu):
            own = pcbnew.LSET()
            own.AddLayer(pcbnew.F_Cu)
            z.SetLayerSet(own)
    if not fp.GetReference().startswith("FID"):
        for it in [fp] + list(fp.Pads()):
            try:
                it.SetLocalClearance(None)
            except TypeError:
                it.SetLocalClearance(0)


def ampere_widths(layout, widths, leave):   # plan-fix v1.11
    """{net: track width for the router} from the currents of the power tree. The clean-up later widens every track to the old standard
    width or the width for the current, whichever is larger, wherever it fits, and the copper areas follow the supply path."""
    if EXEMPT.get("power_track"):
        return {}
    out = {}
    for n, w in ((layout.get("copper") or {}).get("width") or {}).items():
        if n in leave or n not in widths and w <= TRACK:
            continue
        out[n] = min(w, POWER_TRACK)                      # wider ones don't fit between the pins of a chip
        widths[n] = max(w, widths.get(n, 0))
    return out


def exemptions(hints):
    """The placement table and the exemptions of the brief. A board without them is built by the normal rules."""
    global FINE, CLEARANCE, POWER_TRACK, RF_TRACK, EDGE_COPPER
    GIVEN.update({r: (float(p[0]), float(p[1]), float(p[2]), str(p[3])) for r, p in (hints.get("place") or {}).items()})
    EXEMPT.update(hints.get("exempt") or {})
    GIVEN_TRACKS[:] = hints.get("tracks") or []
    via = EXEMPT.get("via") or FINE[1]
    FINE = (float(EXEMPT.get("track") or FINE[0]), (float(via[0]), float(via[1])), float(EXEMPT.get("clearance") or FINE[2]))
    CLEARANCE = float(EXEMPT.get("clearance") or CLEARANCE)
    POWER_TRACK, RF_TRACK = float(EXEMPT.get("power_track") or POWER_TRACK), float(EXEMPT.get("rf_track") or RF_TRACK)
    EDGE_COPPER = float(EXEMPT.get("edge") or EDGE_COPPER)


def rf_width(layout):   # plan-fix v1.11
    """50 ohm on this layer stack, unless the brief names a width of its own."""
    global RF_TRACK
    w = (layout.get("copper") or {}).get("rf")
    if w and not EXEMPT.get("rf_track"):
        RF_TRACK = max(float(w), FINE[0])


def main():
    if os.environ.get("PYTHONHASHSEED") != "0":          # the same input always gives the same board
        os.execve(sys.executable, [sys.executable] + sys.argv, dict(os.environ, PYTHONHASHSEED="0"))
    if sys.argv[1] == "better":             # plan-fix v1.11: better OLD_DIR NEW_DIR; exit code 0 = yes
        sys.exit(0 if better(sys.argv[2], sys.argv[3]) else 3)
    if sys.argv[1] == "another":            # another SPEC OUT_DIR
        sys.exit(0 if another(sys.argv[2], sys.argv[3]) else 3)
    spec_path, width, height, layers, out_dir = sys.argv[1:6]
    stage = sys.argv[6] if len(sys.argv) > 6 else "all"
    width, height, layers = float(width), float(height), int(layers)
    if layers >= 6:                         # a 6-layer board is chosen for a full board: finer tracks and smaller vias, still standard at the board house
        global FINE
        FINE = (0.127, (0.45, 0.3), 0.124)
        if max(width, height) <= TINY_MM:   # a tiny board: parts nearly touch, small fiducials in the corners
            global MARGIN, TINY
            MARGIN, TINY = 0.8, True
            FINE = (0.1, (0.4, 0.2), 0.1)       # still inside the usual 6-layer limits, but small holes can cost extra
            import pcb_placer
            pcb_placer.tiny()
    spec = json.load(open(spec_path, encoding="utf-8"))
    hints = ((spec.get("board") or {}).get("layout") or {}).get("hints") or {}
    exemptions(hints if TINY else {k: v for k, v in hints.items() if k != "exempt"})     # a bigger board keeps the standard rules
    global LIMITS, CLEARANCE, EDGE_COPPER   # plan-fix v1.15: nothing below what the board house can make, also not by an exemption
    LIMITS = fab_rules.limits(((spec.get("board") or {}).get("layout") or {}).get("fab"), layers)
    if LIMITS and (LIMITS["extended"] or LIMITS["drills"]) and not EXEMPT:
        FINE = fab_rules.extended_values(LIMITS)
    elif LIMITS and LIMITS["finer"] and not EXEMPT:
        FINE = (LIMITS["track"], (0.46, 0.254), LIMITS["gap"])
    wanted, FINE = FINE, fab_rules.fine(LIMITS, FINE)
    if LIMITS:
        if LIMITS["finer"] and not EXEMPT:
            CLEARANCE = 0.15                 # finer rules: tracks may pass closer to the pins
        CLEARANCE, EDGE_COPPER = max(CLEARANCE, FINE[2]), max(EDGE_COPPER, LIMITS["edge"])
        if stage in ("place", "all"):
            step(fab_rules.text(LIMITS))
            if FINE != wanted:
                step(f"raised for it: track {wanted[0]:g} to {FINE[0]:g}, via {wanted[1][0]:g}/{wanted[1][1]:g} to {FINE[1][0]:g}/{FINE[1][1]:g}, gap {wanted[2]:g} to {FINE[2]:g} mm")
    rf_width((spec.get("board") or {}).get("layout") or {})
    if round_board.start((spec.get("board") or {}).get("layout") or {}, EDGE_COPPER):   # plan-fix v1.21
        EDGE_COPPER = round_board.SHAPE["edge"]
    PAIR_NETS.update(n for c in (((spec.get("board") or {}).get("layout") or {}).get("impedance") or {}).get("pairs") or [] for n in (c["p"], c["n"]))   # plan-fix v1.17
    if hints.get("exempt") and not TINY:
        print(f"the exemptions in the brief are for 6-layer boards up to {TINY_MM:g} x {TINY_MM:g} mm: not used here", file=sys.stderr, flush=True)
    os.makedirs(out_dir, exist_ok=True)
    EXTRA.update(((spec.get("board") or {}).get("layout") or {}).get("extra") or {})   # plan-fix v1.18
    if stage == "check":
        place(spec, width, height, layers, out_dir, True, only_check=True)
        return
    if stage == "fix":                      # plan-fix v1.11: work on the finished board in out_dir once more
        import pcb_fix
        if any(bga.from_name(p.get("footprint")) for p in spec.get("parts") or []):   # plan-fix v1.18
            b_ = pcbnew.LoadBoard(os.path.join(out_dir, spec["name"] + ".kicad_pcb"))
            BALLS.update(bga.find(sys.modules[__name__], b_))
            FANS[:] = [bga.area(sys.modules[__name__], b_, r) for r in sorted(BALLS)]
        print(json.dumps(pcb_fix.stage(sys.modules[__name__], spec, width, height, layers, out_dir)))
        return
    if stage in ("place", "all"):
        step(f"placing {len(spec.get('parts') or [])} parts")
        place(spec, width, height, layers, out_dir, route=(stage == "place"))
    if stage in ("finish", "all"):
        finish(spec, width, height, layers, out_dir)


if __name__ == "__main__":
    main()
