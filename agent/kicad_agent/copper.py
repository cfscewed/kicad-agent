"""Voltage drop and hot spots on the finished copper (plan-fix v1.11). Runs in the KiCad container on the build server, needs numpy.

run(board, copper) takes a loaded board (zones filled) and spec["board"]["layout"]["copper"] made by power_tree.py. For every supply net the
copper is turned into a net of resistors: tracks (cut where another one joins), vias, and the filled areas as a fine grid. The currents of the
power tree then flow from the source pads to the loads. Returns {"nets": [...], "warnings": [...], "text": ...}.
The ground return is not included: the boards have a ground plane, where the drop is far smaller."""
import math

import numpy as np
import pcbnew

from power_tree import track_amps, volts

RHO = 1.72e-5 * 1.1                     # ohm mm, copper at about 45 C
CELLS = 40000                           # grid cells for one net at most
PLATING = 0.018                         # mm of copper in a via


def _mm(v):
    return v / 1e6


def _fill_rows(points, x0, y0, step, nx, ny):
    """Cells whose centre is inside a closed outline (even-odd rule)."""
    p = np.asarray(points, float)
    q = np.roll(p, -1, axis=0)
    marks = np.zeros((ny, nx + 1), int)
    for (ax, ay), (bx, by) in zip(p, q):
        if ay == by:
            continue
        lo, hi = min(ay, by), max(ay, by)
        r0, r1 = max(0, math.ceil((lo - y0) / step - 0.5)), min(ny - 1, math.ceil((hi - y0) / step - 0.5) - 1)
        if r1 < r0:
            continue
        rows = np.arange(r0, r1 + 1)
        x = ax + (y0 + (rows + 0.5) * step - ay) * (bx - ax) / (by - ay)
        c = np.clip(np.ceil((x - x0) / step - 0.5).astype(int), 0, nx)
        np.add.at(marks, (rows, c), 1)
    return np.cumsum(marks, axis=1)[:, :nx] % 2 == 1


class Net:
    def __init__(self, board, name, thick):
        self.board, self.name, self.thick = board, name, thick
        self.a, self.b, self.r, self.what = [], [], [], []
        self.n, self.spots, self.grids = 0, {}, {}                   # spots: layer -> [(x, y, reach, node)]
        self.pads = {}
        self.build()

    def node(self):
        self.n += 1
        return self.n - 1

    def join(self, a, b, r, what=None):
        if a != b:
            self.a.append(a), self.b.append(b), self.r.append(max(r, 1e-7)), self.what.append(what)

    def build(self):
        code = self.board.FindNet(self.name).GetNetCode()
        layers = [L for L in self.board.GetEnabledLayers().CuStack()]
        zones = [z for z in self.board.Zones() if z.GetNetCode() == code and not z.GetIsRuleArea()]
        self._grids(zones, layers)
        rects = []
        for fp in self.board.GetFootprints():
            for p in fp.Pads():
                if p.GetNetCode() != code:
                    continue
                k = self.node()
                self.pads.setdefault((fp.GetReference(), str(p.GetNumber())), []).append(k)
                bb = p.GetBoundingBox()
                box = (_mm(bb.GetLeft()), _mm(bb.GetTop()), _mm(bb.GetRight()), _mm(bb.GetBottom()))
                on = [L for L in layers if p.IsOnLayer(L)]
                rects.append((box, on, k))
                for L in on:
                    self._to_grid(L, box, k)
        tracks, vias = [], []
        for t in self.board.GetTracks():
            if t.GetNetCode() == code:
                (vias if t.GetClass() == "PCB_VIA" else tracks).append(t)
        dots = {L: [] for L in layers}
        for v in vias:
            x, y, d = _mm(v.GetPosition().x), _mm(v.GetPosition().y), _mm(v.GetDrillValue())
            size = d + 0.15
            ends = {}
            for i, L in enumerate(layers):
                if not v.IsOnLayer(L):
                    continue
                k = ends[i] = self.node()
                dots[L].append((x, y, size / 2, k))
                self._to_grid(L, (x - size / 2, y - size / 2, x + size / 2, y + size / 2), k)
                for box, on, pk in rects:
                    if L in on and box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                        self.join(k, pk, 1e-6)
            idx = sorted(ends)
            for i, j in zip(idx, idx[1:]):
                self.join(ends[i], ends[j], RHO * 1.6 * (j - i) / max(1, len(layers) - 1) / (math.pi * d * PLATING), ("via", x, y, d))
        for L in layers:
            self._tracks(L, [t for t in tracks if t.GetLayer() == L], dots[L], [(b, k) for b, on, k in rects if L in on])

    def _grids(self, zones, layers):
        shapes, area = {}, 0
        for z in zones:
            for L in layers:
                if z.IsOnLayer(L):
                    ps = z.GetFilledPolysList(L)
                    area += ps.Area() / 1e12
                    for i in range(ps.OutlineCount()):
                        o = ps.Outline(i)
                        shapes.setdefault(L, []).append([(_mm(o.CPoint(k).x), _mm(o.CPoint(k).y)) for k in range(o.PointCount())])
        self.step = s = max(0.12, math.sqrt(area / CELLS)) if area else 0.12
        for L, outs in shapes.items():
            pts = np.concatenate([np.asarray(o) for o in outs])
            x0, y0 = pts.min(axis=0) - s
            nx, ny = (int(v) for v in np.ceil((pts.max(axis=0) - (x0, y0)) / s) + 1)
            on = np.zeros((ny, nx), bool)
            for o in outs:
                on |= _fill_rows(o, x0, y0, s, nx, ny)
            ids = np.full((ny, nx), -1)
            k = int(on.sum())
            ids[on] = np.arange(self.n, self.n + k)
            self.n += k
            self.grids[L] = (ids, x0, y0)
            sheet = RHO / self.thick(L)
            for a, b in ((ids[:, :-1], ids[:, 1:]), (ids[:-1], ids[1:])):
                m = (a >= 0) & (b >= 0)
                self.a += a[m].tolist()
                self.b += b[m].tolist()
                self.r += [sheet] * int(m.sum())
                self.what += [None] * int(m.sum())

    def _cells(self, L, box):
        if L not in self.grids:
            return []
        ids, x0, y0 = self.grids[L]
        s = self.step
        c0, r0 = max(0, int((box[0] - x0) / s - 0.5)), max(0, int((box[1] - y0) / s - 0.5))
        c1, r1 = int((box[2] - x0) / s + 0.5), int((box[3] - y0) / s + 0.5)
        if c1 < 0 or r1 < 0:
            return []
        part = ids[r0:r1 + 1, c0:c1 + 1]
        return part[part >= 0].tolist()

    def _to_grid(self, L, box, k):
        """Solid copper: every cell under a pad or via has its voltage."""
        for c in self._cells(L, box):
            self.join(k, c, 1e-5)

    def _tracks(self, L, tracks, dots, pads):
        lines = []
        for t in tracks:
            a, b = t.GetStart(), t.GetEnd()
            lines.append((_mm(a.x), _mm(a.y), _mm(b.x), _mm(b.y), _mm(t.GetWidth())))
        spots = {}
        def at(x, y):
            key = (round(x, 2), round(y, 2))
            if key not in spots:
                spots[key] = self.node()
            return spots[key]
        ends = {}
        for x1, y1, x2, y2, w in lines:
            for x, y in ((x1, y1), (x2, y2)):
                ends[at(x, y)] = (x, y, w / 2)
        for k, (x, y, r) in ends.items():
            for bx, pk in pads:
                if bx[0] - 0.01 <= x <= bx[2] + 0.01 and bx[1] - 0.01 <= y <= bx[3] + 0.01:
                    self.join(k, pk, 1e-6)
            for vx, vy, vr, vk in dots:
                if math.hypot(vx - x, vy - y) <= vr + r:
                    self.join(k, vk, 1e-6)
        dens = RHO / self.thick(L)
        stops = [(x, y, r, k) for k, (x, y, r) in ends.items()] + [(x, y, r, k) for x, y, r, k in dots]
        P = np.array([s[:3] for s in stops]) if stops else np.zeros((0, 3))
        for x1, y1, x2, y2, w in lines:
            length = math.hypot(x2 - x1, y2 - y1)
            if length < 1e-3:
                continue
            ux, uy = (x2 - x1) / length, (y2 - y1) / length
            s, off = (P[:, 0] - x1) * ux + (P[:, 1] - y1) * uy, np.abs((P[:, 1] - y1) * ux - (P[:, 0] - x1) * uy)
            here = np.nonzero((s > 0.01) & (s < length - 0.01) & (off <= w / 2 + 0.01))[0]
            cut = [(0.0, at(x1, y1))] + sorted((float(s[i]), stops[i][3]) for i in here) + [(length, at(x2, y2))]
            fine = []
            for (sa, ka), (sb, kb) in zip(cut, cut[1:]):             # pieces of 0.5 mm, so that a track can feed the copper it runs through
                m = max(1, math.ceil((sb - sa) / 0.5)) if L in self.grids else 1
                prev = ka
                for i in range(1, m + 1):
                    k = kb if i == m else self.node()
                    fine.append((sa + (sb - sa) * i / m, k))
                    self.join(prev, k, dens * max((sb - sa) / m, 1e-4) / w, ("track", x1 + ux * (sa + sb) / 2, y1 + uy * (sa + sb) / 2, w, L))
                    prev = k
            for d, k in [(0.0, cut[0][1])] + fine:
                x, y = x1 + ux * d, y1 + uy * d
                h = max(0.0, w / 2 - self.step / 2)
                self._to_grid(L, (x - h, y - h, x + h, y + h), k)

    def solve(self, sources, loads):
        """Volts below the source at every node, for the nodes that are connected to it. loads: {node: A}."""
        a, b, g = np.array(self.a), np.array(self.b), 1 / np.array(self.r)
        lab = np.zeros(self.n, bool)
        lab[list(sources)] = True
        while True:                                                  # what is connected to the source at all
            new = lab.copy()
            np.logical_or.at(new, a, lab[b])
            np.logical_or.at(new, b, new[a])
            if (new == lab).all():
                break
            lab = new
        fixed = np.zeros(self.n, bool)
        fixed[list(sources)] = True
        rhs = np.zeros(self.n)
        for k, i in loads.items():
            if lab[k]:
                rhs[k] += i
        use = lab & ~fixed
        diag = np.bincount(a, g, self.n) + np.bincount(b, g, self.n)
        diag[diag == 0] = 1
        def times(v):
            d = g * (v[a] - v[b])
            return np.where(use, np.bincount(a, d, self.n) - np.bincount(b, d, self.n), 0)
        x = np.zeros(self.n)
        r = np.where(use, rhs, 0)
        z = r / diag
        p, rz, goal = z.copy(), r @ z, 1e-7 * (np.abs(rhs).sum() or 1)
        for i in range(20000):
            if np.abs(r).max() < goal:
                break
            q = times(p)
            pq = p @ q
            if pq <= 0:
                break
            al = rz / pq
            x += al * p
            r -= al * q
            z = r / diag
            rz, old = r @ z, rz
            p = z + rz / old * p
        amps = np.abs(g * (x[a] - x[b]))
        return x, lab, amps


def run(board, copper, say=None):
    stack = copper.get("stack") or {}
    outer, inner = (stack.get("outer_um") or 35.0) / 1000, (stack.get("inner_um") or 15.2) / 1000
    thick = lambda L: outer if L in (pcbnew.F_Cu, pcbnew.B_Cu) else inner
    out, warn = [], []
    for name, f in sorted((copper.get("flow") or {}).items()):
        info = board.FindNet(name)
        if info is None or not f.get("in") or not f.get("out"):
            continue
        net = Net(board, name, thick)
        src = {k for ref, pins, _ in f["in"] for p in pins for k in net.pads.get((ref, p), [])}
        loads, who = {}, {}
        for ref, pins, amps in f["out"]:
            ks = [k for p in pins for k in net.pads.get((ref, p), [])]
            for k in ks:
                loads[k] = loads.get(k, 0) + amps / len(ks)
            if ks and not set(ks) & src:
                who[ref] = (ks, amps)
        if not src or not who:
            continue
        x, lab, amps = net.solve(src, {k: v for k, v in loads.items() if k not in src})
        drop = {ref: max(float(x[k]) for k in ks if lab[k]) for ref, (ks, _) in who.items() if any(lab[k] for k in ks)}
        cut = sorted(ref for ref, (ks, _) in who.items() if not all(lab[k] for k in ks))
        hot = {}
        for i, w in enumerate(net.what):
            if w is None or amps[i] < 0.05:
                continue
            if w[0] == "via":
                top = track_amps(math.pi * w[3], PLATING * 1000)
            else:
                top = track_amps(w[3], thick(w[4]) * 1000, inner=w[4] not in (pcbnew.F_Cu, pcbnew.B_Cu))
            if amps[i] > 1.3 * top and amps[i] / top > hot.get("x", 0):
                hot = {"x": float(amps[i] / top), "what": w[0], "at": [round(w[1], 2), round(w[2], 2)], "size": round(w[3], 3), "amps": round(float(amps[i]), 2), "ok": round(top, 2)}
        total = sum(a for _, a in who.values())
        worst = max(drop, key=drop.get) if drop else None
        row = {"net": name, "amps": round(total, 3), "from": f["in"][0][0], "worst": worst, "drop_mv": round(1000 * drop[worst], 1) if worst else None,
               "drops_mv": {r: round(1000 * v, 1) for r, v in sorted(drop.items(), key=lambda q: -q[1])[:8]}, "not_reached": cut}
        if hot:
            row["hot"] = hot
            warn.append(f"{name}: {hot['amps']:g} A through a {hot['what']} of {hot['size']:g} mm at {hot['at'][0]:g}, {hot['at'][1]:g}, good for {hot['ok']:g} A")
        v = volts(name)
        limit = max(0.05, 0.02 * v) if v else 0.1
        if worst and drop[worst] > limit:
            warn.append(f"{name}: {1000 * drop[worst]:.0f} mV lost between {row['from']} and {worst} at {total:.2f} A (want under {1000 * limit:.0f} mV)")
        out.append(row)
    low = max(out, key=lambda r: r["drop_mv"] or 0) if out else None
    text = f"voltage drop checked on {len(out)} supplies" + (f", the largest is {low['drop_mv']:g} mV on {low['net']}" if low and low["drop_mv"] else "") if out else "no supply with a known source and load"
    if say:
        say(text + (f", {len(warn)} to look at" if warn else ""))
    return {"nets": out, "warnings": warn, "text": text}


if __name__ == "__main__":                                          # copper.py BOARD SPEC: for a board that exists
    import json
    import sys
    print(json.dumps(run(pcbnew.LoadBoard(sys.argv[1]), json.load(open(sys.argv[2], encoding="utf-8")))))
