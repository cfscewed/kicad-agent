"""Ball grid arrays (plan-fix v1.18): which rules a pitch needs, and the fan-out that is drawn before the router starts.

A ball in the middle of the grid can't be reached on the top layer. It gets a short track at 45 degrees to a via in the middle of four balls, and
the router goes on from there on another layer. Signals in the two outer rings stay on the top layer. Ground and supply balls get a via in every ring.
Balls closer than 0.65 mm need vias drilled by laser or vias in the pads; the agent does not draw those and says so.

Plain Python on the machine of the agent; beside pcb_build.py the KiCad functions get that module handed over as pb."""
import math
import re

NAME = re.compile(r"(?i)(BGA|WLCSP|WLP|CSP)")
DRILLS = (0.3, 0.254, 0.2, 0.15)                                                # mm, the easiest to make first
LAND = ((1.0, 0.45), (0.8, 0.4), (0.65, 0.3), (0.5, 0.25), (0.4, 0.2))          # mm: usual pad for a pitch (IPC-7351), when the name says none
HOLES = 0.5                 # mm between the walls of two plated holes (MacroFab)
HOLE_COPPER = 0.2           # mm between a hole and other copper (usual limit)
LEAST = 0.65                # mm, smallest pitch without laser vias
MASK = 0.05                 # mm the solder mask opening is larger than the pad, all round
MASK_WEB = 0.1              # mm of solder mask that has to stay between two pads


def from_name(footprint):
    """(pitch, pad) in mm from a footprint name such as BGA-169_11.0x11.0mm_Layout13x13_P0.8mm_Ball0.5mm_Pad0.4mm, or None."""
    name = str(footprint or "").partition(":")[2] or str(footprint or "")
    p = re.search(r"_P(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))?mm", name)
    if not NAME.search(name) or not p:
        return None
    pitch = min(float(v) for v in p.groups() if v)
    pad = re.search(r"Pad(\d+(?:\.\d+)?)mm", name)
    return pitch, float(pad[1]) if pad else next((l for q, l in LAND if pitch >= q - 1e-6), pitch / 2)


def pick_via(pitch, pad, lim):
    """The easiest via that fits in the middle of four balls within these limits, or None. One that leaves room for a track between two vias wins."""
    fit = []
    way = pitch / math.sqrt(2) - pad / 2                                         # from the middle of the via to the edge of a ball's pad
    for hole in DRILLS:
        for ring in sorted({max(r, HOLE_COPPER - lim["gap"]) for r in (0.1, lim["ring"]) if r >= lim["ring"]}, reverse=True):   # the router knows no holes: ring and gap keep the copper away from it
            size = math.ceil(round((hole + 2 * ring) * 100, 4)) / 100
            if hole >= lim["drill"] - 1e-6 and way - size / 2 >= lim["gap"] - 1e-4 and way - hole / 2 >= HOLE_COPPER - 1e-4 \
                    and pitch - hole >= min(HOLES, pitch - 0.15) - 1e-3:
                fit.append((size, hole))
    return next((v for v in fit if pitch - v[0] >= 3 * max(lim["gap"], lim["track"]) + 0.02), fit[0] if fit else None)


def between(pitch, pad, track, gap):
    """Tracks that fit between two pads."""
    return max(0, math.floor((pitch - pad - gap + 1e-6) / (track + gap)))


def rings(footprint):
    """Rings of balls round the middle, from Layout13x13 in the name; 9 when it says nothing."""
    m = re.search(r"Layout(\d+)x(\d+)", str(footprint or ""))
    return (min(int(m[1]), int(m[2])) + 1) // 2 if m else 9


def rules_for(spec, fab, limits):
    """The fab settings a board with BGAs needs from the start, and what to tell the user. limits(fab) = fab_rules.limits for this board.
    From four rings on, signals of the inner balls also have to pass between two vias on the inner layers."""
    out, notes = dict(fab), []
    for part in spec.get("parts") or []:
        got = from_name(part.get("footprint"))
        if not got:
            continue
        pitch, pad = got
        if pitch < LEAST - 1e-6:
            notes.append(f"{part['ref']}: balls {pitch:g} mm apart need laser vias or vias in the pads, which the agent does not draw. Only its outer balls can be connected")
            continue
        steps = [{"finer": True}] + ([] if fab.get("never") else ([{"finer": True, "extended": True}] if fab["oz"] == 1 else []) + [{"finer": True, "drills": True, **({"extended": True} if fab["oz"] == 1 else {})}])
        fits = []
        for add in steps:
            lim = limits({**out, **add})
            track, gap = max(lim["track"], 0.1), max(lim["gap"], 0.1)
            via = pick_via(pitch, pad, {**lim, "gap": gap})
            if via and between(pitch, pad, track, gap):
                fits.append((not between(pitch, via[0], track, gap), len(fits), add))
        if not fits:
            notes.append(f"{part['ref']}: a BGA with {pitch:g} mm pitch does not fit the rules for {fab['oz']} oz copper" + (" without the extended options" if fab.get("never") else ""))
            continue
        tight, _, add = min(fits, key=lambda f: f[:2]) if rings(part.get("footprint")) >= 4 else fits[0]
        new = [k for k in add if not out.get(k)]
        out.update(add)
        if "extended" in new or "drills" in new:
            notes.append(f"{part['ref']}: balls {pitch:g} mm apart need the extended rules, they are used from the start")
        if tight and rings(part.get("footprint")) >= 4:
            notes.append(f"{part['ref']}: with these rules no track passes between two vias under the part, so not every inner ball may find a way out")
    return out, notes


# ------------------------------------------------------------ on the board
def grid(pb, fp):
    """{(column, row): pad} and the pitch of a ball grid, or None when this part is none."""
    pads = [p for p in fp.Pads() if re.fullmatch(r"[A-Z]{1,2}\d{1,2}", str(p.GetNumber()))]
    if len(pads) < 9 or len(pads) < 0.9 * len([p for p in fp.Pads() if p.GetNumber()]) or any(p.GetAttribute() != pb.pcbnew.PAD_ATTRIB_SMD for p in pads):
        return None
    a = -fp.GetOrientation().AsRadians()
    o, mm = fp.GetPosition(), pb.pcbnew.ToMM
    at = {}
    for p in pads:
        x, y = mm(p.GetPosition().x - o.x), mm(p.GetPosition().y - o.y)
        at[str(p.GetNumber())] = (x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a), p)
    def steps(i):
        v = sorted(q[i] for q in at.values())
        d = [b - c for c, b in zip(v, v[1:]) if b - c > 0.05]
        return (min(v), (max(v) - min(v)) / round((max(v) - min(v)) / min(d))) if len(d) >= 2 else None
    sx, sy = steps(0), steps(1)
    if not sx or not sy or max(sx[1], sy[1]) > 1.6:
        return None
    cells = {}
    for x, y, p in at.values():
        i, j = (x - sx[0]) / sx[1], (y - sy[0]) / sy[1]
        if abs(i - round(i)) > 0.1 or abs(j - round(j)) > 0.1:
            return None
        cells[(round(i), round(j))] = p
    return (cells, sx[1], sy[1]) if len({c[0] for c in cells}) >= 3 and len({c[1] for c in cells}) >= 3 else None


def find(pb, board):
    """{ref: (cells, pitch x, pitch y)} of all BGAs on the board."""
    got = {fp.GetReference(): grid(pb, fp) for fp in board.GetFootprints()}
    return {r: g for r, g in got.items() if g}


def area(pb, board, ref):
    """The ball field of a BGA with half a pitch round it, in board coordinates (KiCad units)."""
    cells, px, py = grid(pb, board.FindFootprintByReference(ref))
    c = [p.GetPosition() for p in cells.values()]
    e = pb.mm(max(px, py) * 1.6)
    return min(q.x for q in c) - e, min(q.y for q in c) - e, max(q.x for q in c) + e, max(q.y for q in c) + e


def own(t, areas):
    """A locked piece of a fan-out: the clean-up leaves it alone."""
    if not areas or not t.IsLocked():
        return False
    a, b = t.GetStart(), t.GetEnd()
    return any(r[0] <= q.x <= r[2] and r[1] <= q.y <= r[3] for r in areas for q in (a,)) and any(r[0] <= b.x <= r[2] and r[1] <= b.y <= r[3] for r in areas)


def near(t, areas):
    """A track that starts or ends between the balls: the router drew it with the gaps it needs there, so the clean-up does not move it."""
    return t.GetClass() not in ("PCB_VIA", "VIA") and any(r[0] <= q.x <= r[2] and r[1] <= q.y <= r[3] for r in areas for q in (t.GetStart(), t.GetEnd()))


def borders(tracks, areas):
    """Where such tracks go on outside the ball field: {(net, x, y): (half width, half width)}. These points stay where they are."""
    out = {}
    for t in tracks:
        if near(t, areas):
            for q in (t.GetStart(), t.GetEnd()):
                if not any(r[0] <= q.x <= r[2] and r[1] <= q.y <= r[3] for r in areas):
                    out[(t.GetNetCode(), q.x, q.y)] = (t.GetWidth() / 2, t.GetWidth() / 2)
    return out


def settings(pb, ds, spec, lim):
    """KiCad's own check must accept the small vias between the balls."""
    for part in spec.get("parts") or []:
        got = from_name(part.get("footprint"))
        via = pick_via(*got, {**lim, "gap": max(lim["gap"], 0.1)}) if got and got[0] >= LEAST - 1e-6 else None
        if via:
            ds.m_ViasMinSize = min(ds.m_ViasMinSize, pb.mm(via[0]))
            ds.m_MinThroughDrill = min(ds.m_MinThroughDrill, pb.mm(via[1]))
            ds.m_HoleClearance = min(ds.m_HoleClearance, pb.mm(HOLE_COPPER))


def masks(pb, fp, pitch):
    """Solder mask openings a little larger than the pads, as far as enough mask stays between them."""
    for p in fp.Pads():
        d = pb.pcbnew.ToMM(min(p.GetSize().x, p.GetSize().y))
        m = min(MASK, (pitch - d - MASK_WEB) / 2)
        if m > 0 and p.GetLocalSolderMaskMargin() is None:
            p.SetLocalSolderMaskMargin(pb.mm(math.floor(m * 1000) / 1000))


def fan_out(pb, board, supplies, lim, fine):
    """Draws and locks the fan-out of every BGA. supplies = ground and supply nets. Returns what was done, for the report."""
    pcbnew, out = pb.pcbnew, {}
    members = {}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() > 0:
                members[p.GetNetCode()] = members.get(p.GetNetCode(), 0) + 1
    for ref, (cells, px, py) in sorted(find(pb, board).items()):
        fp, pitch = board.FindFootprintByReference(ref), min(px, py)
        pad = max(pcbnew.ToMM(max(p.GetSize().x, p.GetSize().y)) for p in cells.values())
        row = out[ref] = {"pitch": round(pitch, 3), "balls": len(cells), "vias": 0, "no_room": []}
        masks(pb, fp, pitch)
        lim_ = {**lim, "gap": min(fine[2], max(lim["gap"], 0.1)) if lim else fine[2]} if lim else {"drill": 0.3, "ring": 0.1, "gap": fine[2], "track": fine[0]}
        via = pick_via(pitch, pad, lim_) if pitch >= LEAST - 0.01 else None
        row["via"] = via
        if not via:
            row["no_room"] = ["all inner balls"]
            continue
        cols, rows = max(c[0] for c in cells), max(c[1] for c in cells)
        ring = lambda c: min(c[0], cols - c[0], c[1], rows - c[1])
        todo = []
        for c, p in cells.items():
            if members.get(p.GetNetCode(), 0) < 2:
                continue
            heavy, r = p.GetNetname() in supplies, ring(c)
            if r >= 2 or heavy:
                todo.append((0 if r >= 2 else 1, -r, c, p, heavy))
        rot = fp.GetOrientation().AsRadians()
        def turned(x, y):                                                       # from the part's own axes to the board
            return x * math.cos(rot) + y * math.sin(rot), -x * math.sin(rot) + y * math.cos(rot)
        for _, r, c, p, heavy in sorted(todo, key=lambda t: t[:3]):
            sx, sy = 1 if c[0] * 2 >= cols else -1, 1 if c[1] * 2 >= rows else -1
            ways = [(sx, sy), (sx, -sy), (-sx, sy), (-sx, -sy)]                  # outward first
            if r == -1:                                                         # second ring: inward first, the places outside it are the way out of its signals
                ways.reverse()
            ways = [(a * px / 2, b * py / 2) for a, b in ways]
            if r == 0:                                                          # outer ring: straight out, between the balls and the edge of the part
                far = max(0.75 * pitch, pad / 2 + via[0] / 2 + lim_["gap"] + 0.02)
                side = min((c[0], (-far, 0)), (cols - c[0], (far, 0)), (c[1], (0, -far)), (rows - c[1], (0, far)))[1]
                ways.insert(0, side)
            o = p.GetPosition()
            for dx, dy in ways:
                x, y = turned(dx, dy)
                q = pcbnew.VECTOR2I(int(o.x + pb.mm(x)), int(o.y + pb.mm(y)))
                if not _free(pb, board, q, via, p.GetNetCode(), lim_["gap"]):
                    continue
                done = False
                for w in ((0.25, 0.2, fine[0]) if heavy else (fine[0],)):
                    t = pb._new_track(board, pcbnew.VECTOR2I(o.x, o.y), q, p.GetNet(), max(w, fine[0]), fp.GetLayer())
                    if pb._collides(board, t, fp.GetLayer(), lim_["gap"]):
                        pb._rm(board, t)
                        continue
                    t.SetLocked(True)
                    done = True
                    break
                if not done:
                    continue
                v = pcbnew.PCB_VIA(board)
                v.SetPosition(q)
                v.SetWidth(pb.mm(via[0]))
                v.SetDrill(pb.mm(via[1]))
                v.SetNet(p.GetNet())
                v.SetLocked(True)
                v.SetRemoveUnconnected(True)                                    # no ring on layers without a connection: the planes stay whole between the vias
                v.SetKeepStartEnd(True)
                board.Add(v)
                pb._changed(board, v)
                row["vias"] += 1
                break
            else:
                row["no_room"].append(str(p.GetNumber()))
    return out


def drop_unused(pb, board, areas):
    """Fan-out vias that the router did not need (only their own short track ends there, no area of copper touches them) go again. Returns the number."""
    gone = 0
    ends = {}
    for t in board.GetTracks():
        if t.GetClass() not in ("PCB_VIA", "VIA"):
            for q in {(t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)}:
                ends.setdefault((t.GetNetCode(), *q), []).append(t)
    zones = [z for z in board.Zones() if not z.GetIsRuleArea()]
    for v in [t for t in board.GetTracks() if t.GetClass() in ("PCB_VIA", "VIA") and own(t, areas)]:
        c = v.GetPosition()
        at = [t for (n, x, y), ts in ends.items() if n == v.GetNetCode() and abs(x - c.x) < pb.mm(0.1) and abs(y - c.y) < pb.mm(0.1) for t in ts]
        if len(at) != 1 or not at[0].IsLocked() or any(z.GetNetCode() == v.GetNetCode() and z.HitTestFilledArea(L, c) for z in zones for L in z.GetLayerSet().CuStack()):
            continue
        s = at[0]
        o = s.GetStart() if math.hypot(s.GetEnd().x - c.x, s.GetEnd().y - c.y) < pb.mm(0.1) else s.GetEnd()      # its end at the ball
        if any(n == v.GetNetCode() and t is not s and t.GetLayer() == s.GetLayer() and math.hypot(x - o.x, y - o.y) > pb.mm(0.05)
               and pb._seg_dist((x, y), (x, y), (o.x, o.y), (c.x, c.y)) < (s.GetWidth() + t.GetWidth()) / 2 for (n, x, y), ts in ends.items() for t in ts):
            continue                                                        # another track joins it on the way
        pb._rm(board, at[0])
        pb._rm(board, v)
        gone += 1
    return gone


def trim(pb, board, areas):
    """The router starts at the outer balls with straight pieces and leaves their loose ends behind: cut back to the last place where
    something joins. Returns the number of ends cut."""
    n = 0
    zones = [z for z in board.Zones() if not z.GetIsRuleArea()]
    for _ in range(4):
        tracks = [t for t in board.GetTracks() if t.GetClass() not in ("PCB_VIA", "VIA")]
        vias = {(t.GetNetCode(), t.GetPosition().x, t.GetPosition().y) for t in board.GetTracks() if t.GetClass() in ("PCB_VIA", "VIA")}
        pads = [(p.GetNetCode(), p) for fp in board.GetFootprints() for p in fp.Pads() if p.GetNetCode() > 0]
        before = n
        for t in [t for t in tracks if near(t, areas)]:
            net, L = t.GetNetCode(), t.GetLayer()
            others = [o for o in tracks if o is not t and o.GetNetCode() == net and o.GetLayer() == L]
            a, b = t.GetStart(), t.GetEnd()
            for end, far, put in ((b, a, t.SetEnd), (a, b, t.SetStart)):
                P = (end.x, end.y)
                if any(k == net and abs(x - P[0]) < pb.mm(0.05) and abs(y - P[1]) < pb.mm(0.05) for k, x, y in vias) or any(k == net and p.IsOnLayer(L) and p.HitTest(end, int(t.GetWidth() / 2)) for k, p in pads) \
                        or any(pb._seg_dist(P, P, (o.GetStart().x, o.GetStart().y), (o.GetEnd().x, o.GetEnd().y)) < o.GetWidth() / 2 for o in others) \
                        or any(z.GetNetCode() == net and z.IsOnLayer(L) and z.HitTestFilledArea(L, end) for z in zones):
                    continue
                def on(q, reach):                                               # the point of this track beside q, when q touches it
                    dx, dy = b.x - a.x, b.y - a.y
                    f = max(0.0, min(1.0, ((q.x - a.x) * dx + (q.y - a.y) * dy) / max(1.0, dx * dx + dy * dy)))
                    x, y = a.x + f * dx, a.y + f * dy
                    return [(x, y)] if math.hypot(q.x - x, q.y - y) < reach else []
                joins = [x for o in others for q in (o.GetStart(), o.GetEnd()) for x in on(q, (o.GetWidth() + t.GetWidth()) / 2)]
                joins += [x for v in board.GetTracks() if v.GetClass() in ("PCB_VIA", "VIA") and v.GetNetCode() == net for x in on(v.GetPosition(), pb._via_width(v) / 2)]
                joins += [x for k, p in pads if k == net and p.IsOnLayer(L) for x in on(p.GetPosition(), (min(p.GetSize().x, p.GetSize().y) + t.GetWidth()) / 2)]
                # two tracks that cross: no end lies on the other one, so this piece stays
                if any(pb._seg_dist((a.x, a.y), (b.x, b.y), (o.GetStart().x, o.GetStart().y), (o.GetEnd().x, o.GetEnd().y)) < 1000 and not on(o.GetStart(), 1000) and not on(o.GetEnd(), 1000)
                       and not any(pb._seg_dist((q.x, q.y), (q.x, q.y), (o.GetStart().x, o.GetStart().y), (o.GetEnd().x, o.GetEnd().y)) < 1000 for q in (a, b)) for o in others):
                    continue
                last = min(joins, key=lambda q: math.hypot(q[0] - P[0], q[1] - P[1]), default=None)
                n += 1
                if last is None or math.hypot(last[0] - far.x, last[1] - far.y) < pb.mm(0.02):
                    pb._rm(board, t)
                    tracks = [o for o in tracks if o is not t]
                else:
                    put(pb.pcbnew.VECTOR2I(int(last[0]), int(last[1])))
                break
        if n == before:
            break
    return n


def _free(pb, board, q, via, net, gap):
    """Room for a fan-out via: copper, holes and the board edge."""
    mm, pcbnew = pb.mm, pb.pcbnew
    P, R, H = (q.x, q.y), mm(via[0]) / 2, mm(via[1]) / 2
    if pb.BOARD_WH[0]:
        e = via[0] / 2 + pb.EDGE_COPPER
        x, y = pcbnew.ToMM(q.x) - pb.ORIGIN[0], pcbnew.ToMM(q.y) - pb.ORIGIN[1]
        if not (e <= x <= pb.BOARD_WH[0] - e and e <= y <= pb.BOARD_WH[1] - e):
            return False
    for fp in board.GetFootprints():
        b = fp.GetBoundingBox(False)
        if not (b.GetLeft() - mm(1) < q.x < b.GetRight() + mm(1) and b.GetTop() - mm(1) < q.y < b.GetBottom() + mm(1)):
            continue
        for p in fp.Pads():
            hole = p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
            c, s = p.GetPosition(), p.GetSize()
            round_ = p.GetShape() == pcbnew.PAD_SHAPE_CIRCLE
            d = math.hypot(c.x - q.x, c.y - q.y) - s.x / 2 if round_ else pb._rect_seg_dist(pb._pad_rect_abs(p), P, P)
            if d < max(R + mm(0.5 if hole else gap), H + mm(HOLE_COPPER)) - 1000 and (hole or p.GetNetCode() != net or d < R - 1000):
                return False
    for t in board.GetTracks():
        if t.GetClass() in ("PCB_VIA", "VIA"):
            c = t.GetPosition()
            d = math.hypot(c.x - q.x, c.y - q.y)
            if d < max(R + pb._via_width(t) / 2 + mm(gap), H + t.GetDrillValue() / 2 + mm(min(HOLES, 0.45))) - 1000:
                return False
        elif t.GetNetCode() != net:
            a, b = t.GetStart(), t.GetEnd()
            if pb._seg_dist(P, P, (a.x, a.y), (b.x, b.y)) < max(R + mm(gap), H + mm(HOLE_COPPER)) + t.GetWidth() / 2 - 1000:
                return False
    return True


def local_fiducials(pb, board, occupied, width, height, first):
    """Two more fiducials at opposite corners of every BGA and every chip with pins closer than 0.5 mm. Returns (names, parts without room)."""
    pcbnew, out, none = pb.pcbnew, [], []
    pretty = pb.find_pretty("Fiducial")
    if not pretty:
        return out, none
    balls = find(pb, board)
    for fp in sorted(board.GetFootprints(), key=lambda f: pb.ref_key(f.GetReference())):
        ref = fp.GetReference()
        if fp.GetLayer() != pcbnew.F_Cu or not re.match(r"(U|IC)\d", ref):
            continue
        ps = [p.GetPosition() for p in fp.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD and p.GetNumber()]
        near = min((math.hypot(a.x - b.x, a.y - b.y) for i, a in enumerate(ps) for b in ps[i + 1:] if (a.x, a.y) != (b.x, b.y)), default=1e9)
        if ref not in balls and (len(ps) < 16 or near > pb.mm(0.495)):
            continue
        b = pb.box(fp)
        pair = []
        for corners in (((b[0], b[1]), (b[2], b[3])), ((b[2], b[1]), (b[0], b[3]))):
            pair = []
            for x, y in corners:
                sx, sy = (-1 if x == b[0] else 1), (-1 if y == b[1] else 1)
                f = pb.load_footprint(pretty, "Fiducial_1mm_Mask2mm")
                if f is None:
                    return out, none
                pb.put(f, 0, 0)
                s = pb.box(f)
                w, h = s[2] - s[0], s[3] - s[1]
                reg = (min(x - 1, x + sx * 5), min(y - 1, y + sy * 5), max(x + 1, x + sx * 5), max(y + 1, y + sy * 5))
                spot = pb.find_spot((w, h), occupied + [q for _, q in pair], width, height, (x + sx * (w / 2 + 0.3), y + sy * (h / 2 + 0.3)), 0.3, reg)
                if spot is None:
                    break
                pair.append(((f, spot[0] - s[0], spot[1] - s[1]), (spot[0], spot[1], spot[0] + w, spot[1] + h)))
            if len(pair) == 2:
                break
        if len(pair) < 2:
            none.append(ref)
            continue
        for (f, x, y), rect in pair:
            f.SetFPID(pcbnew.LIB_ID("Fiducial", "Fiducial_1mm_Mask2mm"))
            f.SetReference(f"FID{first + len(out)}")
            f.SetValue("Fiducial")
            for txt in (f.Reference(), f.Value()):
                txt.SetVisible(False)
            board.Add(f)
            pb.put(f, x, y)
            occupied.append(rect)
            out.append(f.GetReference())
    return out, none
