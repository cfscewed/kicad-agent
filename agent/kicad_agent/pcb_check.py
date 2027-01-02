#!/usr/bin/env python3
"""Measures a board against the layout rules (plan-fix v1.6). Runs inside KiCad's python on the Pi, after placing and after
routing. The result goes to layout_check.json: findings with the measured value, the limit and the parts, and one score
(lower is better). The language model reads the findings and proposes changes; the numbers decide whether a change stays.
"""
import math
import re

import pcbnew

from pcb_placer import guards

GND = re.compile(r"^(A|D|P|S)?GND\w*$", re.I)
WEIGHT = {"side": 40, "outside": 60, "edge": 25, "clock": 12, "switching": 12, "rf": 10, "decoupling": 5, "far": 4,
          "high_current": 5, "width": 5, "under_chip": 3, "exit45": 2, "unrouted": 10, "via_under_part": 3, "wish": 6,
          "turn": 8, "antenna_gap": 6, "rf_layer": 10, "switch_via": 8, "jagged": 2, "fiducials": 10, "header_edge": 10,
          "copy_layout": 15, "antenna_edge": 25, "crystal": 15, "area": 20,
          "protection": 15, "input_cap": 20, "no_cap": 5, "polarity": 200, "edge_via": 10, "rf_width": 8, "thin_supply": 8}


def mm(v):
    return pcbnew.ToMM(v)


class Board:
    def __init__(self, board, spec, origin, width, height, power, rf, heavy, clock):
        self.b, self.o, self.w, self.h = board, origin, width, height
        self.power, self.rf, self.heavy, self.clock = {n for n in power if not GND.match(n)}, set(rf), set(heavy), set(clock)
        self.part = {p["ref"]: p for p in spec.get("parts") or []}
        self.seq = {r: i for i, r in enumerate(self.part)}           # order of the brief: a capacitor is listed after its chip
        self.fp = {f.GetReference(): f for f in board.GetFootprints() if f.GetReference() in self.part}
        self.pads, self.nets = {}, {}
        for ref, f in self.fp.items():
            self.pads[ref] = []
            for p in f.Pads():
                bb = p.GetBoundingBox()
                r = (mm(bb.GetX()) - origin[0], mm(bb.GetY()) - origin[1], mm(bb.GetRight()) - origin[0], mm(bb.GetBottom()) - origin[1])
                q = {"ref": ref, "num": str(p.GetNumber()), "net": p.GetNetname(), "r": r, "pad": p,
                     "x": mm(p.GetPosition().x) - origin[0], "y": mm(p.GetPosition().y) - origin[1]}
                self.pads[ref].append(q)
                if q["net"]:
                    self.nets.setdefault(q["net"], []).append(q)
        self.out = []
        self.switch = set()                                          # converter switch nets, found in placement()

    def add(self, rule, text, have, want, refs=(), net=""):
        over = min(4.0, max(1.0, have / want)) if want else 1.0
        self.out.append({"rule": rule, "text": text, "have": round(have, 2), "want": want, "refs": list(refs), "net": net,
                         "points": round(WEIGHT[rule] * over, 1)})

    @staticmethod
    def gap(a, b):
        """Edge-to-edge distance of two pads in mm."""
        a, b = a["r"], b["r"]
        return math.hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3]))

    def module(self, ref):
        return self.part[ref].get("module", "")

    def chip(self, ref):
        return ref[0] in "UQ" and len(self.pads[ref]) >= 3

    def tree(self, net):
        """Longest and total length of the shortest set of straight pad-to-pad links that joins the net."""
        ps = [p for p in self.nets.get(net, []) if not p["ref"].startswith("TP")]
        if len(ps) < 2:
            return []
        inn, rest, links = [ps[0]], ps[1:], []
        while rest:
            d, a, b = min(((self.gap(a, b), i, j) for i, a in enumerate(inn) for j, b in enumerate(rest)))
            links.append((d, inn[a], rest[b]))
            inn.append(rest.pop(b))
        return links

    # -------------------------------------------------------- placement
    def placement(self, is_connector, hints=None, skip=(), twins=None):
        for ref, f in self.fp.items():
            if ref in skip:
                continue
            low = f.GetLayer() == pcbnew.B_Cu
            if low and ref not in ((hints or {}).get("place") or {}) and self.module(ref) not in ((hints or {}).get("flip") or ()) and (ref[0] in "UQJKY" or is_connector(f)) and not ref.startswith("TP"):
                self.add("side", f"{ref} is on the bottom; chips, connectors and crystals belong on top", 1, 0, [ref])
            xs, ys = [p["x"] for p in self.pads[ref]], [p["y"] for p in self.pads[ref]]
            if xs and (max(xs) < 0 or min(xs) > self.w or max(ys) < 0 or min(ys) > self.h):
                self.add("outside", f"{ref} is outside the board", 1, 0, [ref])
            lib = str(f.GetFPID().GetLibNickname())
            if xs and re.match(r"Connector_(USB|Coaxial|Phoenix|JST|RJ)|TerminalBlock", lib):
                d = min(min(xs), min(ys), self.w - max(xs), self.h - max(ys))
                if d > 9:
                    self.add("edge", f"{ref} is a cable connector {d:.0f} mm away from the board edge", d, 9, [ref])
            elif xs and re.match(r"Connector_Pin(Header|Socket)", lib):
                d = min(min(xs), min(ys), self.w - max(xs), self.h - max(ys))
                if d > 12:
                    self.add("header_edge", f"header or jumper {ref} is {d:.0f} mm away from the board edge", d, 12, [ref])
        coax = [r for r, f in self.fp.items() if str(f.GetFPID().GetLibNickname()).startswith("Connector_Coaxial")]
        tiny = {r for r in coax if re.search(r"U\.?FL|MHF|MCRF|W\.?FL", str(self.fp[r].GetFPID().GetLibItemName()), re.I)}
        for i, a in enumerate(coax):
            for b in coax[:i]:
                pa, pb = self.fp[a].GetPosition(), self.fp[b].GetPosition()
                d = math.hypot(mm(pa.x - pb.x), mm(pa.y - pb.y))
                least, want = (8, 10 if min(self.w, self.h) >= 65 else 8.5) if {a, b} <= tiny else (20, 25)
                if d < least:
                    self.add("antenna_gap", f"antenna connectors {b} and {a} are {d:.0f} mm apart (want {want:g})", least / max(d, 1), 1, [a, b])
        edges = {}
        for r in coax:
            p = self.fp[r].GetPosition()
            x, y = mm(p.x) - self.o[0], mm(p.y) - self.o[1]
            edges.setdefault(min((self.h - y, "bottom"), (self.w - x, "right"), (y, "top"), (x, "left"))[1], []).append(r)
        if len(edges) > 1:
            self.add("antenna_edge", "antenna connectors belong on one edge: " + "; ".join(f"{', '.join(v)} on the {k}" for k, v in edges.items()),
                     len(edges) - 1, 1, coax)
        elif len(tiny) > 2 and tiny == set(coax):                    # U.FL sockets: a row with equal steps
            i = 0 if set(edges) & {"top", "bottom"} else 1
            at = sorted((mm(self.fp[r].GetPosition()[i]), r) for r in tiny)
            steps = [b[0] - a[0] for a, b in zip(at, at[1:])]
            if max(steps) - min(steps) > 1.0:
                self.add("antenna_edge", "antenna connectors are not evenly spaced: " + ", ".join(r for _, r in at) + " stand "
                         + " / ".join(f"{s:.1f}" for s in steps) + " mm apart", 1, 0, coax)
        self.copies(twins or {})
        self.polarity()
        self.protection(is_connector)
        served = {}                                                  # (chip, supply net) -> its capacitors
        convert = {p["ref"] for n in self.heavy for p in self.nets.get(n, []) if p["ref"][0] == "U" and n not in self.power
                   and any(q["ref"][0] == "L" and len(self.pads[q["ref"]]) == 2 and not re.search(r"\d\s*nH", str(self.part[q["ref"]].get("value", ""))) for q in self.nets[n])}
        for ref in self.fp:
            ps = self.pads[ref]
            nets = {p["net"] for p in ps if p["net"]}
            if ref[0] == "C" and len(ps) == 2 and any(GND.match(n) for n in nets) and nets & self.power and not nets & self.rf:
                q = next(p for p in ps if p["net"] in self.power)
                near = [(self.gap(q, p), p) for p in self.nets[q["net"]] if self.chip(p["ref"]) and self.module(p["ref"]) == self.module(ref)]
                mine = [p["ref"] for _, p in near if p["ref"][0] == "U" and self.seq[p["ref"]] < self.seq[ref]]
                if mine:                                             # not just any chip on this rail: the one it is listed with
                    own = max(mine, key=self.seq.get)
                    near = [t for t in near if t[1]["ref"] == own]
                    served.setdefault((own, q["net"]), []).append(q)
                if near:
                    d, p = min(near, key=lambda t: t[0])
                    small = re.search(r"_(0201|0402)_", self.part[ref].get("footprint", ""))
                    want = 3.0 if small else 8.0
                    if p["ref"] in convert and d > 4.0:
                        first = all(self.gap(o, p) > 4.0 for o in self.nets[q["net"]] if o["ref"][0] == "C" and self.gnd_cap(o["ref"]))
                        self.add("input_cap" if first else "decoupling", f"{ref} is {d:.1f} mm from pin {p['ref']}.{p['num']} ({q['net']}) of its switching "
                                 "converter; the loop of input capacitor and chip must be small", d, 4.0, [ref, p["ref"]], q["net"])
                    elif d > want:
                        self.add("decoupling", f"{ref} is {d:.1f} mm from supply pin {p['ref']}.{p['num']} ({q['net']})", d, want,
                                 [ref, p["ref"]], q["net"])
        for (u, net), caps in served.items():                        # as many capacitors as pins: every pin gets one
            pins = [p for p in self.pads[u] if p["net"] == net and min(p["r"][2] - p["r"][0], p["r"][3] - p["r"][1]) < 1.2]
            if len(self.pads[u]) >= 16 and len(caps) >= len(pins) > 1:
                bare = [p["num"] for p in pins if min(self.gap(p, c) for c in caps) > 5.0]
                if bare:
                    self.add("no_cap", f"{u}: supply pins {', '.join(bare)} ({net}) have no capacitor within 5 mm", len(bare), 1, [u], net)
        self.crystals()
        entry = {n for n in self.power if 1 < len({p["ref"] for p in self.nets.get(n, []) if not p["ref"].startswith("TP")}) <= 4
                 and any(is_connector(self.fp[p["ref"]]) for p in self.nets[n])}        # from the power connector to its fuse
        limits = (("clock", self.clock, 6.0), ("rf", self.rf, 6.0), ("high_current", (self.heavy - self.power) | entry, 12.0))
        done = set()
        for rule, nets, want in limits:
            for net in sorted(nets - self.power if rule != "high_current" else nets):
                if net in done or GND.match(net):
                    continue
                done.add(net)
                for d, a, b in self.tree(net):
                    lim = want
                    if any(is_connector(self.fp[x["ref"]]) for x in (a, b)):
                        lim = 20.0 if rule == "high_current" else 40.0
                    elif rule == "rf" and self.module(a["ref"]) != self.module(b["ref"]):
                        lim = 10.0                               # a 50 ohm line between two blocks
                    if d > lim:
                        self.add(rule, f"{net}: {a['ref']} and {b['ref']} are {d:.1f} mm apart", d, lim, [a["ref"], b["ref"]], net)
        for ref in self.fp:                                          # converters: chip, inductor and capacitors in one small loop
            if ref[0] != "L" or len(self.pads[ref]) != 2 or re.search(r"\d\s*nH", str(self.part[ref].get("value", ""))):
                continue
            for q in self.pads[ref]:
                chips = [p for p in self.nets.get(q["net"], []) if p["ref"][0] == "U"]
                if q["net"] in self.heavy and q["net"] not in self.power and chips:
                    d = min(self.gap(q, p) for p in chips)
                    self.switch.add(q["net"])
                    other = next(p for p in self.pads[ref] if p is not q)
                    chip = min(chips, key=lambda p: self.gap(q, p))
                    if self.gap(other, chip) < self.gap(q, chip) - 0.5:
                        self.add("turn", f"inductor {ref} is turned the wrong way: its switch pad ({q['net']}) points away from {chip['ref']}", 1, 0,
                                 [ref, chip["ref"]], q["net"])
                    if d > 6:
                        self.add("switching", f"inductor {ref} is {d:.1f} mm from its chip on switch net {q['net']}", d, 6.0,
                                 [ref, chips[0]["ref"]], q["net"])
        for net, ps in self.nets.items():                            # small parts of a signal net close together
            if net in done or net in self.power or GND.match(net) or len(ps) > 6:
                continue
            for d, a, b in self.tree(net):
                if self.module(a["ref"]) == self.module(b["ref"]) and d > 12 \
                        and (len(self.pads[a["ref"]]) == 2 or len(self.pads[b["ref"]]) == 2):
                    self.add("far", f"{net}: {a['ref']} and {b['ref']} (same module) are {d:.1f} mm apart", d, 12.0, [a["ref"], b["ref"]], net)
        self.areas((hints or {}).get("areas") or {}, set(skip))
        for near in (hints or {}).get("near") or []:
            a, pin = near["ref"], str(near.get("to", ""))
            to, _, num = pin.partition(".")
            if a not in self.fp or to not in self.fp:
                continue
            d = min(self.gap(p, q) for p in self.pads[a] for q in self.pads[to] if not num or q["num"] == num)
            if d > near.get("mm", 4):
                self.add("wish", f"{a} should be within {near.get('mm', 4)} mm of {pin}, it is {d:.1f} mm away", d, near.get("mm", 4), [a, to])

    def gnd_cap(self, ref):
        return len(self.pads[ref]) == 2 and any(GND.match(p["net"]) for p in self.pads[ref])

    def polarity(self):
        """The + and - printed beside a connector or battery footprint must agree with the nets (plan-fix v1.7)."""
        for ref, f in self.fp.items():
            if ref[0] not in "JPB" or len(self.pads[ref]) != 2:
                continue
            marks = {}
            for g in f.GraphicalItems():
                t = g.GetShownText(False).strip() if hasattr(g, "GetShownText") else ""
                if t in ("+", "-"):
                    q = g.GetPosition()
                    x, y = mm(q.x) - self.o[0], mm(q.y) - self.o[1]
                    marks[t] = min(self.pads[ref], key=lambda p: math.hypot(p["x"] - x, p["y"] - y))
            bad = [t for t, p in marks.items() if bool(GND.match(p["net"])) != (t == "-") and any(GND.match(q["net"]) for q in self.pads[ref])]
            if bad:
                p = marks[bad[0]]
                self.add("polarity", f"{ref} is REVERSED: the footprint's {bad[0]} is pad {p['num']}, but that pad is on {p['net']}. "
                         "Swap the two pins in the brief", 1, 0, [ref], p["net"])

    def protection(self, is_connector):
        """Surge and ESD parts stand right behind the connector they protect (plan-fix v1.7)."""
        parts = {r: (self.part[r].get("value", ""), self.module(r), {p["num"]: p["net"] for p in self.pads[r]}) for r in self.fp}
        plugs = [r for r in self.fp if re.match(r"J\d", r) and is_connector(self.fp[r])]
        for r, (c, net) in guards(parts, plugs, {"3V3"}).items():
            d = min(self.gap(a, b) for a in self.pads[r] for b in self.pads[c] if a["net"] == b["net"] == net)
            if d > 10:
                self.add("protection", f"{r} protects {c} on {net} but stands {d:.0f} mm away; it belongs right behind the connector", d, 10, [r, c], net)

    def areas(self, areas, skip):
        """What was asked to go to a corner or side: it starts there, and no other chip or connector stands in between."""
        by = {}
        for name, where in areas.items():
            by.setdefault(where, []).append(name)
        box = lambda r: (min(p["r"][0] for p in self.pads[r]), min(p["r"][1] for p in self.pads[r]),
                         max(p["r"][2] for p in self.pads[r]), max(p["r"][3] for p in self.pads[r]))
        big = [r for r in self.fp if self.pads[r] and r not in skip and (r[0] in "UQJLDY" or r.startswith("SW")) and not (r[0] == "L" and self.rf & {p["net"] for p in self.pads[r]})]
        for where, names in by.items():
            mine = [r for r in self.fp if self.pads[r] and (r in names or self.module(r) in names)]
            if not mine:
                continue
            bs = [box(r) for r in mine]
            b = (min(x[0] for x in bs), min(x[1] for x in bs), max(x[2] for x in bs), max(x[3] for x in bs))
            what = ", ".join(names)
            for side, d in (("left", b[0]), ("right", self.w - b[2]), ("top", b[1]), ("bottom", self.h - b[3])):
                lim = 10.0 if len(mine) > 1 else 15.0
                if side in where.split() and d > lim:
                    self.add("area", f"{what} should be at the {where}, it starts {d:.0f} mm from the {side} edge", d, lim, names)
            if len(mine) > 1 and len(where.split()) == 2:
                chips = [self.fp[r].IsFlipped() for r in mine if self.chip(r)]      # behind the ground planes only an inductor disturbs
                face = 2 * sum(chips) > len(chips)
                other = [r for r in big if r not in mine and (self.fp[r].IsFlipped() == face or r[0] == "L") and b[0] < (box(r)[0] + box(r)[2]) / 2 < b[2] and b[1] < (box(r)[1] + box(r)[3]) / 2 < b[3]]
                if other:
                    self.add("area", f"other parts stand between {what}: {', '.join(other[:12])}", len(other), 3, other[:12])

    def crystals(self):
        """A crystal or oscillator stands right at the chip it clocks, also when a small series part is in between."""
        for ref in self.fp:
            if ref[0] not in "YX":
                continue
            seen, front, chips = set(), [(p["net"], 0) for p in self.pads[ref]], set()
            while front:
                n, d = front.pop(0)
                if not n or n in seen or n in self.power or GND.match(n) or len(self.nets.get(n, [])) > 8:
                    continue
                seen.add(n)
                here = {p["ref"] for p in self.nets[n] if self.chip(p["ref"]) and self.module(p["ref"]) == self.module(ref)}
                chips |= here
                if not here and d < 3:
                    front += [(q["net"], d + 1) for p in self.nets[n] if p["ref"][0] in "RCL" and len(self.pads[p["ref"]]) == 2
                              for q in self.pads[p["ref"]]]
            if chips:
                d, u = min((min(self.gap(p, q) for p in self.pads[ref] for q in self.pads[u]), u) for u in chips)
                if d > 3.0:
                    self.add("crystal", f"crystal {ref} is {d:.1f} mm from its chip {u}, it belongs right at the clock pins", d, 3.0, [ref, u])

    def copies(self, twins):
        """twins: {ref in a copied module: ref in the original}. A copied circuit (a second radio) gets the same layout again: its chips
        and connectors are turned like the originals and stand at the same place among each other."""
        chips = [(a, b) for a, b in twins.items() if a in self.fp and b in self.fp and (self.chip(a) or a[0] == "J")]
        nets = {r: {p["net"] for p in self.pads[r] if p["net"] and p["net"] not in self.power and not GND.match(p["net"])} for r in self.fp}
        where = lambda r: (mm(self.fp[r].GetPosition().x), mm(self.fp[r].GetPosition().y))
        for a, b in chips:
            turn = (self.fp[a].GetOrientationDegrees() - self.fp[b].GetOrientationDegrees()) % 360
            if min(turn, 360 - turn) > 1:
                self.add("copy_layout", f"{a} is turned {turn:.0f} degrees against {b}, the part it is a copy of; both copies should look the same", 1, 0, [a, b])
        mods = {}                                                    # one shift for each copied module
        for a, b in chips:
            (x, y), (u, v) = where(a), where(b)
            mods.setdefault(self.module(a), []).append((a, b, x - u, y - v))
        names = sorted(mods)
        for i, m in enumerate(names):
            for n in names[:i]:
                near = set().union(*(nets[r] for r in self.fp if self.module(r) == m)) & set().union(*(nets[r] for r in self.fp if self.module(r) == n))
                if not any(len(self.nets[k]) <= 6 for k in near):
                    continue
                (a, b, x, y), (c, d, u, v) = mods[m][0], mods[n][0]
                off = math.hypot(x - u, y - v)
                if off > 10:
                    self.add("copy_layout", f"{c} and {a} stand differently to each other than {d} and {b}, the parts they are copies of "
                             f"({off:.0f} mm off)", off, 10, [a, c])

    # -------------------------------------------------------- tracks
    def tracks(self, widths, bodies, unrouted=None):
        """bodies: {layer: [rect under a chip]}; widths: {net: mm}."""
        ends, seen, off, corners, length = {}, set(), {}, {}, {}
        pours = {}
        for i in range(self.b.GetAreaCount()):
            z = self.b.GetArea(i)
            if not z.GetIsRuleArea() and not z.IsTeardropArea():   # plan-fix v1.10: a teardrop is no pour
                pours.setdefault(z.GetNetname(), []).append(z)
        for side, name in ((pcbnew.F_Cu, "top"), (pcbnew.B_Cu, "bottom")):
            at = [f.GetPosition() for f in self.b.GetFootprints() if f.GetReference().startswith("FID") and f.GetLayer() == side]
            n = len(at)
            if n == 3 and not any(abs(mm(c.x - a.x)) < 4 and abs(mm(c.y - b.y)) < 4 and c.y > a.y and (b.x > c.x) == (side == pcbnew.F_Cu)
                                  for i, c in enumerate(at) for a, b in ((at[i - 1], at[i - 2]), (at[i - 2], at[i - 1]))):
                self.add("fiducials", f"the fiducials on the {name} are not in an L", 1, 0)
            if n < 3:
                self.add("fiducials", f"only {n} fiducials on the {name}, want 3 in an L", 1, 0)
        thin = {}
        for t in self.b.GetTracks():
            net = t.GetNetname()
            if t.GetClass() == "PCB_VIA":
                p = t.GetPosition()
                x, y = mm(p.x) - self.o[0], mm(p.y) - self.o[1]
                if min(x, y, self.w - x, self.h - y) < 0.45:
                    self.add("edge_via", f"via of {net} on the board edge at {x:.1f},{y:.1f}", 1, 0, [], net)
                if net in self.switch and net not in off:
                    off[net] = 1
                    self.add("switch_via", f"switch net {net} goes through a via; it belongs on the top layer only", 1, 0, [], net)
                if not GND.match(net) and any(r[0] < x < r[2] and r[1] < y < r[3] for r in bodies.get(pcbnew.F_Cu, [])):
                    self.add("via_under_part", f"via of {net} under a part at {x:.0f},{y:.0f}", 1, 0, [], net)
                continue
            a, b = t.GetStart(), t.GetEnd()
            A, B = ((mm(p.x) - self.o[0], mm(p.y) - self.o[1]) for p in (a, b))
            if net in self.rf and t.GetLayer() != pcbnew.F_Cu:
                off[net] = off.get(net, 0) + mm(t.GetLength())
            elif not GND.match(net):
                for p in (a, b):
                    corners.setdefault((net, t.GetLayer()), {}).setdefault((p.x, p.y), []).append((b.x - a.x, b.y - a.y))
                length[net, t.GetLayer()] = length.get((net, t.GetLayer()), 0) + mm(t.GetLength())
            c = pcbnew.VECTOR2I((a.x + b.x) // 2, (a.y + b.y) // 2)
            covered = any(z.IsOnLayer(t.GetLayer()) and z.HitTestFilledArea(t.GetLayer(), c, 0) for z in pours.get(net, []))
            if not covered and not GND.match(net) and widths.get(net) and mm(t.GetWidth()) < 0.6 * widths[net]:
                thin[net] = thin.get(net, 0.0) + mm(t.GetLength())
            for r in bodies.get(t.GetLayer(), []):
                m = ((A[0] + B[0]) / 2, (A[1] + B[1]) / 2)
                if not GND.match(net) and not (t.IsLocked() and net in getattr(self, "pairs", ())) and any(r[0] < p[0] < r[2] and r[1] < p[1] < r[3] for p in (A, B, m)):
                    self.add("under_chip", f"track of {net} runs under a part at {m[0]:.0f},{m[1]:.0f}", 1, 0, [], net)
                    break
            for s, e in ((A, B), (B, A)):
                ends.setdefault((round(s[0], 2), round(s[1], 2), t.GetLayer()), []).append((e[0] - s[0], e[1] - s[1]))
        for net, l in thin.items():                                  # necks of a few mm at the pins are fine
            if l > 4.0:
                self.add("rf_width" if net in self.rf else "thin_supply", f"{net}: {l:.0f} mm of its track is much thinner than {widths[net]:g} mm", l, 4.0, [], net)
        for net, l in off.items():
            if net in self.rf and l > 0.5:
                self.add("rf_layer", f"RF net {net} runs {l:.0f} mm on another layer; it belongs on the top layer", 1, 0, [], net)
        for (net, layer), at_ in corners.items():
            if net in getattr(self, "pairs", ()):   # plan-fix v1.17: bumps that make a pair equally long are no jagged tracks
                continue
            n = sum(1 for v in at_.values() if len(v) == 2 and abs(v[0][0] * v[1][1] - v[0][1] * v[1][0]) > 1e6)
            l = length[net, layer]
            if n > 6 and n > 6 + l / 4 and net not in pours:
                self.add("jagged", f"{net} has {n} corners on {l:.0f} mm of track", n, 6 + l / 4, [], net)
        for ref in self.fp:
            if not self.chip(ref):
                continue
            L = self.fp[ref].GetLayer()
            bad = []
            own = {(round(p["x"], 2), round(p["y"], 2)) for p in self.pads[ref]}
            for p in self.pads[ref]:
                w, h = p["r"][2] - p["r"][0], p["r"][3] - p["r"][1]
                if max(w, h) < 1.3 * min(w, h):
                    continue
                for dx, dy in ends.get((round(p["x"], 2), round(p["y"], 2), L), []):
                    if (round(p["x"] + dx, 2), round(p["y"] + dy, 2)) in own:
                        continue                                 # to the next pin of the same chip
                    if abs(dx) > 0.05 and abs(dy) > 0.05 or (abs(dx) > 0.05) != (w > h):
                        bad.append(p["num"])
                        break
            if bad:
                self.add("exit45", f"{ref}: tracks leave pins {', '.join(bad[:12])} sideways or at an angle", len(bad), 1, [ref])
        if unrouted:
            self.add("unrouted", f"{unrouted} connections are not routed", unrouted, 1)

    def result(self):
        self.out.sort(key=lambda f: -f["points"])
        count = {}
        for f in self.out:
            count[f["rule"]] = count.get(f["rule"], 0) + 1
        return {"score": round(sum(f["points"] for f in self.out), 1), "count": count, "findings": self.out, "map": self.map()}

    def map(self):
        """Where the chips and connectors are, for the model that plans the layout."""
        out = []
        for ref in self.fp:
            if (self.chip(ref) or ref[0] in "JYL" and len(self.pads[ref]) != 2 or ref[0] == "J") and self.pads[ref]:
                xs, ys = [p["x"] for p in self.pads[ref]], [p["y"] for p in self.pads[ref]]
                out.append({"ref": ref, "module": self.module(ref), "x": round(sum(xs) / len(xs)), "y": round(sum(ys) / len(ys))})
        return out
