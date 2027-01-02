"""Draws differential pairs before the router starts, and measures them on the finished board (plan-fix v1.17). Runs inside KiCad's python.

Freerouting routes every net alone: it can't keep two tracks side by side. So each pair is drawn here as ONE wide track, found with a
shortest-path search, and then split into its two tracks with the gap between them that gives the impedance:
  ports   where a pair touches a part: two pads beside each other (a connector, an ESD chip, two series resistors)
  legs    from port to port, nearest first. The two tracks leave the pads straight, come together at 45 degrees and stay together.
  sides   D+ stays on the same side all the way. Ends that need it on the other side can't be joined on one layer: that is reported.
  match   the shorter track gets small bumps until the lengths agree.
The tracks are locked: the router and the clean-up leave them alone. What can't be drawn is left to the router and named in the report.
"""
import heapq
import math
import round_board   # plan-fix v1.21
import time

import pcbnew

GRID = 0.1                  # mm
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]       # 45 degrees each
mm = lambda v: pcbnew.FromMM(float(v))
to = pcbnew.ToMM


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


class Drawer:
    def __init__(self, pb, board, seconds=300.0):
        self.pb, self.b, self.end = pb, board, time.time() + seconds
        self.stakes = {}                                     # (part, direction) -> how far the vias of its middle pins reach

    def middle(self, c, layer):
        """An ESD chip has its ground and supply pins between the two lines. They get their vias first: later the pair shuts them in."""
        pb = self.pb
        for fp in self.b.GetFootprints():
            pads = [q for q in fp.Pads() if q.IsOnLayer(layer)]
            if not 5 <= len(pads) <= 10 or not pb_guard(pb, fp) or not {c["p"], c["n"]} <= {q.GetNetname() for q in pads}:
                continue
            at = lambda q: (q.GetPosition().x, q.GetPosition().y)
            for a in [q for q in pads if q.GetNetname() == c["p"]]:
                for b in [q for q in pads if q.GetNetname() == c["n"]]:
                    k = 0 if abs(at(a)[0] - at(b)[0]) < mm(0.1) else 1 if abs(at(a)[1] - at(b)[1]) < mm(0.1) else None
                    if k is None:
                        continue
                    row = [pb._pad_rect_abs(q) for q in pads]
                    out = at(a)[k] - (min(r[k] for r in row) + max(r[k + 2] for r in row)) / 2
                    if abs(out) < mm(0.2):
                        continue
                    e = ((1 if out > 0 else -1), 0) if k == 0 else (0, 1 if out > 0 else -1)
                    lo, hi = sorted((at(a)[1 - k], at(b)[1 - k]))
                    for m in pads:
                        if abs(at(m)[k] - at(a)[k]) > mm(0.1) or not lo < at(m)[1 - k] < hi or not m.GetNetname() or m.GetNetname() in (c["p"], c["n"]):
                            continue
                        size, drill = min(0.5, pb.FINE[1][0]), pb.FINE[1][1]
                        if to(self.b.GetDesignSettings().m_ViasMinSize) > size + 0.001:
                            size, drill = 0.5, 0.3           # a board with the normal vias
                        rad = pb._via_r(size)
                        r = pb._pad_rect_abs(m)
                        if (fp.GetReference(), e) in self.stakes:
                            continue
                        if any(v.GetNetname() == m.GetNetname() and pb._rect_seg_dist(r, *[(v.GetPosition().x, v.GetPosition().y)] * 2) < mm(0.6) for v in pb._vias(self.b)):
                            continue
                        others = [pb.box(o) for o in self.b.GetFootprints() if o.GetReference() != fp.GetReference() and o.GetLayer() == fp.GetLayer()]
                        side = (-e[1], e[0])
                        wide = min(0.3, to(min(r[2] - r[0], r[3] - r[1])))
                        # out of the chip, a little further or beside it when something on the other side is in the way, and last between its two rows
                        for turn, far, off in [(1, a_, b_) for a_ in (0.0, 0.15, 0.3, 0.45, 0.6) for b_ in (0.0, 0.2, -0.2, 0.4, -0.4)] + [(-1, a_, b_) for a_ in (0.0, 0.1, 0.2) for b_ in (0.0, 0.2, -0.2, 0.4, -0.4)]:
                            d = turn * ((r[k + 2] - r[k]) / 2 + mm(rad + 0.08 + far))
                            p = (at(m)[0] + e[0] * d + side[0] * mm(off), at(m)[1] + e[1] * d + side[1] * mm(off))
                            x, y = to(p[0]) - pb.ORIGIN[0], to(p[1]) - pb.ORIGIN[1]
                            if turn > 0 and any(o[0] - rad < x < o[2] + rad and o[1] - rad < y < o[3] + rad for o in others):
                                continue
                            was = pb.EXEMPT.get("under_parts")
                            pb.EXEMPT["under_parts"] = True              # its own outline may be touched, the others were just checked
                            free = pb._pad_clear(self.b, x, y, rad, m.GetNetCode(), clearance=max(0.15, pb.FINE[2]))
                            pb.EXEMPT["under_parts"] = was
                            if not free:
                                continue
                            stub = self.put(m.GetNetname(), self.clean([at(m), (at(m)[0] + e[0] * (d - turn * mm(abs(off))), at(m)[1] + e[1] * (d - turn * mm(abs(off)))), p]), wide, layer)
                            if not self.free(stub, pb.FINE[2]):
                                for t in stub:
                                    pb._rm(self.b, t)
                                continue
                            for t in stub:
                                t.SetLocked(True)
                            pb._new_via(self.b, x, y, self.b.FindNet(m.GetNetname()), size, min(drill, 0.3)).SetLocked(True)
                            if turn > 0:
                                self.stakes[fp.GetReference(), e] = _dot(p, e) + mm(rad + 0.05)
                            break

    # -------------------------------------------------------- where a pair touches the parts
    def ports(self, p, n, layer):
        """[{"name", "at", "opts": [(pad p, pad n, direction, hand)]}]; hand = on which side of the way out the positive track lies."""
        pads, out, loose = {}, [], {p: [], n: []}
        for fp in self.b.GetFootprints():
            if fp.GetReference().startswith("TP"):
                continue
            mine = {k: [q for q in fp.Pads() if q.GetNetname() == k and q.IsOnLayer(layer)] for k in (p, n)}
            if mine[p] and mine[n]:
                out.append(self.port(fp.GetReference(), [(fp, a, fp, b) for a in mine[p] for b in mine[n]]))
            else:
                for k in (p, n):
                    loose[k] += [(fp, q) for q in mine[k]]
        two = sorted(((a[1].GetPosition() - b[1].GetPosition()).EuclideanNorm(), a[0].GetReference(), b[0].GetReference(), i, j)
                     for i, a in enumerate(loose[p]) for j, b in enumerate(loose[n])
                     if len(list(a[0].Pads())) == len(list(b[0].Pads())) and a[0].GetReference()[:1] == b[0].GetReference()[:1])
        seen = set()
        for d, _, _, i, j in two:                            # two parts that belong together: the series resistors
            if d < mm(6) and ("p", i) not in seen and ("n", j) not in seen:
                seen |= {("p", i), ("n", j)}
                a, b = loose[p][i], loose[n][j]
                out.append(self.port(f"{a[0].GetReference()}/{b[0].GetReference()}", [(*a, *b)]))
        return out

    def port(self, name, pairs):
        opts = []
        for fa, a, fb, b in pairs:
            pa, pb_ = a.GetPosition(), b.GetPosition()
            d = (pb_.x - pa.x, pb_.y - pa.y)
            if math.hypot(*d) > mm(6.5):
                continue
            ea, eb = self.pb._exit_dirs(fa, a), self.pb._exit_dirs(fb, b)
            if fa is fb and len(list(fa.Pads())) == 2 or a.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
                ea = eb = None                               # a resistor from one line to the other: the pair runs past it, on both sides
            elif fa is fb and min(abs(d[0]), abs(d[1])) < mm(0.1):       # two pins in one row: out of the part, away from its middle
                k = 0 if abs(d[0]) < abs(d[1]) else 1
                rs = [self.pb._pad_rect_abs(q) for q in fa.Pads()]
                out = (pa.x, pa.y)[k] - (min(r[k] for r in rs) + max(r[k + 2] for r in rs)) / 2
                ea = eb = [(1 if out > 0 else -1, 0) if k == 0 else (0, 1 if out > 0 else -1)] if abs(out) > mm(0.2) else None
            for e in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                if ea and e not in ea or eb and e not in eb:
                    continue
                side = _cross(e, d)                          # > 0: n lies to the right of p on the screen (y points down)
                if abs(side) < mm(0.25) or abs(_dot(e, d)) > max(mm(1.5), abs(side)):
                    continue
                opts.append((a, b, e, 1 if side > 0 else -1, None))
        # an ESD diode with both lines on one side (SOT-23): the pair may go on straight through it, and is together again behind it
        fp = pairs[0][0]
        if all(x[0] is fp and x[2] is fp for x in pairs) and 3 <= len(list(fp.Pads())) <= 6 and len({o[2] for o in opts}) == 1 and fp.GetReference()[0] in "DU":
            for a, b, e, hand, _ in list(opts):
                back = (-e[0], -e[1])
                rs = [self.pb._pad_rect_abs(q) for q in fp.Pads()]
                opts.append((a, b, back, -hand, max(_dot((x, y), back) for r in rs for x in (r[0], r[2]) for y in (r[1], r[3]))))
        # pads right beside each other first: nothing stands between them
        opts.sort(key=lambda o: (o[0].GetPosition() - o[1].GetPosition()).EuclideanNorm())
        x = sum(a.GetPosition().x + b.GetPosition().x for _, a, _, b in pairs) / 2 / len(pairs)
        y = sum(a.GetPosition().y + b.GetPosition().y for _, a, _, b in pairs) / 2 / len(pairs)
        return {"name": name, "at": (x, y), "opts": opts, "used": [], "guard": name[0] == "D" or pb_guard(self.pb, pairs[0][0])}

    # -------------------------------------------------------- the map for the middle of the pair
    def chart(self, c, layer, x0, y0, W, H, clear):
        """Two maps of the grid, 0 = the pair can't be centred here: because of other copper, and because of its own pads and tracks."""
        pb, G = self.pb, mm(GRID)
        far = (mm(c["width"]) + mm(c["gap"])) / 2 * 1.083 + mm(c["width"]) / 2
        hard, own = bytearray(b"\x01") * (W * H), bytearray(b"\x01") * (W * H)
        names = (c["p"], c["n"])
        def block(grid, shape, dist):
            """shape = rectangle, or line with two ends"""
            rect = not isinstance(shape[0], tuple)
            bx = shape if rect else (min(shape[0][0], shape[1][0]), min(shape[0][1], shape[1][1]), max(shape[0][0], shape[1][0]), max(shape[0][1], shape[1][1]))
            i0, i1 = max(0, int((bx[0] - dist - x0) // G)), min(W - 1, int((bx[2] + dist - x0) // G) + 1)
            j0, j1 = max(0, int((bx[1] - dist - y0) // G)), min(H - 1, int((bx[3] + dist - y0) // G) + 1)
            for j in range(j0, j1 + 1):
                y = y0 + j * G
                for i in range(i0, i1 + 1):
                    x = x0 + i * G
                    if rect:
                        d = math.hypot(max(bx[0] - x, x - bx[2], 0), max(bx[1] - y, y - bx[3], 0))
                    else:
                        d = pb._seg_dist((x, y), (x, y), *shape)
                    if d < dist:
                        grid[j * W + i] = 0
        for fp in self.b.GetFootprints():
            for q in fp.Pads():
                hole = q.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
                if q.IsOnLayer(layer) or hole:
                    mine = q.GetNetname() in names
                    block(own if mine else hard, pb._pad_rect_abs(q) if q.GetNetCode() else pb._pad_rect_kept(q), far + (max(clear, mm(0.25)) if hole else clear))
        for t, code, lay in list(pb._items(self.b)["flat"].values()):
            if lay not in (None, layer):
                continue
            a, b = (t.GetPosition(),) * 2 if lay is None else (t.GetStart(), t.GetEnd())
            block(own if t.GetNetname() in names else hard, ((a.x, a.y), (b.x, b.y)), far + clear + (pb._via_width(t) if lay is None else t.GetWidth()) / 2)
        for z in list(pb._zones(self.b)) + [z for f in self.b.GetFootprints() for z in f.Zones()]:
            if z.GetIsRuleArea() and z.GetDoNotAllowTracks() and z.IsOnLayer(layer):
                for zb in round_board.boxes(pb, z):   # plan-fix v1.21
                    block(hard, zb, far + mm(0.1))
        for r in pb.body_keepouts(self.b, quads=True, side=layer):
            block(hard, tuple(mm(v + pb.ORIGIN[i % 2]) for i, v in enumerate(r)), far)
        return hard, own

    # -------------------------------------------------------- one leg
    def start(self, c, opt, x0, y0, W, H, hard, own):
        """Where the pair is together for the first time, on the grid: (cell, direction index) and the two ways out of the pads."""
        a, b, e, hand, past = opt
        G, q = mm(GRID), mm(c["width"] + c["gap"] + 0.002)
        pa, pn = ((v.GetPosition().x, v.GetPosition().y) for v in (a, b))
        side = (-e[1], e[0])                                 # right of the way out, on the screen
        mid = (_dot(pa, side) + _dot(pn, side)) / 2
        o = _dot((x0, y0), side)
        mid = o + round((mid - o) / G) * G                   # onto the grid
        shift = [mid - hand * q / 2 - _dot(pa, side), mid + hand * q / 2 - _dot(pn, side)]
        edge = []
        for pad, pos, s in ((a, pa, shift[0]), (b, pn, shift[1])):
            r = self.pb._pad_rect_abs(pad)
            reach = (r[2] - r[0]) / 2 if e[0] else (r[3] - r[1]) / 2
            edge.append(max(_dot(pos, e) + reach if past is None else past, self.stakes.get((pad.GetParentFootprint().GetReference(), e), -1e18)) + mm(0.1) + abs(s))
        f0 = _dot((x0, y0), e)
        f = f0 + math.ceil((max(edge) - f0) / G) * G
        centre = (e[0] * f + side[0] * mid, e[1] * f + side[1] * mid)
        i, j = round((centre[0] - x0) / G), round((centre[1] - y0) / G)
        for _ in range(40):                                  # out of the reach of its own pads
            if not (0 <= i < W and 0 <= j < H) or not hard[j * W + i]:
                return None
            if own[j * W + i]:
                return (i, j), DIRS.index(e), shift
            i, j = i + e[0], j + e[1]
        return None

    def search(self, c, A, B, layer, clear, ban):
        """The shortest way for the middle of the pair from port A to port B. Returns (option at A, option at B, points) or the reason why not."""
        G = mm(GRID)
        pts = [A["at"], B["at"]]
        e = mm(self.pb.EDGE_COPPER + 0.05 + c["width"] + c["gap"] / 2)
        ox, oy = mm(self.pb.ORIGIN[0]), mm(self.pb.ORIGIN[1])
        X0, Y0 = max(min(p[0] for p in pts) - mm(12), ox + e), max(min(p[1] for p in pts) - mm(12), oy + e)
        X1, Y1 = min(max(p[0] for p in pts) + mm(12), ox + mm(self.pb.BOARD_WH[0]) - e), min(max(p[1] for p in pts) + mm(12), oy + mm(self.pb.BOARD_WH[1]) - e)
        W, H = int((X1 - X0) // G) + 1, int((Y1 - Y0) // G) + 1
        if W < 3 or H < 3:
            return "no room"
        X0, Y0 = int(X0), int(Y0)
        hard, own = self.chart(c, layer, X0, Y0, W, H, clear)
        src, dst = {}, {}
        for store, port, k in ((src, A, 0), (dst, B, 1)):
            for n, o in enumerate(port["opts"]):
                if (k, n) in ban:
                    continue
                got = self.start(c, o, X0, Y0, W, H, hard, own)
                if got:
                    hand = o[3] if k == 0 else -o[3]         # seen in the direction of travel
                    d = got[1] if k == 0 else (got[1] + 4) % 8
                    store.setdefault((got[0], d, hand), n)
        if not src or not dst:
            return "its pads are boxed in at " + " and ".join(x["name"] for x, s in ((A, src), (B, dst)) if not s)
        hands = {k[2] for k in src} & {k[2] for k in dst}
        if not hands:
            return "crossed"
        q = (c["width"] + c["gap"]) / GRID
        run = {0: max(1, math.ceil(0.45 * q)), 1: max(1, math.ceil(0.45 * q / 1.4142))}       # least straight piece after a bend, in cells
        best = None
        for hand in sorted(hands):
            goals = {k[:2]: n for k, n in dst.items() if k[2] == hand}
            gx = [g[0] for g in goals]
            h = lambda i, j: min(max(abs(i - x), abs(j - y)) + 0.4142 * min(abs(i - x), abs(j - y)) for x, y in gx)
            dist, prev, heap = {}, {}, []
            for k, n in src.items():
                if k[2] == hand:
                    dist[k[:2]] = 0.0
                    heapq.heappush(heap, (h(*k[0]), 0.0, k[:2]))
            while heap:
                _, g, s = heapq.heappop(heap)
                if g > dist.get(s, 1e9) + 1e-9:
                    continue
                if s in goals:
                    way = [s]
                    while way[-1] in prev:
                        way.append(prev[way[-1]])
                    way.reverse()
                    if best is None or g < best[0]:
                        best = g, next(n for k, n in src.items() if k[:2] == way[0] and k[2] == hand), goals[s], [(X0 + w[0][0] * G, Y0 + w[0][1] * G) for w in way]
                    break
                if len(dist) > 1500000 or time.time() > self.end:
                    break
                (i, j), d = s
                for turn in (0, 1, -1):
                    m = (d + turn) % 8
                    dx, dy = DIRS[m]
                    u, v, ok = i, j, True
                    for _ in range(1 if turn == 0 else run[m % 2]):
                        u, v = u + dx, v + dy
                        if not (0 <= u < W and 0 <= v < H) or not hard[v * W + u] or not own[v * W + u]:
                            ok = False
                            break
                    if not ok:
                        continue
                    g1 = g + math.hypot(u - i, v - j) + (3.0 if turn else 0.0)
                    s1 = ((u, v), m)
                    if g1 < dist.get(s1, 1e9):
                        dist[s1], prev[s1] = g1, s
                        heapq.heappush(heap, (g1 + h(u, v), g1, s1))
        return best[1:] if best else "no free way on this layer"

    @staticmethod
    def clean(pts):
        """Without the points in the middle of straight pieces."""
        out = []
        for p in pts:
            if out and math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) < 2:
                continue
            if len(out) > 1:
                a, b = (out[-1][0] - out[-2][0], out[-1][1] - out[-2][1]), (p[0] - out[-1][0], p[1] - out[-1][1])
                if abs(_cross(a, b)) < 20 * (math.hypot(*a) + math.hypot(*b)) and _dot(a, b) > 0:
                    out[-1] = p
                    continue
            out.append(p)
        return out

    @staticmethod
    def beside(line, off):
        """The line moved sideways by off (to the right of the way, on the screen), with proper corners."""
        d = []
        for a, b in zip(line, line[1:]):
            n = math.hypot(b[0] - a[0], b[1] - a[1])
            d.append(((b[0] - a[0]) / n, (b[1] - a[1]) / n))
        out = []
        for i, p in enumerate(line):
            u, v = d[max(0, i - 1)], d[min(len(d) - 1, i)]
            n1, n2 = (-u[1], u[0]), (-v[1], v[0])
            k = off / (1 + _dot(n1, n2))
            out.append((p[0] + (n1[0] + n2[0]) * k, p[1] + (n1[1] + n2[1]) * k))
        return out

    def split(self, c, oa, ob, line):
        """The two tracks, pad to pad: {net: points}."""
        q = mm(c["width"] + c["gap"] + 0.002)
        line = self.clean(line)
        if len(line) < 2:                                    # the two ways out meet at once
            return None
        out = {}
        for k, net in enumerate((c["p"], c["n"])):
            off = (-1 if k == 0 else 1) * oa[3] * q / 2
            pts = self.beside(line, off)
            ends = []
            for o, first in ((oa, pts[0]), (ob, pts[-1])):
                e, pos = o[2], (o[k].GetPosition().x, o[k].GetPosition().y)
                side = (-e[1], e[0])
                s = _dot(first, side) - _dot(pos, side)
                f = _dot(first, e) - abs(s)                  # the bend comes as late as it can
                knee = (e[0] * f + side[0] * _dot(pos, side), e[1] * f + side[1] * _dot(pos, side))
                ends.append([pos, knee])
            out[net] = self.clean(ends[0] + pts + ends[1][::-1])
        return out

    def put(self, net, pts, width, layer):
        info = self.b.FindNet(net)
        return [self.pb._new_track(self.b, pcbnew.VECTOR2I(int(round(a[0])), int(round(a[1]))), pcbnew.VECTOR2I(int(round(b[0])), int(round(b[1]))), info, width, layer)
                for a, b in zip(pts, pts[1:])]

    def free(self, tracks, clear):
        return not any(self.pb._collides(self.b, t, t.GetLayer(), clear) for t in tracks)

    def leg(self, c, A, B, layer):
        """Draws the pair between two ports. Returns "" or the reason why not."""
        why = ""
        for clear in sorted({max(0.2, self.pb.FINE[2]), self.pb.FINE[2]}, reverse=True):
            ban = set()
            for _ in range(8):
                if time.time() > self.end:
                    return why or "the time for drawing pairs is over"
                got = self.search(c, A, B, layer, mm(clear), ban)
                if isinstance(got, str):
                    why = why or got
                    break
                na, nb, line = got
                oa, ob = A["opts"][na], B["opts"][nb]
                two = self.split(c, oa, ob, line)
                made = [t for net, pts in (two or {}).items() for t in self.put(net, pts, c["width"], layer)]
                straight = to(math.hypot(A["at"][0] - B["at"][0], A["at"][1] - B["at"][1]))
                if made and not c["must"] and sum(to(t.GetLength()) for t in made) / 2 > 1.6 * straight + 8:      # a wall across the board costs more than it helps
                    for t in made:
                        self.pb._rm(self.b, t)
                    return "only with a long detour, so the router draws it"
                if made and self.free(made, min(self.pb.FINE[2], c["gap"]) - 0.002):
                    for t in made:
                        t.SetLocked(True)
                    A["used"].append(oa)
                    B["used"].append(ob)
                    return ""
                for t in made:
                    self.pb._rm(self.b, t)
                why = "the way out of the pads is too tight"
                ban |= {(0, na)} if len(ban) % 2 == 0 else {(1, nb)}
        return "" if self.direct(c, A, B, layer) else why

    def direct(self, c, A, B, layer, reach=4.5):
        """Two parts that stand right in front of each other: no room to bring the lines together, so each goes straight over, both alike."""
        for oa in A["opts"]:
            for ob in B["opts"]:
                if oa[2] != (-ob[2][0], -ob[2][1]) or oa[3] != -ob[3]:
                    continue
                e, ways = oa[2], []
                side = (-e[1], e[0])
                for k in (0, 1):
                    p, q = ((o[k].GetPosition().x, o[k].GetPosition().y) for o in (oa, ob))
                    d = (q[0] - p[0], q[1] - p[1])
                    ways.append((p, q, _dot(d, e), _dot(d, side)))
                if any(f <= abs(s) or f > mm(reach + 2.5 * (oa[4] is not None) + 2.5 * (ob[4] is not None)) for _, _, f, s in ways):
                    continue
                for part in (0.5, 0.35, 0.65, 0.2, 0.8):
                    made = []
                    for net, (p, q, f, s) in zip((c["p"], c["n"]), ways):
                        t = (f - abs(s)) * part
                        a = (p[0] + e[0] * t, p[1] + e[1] * t)
                        b = (a[0] + e[0] * abs(s) + side[0] * s, a[1] + e[1] * abs(s) + side[1] * s)
                        made += self.put(net, self.clean([p, a, b, q]), c["width"], layer)
                    if self.free(made, self.pb.FINE[2]):
                        for t in made:
                            t.SetLocked(True)
                        A["used"].append(oa)
                        B["used"].append(ob)
                        return True
                    for t in made:
                        self.pb._rm(self.b, t)
        return False

    def through(self, c, port, layer):
        """An ESD chip with the pair on both of its sides: each track goes straight on through the chip, pad to pad."""
        if len({o[2] for o in port["used"]}) < 2:
            return
        for k, net in ((0, c["p"]), (1, c["n"])):
            a, b = port["used"][0][k], port["used"][-1][k]
            p, q = a.GetPosition(), b.GetPosition()
            if (p.x, p.y) == (q.x, q.y) or min(abs(p.x - q.x), abs(p.y - q.y)) > mm(0.05):
                continue
            made = self.put(net, [(p.x, p.y), (q.x, q.y)], c["width"], layer)
            if self.free(made, self.pb.FINE[2]):
                made[0].SetLocked(True)
            else:
                self.pb._rm(self.b, made[0])

    # -------------------------------------------------------- equal lengths
    def lengths(self, c):
        L = {c["p"]: 0.0, c["n"]: 0.0}
        for t in self.pb._items(self.b)["tracks"].values():
            if t.GetNetname() in L and t.IsLocked():
                L[t.GetNetname()] += to(t.GetLength())
        return L

    def match(self, c):
        """Small bumps in the shorter track, away from the other one, until the lengths agree. Returns the number of bumps."""
        L = self.lengths(c)
        short, long_ = sorted(L, key=L.get)
        miss, bumps = L[long_] - L[short], 0
        if miss <= max(0.05, 0.5 * c["skew"]):
            return 0
        w, other = c["width"], [t for t in self.pb._items(self.b)["tracks"].values() if t.GetNetname() == long_ and t.IsLocked()]
        todo = sorted((t for t in self.pb._items(self.b)["tracks"].values() if t.GetNetname() == short and t.IsLocked()), key=lambda t: -t.GetLength())
        for t in todo:
            a, b = (t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)
            n = math.hypot(b[0] - a[0], b[1] - a[1])
            if n < mm(1.5) or miss <= 0.03:
                break
            u = ((b[0] - a[0]) / n, (b[1] - a[1]) / n)
            m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            near = min(other, key=lambda o: self.pb._seg_dist(m, m, (o.GetStart().x, o.GetStart().y), (o.GetEnd().x, o.GetEnd().y)))
            out = (-u[1], u[0])
            if _dot(out, (near.GetStart().x - m[0], near.GetStart().y - m[1])) > 0:
                out = (-out[0], -out[1])
            for high in (0.5, 0.35, 0.25, 0.15):
                high = max(high, 0.0)
                k = math.ceil(miss / (0.8284 * high))
                top, rest = 3 * w, 3 * w
                k = min(k, int((to(n) - 0.6) / (2 * high + top + rest)))
                if k < 1:
                    continue
                h = min(high, miss / (0.8284 * k))
                pts, pos = [a], mm(0.3)
                at = lambda s, o: (a[0] + u[0] * s + out[0] * o, a[1] + u[1] * s + out[1] * o)
                for _ in range(k):
                    pts += [at(pos, 0), at(pos + mm(h), mm(h)), at(pos + mm(h + top), mm(h)), at(pos + mm(2 * h + top), 0)]
                    pos += mm(2 * h + top + rest)
                made = self.put(short, self.clean(pts + [b]), w, t.GetLayer())
                if self.free(made, max(0.2, self.pb.FINE[2])):
                    for x in made:
                        x.SetLocked(True)
                    self.pb._rm(self.b, t)
                    miss -= 0.8284 * h * k
                    bumps += k
                    break
                for x in made:
                    self.pb._rm(self.b, x)
        return bumps

    # -------------------------------------------------------- one pair
    def pair(self, c):
        layers = [L for L in (pcbnew.F_Cu, pcbnew.B_Cu)]
        home = {self.pb._home(self.b, c["p"]), self.pb._home(self.b, c["n"])}
        layer = home.pop() if len(home) == 1 else layers[0]
        tries = []
        for way in (0, 1, 2, 3, 4, 5):                       # other orders and other sides of the ESD chip, when a piece stays open or makes a long detour
            if way == 4 and not any(q["guard"] for q in self.ports(c["p"], c["n"], layer)):
                break
            said = self.attempt(c, layer, way)
            if said is None:
                break
            size = sum(self.lengths(c).values()) / 2
            if said["drawn"] >= said["legs"] and size <= 1.5 * said["ideal"] + 5:
                return said
            tries.append((said["legs"] - said["drawn"], size * (1.3 if way & 4 else 1.0), way))
            self.undo(c)
        return self.attempt(c, layer, min(tries)[2])

    def undo(self, c):
        for t in list(self.pb._items(self.b)["tracks"].values()):
            if t.IsLocked() and t.GetNetname() in (c["p"], c["n"]):
                self.pb._rm(self.b, t)

    def attempt(self, c, layer, way):
        """way & 1: the nearest parts first instead of the connector and its ESD chip; way & 2: the sides of a part are not kept free for the next leg;
        way & 4: the pair runs past its ESD chip, which the router then joins with short branches."""
        self.middle(c, layer)
        ports = self.ports(c["p"], c["n"], layer)
        if way & 4:
            past = [q["name"] for q in ports if q["guard"]]
            ports = [q for q in ports if not q["guard"]]
            if len(ports) < 2:
                return None
        said = {"p": c["p"], "n": c["n"], "legs": max(0, len(ports) - 1), "drawn": 0, "open": [], "ideal": 0.0}
        if way & 4:
            said["past"] = past
        if len(ports) < 2:
            said["open"].append("it has fewer than two places where both lines stand beside each other on one side of the board")
            return said
        root = {i: i for i in range(len(ports))}
        def find(i):
            while root[i] != i:
                i = root[i]
            return i
        plug = lambda x: x["name"][0] in "JPX"               # the connector's own ESD chip comes right behind it, before the way on
        edges = sorted((math.hypot(a["at"][0] - b["at"][0], a["at"][1] - b["at"][1]) * (0.4 if not way & 1 and plug(a) != plug(b) and (a if plug(b) else b)["guard"] else 1.0), i, j) for i, a in enumerate(ports) for j, b in enumerate(ports) if i < j)
        why, tree, up = {}, {i: [] for i in range(len(ports))}, dict(root)
        for _, i, j in edges:                                # who will probably be joined to whom
            x, y = i, j
            while up[x] != x:
                x = up[x]
            while up[y] != y:
                y = up[y]
            if x != y:
                up[x] = y
                tree[i].append(j)
                tree[j].append(i)
        def sides(i, j):
            """Port i for the way to port j, without the side that looks at its other neighbour."""
            port, rest = ports[i], [k for k in tree[i] if k != j]
            if way & 2 or len(rest) != 1 or len({o[2] for o in port["opts"]}) < 2:
                return port
            z = ports[rest[0]]["at"]
            far = lambda o: math.hypot((o[0].GetPosition().x + o[1].GetPosition().x) / 2 + o[2][0] * mm(1) - z[0], (o[0].GetPosition().y + o[1].GetPosition().y) / 2 + o[2][1] * mm(1) - z[1])
            last = min(port["opts"], key=far)[2]
            return {**port, "opts": [o for o in port["opts"] if o[2] != last]}
        for _, i, j in edges:                                # the shortest this tree can be
            if j in tree[i]:
                said["ideal"] += to(math.hypot(ports[i]["at"][0] - ports[j]["at"][0], ports[i]["at"][1] - ports[j]["at"][1]))
        for _, i, j in edges:
            if find(i) == find(j):
                continue
            got = self.leg(c, sides(i, j), sides(j, i), layer)
            if got:
                why[i, j] = got
            else:
                root[find(i)] = find(j)
                said["drawn"] += 1
        for (i, j), text in why.items():
            if find(i) != find(j):
                a, b = ports[i]["name"], ports[j]["name"]
                said["open"].append(f"{a} to {b}: " + (f"the two lines stand in the opposite order at {b}. Turn {b} round, or swap the two lines there when the part allows it" if text == "crossed" else text))
        for port in ports:
            self.through(c, port, layer)
        said["bumps"] = self.match(c) if said["drawn"] else 0
        return said


def draw(pb, board, pairs, seconds=300.0):
    """Draws all pairs that can be drawn, the fastest signals first. Returns what was done for each."""
    d, out = Drawer(pb, board, seconds), []
    for c in sorted(pairs, key=lambda c: (not c["must"], c["ohm"] is None, c["p"])):
        try:
            out.append(d.pair(c))
        except Exception as e:
            out.append({"p": c["p"], "n": c["n"], "legs": 0, "drawn": 0, "open": [f"not drawn: {str(e)[:120]}"]})
    return out


# ------------------------------------------------------------ placing the small parts of a pair in line
def arrange(pb, board, pairs, fixed, gap=1.0, seconds=60.0):
    """Turns and moves the ESD chips and series parts of the pairs until they stand in one line between the parts they join, the two series
    parts side by side, and no pair has to cross itself. Connectors, big chips and parts in `fixed` stay. Returns the parts moved."""
    end, fps = time.time() + seconds, {f.GetReference(): f for f in board.GetFootprints()}
    of = {c[k]: (i, k) for i, c in enumerate(pairs) for k in ("p", "n")}
    nets = {r: {q.GetNetname() for q in f.Pads()} & set(of) for r, f in fps.items() if not r.startswith("TP")}
    units, used = [], set()
    def small(r):
        return r not in fixed and len(list(fps[r].Pads())) <= 8 and not pb._is_connector(fps[r]) and r[0] in "DRCLFU"
    for c in pairs:
        both = [r for r, n in nets.items() if {c["p"], c["n"]} <= n and small(r)]
        units += [[r] for r in both if r not in used and (r[0] in "DL" or pb_guard(pb, fps[r]) or len(list(fps[r].Pads())) == 2)]
        used |= {u[0] for u in units if len(u) == 1}
        a = [r for r, n in nets.items() if c["p"] in n and c["n"] not in n and len(list(fps[r].Pads())) == 2]
        b = [r for r, n in nets.items() if c["n"] in n and c["p"] not in n and len(list(fps[r].Pads())) == 2]
        for x in a:                                          # series parts: both go from this pair to the same next pair
            nx = nets[x] - {c["p"]}
            y = next((y for y in b if y not in used and len(nx) == 1 and len(nets[y] - {c["n"]}) == 1 and of[min(nx)][0] == of[min(nets[y] - {c["n"]})][0]
                      and str(fps[x].GetFPID().GetLibItemName()) == str(fps[y].GetFPID().GetLibItemName())), None)
            if y and x not in used and small(x) and small(y):
                units.append([x, y])
                used |= {x, y}
    if not units:
        return []
    def pads(refs):
        return [(q.GetNetname(), to(q.GetPosition().x) - pb.ORIGIN[0], to(q.GetPosition().y) - pb.ORIGIN[1], r) for r in refs for q in fps[r].Pads() if q.GetNetname() in of]
    def where(r):
        p = fps[r].GetPosition()
        return to(p.x) - pb.ORIGIN[0], to(p.y) - pb.ORIGIN[1], fps[r].GetOrientationDegrees()
    def cross(a, b, c, d):
        o = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return o(a, b, c) * o(a, b, d) < 0 and o(c, d, a) * o(c, d, b) < 0
    def cost(mine, others, guard):
        """Length of the lines to the neighbours, lines that cross, and neighbours on the wrong side of the part."""
        total = 0.0
        cx, cy = sum(m[1] for m in mine) / len(mine), sum(m[2] for m in mine) / len(mine)
        groups, busy = {}, set()
        for o in others:
            groups.setdefault((of[o[0]][0], o[4]), []).append(o)
        for (i, _), os_ in groups.items():
            ends = {}
            for k in ("p", "n"):
                ps, qs = [m for m in mine if of[m[0]] == (i, k)], [o for o in os_ if of[o[0]] == (i, k)]
                if ps and qs:
                    d, m, q = min(((math.hypot(m[1] - q[1], m[2] - q[2]), m, q) for m in ps for q in qs), key=lambda t: t[0])
                    ends[k] = (m[1:3], q[1:3])
                    if m[:3] in busy and len(ps) > 1:        # in on one side, out on the other
                        total += 10.0
                    busy.add(m[:3])
                    total += d * (2.0 if guard and os_[0][5] else 1.0)
                    if (m[1] - cx) * (q[1] - m[1]) + (m[2] - cy) * (q[2] - m[2]) < 0:       # the line starts backwards, over the part itself
                        total += 4.0
            if len(ends) == 2:
                (a, b), (c, d) = ends["p"], ends["n"]
                total += 25.0 if cross(a, b, c, d) else 0.0
                total += 0.5 * abs(math.hypot(a[0] - b[0], a[1] - b[1]) - math.hypot(c[0] - d[0], c[1] - d[1]))
        return total
    unit_of = {r: "/".join(u) for u in units for r in u}
    moved = set()
    for turn in range(3):
        changed = False
        for u in units:
            if time.time() > end:
                break
            mine = pads(u)
            ids = {of[m[0]][0] for m in mine}
            others = [(*o, unit_of.get(o[3], o[3]), pb._is_connector(fps[o[3]])) for r in nets if r not in u and nets[r] for o in pads([r]) if of[o[0]][0] in ids]
            # parts that only hang on one line (a pull-up, a test point) don't decide
            others = [o for o in others if "/" in o[4] or {k for q in others if q[3] == o[3] for k in [of[q[0]][1]]} == {"p", "n"}]
            if not others:
                continue
            guard, side = len(u) == 1 and (u[0][0] == "D" or pb_guard(pb, fps[u[0]])), fps[u[0]].GetLayer()
            solid = [pb._box(f) for r, f in fps.items() if r not in u and (f.GetLayer() == side or any(q.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH) for q in f.Pads()))]
            home = [where(r) for r in u]
            now = cost(mine, others, guard)
            best = (now - 1.0, None)                         # only when it is clearly better
            xs, ys = [o[1] for o in others], [o[2] for o in others]
            X0, X1, Y0, Y1 = max(1.0, min(xs) - 5), min(pb.BOARD_WH[0] - 1, max(xs) + 5), max(1.0, min(ys) - 5), min(pb.BOARD_WH[1] - 1, max(ys) + 5)
            for rot in (0, 90, 180, 270):
                for r in u:
                    pb.put(fps[r], 0, 0, rot)
                size = [pb._box(fps[r]) for r in u]
                shapes = [[(0.0, 0.0)]]
                if len(u) == 2:                              # side by side, across the direction of the parts
                    d = (size[0][3] - size[0][1] if rot % 180 == 0 else size[0][2] - size[0][0]) + 0.1
                    step = (0.0, d) if rot % 180 == 0 else (d, 0.0)
                    shapes = [[(-step[0] / 2, -step[1] / 2), (step[0] / 2, step[1] / 2)], [(step[0] / 2, step[1] / 2), (-step[0] / 2, -step[1] / 2)]]
                base = [pads([r]) for r in u]
                for shape in shapes:
                    rel = [(n, x + dx, y + dy, r) for ps, (dx, dy) in zip(base, shape) for n, x, y, r in ps]
                    bx = [min(b[0] + d[0] for b, d in zip(size, shape)), min(b[1] + d[1] for b, d in zip(size, shape)),
                          max(b[2] + d[0] for b, d in zip(size, shape)), max(b[3] + d[1] for b, d in zip(size, shape))]
                    y = Y0
                    while y <= Y1:
                        x = X0
                        while x <= X1:
                            if bx[0] + x > 0.6 and bx[1] + y > 0.6 and bx[2] + x < pb.BOARD_WH[0] - 0.6 and bx[3] + y < pb.BOARD_WH[1] - 0.6 and not any(
                                    bx[0] + x - gap < s[2] and s[0] < bx[2] + x + gap and bx[1] + y - gap < s[3] and s[1] < bx[3] + y + gap for s in solid):
                                v = cost([(n, a + x, b + y, r) for n, a, b, r in rel], others, guard)
                                if v < best[0]:
                                    best = v, [(x + d[0], y + d[1], rot) for d in shape]
                            x += 0.5
                        y += 0.5
            for r, p in zip(u, best[1] or home):
                pb.put(fps[r], *p)
            if best[1]:
                moved |= set(u)
                changed = True
        if not changed:
            break
    return sorted(moved)


def pb_guard(pb, fp):
    from pcb_placer import GUARD
    return bool(GUARD.match(fp.GetValue() or ""))


# ------------------------------------------------------------ measuring the finished board
def _ground_below(board, layer, ground):
    """The filled copper of the ground plane next to this outer layer, or None when that layer is no ground plane."""
    n = board.GetCopperLayerCount()
    if n == 2:
        want = pcbnew.B_Cu if layer == pcbnew.F_Cu else pcbnew.F_Cu
    elif layer == pcbnew.F_Cu:
        want = pcbnew.In1_Cu
    elif layer == pcbnew.B_Cu and n >= 6:
        want = board.GetLayerID(f"In{n - 2}.Cu")
    else:
        return None
    for i in range(board.GetAreaCount()):
        z = board.GetArea(i)
        if not z.GetIsRuleArea() and z.GetNetname() == ground and z.IsOnLayer(want) and not z.IsTeardropArea() and z.GetFilledPolysList(want).OutlineCount():
            return z.GetFilledPolysList(want)
    return None


def _points(t, step=0.2):
    a, b = t.GetStart(), t.GetEnd()
    n = max(1, int(to(t.GetLength()) / step))
    return [(a.x + (b.x - a.x) * (i + 0.5) / n, a.y + (b.y - a.y) * (i + 0.5) / n) for i in range(n)]


def measure(pb, board, plan, drawn=(), ground="GND"):
    """What came out of it: {"lines": [text for the report], "faults": [text], "pairs": [numbers]}. faults make a board not ready."""
    lines, faults, numbers, below = [], [], [], {}
    tracks, vias = {}, {}
    for t in board.GetTracks():
        (vias if t.GetClass() == "PCB_VIA" else tracks).setdefault(t.GetNetname(), []).append(t)
    def holes(ts):
        """mm of track without the ground plane under it"""
        bad = 0.0
        for t in ts:
            L = t.GetLayer()
            if L not in below:
                below[L] = _ground_below(board, L, ground)
            pts = _points(t)
            miss = sum(1 for p in pts if below[L] is None or not below[L].Contains(pcbnew.VECTOR2I(int(p[0]), int(p[1]))))
            bad += to(t.GetLength()) * miss / len(pts)
        return bad
    total = lambda ts: sum(to(t.GetLength()) for t in ts)
    done = {(d["p"], d["n"]): d for d in drawn}
    for c in plan.get("pairs") or []:
        name, tp, tn = f"{c['p']}/{c['n']}", tracks.get(c["p"], []), tracks.get(c["n"], [])
        own = [[t for t in ts if t.IsLocked()] for ts in (tp, tn)]              # the pair itself; the rest are branches to other pads
        d = done.get((c["p"], c["n"])) or {}
        whole = bool(d.get("legs")) and d.get("drawn") == d.get("legs")
        a, b = (own if d.get("drawn") else (tp, tn))
        lp, ln = total(a), total(b)
        together = 0.0
        want = mm(c["width"] + c["gap"])
        for t in a:
            pts = _points(t)
            ok = sum(1 for p in pts if any(u.GetLayer() == t.GetLayer() and abs(pb._seg_dist(p, p, (u.GetStart().x, u.GetStart().y), (u.GetEnd().x, u.GetEnd().y)) - want) < 0.1 * want for u in b))
            together += to(t.GetLength()) * ok / len(pts)
        n_via = len(vias.get(c["p"], [])) + len(vias.get(c["n"], []))
        gap_below = holes(a + b)
        share = together / lp if lp else 0.0
        wrong, hint = [], []
        if not lp or not ln:
            wrong.append("not routed")
        else:
            apart = lp - together
            if not whole:
                wrong += d.get("open") or ["the router drew it, not as a pair"]
            elif c["ohm"] and share < 0.5 and apart > 8.0:
                hint.append(f"only {share:.0%} side by side: the parts of this pair leave little room between them")
            if abs(lp - ln) > c["skew"]:
                wrong.append(f"lengths differ by {abs(lp - ln):.1f} mm, {c['skew']:g} mm is allowed")
            if d.get("past"):
                hint.append(f"the pair runs past {', '.join(d['past'])} and short branches go there; turned, so that the pair can run through it, would be better")
            if c["ohm"] and gap_below > max(2.0, 0.04 * (lp + ln)) and board.GetCopperLayerCount() > 1:
                wrong.append(f"{gap_below:.1f} mm of track has no solid ground under it")
            if c["ohm"] and c["real"] and abs(c["real"] / c["ohm"] - 1) > 0.1:
                wrong.append(f"{c['real']:g} ohm instead of {c['ohm']:g}")
        text = f"{name} ({c['what']}" + (f", {c['ohm']:g} ohm" if c["ohm"] else "") + f"): {lp:.1f} / {ln:.1f} mm, {share:.0%} side by side, {n_via} vias"
        lines.append(("WARNING pair " if wrong else "pair ") + text + (": " + "; ".join(wrong + hint) if wrong or hint else ", ok"))
        if wrong and c["must"]:
            faults.append(f"{name}: " + "; ".join(wrong))
        numbers.append({"p": c["p"], "n": c["n"], "mm": [round(lp, 2), round(ln, 2)], "together": round(share, 2), "vias": n_via, "no_ground_mm": round(gap_below, 1), "ok": not wrong})
    for c in plan.get("singles") or []:
        ts = tracks.get(c["net"], [])
        L = total(ts)
        off = sum(to(t.GetLength()) for t in ts if abs(to(t.GetWidth()) - c["width"]) > 0.1 * c["width"])
        gone, wrong = holes(ts), []
        if not L:
            wrong.append("not routed")
        if off > 2.0:
            wrong.append(f"{off:.1f} mm of track does not have the width {c['width']:g} mm")
        if gone > max(2.0, 0.08 * L):
            wrong.append(f"{gone:.1f} mm of track has no solid ground under it")
        if abs(c["real"] / c["ohm"] - 1) > 0.1:
            wrong.append(f"{c['real']:g} ohm instead of {c['ohm']:g}")
        lines.append(("WARNING " if wrong else "") + f"line {c['net']} ({c['ohm']:g} ohm): {L:.1f} mm, {len(vias.get(c['net'], []))} vias" + (": " + "; ".join(wrong) if wrong else ", ok"))
        if wrong:
            faults.append(f"{c['net']} ({c['ohm']:g} ohm): " + "; ".join(wrong))
    return {"lines": lines, "faults": faults, "pairs": numbers}


def net_classes(board, plan):
    """KiCad's own net classes with the widths and gaps, so the pair tools and the board setup in KiCad show the same values."""
    ns, n = board.GetDesignSettings().m_NetSettings, 0
    base = ns.GetDefaultNetclass()
    least = board.GetDesignSettings().m_MinClearance
    if 0 < least < base.GetClearance():                      # small boards: KiCad's own 0.2 mm would call the pins of fine chips faults; the board house's value counts
        base.SetClearance(least)
    made = {}
    for c in (plan.get("pairs") or []) + [{**s, "gap": None} for s in plan.get("singles") or []]:
        name = (f"{'PAIR' if c['gap'] else 'LINE'}_{c['ohm']:g}R" if c["ohm"] else "PAIR") + f"_{c['width']:g}".replace(".", "p")
        if name not in made:
            k = pcbnew.NETCLASS(name)
            k.SetClearance(min(base.GetClearance(), mm(c["gap"] - 0.002)) if c["gap"] else base.GetClearance())     # against other nets KiCad takes the larger one of the two classes
            k.SetTrackWidth(mm(c["width"]))
            k.SetViaDiameter(base.GetViaDiameter())
            k.SetViaDrill(base.GetViaDrill())
            if c["gap"]:
                k.SetDiffPairWidth(mm(c["width"]))
                k.SetDiffPairGap(mm(c["gap"]))
            ns.SetNetclass(name, k)
            made[name] = k
        for net in (c["p"], c["n"]) if c["gap"] else (c["net"],):
            ns.SetNetclassPatternAssignment(net, name)
            n += 1
    return n
