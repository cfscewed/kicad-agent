"""Teardrops on every via and plated through-hole pad (plan-fix v1.10). Runs in the KiCad container on the Pi.

A teardrop is the copper that widens a track where it enters a via or a pad. When a hole is drilled a little off centre, the
track still has copper around it, and the joint does not crack so easily.

KiCad's own generator can only be reached from its window, so this file draws the same thing: teardrop zones, with the same
sizes, that KiCad shows, fills and plots as its own. The setting is also switched on at every via and pad, so KiCad draws a
teardrop again by itself when a track there is moved by hand.

  add(board)          draws them on a loaded board
  guarded(path, dir)  draws them on a saved board and keeps only what KiCad's rule check accepts
  python3 teardrops.py board.kicad_pcb       the same, from the command line; prints the counts as JSON"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile

import pcbnew

LENGTH, MAX_LENGTH = 0.5, 1.0          # half the pad's size beyond its edge, at most 1 mm    (KiCad's defaults)
WIDTH, MAX_WIDTH = 1.0, 2.0            # as wide as the pad, at most 2 mm
MAX_TRACK = 0.9                        # a track this wide compared with the pad needs none
SCALES = (1.0, 0.75, 0.5, 0.35)        # where there is no room for the full size
SHORTEST = 0.05                        # mm, a shorter one is not worth its copper
PRIORITY = 30000                       # above every pour


def mm(v):
    return pcbnew.FromMM(v)


def _zones(board):
    return [board.GetArea(i) for i in range(board.GetAreaCount())]


def remove(board, ids=None):
    """Takes out all teardrops, or only those with these ids."""
    gone = [z for z in _zones(board) if z.IsTeardropArea() and (ids is None or z.m_Uuid.AsString() in ids)]
    for z in gone:
        board.Delete(z)
    return len(gone)


def _hull(pts):
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts
    def half(seq):
        out = []
        for p in seq:
            while len(out) > 1 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]
    return half(pts) + half(pts[::-1])


def _inside(poly, x, y):
    """poly: convex, counter-clockwise as _hull gives it."""
    return all((b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0]) >= 0 for a, b in zip(poly, poly[1:] + poly[:1]))


def _cut(poly, a, b, c):
    """The part of a convex polygon where a*x + b*y <= c."""
    out = []
    for p, q in zip(poly, poly[1:] + poly[:1]):
        dp, dq = a * p[0] + b * p[1] - c, a * q[0] + b * q[1] - c
        if dp <= 0:
            out.append(p)
        if dp * dq < 0:
            k = dp / (dp - dq)
            out.append((p[0] + k * (q[0] - p[0]), p[1] + k * (q[1] - p[1])))
    return out


def _outline(item, layer):
    poly = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(poly, layer, 0, mm(0.002), pcbnew.ERROR_INSIDE)
    if not poly.OutlineCount():
        return []
    ol = max((poly.Outline(i) for i in range(poly.OutlineCount())), key=lambda o: o.PointCount())
    return _hull([(ol.CPoint(i).x, ol.CPoint(i).y) for i in range(ol.PointCount())])


def _drop(poly, size, start, end, half, further, scale):
    """The outline of one teardrop, or None. start is in the pad, end is outside; further = the end of the next piece of track."""
    seg = math.hypot(end[0] - start[0], end[1] - start[1])
    ux, uy = (end[0] - start[0]) / seg, (end[1] - start[1]) / seg
    lo, hi = 0.0, seg                                         # where the middle of the track leaves the pad
    for _ in range(24):
        m = (lo + hi) / 2
        if _inside(poly, start[0] + ux * m, start[1] + uy * m):
            lo = m
        else:
            hi = m
    want = min(size * LENGTH, mm(MAX_LENGTH)) * scale
    vx, vy = ux, uy
    if seg - hi >= want:
        tip, got = (start[0] + ux * (hi + want), start[1] + uy * (hi + want)), want
    else:
        tip, got = end, seg - hi
        if further:
            n = math.hypot(further[0] - end[0], further[1] - end[1])
            if n > 0:
                wx, wy = (further[0] - end[0]) / n, (further[1] - end[1]) / n
                if ux * wx + uy * wy > 0.7:                   # straight on, or a 45 degree bend
                    s = min(n, want - got)
                    tip, got, vx, vy = (end[0] + wx * s, end[1] + wy * s), got + s, wx, wy
    if got < mm(SHORTEST):
        return None
    band = half + (min(size * WIDTH, mm(MAX_WIDTH)) / 2 - half) * scale
    nx, ny = -uy, ux                                          # the pad's front half, no wider than the band
    c = nx * start[0] + ny * start[1]
    cx, cy = sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly)
    front = _cut(poly, nx, ny, c + band)
    front = _cut(front, -nx, -ny, band - c) if front else front
    # the half towards the track, and never less than what the track itself covers
    front = _cut(front, -ux, -uy, -min(ux * cx + uy * cy, ux * start[0] + uy * start[1])) if front else front
    if len(front) < 2:
        return None
    pts = [(int(round(x)), int(round(y))) for x, y in front]
    pts += [(int(round(tip[0] + k * -vy * half)), int(round(tip[1] + k * vx * half))) for k in (1, -1)]
    return _hull(pts)


class _Obstacles:
    """The copper, holes, board edge and no-copper areas a teardrop must keep clear of."""
    CELL = 2000000

    def __init__(self, board):
        self.grid, self.done, self.n = {}, {}, 0
        ds = board.GetDesignSettings()
        self.hole, edge = ds.m_HoleClearance, ds.m_CopperEdgeClearance
        self.layers = list(board.GetEnabledLayers().CuStack())
        big = mm(0.5)
        for fp in board.GetFootprints():
            for p in fp.Pads():
                self._put(p, p.GetBoundingBox(), "pad", big)
            for z in fp.Zones():
                self._zone(z)
            for g in fp.GraphicalItems():
                self._drawing(g, edge, big)
        for t in board.GetTracks():
            self._put(t, t.GetBoundingBox(), "track", big)
        for g in board.GetDrawings():
            self._drawing(g, edge, big)
        for z in _zones(board):
            self._zone(z)

    def _drawing(self, g, edge, big):
        if g.GetLayer() == pcbnew.Edge_Cuts:
            self.edge = edge
            self._put(g, g.GetBoundingBox(), "edge", max(edge, big))
        elif g.IsOnCopperLayer():
            self._put(g, g.GetBoundingBox(), "drawing", big)

    def _zone(self, z):
        if z.GetIsRuleArea() and z.GetDoNotAllowCopperPour():
            self._put(z, z.GetBoundingBox(), "area", 0)

    def _put(self, item, bb, kind, grow):
        self.n += 1
        entry = (self.n, item, kind)
        for i in range((bb.GetLeft() - grow) // self.CELL, (bb.GetRight() + grow) // self.CELL + 1):
            for j in range((bb.GetTop() - grow) // self.CELL, (bb.GetBottom() + grow) // self.CELL + 1):
                self.grid.setdefault((i, j), []).append(entry)

    def _shape(self, n, item, kind, layer, gap):
        key = (n, layer, gap)
        if key not in self.done:
            poly = pcbnew.SHAPE_POLY_SET()
            if kind == "area":
                if item.IsOnLayer(layer):
                    poly.Append(item.Outline())
            elif kind == "edge":
                item.TransformShapeToPolygon(poly, pcbnew.Edge_Cuts, self.edge, mm(0.005), pcbnew.ERROR_OUTSIDE)
            else:
                if item.IsOnLayer(layer):
                    item.TransformShapeToPolygon(poly, layer, gap, mm(0.005), pcbnew.ERROR_OUTSIDE)
                if item.HasHole():
                    if kind == "pad":
                        item.TransformHoleToPolygon(poly, self.hole, mm(0.005), pcbnew.ERROR_OUTSIDE)
                    else:
                        c, r, m = item.GetPosition(), item.GetDrillValue() / 2 + self.hole, 24
                        poly.NewOutline()
                        for k in range(m):
                            a = 2 * math.pi * k / m
                            poly.Append(int(c.x + r * 1.01 * math.cos(a)), int(c.y + r * 1.01 * math.sin(a)))
            bb = poly.BBox() if poly.OutlineCount() else None
            self.done[key] = (poly, bb and (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom()))
        return self.done[key]

    def hit(self, pts, net, layer, gap):
        x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
        x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
        mine, seen = None, set()
        for i in range(x0 // self.CELL, x1 // self.CELL + 1):
            for j in range(y0 // self.CELL, y1 // self.CELL + 1):
                for n, item, kind in self.grid.get((i, j), ()):
                    if n in seen:
                        continue
                    seen.add(n)
                    g = gap
                    if kind in ("pad", "track"):
                        if item.GetNetCode() == net:
                            continue
                        g = max(gap, item.GetOwnClearance(layer))
                    poly, bb = self._shape(n, item, kind, layer, g)
                    if not bb or bb[0] > x1 or bb[2] < x0 or bb[1] > y1 or bb[3] < y0:
                        continue
                    if mine is None:
                        mine = pcbnew.SHAPE_POLY_SET()
                        mine.NewOutline()
                        for p in pts:
                            mine.Append(p[0], p[1])
                    both = pcbnew.SHAPE_POLY_SET(mine)
                    both.BooleanIntersection(poly)
                    if both.OutlineCount():
                        return True
        return False


def _switch_on(item):
    item.SetTeardropsEnabled(True)
    item.SetTeardropBestLengthRatio(LENGTH)
    item.SetTeardropMaxLength(mm(MAX_LENGTH))
    item.SetTeardropBestWidthRatio(WIDTH)
    item.SetTeardropMaxWidth(mm(MAX_WIDTH))
    item.SetTeardropMaxTrackWidth(MAX_TRACK)
    item.SetTeardropCurved(False)
    item.SetTeardropAllowSpanTwoTracks(True)
    item.SetTeardropPreferZoneConnections(False)


# KiCad 9's Python can't set a zone's teardrop mark, but a zone read from a file has it and a copy keeps it.
PATTERN = """(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0") (general (thickness 1.6)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user)) (net 0 "")
 (zone (net 0) (net_name "") (layer "F.Cu") (uuid "7ea2d209-0000-4000-8000-000000000001") (name "$teardrop_padvia$") (hatch none 0.1)
  (priority 30000) (attr (teardrop (type padvia))) (connect_pads yes (clearance 0)) (min_thickness 0.0254)
  (filled_areas_thickness no) (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5) (island_removal_mode 1) (island_area_min 10))
  (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1)))))
"""
_PATTERN = []


def _pattern():
    if not _PATTERN:
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "teardrop.kicad_pcb")
            with open(f, "w", encoding="utf-8") as out:
                out.write(PATTERN)
            _PATTERN.append(pcbnew.LoadBoard(f))
        if not _PATTERN[0].GetArea(0).IsTeardropArea():
            raise RuntimeError("this KiCad does not know teardrop zones")
    return _PATTERN[0].GetArea(0)


def _zone(board, n, net, layer, pts):
    z = _pattern().Duplicate().Cast()                         # with an id of its own
    z.SetLayer(layer)
    z.SetZoneName("$teardrop_padvia$")                        # KiCad's own name for them
    z.SetLocalClearance(0)
    z.SetMinThickness(mm(0.0254))
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
    z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_NEVER)
    z.SetAssignedPriority(PRIORITY + n)
    z.SetBorderDisplayStyle(pcbnew.ZONE_BORDER_DISPLAY_STYLE_INVISIBLE_BORDER, mm(0.1), True)
    ol = z.Outline()
    ol.RemoveAllContours()
    ol.NewOutline()
    for p in pts:
        ol.Append(p[0], p[1])
    board.Add(z)
    z.SetNetCode(net)
    return z


def add(board, skip=()):
    """Draws the teardrops; the zones still have to be filled. skip = places from place(...) that must stay as they are.
    Returns ({"vias", "pads", "smaller", "no_room", "wide_tracks"}, {id: place})."""
    remove(board)
    room = _Obstacles(board)
    ends, tracks = {}, {}
    for t in board.GetTracks():
        if t.GetClass() == "PCB_TRACK" and t.GetNetCode() > 0 and t.GetLength() > 0:
            a, b = (t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)
            row = (t.m_Uuid.AsString(), a, b, t.GetWidth(), t.GetLayer())
            for p, q in ((a, b), (b, a)):
                ends.setdefault((t.GetNetCode(), t.GetLayer(), p), []).append((row[0], q, t.GetWidth()))
            x0, x1 = sorted((a[0] // room.CELL, b[0] // room.CELL))
            y0, y1 = sorted((a[1] // room.CELL, b[1] // room.CELL))
            for i in range(x0, x1 + 1):
                for j in range(y0, y1 + 1):
                    tracks.setdefault((t.GetNetCode(), i, j), {})[row[0]] = row
    places = [("vias", v, v.GetPosition()) for v in board.GetTracks() if v.GetClass() == "PCB_VIA"]
    places += [("pads", p, p.GetPosition()) for fp in board.GetFootprints() for p in fp.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH]
    count, drawn, n = {"vias": 0, "pads": 0, "smaller": 0, "no_room": 0, "wide_tracks": 0}, {}, 0
    for kind, item, _ in places:
        _switch_on(item)
        net, bb, near = item.GetNetCode(), item.GetBoundingBox(), {}
        if net <= 0:
            continue
        for i in range(bb.GetLeft() // room.CELL, bb.GetRight() // room.CELL + 1):
            for j in range(bb.GetTop() // room.CELL, bb.GetBottom() // room.CELL + 1):
                near.update(tracks.get((net, i, j), {}))
        got, outlines, me = False, {}, item.m_Uuid.AsString()
        for tid, a, b, width, layer in sorted(near.values(), key=lambda r: (r[4], r[1:4])):
            if not item.IsOnLayer(layer) or not item.FlashLayer(layer):
                continue
            if layer not in outlines:
                outlines[layer] = _outline(item, layer)
            poly = outlines[layer]
            if len(poly) < 3:
                continue
            size = min(max(p[0] for p in poly) - min(p[0] for p in poly), max(p[1] for p in poly) - min(p[1] for p in poly))
            for k, (s, e) in enumerate(((a, b), (b, a))):
                if not _inside(poly, *s) or _inside(poly, *e):
                    continue
                if width > size * MAX_TRACK:
                    count["wide_tracks"] += 1
                    continue
                place = f"{me}/{tid}/{k}"
                if place in skip:
                    count["no_room"] += 1
                    continue
                on = [x for x in ends[(net, layer, e)] if x[0] != tid]
                further = on[0][1] if len(on) == 1 and abs(on[0][2] - width) <= 1000 else None
                gap = item.GetOwnClearance(layer)
                for scale in SCALES:
                    pts = _drop(poly, size, s, e, width / 2, further, scale)
                    if not pts or len(pts) < 3:
                        pts = None
                        break
                    if not room.hit(pts, net, layer, gap):
                        break
                else:
                    pts = None
                if not pts:
                    count["no_room"] += 1
                    continue
                n += 1
                drawn[_zone(board, n, net, layer, pts).m_Uuid.AsString()] = place
                count["smaller"] += scale < 1
                got = True
        count[kind] += got
    count["teardrops"] = n
    return count, drawn


def _fill(board):
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())


def _check(path):
    """KiCad's rule check: {fault: places}, the open connections."""
    out = path + ".drc.json"
    if os.path.exists(out):
        os.remove(out)
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--output", out, path], capture_output=True, text=True, timeout=600)
    data = json.load(open(out, encoding="utf-8"))
    def spots(v):
        return [(i.get("uuid"), (i.get("pos") or {}).get("x", 0), (i.get("pos") or {}).get("y", 0)) for i in v.get("items", [])]
    faults = {}
    for v in data.get("violations", []):
        faults.setdefault((v["type"], tuple(sorted(str(s[0]) for s in spots(v)))), []).extend(spots(v))
    return faults, [spots(v) for v in data.get("unconnected_items", [])]


def guarded(path, work, rounds=4, say=lambda text: None):
    """guard() with the counts in words under "text"."""
    count = guard(path, work, rounds, say)
    return {**count, "text": words(count)}


def guard(path, work, rounds, say):
    """Puts teardrops on the saved board. Every teardrop that causes a new fault or opens a connection in KiCad's rule check is taken
    out again; when faults remain after that, the board stays exactly as it was. Returns the counts for the report."""
    os.makedirs(work, exist_ok=True)
    trial, base = (os.path.join(work, d, os.path.basename(path)) for d in ("trial", "base"))
    try:
        pro = os.path.splitext(path)[0] + ".kicad_pro"
        def rules(f):                                         # both boards are checked with the board's own rules
            if os.path.exists(pro):
                shutil.copy(pro, os.path.splitext(f)[0] + ".kicad_pro")
        for f in (trial, base):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            rules(f)
        _pattern()                                            # before the board: KiCad keeps the rules of the board loaded last
        board = pcbnew.LoadBoard(path)
        remove(board)
        _fill(board)
        pcbnew.SaveBoard(base, board)
        rules(base)
        old, was_open = _check(base)
        skip = set()
        for _ in range(rounds):
            board = pcbnew.LoadBoard(path)
            count, drawn = add(board, skip)
            if not drawn:
                return {**count, "note": "no track enters a via or through-hole pad"}
            say(f"{count['teardrops']} teardrops drawn, checking them")
            _fill(board)
            pcbnew.SaveBoard(trial, board)
            rules(trial)
            new, now_open = _check(trial)
            bad = [s for k, v in new.items() if k not in old for s in v]
            if len(now_open) > len(was_open):
                before = {s[0] for v in was_open for s in v}
                bad += [s for v in now_open for s in v if s[0] not in before] or [s for v in now_open for s in v]
            if not bad:
                shutil.copy(trial, path)
                return count
            direct = {drawn[s[0]] for s in bad if s[0] in drawn}
            if direct - skip:
                skip |= direct
                continue
            where, close = {z.m_Uuid.AsString(): z.GetBoundingBox() for z in _zones(board) if z.IsTeardropArea()}, set()
            for _u, x, y in bad:
                for u, bb in where.items():
                    dx = max(bb.GetLeft() - mm(x), 0, mm(x) - bb.GetRight())
                    dy = max(bb.GetTop() - mm(y), 0, mm(y) - bb.GetBottom())
                    if math.hypot(dx, dy) < mm(1.5):
                        close.add(drawn[u])
            if not close - skip:
                break
            skip |= close
        kinds = sorted({k[0] for k in new if k not in old} | ({"open connections"} if len(now_open) > len(was_open) else set()))
        return {"teardrops": 0, "note": "left out: KiCad's rule check found new faults with them (" + ", ".join(kinds) + ")"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def words(c):
    """The counts in one sentence."""
    if not c.get("teardrops"):
        return "no teardrops: " + c.get("note", "none needed")
    text = f"{c['teardrops']} teardrops on {c['vias']} vias and {c['pads']} through-hole pads"
    if c.get("smaller"):
        text += f", {c['smaller']} of them smaller to keep the spacing"
    if c.get("wide_tracks"):
        text += f"; {c['wide_tracks']} tracks are about as wide as their via or pad and need none"
    if c.get("no_room"):
        text += f"; {c['no_room']} track ends had no room for one"
    return text


if __name__ == "__main__":
    file = os.path.abspath(sys.argv[1])
    result = guarded(file, os.path.join(os.path.dirname(file), "teardrop_check"), say=lambda t: print("step: " + t, file=sys.stderr, flush=True))
    print("step: " + result["text"], file=sys.stderr, flush=True)
    print(json.dumps(result))
