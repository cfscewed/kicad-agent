"""Placement for boards with several modules (plan-fix v1.6). Pure geometry, no pcbnew.

1. clusters   every IC gets its own parts: decoupling caps at its supply pins, then the parts on its signal nets.
              Copied modules (RADIO_B from RADIO_A) get the same arrangement.
2. floor plan clusters and edge connectors are arranged together (annealing on wire length; RF nets count most,
              switching converters keep away from RF).
3. clean-up   parts that still overlap move, then every part is tried at better spots near where it stands.

part = {"ref", "module", "value", "lib", "fp", "geo": {rot: (box, pads)}, "datum": {rot: d or None}, "fixed": (x, y, rot) or None}
box = (x0, y0, x1, y1), pads = [(number, net, x, y, w, h)], both relative to the part's position at that rotation.
datum = distance from the part's position to the board edge (edge-mount connectors), for the rotation facing out.
"""
import math
import random
import re

GAP = 0.6            # mm between courtyards
CLUSTER_GAP = 1.6    # mm between clusters
FAN_OUT = 3.0                    # mm round the pins of a chip with 24 pins or more
FIDUCIAL = 2.0        # the MARGIN of pcb_build.add_fiducials
STEP = 0.25           # mm, cell size for packing blocks by their shape
EDGE = 1.0           # mm from courtyards to the board edge
CELL = 4.0
TINY = False


def tiny():
    """Small 6-layer boards (under 900 mm2): less room between courtyards, blocks close together, parts up to 0.5 mm from the edge."""
    global GAP, CLUSTER_GAP, FAN_OUT, EDGE, TINY
    GAP, CLUSTER_GAP, FAN_OUT, EDGE, TINY = 0.4, 1.2, 2.0, 0.5, True


GND = re.compile(r"^(GND|AGND|DGND|PGND|VSS)\w*$", re.I)


SMALL_COAX = re.compile(r"U\.?FL|MHF|MCRF|W\.?FL", re.I)          # small sockets for a cable: a row on one board edge, evenly spaced


GUARD = re.compile(r"^(SM[ABCF]J?\d|SMF\d|P[46]KE|P4SMA|1\.5KE|USBLC|PESD|ESD|TPD\d+[ES]|NUP\d|SM712|PRTR|SP05|SP30|CDSOT|RCLAMP|SRV05|IP4\d{3}|LESD)", re.I)


def guards(parts, connectors, skip=()):
    """Surge and ESD parts and the connector each one protects: {part: (connector, net)} (plan-fix v1.7).
    parts = {ref: (value, module, {pin: net})}; only a part that shares a net directly with a connector counts."""
    out = {}
    for r, (value, module, pins) in parts.items():
        if kind(r) not in ("D", "U", "IC", "TVS", "Z") or not GUARD.match(str(value).strip()):
            continue
        mine = {n for n in pins.values() if n and not GND.match(n) and n not in skip}
        best = None
        for c in connectors:
            nets = set(parts[c][2].values())
            both = mine & nets
            if both:
                k = (len(both), parts[c][1] == module, -len(parts[c][2]), c)
                if best is None or k > best[0]:
                    best = k, c, sorted(both, key=lambda n: (bool(re.match(r"^(VBUS|V\w*|\+?\d+V\d*)$", n)), n))[0]
        if best:
            out[r] = best[1:]
    return out


def ref_key(ref):
    m = re.match(r"([A-Za-z]+)(\d*)", ref)
    return (m.group(1), int(m.group(2) or 0)) if m else (ref, 0)


def farad(value):
    m = re.match(r"\s*([\d.]+)\s*([pnuµμm]?)F", str(value), re.I)
    return float(m.group(1)) * {"p": 1e-12, "n": 1e-9, "m": 1e-3, "": 1.0}.get(m.group(2).lower(), 1e-6) if m else 0.0


def ohm(value):
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(m|k|M|R|Ω|ohm)?(\d*)", str(value))
    if not m:
        return 1e9
    v = float(m.group(1) + ("." + m.group(3) if m.group(2) in ("R", "k", "M") and m.group(3) else ""))
    return v * {"m": 1e-3, "k": 1e3, "M": 1e6}.get(m.group(2) or "", 1.0)


def p_conn(p):
    return p["lib"].startswith(("Connector", "TerminalBlock"))


def kind(ref):
    return re.match(r"[A-Za-z]*", ref).group(0).upper()


class Grid:
    """Occupied rectangles with a bucket index."""
    def __init__(self):
        self.r, self.b = {}, {}

    def _cells(self, r):
        for i in range(int(math.floor(r[0] / CELL)), int(math.floor(r[2] / CELL)) + 1):
            for j in range(int(math.floor(r[1] / CELL)), int(math.floor(r[3] / CELL)) + 1):
                yield i, j

    def add(self, key, r):
        self.r[key] = r
        for c in self._cells(r):
            self.b.setdefault(c, set()).add(key)

    def drop(self, key):
        r = self.r.pop(key, None)
        if r:
            for c in self._cells(r):
                self.b[c].discard(key)

    def hit(self, r, gap):
        q = (r[0] - gap + 1e-6, r[1] - gap + 1e-6, r[2] + gap - 1e-6, r[3] + gap - 1e-6)
        for c in self._cells(q):
            for k in self.b.get(c, ()):
                o = self.r[k]
                if q[0] < o[2] and o[0] < q[2] and q[1] < o[3] and o[1] < q[3]:
                    return True
        return False


SIDES = {"bottom": 0, "right": 1, "top": 2, "left": 3}


class Placer:
    def __init__(self, parts, width, height, power=(), keep=(), seed=1, log=None, hints=None, heavy=()):
        self.P = {p["ref"]: p for p in parts}
        self.order = [p["ref"] for p in parts]
        self.seq = {p["ref"]: p.get("seq", i) for i, p in enumerate(parts)}      # the order of the brief: a capacitor stands after its chip
        self.W, self.H = width, height
        self.keep = list(keep)
        self.rng = random.Random(seed)
        self.log = log or (lambda s: None)
        self.nets = {}                                       # net -> refs
        for p in parts:
            for n in {q[1] for q in p["geo"][0][1] if q[1]}:
                self.nets.setdefault(n, []).append(p["ref"])
        self.power = {n for n in self.nets if n in set(power) and not GND.match(n)}
        self.power |= {n for n, r in self.nets.items() if len(r) > 9 and not GND.match(n)}
        self.rf = self.rf_nets()
        self.clock = self.clock_nets()
        self.hints = hints or {}                             # the layout plan: what the language model (or the user) asked for
        kinds = {n: k for n, k in (self.hints.get("nets") or {}).items() if n in self.nets and not GND.match(n)}
        self.rf |= {n for n, k in kinds.items() if k == "rf" and n not in self.power}
        self.clock |= {n for n, k in kinds.items() if k == "clock" and n not in self.power}
        self.weight = {n: 0.0 if GND.match(n) else (1.0 if len(self.nets[n]) <= 4 else 0.12) if n in self.power else 3.0 if n in self.rf else 2.5 if n in self.clock else 1.0 for n in self.nets}
        self.path = {n for n in heavy if n in self.nets and len([r for r in self.nets[n] if kind(r) not in ("C", "TP")]) <= 4 and not GND.match(n)}
        for n in heavy:                                      # the supply path: short, although only two or three parts are on it (plan-fix v1.7)
            if n in self.nets and len(self.nets[n]) <= 6 and n not in self.rf:
                self.weight[n] = max(self.weight[n], 2.5)
        for n, k in kinds.items():
            self.weight[n] = {"high_current": 1.5, "sensitive": 2.0, "slow": 0.4}.get(k, self.weight[n])
        self.near = {}                                       # ref -> [(other ref, pad index of it or None, weight)]
        for i, h in enumerate(self.hints.get("near") or []):
            to, _, num = str(h.get("to", "")).partition(".")
            if h.get("ref") in self.P and to in self.P and to != h["ref"]:
                k = next((j for j, q in enumerate(self.P[to]["geo"][0][1]) if num and q[0] == num), None)
                self.near.setdefault(h["ref"], []).append((to, k, i))
                self.weight[f"~{i}"] = 4.0
        table = {r: (p["value"], p["module"], {q[0]: q[1] for q in p["geo"][0][1]}) for r, p in self.P.items()}
        self.guard = guards(table, [r for r in self.order if kind(r) == "J" and p_conn(self.P[r])], {"3V3"})
        for i, (r, (c, net)) in enumerate(self.guard.items()):      # surge and ESD parts stand right behind their connector
            if self.P[r]["fixed"] or r in self.near:
                continue
            k = next(j for j, q in enumerate(self.P[c]["geo"][0][1]) if q[1] == net)
            self.near[r] = [(c, k, 1000 + i)]
            self.weight[f"~{1000 + i}"] = 9.0
        self.low = {r for r in self.order if self.goes_low(r)}   # parts for the bottom side
        for r in self.low:
            self.P[r]["high"], self.P[r]["geo"] = self.P[r]["geo"], self.P[r]["low"]
        self.area_of = {}                                    # ref -> (-1 left / 1 right / 0, -1 top / 1 bottom / 0), a place on the board
        for name, where in sorted((self.hints.get("areas") or {}).items(), key=lambda t: t[0] in self.P):      # a single part wins over its module
            at = ((" right" in f" {where}") - (" left" in f" {where}"), (" bottom" in f" {where}") - (" top" in f" {where}"))
            for r, p in self.P.items():
                if at != (0, 0) and (r == name or p.get("module") == name):
                    self.area_of[r] = at
                    if r == name and self.is_edge(r) and r not in (self.hints.get("edges") or {}):
                        self.hints = {**self.hints, "edges": {**(self.hints.get("edges") or {}), r: where.split()[0]}}
        # many connectors wanted on the top or bottom edge: the fiducials stand on the left and right edge instead
        self.fid_side = sum(v in ("top", "bottom") for v in (self.hints.get("edges") or {}).values()) >= 3
        self.pos = {}                                        # ref -> (x, y, rot)
        self.pin = {}                                        # decap ref -> (ic ref, pad index)
        self.first, self.ways = set(), {}                    # crystals and their parts: placed first, then left alone

    # -------------------------------------------------- which side
    def goes_low(self, ref):
        """Decoupling capacitors and small support parts (up to 0805) go on the bottom. Chips, connectors and everything else
        stay on top, and so do RF and clock parts, capacitors under 1 nF and the parts of a switching converter."""
        p = self.P[ref]
        if p.get("flip"):
            return True
        if not p.get("low") or kind(ref) not in ("C", "R", "FB") or len(p["geo"][0][1]) != 2 or self.area(ref) > 7.2:
            return False
        if ref in (self.hints.get("top") or ()):
            return False
        nets = self.part_nets(ref)
        if nets & (self.rf | self.clock):
            return False
        if ref in (self.hints.get("bottom") or ()):
            return True
        m = re.match(r"\s*([\d.]+)\s*pF", p["value"], re.I)
        if kind(ref) == "C" and m and float(m.group(1)) < 1000:
            return False
        return not nets & self.switching()

    def switching(self):
        """Nets of switching converters: the two ends of each big inductor and the other nets of the chip that drives it."""
        if not hasattr(self, "_sw"):
            self._sw = set()
            self.switch_nets = set()                         # between a converter chip and its inductor
            for r in self.order:
                if kind(r) == "L" and self.area(r) > 20:
                    for n in self.part_nets(r):
                        self._sw.add(n)
                        if n in self.power:
                            continue
                        for u in self.nets[n]:
                            if kind(u) in ("U", "IC"):
                                self.switch_nets.add(n)
                                self._sw |= {x for x in self.part_nets(u) if x not in self.power and not GND.match(x)}
                                self._swic = getattr(self, "_swic", []) + [u]
        return self._sw

    def grids(self):
        g = (Grid(), Grid())
        for i, k in enumerate(self.keep):
            for h in g:
                h.add(("keep", i), k)
        return g

    def occupy(self, grid, ref):
        """The part on its side, and on the other side its through-hole pads and the vias in its exposed pad."""
        mine, other = (grid[1], grid[0]) if ref in self.low else grid
        mine.add(ref, self.rect(ref))
        x, y, rot = self.pos[ref]
        for i, b in enumerate(self.P[ref].get("through", {}).get(rot, ())):
            other.add((ref, i), (x + b[0], y + b[1], x + b[2], y + b[3]))

    def vacate(self, grid, ref):
        for g in grid:
            g.drop(ref)
        for i in range(max([len(v) for v in self.P[ref].get("through", {}).values()] or [0])):
            for g in grid:
                g.drop((ref, i))

    # -------------------------------------------------- what belongs together
    def part_nets(self, ref):
        return {q[1] for q in self.P[ref]["geo"][0][1] if q[1]}

    def rf_nets(self):
        """Nets reached from a coax connector or antenna, or from any inductor of some nH, through small L, C and R only. So the lines
        between a radio and its amplifier count too (plan-fix v1.7); a net with 1 nF or more to ground is a supply, not a signal."""
        out, fed = set(), set()
        for r, p in self.P.items():
            ns = self.part_nets(r)
            if kind(r) == "C" and any(GND.match(n) for n in ns) and farad(p["value"]) >= 0.9e-9:
                fed |= {n for n in ns if not GND.match(n)}
        front = [n for r, p in self.P.items() if p["lib"].startswith(("Connector_Coaxial", "RF_Antenna"))
                 for n in self.part_nets(r) if not GND.match(n)]
        front += [n for r, p in self.P.items() if kind(r) == "L" and re.match(r"\s*[\d.]+\s*nH", str(p["value"]), re.I)
                  for n in self.part_nets(r) if not GND.match(n)]
        while front:
            n = front.pop()
            if n in out or n in self.power or n in fed or len(self.nets[n]) > 9:
                continue
            out.add(n)
            for r in self.nets[n]:
                if kind(r) in ("L", "C", "FL") or kind(r) == "R" and ohm(self.P[r]["value"]) <= 330:
                    front += [m for m in self.part_nets(r) if not GND.match(m) and m not in out]
        return out

    def clock_nets(self):
        """Crystal and oscillator nets, also behind the series part: they stay short, so the crystal sits at its chip."""
        out = set()
        front = [(n, 0) for r in self.P if kind(r) in ("Y", "X") for n in self.part_nets(r)]
        while front:
            n, d = front.pop()
            if n in out or GND.match(n) or n in self.power or len(self.nets[n]) > 6:
                continue
            out.add(n)
            for r in self.nets[n]:
                if d < 3 and kind(r) in ("L", "C", "R"):
                    front += [(m, d + 1) for m in self.part_nets(r)]
        return out

    def is_edge(self, ref):
        p = self.P[ref]
        return p["lib"].startswith(("Connector", "TerminalBlock")) and kind(ref) != "TP" \
            and not p["fp"].startswith("Tag-Connect") and not p["fixed"]

    def twins(self):
        """Modules that are copies: {ref in the copy: ref in the original}."""
        mods = {}
        for r in self.order:
            mods.setdefault(self.P[r]["module"], []).append(r)
        names, out, done = list(mods), {}, set()
        def sig(m):
            return [(kind(r), self.P[r]["lib"], self.P[r]["fp"], kind(r) in ("TP", "J") or self.P[r]["value"]) for r in mods[m]]
        sigs = {m: sig(m) for m in names}
        for i, a in enumerate(names):
            if len(mods[a]) < 5 or a in done or not a:
                continue
            for b in names[i + 1:]:
                if b in done or sigs[a] != sigs[b]:
                    continue
                net, ok = {}, True
                for x, y in zip(mods[a], mods[b]):
                    for p, q in zip(self.P[x]["geo"][0][1], self.P[y]["geo"][0][1]):
                        ok &= net.setdefault(p[1], q[1]) == q[1]
                if ok:
                    done.add(b)
                    out.update({y: x for x, y in zip(mods[a], mods[b])})
        return out

    def clusters(self):
        """[[refs]], main IC first. Edge connectors and fixed parts are not in any cluster."""
        alone = {r for r in self.guard if r in self.near and self.near[r][0][2] >= 1000 and kind(r) not in ("U", "IC")}      # goes to its connector, not to a chip
        free = [r for r in sorted(self.order, key=lambda r: self.seq[r]) if not self.is_edge(r) and not self.P[r]["fixed"] and r not in alone]
        mods = {}
        for r in free:
            mods.setdefault(self.P[r]["module"], []).append(r)
        def ics(rs):
            return [r for r in rs if kind(r) in ("U", "IC") and len(self.P[r]["geo"][0][1]) >= 4]
        signal = lambda r: {n for n in self.part_nets(r) if not GND.match(n) and n not in self.power}
        # a module without an IC (matching network) joins the module it shares most signal nets with
        for m in [m for m in mods if not ics(mods[m])]:
            mine = {n for r in mods[m] for n in signal(r)}
            best = max(((len(mine & {n for r in rs for n in signal(r)}), -list(mods).index(k), k)
                        for k, rs in mods.items() if k != m and ics(rs)), default=None)
            if best and best[0]:
                mods[best[2]] += mods.pop(m)
        out = []
        for m, rs in mods.items():
            seeds = ics(rs) or [max(rs, key=lambda r: self.area(r))]
            own = {s: s for s in seeds}
            # ICs of one module that share a small net stay together
            for i, a in enumerate(seeds):
                for b in seeds[i + 1:]:
                    if any(len(self.nets[n]) <= 6 for n in signal(a) & signal(b)):
                        root = own[b]
                        for s in seeds:
                            if own[s] == root:
                                own[s] = own[a]
            left = [r for r in rs if r not in own]
            while left:
                step = {}
                for r in left:
                    c = {}
                    for n in signal(r):
                        for q in self.nets[n]:
                            if q in own:
                                c[own[q]] = c.get(own[q], 0) + 1
                    if c:
                        step[r] = max(c, key=lambda k: (c[k], -abs(ref_key(k)[1] - ref_key(r)[1])))
                if not step:
                    break
                own.update(step)
                left = [r for r in left if r not in own]
            idx = {r: i for i, r in enumerate(rs)}
            for r in left:                                    # power only: the IC on that rail listed last before it
                rails = self.part_nets(r) & self.power
                cand = [s for s in seeds if self.part_nets(s) & rails] or \
                       [s for s in seeds if any(own[q] == own[s] and self.part_nets(q) & rails for q in own)] or seeds
                before = [s for s in cand if idx[s] < idx[r]]
                own[r] = own[before[-1] if before else cand[0]]
            for s in dict.fromkeys(own[s] for s in seeds):
                out.append([s] + sorted((r for r in rs if own[r] == s and r != s), key=lambda r: (self.P[r]["module"], ref_key(r))))
        out += [[r] for r in self.order if r in alone]
        home = {r: c for c in out for r in c}
        for r, hs in self.near.items():                       # a part wanted at another group's chip moves to that group
            to = hs[0][0]
            if r in home and to in home and home[r] is not home[to] and home[r][0] != r:
                home[r].remove(r)
                home[to].append(r)
                home[r] = home[to]
        return out

    # -------------------------------------------------- geometry
    def area(self, ref):
        b = self.P[ref]["geo"][0][0]
        return (b[2] - b[0]) * (b[3] - b[1])

    def rect(self, ref, pos=None):
        x, y, rot = pos or self.pos[ref]
        b = self.P[ref]["geo"][rot][0]
        return (x + b[0], y + b[1], x + b[2], y + b[3])

    def pads(self, ref, pos=None):
        x, y, rot = pos or self.pos[ref]
        return [(q[0], q[1], x + q[2], y + q[3], q[4], q[5]) for q in self.P[ref]["geo"][rot][1]]

    # -------------------------------------------------- one part at its best spot
    def assign_caps(self, refs):
        """Every decoupling cap of a cluster gets a supply pin of an IC of that cluster, smallest value first."""
        ic = [r for r in refs if kind(r) in ("U", "IC", "Y")]
        load, caps = {}, []
        for r in refs:
            ns = self.part_nets(r)
            if kind(r) != "C" or len(ns) != 2 or not any(GND.match(n) for n in ns):
                continue
            rail = next(n for n in ns if not GND.match(n))
            pins = [(u, i) for u in ic for i, q in enumerate(self.P[u]["geo"][0][1])
                    if q[1] == rail and min(q[4], q[5]) < 1.2]
            if pins and (rail in self.power or not self.nets[rail] or len(self.nets[rail]) <= 9):
                caps.append((self.area(r), ref_key(r), r, pins))
        for _, _, r, pins in sorted(caps):
            best = min(pins, key=lambda p: (load.get(p, 0), ref_key(p[0]) if kind(p[0]) == "Y" else ("", 0), p[1]))
            load[best] = load.get(best, 0) + 1
            self.pin[r] = best

    def targets(self, ref, placed_pads):
        """[(pad index, [points], weight)] for the wires of this part."""
        out = []
        pads = self.P[ref]["geo"][0][1]
        pin = self.pin.get(ref)
        single = len(pads) == 1
        for i, q in enumerate(pads):
            n = q[1]
            if not n or GND.match(n):
                continue
            if pin and pin[0] in self.pos and n == self.P[pin[0]]["geo"][0][1][pin[1]][1]:
                t = self.pads(pin[0])[pin[1]]
                out.append((i, [(t[2], t[3])], 4.0 if self.area(ref) < 3 else 2.0))
                continue
            pts = [(x, y) for r, x, y in placed_pads.get(n, ()) if r != ref]
            if pts:
                w = self.weight[n]
                out.append((i, pts, 0.3 * w if single else w))
        for to, k, h in self.near.get(ref, ()):
            if to in self.pos:
                ps = self.pads(to)
                net = ps[k][1] if k is not None else None
                i = next((j for j, q in enumerate(pads) if q[1] and (q[1] == net if net else q[1] in self.part_nets(to))), 0)
                out.append((i, [(ps[k][2], ps[k][3])] if k is not None else [(q[2], q[3]) for q in ps], self.weight[f"~{h}"]))
        return out

    def best_spot(self, ref, placed_pads, grid, centre, inside=None, near=None, gap=None):
        """Cheapest legal (cost, pos) for the part; near = (x, y, radius) limits the search."""
        gap = GAP if gap is None else gap
        tg = self.targets(ref, placed_pads)
        geo = self.P[ref]["geo"]
        if near:
            rings = [(near[2], 0.5)]
        else:
            rings = [(4, 0.4), (9, 0.75), (20, 1.5), (70, 3.0)]
        for R, step in rings:
            cand = []
            for rot in (0, 90, 180, 270):
                if rot not in geo:
                    continue
                pads = geo[rot][1]
                tt = [([(x - pads[i][2], y - pads[i][3]) for x, y in pts], w) for i, pts, w in tg]
                gnd = [(q[2], q[3]) for q in pads if GND.match(q[1] or "")] if len(pads) == 2 and len(tt) == 1 else []
                if near:
                    ox, oy = near[0], near[1]
                elif tt:
                    big = sum(w for _, w in tt)
                    f = [min(p, key=lambda c: abs(c[0] - centre[0]) + abs(c[1] - centre[1])) if len(p) > 1 else p[0] for p, _ in tt]
                    ox, oy = sum(c[0] * w for c, (_, w) in zip(f, tt)) / big, sum(c[1] * w for c, (_, w) in zip(f, tt)) / big
                else:
                    ox, oy = centre
                n = int(R / step)
                for a in range(-n, n + 1):
                    x = ox + a * step
                    for b in range(-n, n + 1):
                        y = oy + b * step
                        c = 0.03 * (abs(x - centre[0]) + abs(y - centre[1]))
                        for p, w in tt:
                            if len(p) == 1:
                                c += w * math.hypot(x - p[0][0], y - p[0][1])
                            else:
                                c += w * min(math.hypot(x - u, y - v) for u, v in p)
                        if gnd:                    # turn the ground pad away from the net
                            i, pts, w = tg[0]
                            gx, gy = x + gnd[0][0], y + gnd[0][1]
                            u, v = min(pts, key=lambda t: abs(t[0] - x) + abs(t[1] - y))
                            c -= 0.4 * w * (math.hypot(gx - u, gy - v) - math.hypot(x + pads[i][2] - u, y + pads[i][3] - v))
                        cand.append((c, x, y, rot))
            cand.sort()
            for c, x, y, rot in cand:
                if self.legal(ref, (x, y, rot), grid, inside, gap):
                    return self.line_up(ref, (c, (x, y, rot)), tg, grid, inside, gap)
        return None

    def fan_out(self, ref, pos):
        """Too close to the pin rows of a chip with many pins: its tracks and vias need that room. Decoupling, RF and clock
        parts may go nearer, and so may a part that this chip's pin cannot do without (the layout plan's "near")."""
        if not hasattr(self, "_wide"):
            self._wide = [r for r in self.order if kind(r) in ("U", "IC") and len(self.P[r]["geo"][0][1]) >= 24]
        if ref in self._wide or ref in self.pin or ref in self.near or self.part_nets(ref) & (self.rf | self.clock):
            return False
        r = None
        for u in self._wide:
            if u in self.pos:
                r = r or self.rect(ref, pos)
                o = self.rect(u)
                if r[0] < o[2] + FAN_OUT and o[0] < r[2] + FAN_OUT and r[1] < o[3] + FAN_OUT and o[1] < r[3] + FAN_OUT:
                    return True
        return False

    def legal(self, ref, pos, grid, inside, gap):
        if gap >= GAP and self.fan_out(ref, pos):
            return False
        r = self.rect(ref, pos)
        if inside and (r[0] < inside[0] or r[1] < inside[1] or r[2] > inside[2] or r[3] > inside[3]):
            return False
        if grid[1 if ref in self.low else 0].hit(r, gap):
            return False
        for b in self.P[ref].get("through", {}).get(pos[2], ()):
            if grid[0 if ref in self.low else 1].hit((pos[0] + b[0], pos[1] + b[1], pos[0] + b[2], pos[1] + b[3]), 0.3):
                return False
        return True

    def line_up(self, ref, best, tg, grid, inside, gap):
        """Shift the part a little so a pad stands exactly in line with the pad it connects to: one straight track."""
        c0, (x, y, rot) = best
        pads = self.P[ref]["geo"][rot][1]
        pick = None
        for i, pts, w in tg:
            px, py = x + pads[i][2], y + pads[i][3]
            u, v = min(pts, key=lambda p: math.hypot(px - p[0], py - p[1]))
            for dx, dy in ((u - px, 0.0), (0.0, v - py)):
                d = abs(dx) + abs(dy)
                if d <= 0.9 and self.legal(ref, (x + dx, y + dy, rot), grid, inside, gap):
                    k = (-w, d)
                    if pick is None or k < pick[0]:
                        pick = (k, (x + dx, y + dy, rot))
        return (c0, pick[1]) if pick else best

    def add_pads(self, table, ref):
        for q in self.pads(ref):
            if q[1]:
                table.setdefault(q[1], []).append((ref, q[2], q[3]))

    def drop_pads(self, table, ref):
        for n in self.part_nets(ref):
            table[n] = [t for t in table.get(n, ()) if t[0] != ref]

    def build(self, refs):
        """Arrange one cluster round its main IC at (0, 0), its crystals first."""
        return self.arrange(refs, self.clocks_first(refs))

    def arrange(self, refs, ready=None):
        ready = ready or {}
        self.assign_caps(refs)
        grid, table = (Grid(), Grid()), {}
        def put(r, pos):
            self.pos[r] = pos
            self.occupy(grid, r)
            self.add_pads(table, r)
        def take(r):
            self.vacate(grid, r)
            self.drop_pads(table, r)
            self.pos.pop(r)
        put(refs[0], (0.0, 0.0, 0))
        for r, p in ready.items():
            put(r, tuple(p))
        todo = [r for r in refs[1:] if r not in ready]
        while todo:
            def rank(r):
                tg = self.targets(r, table)
                small = r in self.pin and self.pin[r][0] in self.pos and self.area(r) < 3
                s = sum(w for _, _, w in tg)
                return (not small, kind(r) == "TP", -min(s, 2) if kind(r) != "TP" else 0, -s, -self.area(r) if s else 0, ref_key(r))
            todo.sort(key=rank)
            r = todo.pop(0)
            put(r, self.best_spot(r, table, grid, (0, 0))[1])
        for _ in range(3):
            moved = 0
            for r in sorted((r for r in refs[1:] if r not in ready), key=lambda r: (r not in self.pin, self.area(r), ref_key(r))):
                old = self.pos[r]
                take(r)
                c0 = self.cost(r, old, table, (0, 0))
                new = self.best_spot(r, table, grid, (0, 0))
                if new and new[0] < c0 - 0.05:
                    moved += 1
                    old = new[1]
                put(r, old)
            if not moved:
                break
        out = {r: self.pos.pop(r) for r in refs}
        return out

    # -------------------------------------------------- a whole group as a designer would lay it out
    # -------------------------------------------------- crystals come first
    def clock_group(self, refs):
        """The crystals of a group with the small parts of their nets: [refs], and {crystal: [(pad index, chip, pad index of it)]}."""
        chip, small = refs[0], [r for r in refs[1:] if kind(r) in ("L", "C", "R", "FB") and len(self.P[r]["geo"][0][1]) == 2]
        out, ways = [], {}
        for y in (r for r in refs[1:] if kind(r) in ("Y", "X")):
            ways[y] = []
            for i, q in enumerate(self.P[y]["geo"][0][1]):
                front, seen = [(q[1], 0)], set()
                while front:
                    n, d = front.pop(0)
                    if not n or n in seen or GND.match(n) or n in self.power or len(self.nets[n]) > 6:
                        continue
                    seen.add(n)
                    to = [k for k, c in enumerate(self.P[chip]["geo"][0][1]) if c[1] == n]
                    if to:
                        ways[y].append((i, chip, to[0]))
                    for r in small:
                        if n in self.part_nets(r):
                            if r not in out:
                                out.append(r)
                            if d < 3 and not to:
                                front += [(m, d + 1) for m in sorted(self.part_nets(r)) if m != n]
            if not ways[y]:
                ways.pop(y)
        if not ways:
            return [], {}
        return list(ways) + out, ways

    def clocks_first(self, refs):
        """Before anything else goes round the chip: its crystals right at their pins, with their own small parts. They stay there."""
        grp, ways = self.clock_group(refs)
        if not grp:
            return {}
        self.ways.update(ways)
        sub, best, locked = [refs[0]] + grp, None, self.lock_crystals(refs[0], list(ways), self.series_first(refs[0], grp, ways))
        self.first |= set(locked)
        start = self.arrange(sub, locked)
        for seed in range(8):
            self.pos = dict(start)
            got = self.polish(sub, 4000, seed=seed)
            if got and (best is None or got[1] < best[0]):
                best = got[1], {r: self.pos[r] for r in grp}
        self.pos = {}
        got = best[1] if best else {r: start[r] for r in grp}
        self.first |= set(grp)
        return got

    def series_first(self, chip, grp, ways):
        """An oscillator that feeds its chip through small series parts: the last of them stands straight in front of the clock pin.
        Anywhere else its track runs across the pins next to it and boxes them in. {part: pos}"""
        out, grid = {}, (Grid(), Grid())
        self.pos = {chip: (0.0, 0.0, 0)}
        self.occupy(grid, chip)
        a, pins = self.rect(chip), self.pads(chip)
        for y, way in ways.items():
            for i, _, k in way:
                net = pins[k][1]
                if net == self.P[y]["geo"][0][1][i][1] or net in self.part_nets(y):
                    continue
                ser = [r for r in grp if r not in ways and r not in out and net in self.part_nets(r) and not any(GND.match(n) for n in self.part_nets(r))]
                if len(ser) != 1:
                    continue
                px, py = pins[k][2], pins[k][3]
                u, v = min(((a[2] - px, (1, 0)), (px - a[0], (-1, 0)), (a[3] - py, (0, 1)), (py - a[1], (0, -1))))[1]
                best = None
                for rot in self.P[ser[0]]["geo"]:
                    q = self.P[ser[0]]["geo"][rot][1]
                    j = next(n for n in (0, 1) if q[n][1] == net)
                    if (q[1 - j][2] - q[j][2]) * u + (q[1 - j][3] - q[j][3]) * v < 0.3:       # its other end points away from the chip
                        continue
                    for step in range(80):
                        d = 0.05 * step
                        pos = (px + u * d - q[j][2], py + v * d - q[j][3], rot)
                        if self.legal(ser[0], pos, grid, None, GAP):
                            if best is None or d < best[0]:
                                best = d, pos
                            break
                if best:
                    out[ser[0]] = self.pos[ser[0]] = best[1]
                    self.occupy(grid, ser[0])
        self.pos = {}
        return out

    def lock_crystals(self, chip, ys, ready=None):
        """The crystals alone round their chip, each at the free place closest to its pins; {crystal: pos}."""
        ready = ready or {}
        best = None
        for order in ([ys, ys[::-1]] if len(ys) > 1 else [ys]):
            grid, total = (Grid(), Grid()), 0.0
            self.pos = {chip: (0.0, 0.0, 0)}
            self.occupy(grid, chip)
            for r, p in ready.items():
                self.pos[r] = p
                self.occupy(grid, r)
            for y in order:
                a, spots = self.rect(chip), []
                for rot in self.P[y]["geo"]:
                    b = self.P[y]["geo"][rot][0]
                    n = lambda lo, hi: [lo + 0.25 * k for k in range(int((hi - lo) / 0.25) + 1)]
                    side = [(x, v) for x in n(a[0] - b[2] - 4, a[2] - b[0] + 4) for v in (a[1] - GAP - b[3] - 0.01, a[3] + GAP - b[1] + 0.01)] \
                        + [(u, v) for v in n(a[1] - b[3] - 4, a[3] - b[1] + 4) for u in (a[0] - GAP - b[2] - 0.01, a[2] + GAP - b[0] + 0.01)]
                    for x, v in side:
                        self.pos[y] = (x, v, rot)
                        spots.append((self.way_cost(y), x, v, rot))
                    self.pos.pop(y)
                got = next(((c, (x, v, rot)) for c, x, v, rot in sorted(spots) if self.legal(y, (x, v, rot), grid, None, GAP)), None)
                if got is None:
                    continue
                total += got[0]
                self.pos[y] = got[1]
                self.occupy(grid, y)
            if len(self.pos) == len(ys) + len(ready) + 1 and (best is None or total < best[0]):
                best = total, {y: self.pos[y] for y in [*ready, *ys]}
        self.pos = {}
        return best[1] if best else {}

    def way_cost(self, y):
        """Crystal pads to their chip pins, and the free space between the two bodies."""
        c, ps = 0.0, self.pads(y)
        for i, chip, k in self.ways[y]:
            q = self.pads(chip)[k]
            c += 3.0 * math.hypot(ps[i][2] - q[2], ps[i][3] - q[3])
        a, b = self.rect(y), self.rect(self.ways[y][0][1])
        return c + 6.0 * math.hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3]))

    def pull(self, net):
        """Weight of a net inside a group. A supply net counts here like any other: its parts stand in the order the current flows."""
        if GND.match(net):
            return 0.0
        self.switching()
        if net in self.switch_nets:
            return 5.0
        if net in self.clock:                                # the crystal or oscillator stands against its chip
            return 4.0
        return max(self.weight.get(net, 1.0), 1.0) if net in self.power else self.weight.get(net, 1.0)

    @staticmethod
    def _ends(a, b):
        """Where a straight track would join two pads: the centre of the smaller one, and the nearest point well inside the other."""
        if a[4] * a[5] < b[4] * b[5]:
            q, p = Placer._ends(b, a)
            return p, q
        mx, my = max(0.0, a[4] / 2 - 0.35), max(0.0, a[5] / 2 - 0.35)
        return (min(max(b[2], a[2] - mx), a[2] + mx), min(max(b[3], a[3] - my), a[3] + my)), (b[2], b[3])

    def _links(self, net, pads):
        """Shortest set of straight links between the pads of a net: [(length, ref, point, ref, point)]."""
        rest, inn, out = list(pads[1:]), [pads[0]], []
        best = [(self._link(pads[0], q), 0) for q in rest]
        while rest:
            k = min(range(len(rest)), key=lambda i: best[i][0][0])
            (d, a, b), _ = best[k]
            q = rest.pop(k)
            j = best.pop(k)[1]
            out.append((d, inn[j][0], a, q[0], b))
            inn.append(q)
            for i, o in enumerate(rest):
                t = self._link(q, o)
                if t[0] < best[i][0][0]:
                    best[i] = (t, len(inn) - 1)
        return out

    def _link(self, a, b):
        """Length of the track between two pads, with a surcharge when it needs a bend."""
        p, q = self._ends(a[1], b[1])
        dx, dy = abs(p[0] - q[0]), abs(p[1] - q[1])
        return max(dx, dy) + 0.4142 * min(dx, dy) + (0.0 if min(dx, dy) < 0.08 else 0.5), p, q

    @staticmethod
    def _cuts(p, q, b):
        """Does the straight line p-q run through the rectangle?"""
        t0, t1 = 0.0, 1.0
        for i, lo, hi in ((0, b[0], b[2]), (1, b[1], b[3])):
            d = q[i] - p[i]
            if abs(d) < 1e-9:
                if not lo < p[i] < hi:
                    return False
                continue
            u, v = (lo - p[i]) / d, (hi - p[i]) / d
            t0, t1 = max(t0, min(u, v)), min(t1, max(u, v))
            if t0 >= t1:
                return False
        return True

    @staticmethod
    def _meet(p, q, r, s):
        def side(a, b, c):
            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return side(p, q, r) * side(p, q, s) < -1e-6 and side(r, s, p) * side(r, s, q) < -1e-6

    def sense(self, refs):
        """Current-sense resistors (50 mOhm or less): {(resistor, net): (amplifier, pad index)}. Its sense lines must be short."""
        out = {}
        for r in refs:
            m = re.match(r"\s*(?:(\d+(?:\.\d+)?)\s*m|(0?\.0\d+))", str(self.P[r]["value"]))
            if kind(r) != "R" or not m or len(self.P[r]["geo"][0][1]) != 2:
                continue
            if (float(m.group(1)) / 1000 if m.group(1) else float(m.group(2))) > 0.05:
                continue
            ends = self.part_nets(r)
            amps = [u for u in refs if kind(u) in ("U", "IC") and ends <= self.part_nets(u)]
            if len(ends) == 2 and amps:
                u = min(amps, key=lambda u: (len(self.P[u]["geo"][0][1]), ref_key(u)))
                for n in ends:
                    out[r, n] = (u, next(i for i, q in enumerate(self.P[u]["geo"][0][1]) if q[1] == n))
        return out

    def core(self, ref):
        """The body of a part between its pads: a track from its own pad must not run under it."""
        ps = self.pads(ref)
        xs = [q[2] for q in ps]
        ys = [q[3] for q in ps]
        if len(ps) < 2:
            return None
        if max(xs) - min(xs) < 0.3:
            return (xs[0] - 0.3, min(ys) + 0.1, xs[0] + 0.3, max(ys) - 0.1)
        if max(ys) - min(ys) < 0.3:
            return (min(xs) + 0.1, ys[0] - 0.3, max(xs) - 0.1, ys[0] + 0.3)
        return (min(xs) + 0.1, min(ys) + 0.1, max(xs) - 0.1, max(ys) - 0.1)

    def polish(self, refs, steps, seed=0):
        """Improve a finished group: turn, line up, swap and move parts. Counts track length (switch nets and RF most), bends, tracks
        that cross each other or have to go round a part, and the size of the group."""
        rng = random.Random(seed)
        free = [r for r in refs[1:] if r not in self.first]
        load = []                                               # small parts wired to a crystal pad: right beside that pad
        for y in (y for y in self.ways if y in refs):
            for i, q in enumerate(self.P[y]["geo"][0][1]):
                if q[1] and not GND.match(q[1]) and q[1] not in self.power:
                    load += [(r, next(k for k, p in enumerate(self.P[r]["geo"][0][1]) if p[1] == q[1]), y, i)
                             for r in free if r != y and q[1] in self.part_nets(r) and len(self.P[r]["geo"][0][1]) == 2]
        if len(free) < 2 or not steps:
            return
        inn = set(refs)
        grid = (Grid(), Grid())
        for r in refs:
            self.occupy(grid, r)
        nets = {}
        for r in refs:
            if kind(r) != "TP":
                for i, q in enumerate(self.P[r]["geo"][0][1]):
                    if q[1] and not GND.match(q[1]):
                        tied = r in self.pin and self.pin[r][0] in inn and q[1] == self.P[self.pin[r][0]]["geo"][0][1][self.pin[r][1]][1]
                        nets.setdefault((q[1], r) if tied else q[1], []).append((r, i))
        tests = {}
        for r in refs:
            if kind(r) == "TP":
                for i, q in enumerate(self.P[r]["geo"][0][1]):
                    if q[1] in nets:
                        tests[r] = q[1]
        for key in list(nets):
            if isinstance(key, tuple):
                nets[key].append(self.pin[key[1]])
        for (r, n), pin in self.sense(refs).items():            # a link of its own from each end of the resistor to the amplifier
            nets[n, r] = [(r, next(i for i, q in enumerate(self.P[r]["geo"][0][1]) if q[1] == n)), pin]
        nets = {k: v for k, v in nets.items() if len({r for r, _ in v}) > 1}
        w = {k: (4.0 if self.area(k[1]) < 3 else 2.5) if isinstance(k, tuple) else self.pull(k) for k in nets}
        of = {r: [k for k, v in nets.items() if any(a == r for a, _ in v)] for r in refs}
        wishes = [(r, to, k, h) for r, hs in self.near.items() if r in inn for to, k, h in hs if to in inn]
        mine = {r for r in refs if (r in self.low) == (refs[0] in self.low)}      # what stands on the same side as the chip
        top = [r for r in refs if r in mine]

        chips = {r for r in refs if kind(r) in ("U", "IC") and len(self.P[r]["geo"][0][1]) >= 12}
        small = {k: [r for r in {a for a, _ in v} if r != refs[0]] for k, v in nets.items()
                 if not isinstance(k, tuple) and len({a for a, _ in v}) <= 5}
        chain = {r: [q for k in of[r] if k in small for q in small[k] if q != r and q not in chips and q in of and q not in self.first] for r in free}

        def lay(k):
            return self._links(k, [(r, self.pads(r)[i]) for r, i in nets[k]])
        links = {k: lay(k) for k in nets}
        body = {r: self.rect(r) for r in top}
        mid = {r: self.core(r) for r in top}

        cross = [3.0]
        def total():
            c, flat = 0.0, []
            for k, v in links.items():
                for d, a, p, b, q in v:
                    c += w[k] * d
                    if a in mine and b in mine:
                        flat.append((k[0] if isinstance(k, tuple) else k, a, p, b, q))
            for i, (n, a, p, b, q) in enumerate(flat):
                x0, x1, y0, y1 = min(p[0], q[0]), max(p[0], q[0]), min(p[1], q[1]), max(p[1], q[1])
                for r in top:
                    o = mid[r] if r in (a, b) else body[r]
                    if o and o[0] < x1 + 1e-9 and x0 - 1e-9 < o[2] and o[1] < y1 + 1e-9 and y0 - 1e-9 < o[3] and self._cuts(p, q, o):
                        c += 6.0 if r in chips else 2.5
                for m, _, u, _, v in flat[:i]:
                    if m != n and max(u[0], v[0]) > x0 and min(u[0], v[0]) < x1 and max(u[1], v[1]) > y0 and min(u[1], v[1]) < y1 \
                            and self._meet(p, q, u, v):
                        c += cross[0] if m in self.rf and n in self.rf else 3.0      # radio lines have one layer only (plan-fix v1.7)
            for r, to, k, h in wishes:
                a, b = self.pos[r], self.pads(to)[k][2:4] if k is not None else self.pos[to]
                c += 4.0 * math.hypot(a[0] - b[0], a[1] - b[1])
            for r, k, y, i in load:
                a, b = self.pads(r)[k], self.pads(y)[i]
                c += 3.0 * math.hypot(a[2] - b[2], a[3] - b[3])
            for r in tests:
                c += 0.1 * math.hypot(self.pos[r][0], self.pos[r][1])
            rs = [self.rect(r) for r in refs]
            wide, high = max(o[2] for o in rs) - min(o[0] for o in rs), max(o[3] for o in rs) - min(o[1] for o in rs)
            return c + 0.4 * (wide + high) + 0.3 * self.tight * wide * high

        def move(new):
            """Apply {ref: pos}; False (and nothing changed) when a spot is taken."""
            old = {r: self.pos[r] for r in new}
            for r in new:
                self.vacate(grid, r)
            done, ok = [], True
            for r, p in new.items():
                hold = self.pos.pop(r)
                good = self.legal(r, p, grid, None, GAP)
                self.pos[r] = p if good else hold
                if not good:
                    ok = False
                    break
                self.occupy(grid, r)
                done.append(r)
            if not ok:
                for r in done:
                    self.vacate(grid, r)
                for r, p in old.items():
                    self.pos[r] = p
                    self.occupy(grid, r)
            return ok

        def refresh(rs):
            for k in {k for r in rs for k in of[r]}:
                links[k] = lay(k)
            for r in rs:
                if r in body:
                    body[r], mid[r] = self.rect(r), self.core(r)
        now = total()
        best, keep = now, {r: self.pos[r] for r in refs}
        first = now
        big = [r for r in free if self.area(r) > 6] or free
        radio = sum(1 for r in free if self.rf & self.part_nets(r)) > 6
        rise = {int(0.4 * steps): 8.0, int(0.6 * steps): 25.0, int(0.75 * steps): 60.0, int(0.9 * steps): 200.0} if radio else {}
        hot = 20.0 if radio else 5.0
        for s in range(steps):
            if s in rise:                                       # first find the arrangement, then get the radio lines apart
                cross[0] = rise[s]
                now = total()
                best, keep = now, {a: self.pos[a] for a in refs}
            T = hot * (0.05 / hot) ** (s / steps)
            r = rng.choice(free if rng.random() < 0.7 else big)
            x, y, rot = self.pos[r]
            m = rng.random()
            turns = [k for k in (90, 180, 270) if (rot + k) % 360 in self.P[r]["geo"]]
            if m < 0.2 and turns:
                new = {r: (x, y, (rot + rng.choice(turns)) % 360)}
            elif m < 0.3 and len(free) > 1:
                o = rng.choice([q for q in free if q != r])
                if (r in self.low) != (o in self.low):
                    continue
                a, b = self.pos[r], self.pos[o]
                new = {r: (b[0], b[1], a[2]), o: (a[0], a[1], b[2])}
            elif m < 0.75 and of[r]:                        # next to, or in line with, a pad it connects to
                k = rng.choice(of[r])
                own = [i for a, i in nets[k] if a == r]              # not "mine": total() reads that one, and lost the crossings by it (plan-fix v1.7)
                other = [(a, i) for a, i in nets[k] if a != r]
                turn = rng.choice([rot] + [(rot + t) % 360 for t in turns])
                q = self.P[r]["geo"][turn][1][rng.choice(own)]
                a, i = rng.choice(other)
                t = self.pads(a)[i]
                if rng.random() < 0.5:                      # slide in line
                    nx, ny = (t[2] - q[2], y) if rng.random() < 0.5 else (x, t[3] - q[3])
                else:                                       # jump: in line, a little away
                    d = rng.uniform(0.6, 6.0) * rng.choice((-1, 1))
                    nx, ny = (t[2] - q[2], t[3] - q[3] + d) if rng.random() < 0.5 else (t[2] - q[2] + d, t[3] - q[3])
                new = {r: (nx, ny, turn)}
            elif m < 0.85 and chain[r]:                     # a chain of parts goes together: round the chip, or along it
                grp, todo, size = {r}, [r], rng.randint(2, 7)
                while todo and len(grp) < size:
                    for q in chain[todo.pop(0)]:
                        if len(grp) < size and q not in grp:
                            grp.add(q)
                            todo.append(q)
                k = rng.choice((0, 0, 1, 2, 3))
                dx, dy = (rng.gauss(0, 2.0), 0.0) if rng.random() < 0.5 else (0.0, rng.gauss(0, 2.0))
                new = {q: self.turn(self.pos[q], k) for q in sorted(grp)}
                if any(v[2] not in self.P[q]["geo"] for q, v in new.items()):
                    continue
                new = {q: (v[0] + dx, v[1] + dy, v[2]) for q, v in new.items()}
            else:
                g = max(0.3, 4.0 * (1 - s / steps))
                nx, ny = (x + rng.gauss(0, g), y) if rng.random() < 0.5 else (x, y + rng.gauss(0, g))
                new = {r: (nx, ny, rot)}
            old = {a: self.pos[a] for a in new}
            if not move(new):
                continue
            refresh(new)
            c = total()
            if c <= now or rng.random() < math.exp((now - c) / T):
                now = c
                if c < best - 1e-6:
                    best, keep = c, {a: self.pos[a] for a in refs}
            else:
                for a in new:
                    self.vacate(grid, a)
                for a, p in old.items():
                    self.pos[a] = p
                for a in new:
                    self.occupy(grid, a)
                refresh(new)
        self.pos.update(keep)
        return first, best

    def polish_all(self, groups, tries=3):
        """groups = [{ref: pos}], main part first. Every group is polished `tries` times from different seeds; the best one counts."""
        radio = {i for i, g in enumerate(groups) if sum(1 for r in g if self.rf & self.part_nets(r)) > 6}      # these get more tries and more time (v1.7)
        jobs = sorted(((len(g), i, t) for i, g in enumerate(groups) for t in range(2 * tries if i in radio else tries) if len(g) > 2), reverse=True)

        def one(j):
            _, i, t = jobs[j]
            g = groups[i]
            self.pos = dict(g)
            got = self.polish(list(g), (2 if i in radio else 1) * (3000 + 600 * min(len(g), 50)), seed=100 * i + t)
            return [i, got[0], got[1], {r: self.pos[r] for r in g}] if got else None
        best = {}
        for got in self.spread(one, len(jobs)):
            if got and (got[0] not in best or got[2] < best[got[0]][2]):
                best[got[0]] = got
        self.pos = {}
        for i, (_, a, b, pos) in sorted(best.items()):
            self.log(f"group {next(iter(groups[i]))}: {a:.0f} -> {b:.0f}")
            groups[i] = {r: tuple(pos[r]) for r in groups[i]}
        return groups

    def cost(self, ref, pos, table, centre):
        pads = self.P[ref]["geo"][pos[2]][1]
        c = 0.03 * (abs(pos[0] - centre[0]) + abs(pos[1] - centre[1]))
        tg = self.targets(ref, table)
        for i, pts, w in tg:
            x, y = pos[0] + pads[i][2], pos[1] + pads[i][3]
            c += w * min(math.hypot(x - u, y - v) for u, v in pts)
        gnd = [(q[2], q[3]) for q in pads if GND.match(q[1] or "")]
        if len(pads) == 2 and len(tg) == 1 and gnd:          # the same bonus as in best_spot
            i, pts, w = tg[0]
            u, v = min(pts, key=lambda t: abs(t[0] - pos[0]) + abs(t[1] - pos[1]))
            c -= 0.4 * w * (math.hypot(pos[0] + gnd[0][0] - u, pos[1] + gnd[0][1] - v)
                            - math.hypot(pos[0] + pads[i][2] - u, pos[1] + pads[i][3] - v))
        return c

    @staticmethod
    def turn(pos, k):
        """Rotate a position (y down) by k * 90 degrees counter-clockwise, as KiCad does."""
        x, y, rot = pos
        for _ in range(k % 4):
            x, y = y, -x
        return x, y, (rot + 90 * k) % 360

    # -------------------------------------------------- floor plan
    def floorplan(self, blocks, edge, steps, tries, seed=0):
        """blocks = [{ref: pos}], edge = [ref]. Returns [(cost, {ref: pos})], the best plan first."""
        items = []
        for b in blocks:
            forms = []
            for k in range(4):
                pos = {r: self.turn(p, k) for r, p in b.items()}
                rs = [self.rect(r, p) for r, p in pos.items()]
                bb = (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))
                nets = {}
                for r, p in pos.items():
                    for q in self.pads(r, p):
                        if q[1] and self.weight[q[1]]:
                            nets.setdefault(q[1], []).append((q[2], q[3]))
                    for n, x, y in self.near_marks(r, p):
                        nets.setdefault(n, []).append((x, y))
                forms.append((bb, {n: (sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v)) for n, v in nets.items()}, pos))
            hot = any(kind(r) == "L" and self.area(r) > 20 for r in b)
            rf = any(self.rf & self.part_nets(r) for r in b)
            items.append({"forms": forms, "hot": hot, "rf": rf, "edge": False, "coax": False, "refs": set(b)})
        for r in edge:
            forms = []
            for side in range(4):
                pos = self.edge_pos(r, side, 0.0)
                bb = self.rect(r, pos)
                nets = {}
                for q in self.pads(r, pos):
                    if q[1] and self.weight[q[1]]:
                        nets.setdefault(q[1], []).append((q[2], q[3]))
                for n, x, y in self.near_marks(r, pos):
                    nets.setdefault(n, []).append((x, y))
                forms.append((bb, {n: (sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v)) for n, v in nets.items()}, {r: pos}))
            items.append({"forms": forms, "hot": False, "rf": bool(self.rf & self.part_nets(r)), "edge": True,
                          "coax": self.P[r]["lib"].startswith("Connector_Coaxial"), "refs": {r},
                          "side": SIDES.get((self.hints.get("edges") or {}).get(r))})
        fixed = [self.rect(r, p["fixed"]) for r, p in self.P.items() if p["fixed"]] + self.keep
        full = sum((f[2] - f[0]) * (f[3] - f[1]) for f in (it["forms"][0][0] for it in items)) / (self.W * self.H)
        nest = full > 0.6                                           # a tight board: blocks may reach into each other's empty corners
        self.log(f"blocks cover {100 * full:.0f} % of the board" + (", packed by their real shape" if nest else ""))
        if nest:
            big = max(max(f[2] - f[0], f[3] - f[1]) for f in [it["forms"][0][0] for it in items] + fixed)
            row = 2 * int(big / STEP + 12)                          # cells in a row: two blocks side by side never wrap round
            for it in items:
                it["mask"] = [self._mask(pos, bb, row) for bb, _, pos in it["forms"]]
            wall = [(b, (self._cover([b], b, row, 0.0),) * 2) for b in fixed]
        room = {}                                                   # area wanted -> its size in mm, from the parts that go there
        for it in items:
            votes = [self.area_of[r] for r in it["refs"] if r in self.area_of]
            it["area"] = max(set(votes), key=votes.count) if 2 * len(votes) > len(it["refs"]) else None
            if it["area"] and not it["edge"]:
                b = it["forms"][0][0]
                room[it["area"]] = room.get(it["area"], 0.0) + (b[2] - b[0]) * (b[3] - b[1])
        room = {k: math.sqrt(v) for k, v in room.items() if 0 not in k}
        for k, v in room.items():
            self.log(f"corner {k}: kept for its blocks, {v:.0f} x {v:.0f} mm")
        used = {}
        for i, it in enumerate(items):
            for n in it["forms"][0][1]:
                used.setdefault(n, []).append(i)
        pegs = {}                                                   # what already stands (placement table, holes) pulls too (plan-fix v1.7)
        for r, p in self.P.items():
            if p["fixed"] and kind(r) != "MH":
                for q in self.pads(r, p["fixed"]):
                    if q[1] and self.weight[q[1]] and q[1] in used:
                        pegs.setdefault(q[1], {}).setdefault(r, []).append((q[2], q[3]))
                for n, x, y in self.near_marks(r, p["fixed"]):
                    if n in used:
                        pegs.setdefault(n, {}).setdefault(r, []).append((x, y))
        pegs = {n: [(sum(a for a, _ in v) / len(v), sum(b for _, b in v) / len(v)) for v in by.values()] for n, by in pegs.items()}
        used = {n: v for n, v in used.items() if len(v) + len(pegs.get(n, ())) > 1}
        for it in items:
            it["nets"] = [n for n in it["forms"][0][1] if n in used]
        N, W, H = len(items), self.W, self.H
        apart = {}
        for h in self.hints.get("apart") or []:
            for i, a in enumerate(items):
                for j, b in enumerate(items):
                    if i != j and h.get("a") in a["refs"] and h.get("b") in b["refs"]:
                        apart[i, j] = apart[j, i] = float(h.get("mm", 20))
        twin, at = self.twins(), {ref: i for i, it in enumerate(items) for ref in it["refs"]}
        pairs = sorted({(at[twin[ref]], at[ref]) for ref in twin if ref in at and twin[ref] in at})
        same = {}                                                   # item: (original, copy) pairs it belongs to
        for p in pairs:
            for i in p:
                same.setdefault(i, []).append(p)
        near_nets = {n for n, v in used.items() if len(v) <= 4}
        linked = {}                                                 # copies that belong together keep the same arrangement
        for p in pairs:
            for q in pairs:
                if p != q and set(items[p[0]]["nets"]) & set(items[q[0]]["nets"]) & near_nets:
                    for i in p + q:
                        linked.setdefault(i, set()).add((min(p, q), max(p, q)))
        linked = {i: sorted(v) for i, v in linked.items()}
        feed = {n for n in used if n in self.power and len(self.nets[n]) <= 4 and any(self.is_edge(r) or self.P[r]["fixed"] and p_conn(self.P[r]) for r in self.nets[n])}   # power in: fuse at its connector
        gain = {n: 3.5 if n in self.rf else (8.0 if nest else 5.0) if n in feed else 4.0 if n in self.path else 1.0 for n in used}      # RF links between groups count most
        inset = 9.0
        socks = [i for i, it in enumerate(items) if it["coax"] and all(SMALL_COAX.search(self.P[r]["fp"]) for r in it["refs"])]
        room10 = 10.0 if min(W, H) >= 65 else 8.5                    # mm between two sockets, a little less on a very small board
        along = lambda s: s[1] if s[0] in (0, 2) else s[2]          # where an edge part stands on its side
        if nest:
            steps = int(steps * 2.5)
        def one(attempt):
            rng = random.Random(1000 + seed + attempt)
            st = []
            for it in items:
                k = rng.randrange(4)
                st.append(self._slide(it, k, rng.uniform(inset, W - inset), rng.uniform(inset, H - inset)))
            def box(i, s):
                b = items[i]["forms"][s[0]][0]
                return (b[0] + s[1], b[1] + s[2], b[2] + s[1], b[3] + s[2])
            boxes = [box(i, s) for i, s in enumerate(st)]
            def net_cost(n):
                xs, ys = [], []
                for i in used[n]:
                    f = items[i]["forms"][st[i][0]][1][n]
                    xs.append(f[0] + st[i][1])
                    ys.append(f[1] + st[i][2])
                for x, y in pegs.get(n, ()):
                    xs.append(x)
                    ys.append(y)
                return gain[n] * self.weight[n] * (max(xs) - min(xs) + max(ys) - min(ys))
            def meet(b, m, o, w):
                """Area in mm2 on which the parts of two blocks (box, mask) really meet, on either side of the board."""
                s = round((o[1] - b[1]) / STEP) * row + round((o[0] - b[0]) / STEP)
                n = 0
                for p, q in zip(m, w):
                    if p and q:
                        n += ((p & (q << s)) if s >= 0 else ((p << -s) & q)).bit_count()
                return n * STEP * STEP
            def clash(i, j):
                a, b = boxes[i], boxes[j]
                if min(a[2], b[2]) - max(a[0], b[0]) < -1 or min(a[3], b[3]) - max(a[1], b[1]) < -1:
                    return 0.0
                return meet(a, items[i]["mask"][st[i][0]], b, items[j]["mask"][st[j][0]])
            def geo_cost(i, K):
                b, it, c = boxes[i], items[i], 0.0
                g = CLUSTER_GAP
                for j in range(N):
                    if j == i:
                        continue
                    o = boxes[j]
                    dx = min(b[2], o[2]) - max(b[0], o[0]) + g
                    dy = min(b[3], o[3]) - max(b[1], o[1]) + g
                    if dx > 0 and dy > 0 and nest:
                        m = clash(i, j)
                        c += K * (1.2 * math.sqrt(m) + 0.3 * m) * (3 if it["edge"] and items[j]["edge"] else 1)
                        if it["hot"] != items[j]["hot"] and (it["rf"] or items[j]["rf"]):
                            c += 45.0
                    elif dx > 0 and dy > 0:
                        c += K * (min(dx, dy) * 2 + dx * dy * 0.15)
                    elif it["hot"] and items[j]["rf"] and not items[j]["hot"] or it["rf"] and items[j]["hot"] and not it["hot"]:
                        d = max(-dx, -dy)
                        if d < 15:
                            c += 2.0 * (15 - d)
                    if (i, j) in apart:
                        c += 4.0 * max(0.0, apart[i, j] - max(-dx, -dy))
                    if it["edge"] and items[j]["edge"]:         # a connector wanted in a corner is the one nearest to it
                        for q, s, t in ((it, b, o), (items[j], o, b)):
                            u, v = q["area"] or (0, 0)
                            if u and v:
                                far = [abs((W if u > 0 else 0) - (z[0] + z[2]) / 2) + abs((H if v > 0 else 0) - (z[1] + z[3]) / 2) for z in (s, t)]
                                c += 60.0 + 3.0 * (far[0] - far[1]) if far[0] > far[1] and (q is it or items[j]["area"] != it["area"]) else 0.0
                    if it["coax"] and items[j]["coax"]:         # antenna connectors 25 mm apart when there is room
                        if not (i in socks and j in socks):
                            c += 15.0 * max(0.0, 24 - math.hypot(b[0] + b[2] - o[0] - o[2], b[1] + b[3] - o[1] - o[3]) / 2)
                        if st[i][0] != st[j][0]:                # and all of them on one edge
                            c += 150.0
                if i in socks and len(socks) > 1 and len({st[j][0] for j in socks}) == 1:      # U.FL sockets: a row with equal steps
                    ts = sorted(along(st[j]) for j in socks)
                    step = (ts[-1] - ts[0]) / (len(ts) - 1)
                    c += sum(3.0 * abs(v - u - step) + 80.0 * max(0.0, room10 - (v - u)) for u, v in zip(ts, ts[1:]))
                for a, d in same.get(i, ()):                    # a copied block stands the same way round as its original
                    if st[a][0] != st[d][0]:
                        c += 120.0 + 280.0 * nest
                for (a, d), (e, g2) in linked.get(i, ()):       # and at the same place among its neighbours
                    off = math.hypot(st[d][1] - st[a][1] - st[g2][1] + st[e][1], st[d][2] - st[a][2] - st[g2][2] + st[e][2])
                    c += (8.0 if nest else 4.0) * max(0.0, off - 2.0)
                if it["area"]:                                  # wanted in a corner or on a side: tight against it
                    u, v = it["area"]
                    p = (W - (b[0] + b[2]) / 2 if u > 0 else (b[0] + b[2]) / 2) if u else 0.0
                    q = (H - (b[1] + b[3]) / 2 if v > 0 else (b[1] + b[3]) / 2) if v else 0.0
                    c += 5.0 * max(p, q) + 1.0 * (p + q)
                for (u, v), d in room.items() if it["area"] not in room else ():     # everything else stays out of that corner
                    c += 4.0 * max(0.0, d - max(W - b[2] if u > 0 else b[0], H - b[3] if v > 0 else b[1]))
                for o, w in wall if nest else ():
                    if min(b[2], o[2]) - max(b[0], o[0]) > -1 and min(b[3], o[3]) - max(b[1], o[1]) > -1:
                        m = meet(b, it["mask"][st[i][0]], o, w)
                        c += K * (1.2 * math.sqrt(m) + 0.3 * m)
                for o in () if nest else fixed:
                    dx = min(b[2], o[2]) - max(b[0], o[0]) + 1
                    dy = min(b[3], o[3]) - max(b[1], o[1]) + 1
                    if dx > 0 and dy > 0:
                        c += K * (min(dx, dy) * 2 + dx * dy * 0.15)
                if not it["edge"]:
                    c += K * 3 * (max(0, EDGE - b[0]) + max(0, EDGE - b[1]) + max(0, b[2] - W + EDGE) + max(0, b[3] - H + EDGE))
                return c
            nc = {n: net_cost(n) for n in used}
            T0, T1 = 150.0, 0.5
            for s in range(steps):
                f = s / steps
                T = T0 * (T1 / T0) ** f
                K = 3.0 + 40.0 * f
                i = rng.randrange(N)
                it, js = items[i], [i]
                m = rng.random()
                old = {i: (st[i], boxes[i])}
                span = 4 + 60 * (1 - f)
                if m < 0.12 and N > 1:                        # swap two items of the same sort
                    j = rng.randrange(N)
                    if j == i or items[j]["edge"] != it["edge"]:
                        continue
                    js, old[j] = [i, j], (st[j], boxes[j])
                    a, b = st[i], st[j]
                    na, nb = self._slide(it, b[0] if it["edge"] else a[0], b[1], b[2]), \
                        self._slide(items[j], a[0] if it["edge"] else b[0], a[1], a[2])
                    new = {i: na, j: nb}
                elif m < 0.3:
                    k = rng.randrange(4)
                    b = boxes[i]
                    new = {i: self._slide(it, k, st[i][1] if it["edge"] else st[i][1], st[i][2], (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)}
                else:
                    new = {i: self._slide(it, st[i][0], st[i][1] + rng.gauss(0, span / 2), st[i][2] + rng.gauss(0, span / 2))}
                nets = set(items[i]["nets"])
                for j in js[1:]:
                    nets |= set(items[j]["nets"])
                c0 = sum(nc[n] for n in nets) + sum(geo_cost(j, K) for j in js)
                for j, v in new.items():
                    st[j], boxes[j] = v, box(j, v)
                nn = {n: net_cost(n) for n in nets}
                c1 = sum(nn.values()) + sum(geo_cost(j, K) for j in js)
                if c1 <= c0 or rng.random() < math.exp((c0 - c1) / T):
                    nc.update(nn)
                else:
                    for j, (a, b) in old.items():
                        st[j], boxes[j] = a, b
            total = sum(nc.values()) + sum(geo_cost(i, 43.0) for i in range(N))
            if len(socks) > 1 and len({st[j][0] for j in socks}) == 1:      # the last millimetres of the row: exactly equal steps
                order = sorted(socks, key=lambda j: along(st[j]))
                a, step = along(st[order[0]]), (along(st[order[-1]]) - along(st[order[0]])) / (len(order) - 1)
                for k, j in enumerate(order):
                    t = a + max(step, 0.0) * k
                    st[j] = (st[j][0], t, st[j][2]) if st[j][0] in (0, 2) else (st[j][0], st[j][1], t)
                    boxes[j] = box(j, st[j])
            if nest:                                            # what counts at the end: how much really overlaps
                for i, it in enumerate(items):                  # onto the grid the search counted with
                    if not it["edge"]:
                        st[i] = (st[i][0], st[i][1] + round(boxes[i][0] / STEP) * STEP - boxes[i][0], st[i][2] + round(boxes[i][1] / STEP) * STEP - boxes[i][1])
                over = sum(clash(i, j) for i in range(N) for j in range(i))
                self.log(f"floor plan {attempt + 1}: {over:.0f} mm2 of parts overlap")
            return total, sum(nc.values()), attempt, list(st)
        got = sorted(self.spread(one, tries), key=lambda g: (g[0], g[2]))
        for total, wires, attempt, _ in got:
            self.log(f"floor plan {attempt + 1}: wires {wires:.0f}, overlap/noise {total - wires:.0f}")
        plans = []
        for total, _, _, st in got:
            out = {}
            for it, (k, x, y) in zip(items, st):
                for r, p in it["forms"][int(k)][2].items():
                    out[r] = (p[0] + x, p[1] + y, p[2])
            plans.append((total, out))
        return plans

    def near_marks(self, ref, pos):
        """Pull points for the floor plan, one at each end of every "near" wish."""
        out = [(f"~{h}", pos[0], pos[1]) for _, _, h in self.near.get(ref, ())]
        for r, hs in self.near.items():
            for to, k, h in hs:
                if to == ref:
                    q = self.pads(ref, pos)[k] if k is not None else (0, 0, pos[0], pos[1])
                    out.append((f"~{h}", q[2], q[3]))
        return out

    @staticmethod
    def spread(fn, n):
        """fn(0) .. fn(n - 1), one process each (up to 4), or one after another where that does not work."""
        import json
        import os
        out, jobs = {}, []
        cores = min(4, os.cpu_count() or 1)
        for i in range(n):
            try:
                if cores < 2:
                    raise OSError
                while len([j for j in jobs if j[1] is not None]) >= cores:
                    Placer._collect(jobs, out)
                r, w = os.pipe()
                pid = os.fork()
                if pid == 0:
                    try:
                        with os.fdopen(w, "w") as f:
                            json.dump(fn(i), f)
                    finally:
                        os._exit(0)
                os.close(w)
                jobs.append([i, r, pid])
            except OSError:
                out[i] = fn(i)
        while any(j[1] is not None for j in jobs):
            Placer._collect(jobs, out)
        return [out[i] if i in out else fn(i) for i in range(n)]

    @staticmethod
    def _collect(jobs, out):
        import json
        import os
        j = next(j for j in jobs if j[1] is not None)
        with os.fdopen(j[1]) as f:
            text = f.read()
        j[1] = None
        os.waitpid(j[2], 0)
        try:
            out[j[0]] = json.loads(text)
        except ValueError:
            pass

    @staticmethod
    def _cover(rects, bb, row, gap):
        """The cells that rectangles cover, counted from the corner of the box bb, as one long number: line by line, row cells in a line."""
        out = 0
        for b in rects:
            x0, x1 = round((b[0] - bb[0] - gap) / STEP) + 4, round((b[2] - bb[0] + gap) / STEP) + 4
            line = ((1 << max(1, x1 - x0)) - 1) << max(0, x0)
            for y in range(max(0, round((b[1] - bb[1] - gap) / STEP) + 4), round((b[3] - bb[1] + gap) / STEP) + 4):
                out |= line << (y * row)
        return out

    def _mask(self, pos, bb, row):
        """What a block covers on (top, bottom)."""
        out = [[], []]
        for r, (x, y, rot) in pos.items():
            low = r in self.low
            out[low].append(self.rect(r, (x, y, rot)))
            out[not low] += [(x + b[0], y + b[1], x + b[2], y + b[3]) for b in self.P[r].get("through", {}).get(rot, ())]
        return tuple(self._cover(s, bb, row, GAP / 2) for s in out)

    def _slide(self, it, k, x, y, cx=None, cy=None):
        """State (form, x, y) kept on the board; edge parts stay on their side."""
        if it.get("side") is not None:
            k = it["side"]
        bb = it["forms"][k][0]
        if not it["edge"]:
            if cx is not None:
                x, y = cx - (bb[0] + bb[2]) / 2, cy - (bb[1] + bb[3]) / 2
            return k, min(max(x, EDGE - bb[0]), self.W - EDGE - bb[2]), min(max(y, EDGE - bb[1]), self.H - EDGE - bb[3])
        c = 8.0
        if k in (0, 2):
            return k, min(max(x, c - bb[0]), self.W - c - bb[2]), 0.0
        return k, 0.0, min(max(y, c - bb[1]), self.H - c - bb[3])

    def edge_pos(self, ref, side, t):
        """Position on a board side (0 bottom, 1 right, 2 top, 3 left), mating side facing out."""
        p = self.P[ref]
        rot = p["face"][side]
        b = p["geo"][rot][0]
        d = p["datum"]
        out = d if d is not None else {0: b[3], 1: b[2], 2: -b[1], 3: -b[0]}[side] + 0.5
        return {0: (t, self.H - out, rot), 1: (self.W - out, t, rot), 2: (t, out, rot), 3: (out, t, rot)}[side]

    def nudge(self, ref, old, grid, inside, reach=2.5, step=0.2):
        """The nearest free place around the planned one, not turned; None when it is taken all round."""
        n = int(reach / step)
        for _, a, b in sorted((math.hypot(a, b), a, b) for a in range(-n, n + 1) for b in range(-n, n + 1)):
            pos = (old[0] + a * step, old[1] + b * step, old[2])
            if self.legal(ref, pos, grid, inside, 0.1):
                return 0.0, pos
        return None

    def make_room(self, ref, old, table, grid, inside, edge, reach=14.0, tries=60):
        """A part with no free place left: smaller parts around it move over, all of them or none."""
        mine = self.area(ref)
        stay = lambda r: r in edge or r in self.first or self.P[r]["fixed"] or self.area(r) > 0.6 * mine
        rects = {r: self.rect(r) for r in self.pos}
        both = lambda r: any(self.P[r].get("through", {}).values())
        n, spots = int(reach), []
        for rot in dict.fromkeys((old[2], (old[2] + 90) % 360)):
            for a in range(-n, n + 1):
                for b in range(-n, n + 1):
                    pos = (old[0] + a, old[1] + b, rot)
                    q = self.rect(ref, pos)
                    if q[0] < inside[0] or q[1] < inside[1] or q[2] > inside[2] or q[3] > inside[3]:
                        continue
                    hit = [r for r, o in rects.items() if ((r in self.low) == (ref in self.low) or both(r) or both(ref))
                           and min(q[2], o[2]) - max(q[0], o[0]) > -0.25 and min(q[3], o[3]) - max(q[1], o[1]) > -0.25]
                    if not any(stay(r) for r in hit):
                        spots.append((sum(self.area(r) + 1 for r in hit) + 0.5 * math.hypot(a, b), pos, hit))
        def take(r, p):
            self.pos[r] = p
            self.occupy(grid, r)
            self.add_pads(table, r)
        def lift(r):
            self.vacate(grid, r)
            self.drop_pads(table, r)
            return self.pos.pop(r)
        for _, pos, hit in sorted(spots, key=lambda s: s[:2])[:tries]:
            was = {r: lift(r) for r in hit}
            done = []
            if self.legal(ref, pos, grid, inside, 0.1):
                take(ref, pos)
                done.append(ref)
                for r in sorted(hit, key=self.area, reverse=True):
                    new = self.nudge(r, was[r], grid, inside) or self.best_spot(r, table, grid, was[r][:2], inside)
                    if new is None:
                        break
                    take(r, new[1])
                    done.append(r)
            if len(done) == len(hit) + 1:
                self.log(f"{ref}: {len(hit)} smaller parts made room for it")
                return True
            for r in done:
                lift(r)
            for r, p in was.items():
                take(r, p)
        self.log(f"{ref}: no room")
        return False

    # -------------------------------------------------- clean-up on the whole board
    def cleanup(self, edge, passes=3):
        inside = (EDGE, EDGE, self.W - EDGE, self.H - EDGE)
        grid, table, ok = self.grids(), {}, set()
        for r, p in self.P.items():
            if p["fixed"]:
                self.pos[r] = p["fixed"]
        for r in [r for r, p in self.P.items() if p["fixed"]] + list(edge):
            self.occupy(grid, r)
            ok.add(r)
        lost = []
        first = lambda r: 0 if kind(r) in ("U", "IC") and len(self.P[r]["geo"][0][1]) >= 24 else 1 if r in self.first else 2
        for r in sorted((r for r in self.pos if r not in ok), key=lambda r: (first(r), -self.area(r))):
            if self.legal(r, self.pos[r], grid, inside, 0.1 if self.tight else 0.4):
                self.occupy(grid, r)
                ok.add(r)
            else:
                lost.append(r)
        for r in ok:
            self.add_pads(table, r)
        self.log(f"clean-up: {len(lost)} parts to move: {' '.join(lost)}")
        failed = []
        lost_at = {r: self.pos.pop(r) for r in lost}
        for r in lost:
            old = lost_at[r]
            new = self.nudge(r, old, grid, inside) if self.tight else None
            new = new or self.best_spot(r, table, grid, old[:2], inside) or self.best_spot(r, table, grid, old[:2], inside, gap=0.4)
            if new is None:
                failed.append(r)
                continue
            self.pos[r] = new[1]
            self.occupy(grid, r)
            self.add_pads(table, r)
        if failed and self.tight:
            failed = [r for r in failed if not self.make_room(r, lost_at[r], table, grid, inside, set(edge))]
        free = [r for r in self.pos if not self.P[r]["fixed"] and r not in edge and (r in lost_at or not self.polished)]
        for _ in range(passes):
            n = 0
            for r in sorted(free, key=lambda r: (r not in self.pin, self.area(r), ref_key(r))):
                if self.area(r) > 60:
                    continue
                old = self.pos[r]
                self.vacate(grid, r)
                self.drop_pads(table, r)
                self.pos.pop(r)
                c0 = self.cost(r, old, table, old[:2])
                new = self.best_spot(r, table, grid, old[:2], inside, near=(old[0], old[1], 4.0)) if c0 > 1 else None
                if new and new[0] < c0 - 0.3:
                    old, n = new[1], n + 1
                self.pos[r] = old
                self.occupy(grid, r)
                self.add_pads(table, r)
            self.log(f"clean-up pass: {n} parts moved")
            if n < 3:
                break
        return failed

    def raise_converter_parts(self, clusters):
        """Everything in the group of a switching converter stays on top beside the chip (short current loops)."""
        self.switching()
        for c in clusters:
            if any(u in c for u in getattr(self, "_swic", [])) and c[0] not in self.low:
                for r in c:
                    if r in self.low:
                        self.low.discard(r)
                        self.P[r]["geo"] = self.P[r]["high"]

    def run(self, steps=int(__import__("os").environ.get("PLS", 200000)), tries=8, polish=True):
        self.polished = polish
        fill = max(sum(self.area(r) for r in self.order if (r in self.low) == low) for low in (False, True)) / (self.W * self.H)
        self.tight = max(0.0, min(1.0, (fill - 0.3) / 0.15))        # 0 = plenty of room; 1 = every block as small as it gets
        self.log(f"parts fill {100 * fill:.0f} % of the fuller side")
        if self.tight:                                              # keep the corners of the fiducial L free on both sides
            m = FIDUCIAL
            a, b = (m + 1.5, m + 9) if self.fid_side else (m + 9, m + 1.5)
            half = 2.0
            if TINY:
                a, b, half = 1.5, 1.5, 0.9
            self.keep += [(x - half, y - half, x + half, y + half) for x in (a, self.W - a) for y in (b, self.H - b)]
        twin = self.twins()
        cl = self.clusters()
        self.count = len(cl)
        self.raise_converter_parts(cl)
        by = {}
        blocks = []
        rev = {}
        for c in cl:
            if all(r in twin for r in c):
                continue
            blocks.append(self.build(c))
        if polish:
            blocks = self.polish_all(blocks)
        for b in blocks:
            for r, p in b.items():
                by[r] = p
        for c in cl:
            if all(r in twin for r in c):
                if all(twin[r] in by for r in c):
                    blocks.append({r: by[twin[r]] for r in c})
                    for r in c:
                        if twin[r] in self.pin:
                            u, i = self.pin[twin[r]]
                            back = [k for k, v in twin.items() if v == u and k in c]
                            if back:
                                self.pin[r] = (back[0], i)
                    self.first |= {r for r in c if twin[r] in self.first}
                else:
                    blocks.append(self.build(c))
        for b in blocks:
            rs = [self.rect(r, p) for r, p in b.items()]
            w, h = max(r[2] for r in rs) - min(r[0] for r in rs), max(r[3] for r in rs) - min(r[1] for r in rs)
            self.log(f"cluster {next(iter(b))}: {len(b)} parts, {w:.0f} x {h:.0f} mm")
        edge = [r for r in self.order if self.is_edge(r)]
        best_yet = None
        for batch in range(3):                                      # no plan with room for everything: eight new ones, twice at most
            got = self.finish_plans(self.floorplan(blocks, edge, steps, tries, 100 * batch), edge)
            if best_yet is None or got[0] < best_yet[0]:
                best_yet = got
            if not best_yet[1] or not self.tight:
                break
        self.pos = {r: tuple(p) for r, p in best_yet[2].items()}
        return self.pos, best_yet[1]

    def judge(self, edge):
        """The big faults the board check would find in this plan, in about the same points: copied circuits that differ, strangers
        in a corner that was asked for, a fuse far from its connector."""
        at, out, mods = self.pos, 0.0, {}
        big = lambda r: r in edge or kind(r) in ("U", "IC")
        for a, b in self.twins().items():
            if a in at and b in at and big(a):
                out += 15.0 * ((at[a][2] - at[b][2]) % 360 != 0)
                mods.setdefault(self.P[a]["module"], (at[a][0] - at[b][0], at[a][1] - at[b][1]))
        moves = list(mods.values())
        for i, p in enumerate(moves):
            off = max((math.hypot(p[0] - q[0], p[1] - q[1]) for q in moves[:i]), default=0.0)
            out += 1.5 * off if off > 10 else 0.0
        areas = self.hints.get("areas") or {}
        want = {r: areas.get(r) or areas.get(self.P[r]["module"]) for r in at}
        for w in sorted({w for w in want.values() if w and len(w.split()) == 2}):
            mine = [self.rect(r) for r in at if want[r] == w]
            face = 2 * sum(r in self.low for r in at if want[r] == w and big(r)) > sum(1 for r in at if want[r] == w and big(r))
            if len(mine) > 1:
                x0, y0, x1, y1 = min(b[0] for b in mine), min(b[1] for b in mine), max(b[2] for b in mine), max(b[3] for b in mine)
                out += 6.7 * sum(1 for r in at if want[r] is None and ((r in self.low) == face or kind(r) == "L") and (big(r) or kind(r) in ("Q", "D", "J", "SW", "Y")) and x0 < at[r][0] < x1 and y0 < at[r][1] < y1)
        for n in self.power:
            rs = [r for r in self.nets.get(n, ()) if r in at]
            if 1 < len(rs) <= 4 and any(r in edge for r in rs):
                d = max(abs(at[a][0] - at[b][0]) + abs(at[a][1] - at[b][1]) for a in rs for b in rs)
                out += max(0.0, d - 15.0)
        return out

    def finish_plans(self, plans, edge):
        """Clean every plan up and return the best: [cost, parts left over, {ref: pos}]."""
        if not self.tight:
            plans = plans[:1]
        def finish(i):                                          # a full board: which plan still has room for every part shows only here
            self.pos = dict(plans[i][1])
            failed = self.cleanup(edge)
            shift = sum((4 if r in self.first else 1) * math.hypot(p[0] - self.pos[r][0], p[1] - self.pos[r][1]) for r, p in plans[i][1].items() if r in self.pos)
            return [1e6 * len(failed) + plans[i][0] + 25 * shift + 100 * self.judge(edge), failed, self.pos]
        done = self.spread(finish, len(plans)) if len(plans) > 1 else [finish(0)]
        best = min(range(len(done)), key=lambda i: (done[i][0], i))
        if len(done) > 1:
            self.log("plans after the clean-up: " + ", ".join(f"{d[0]:.0f}" + (f" ({len(d[1])} parts left over)" if d[1] else "") for d in done))
        return done[best]
