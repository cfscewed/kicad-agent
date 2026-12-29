"""Makes room for connections that found no way (plan-fix v1.11). Runs inside KiCad's python on the Pi, called by pcb_build.py.

For every open connection the search looks for the way it would take if small parts nearby were not there. The resistors, capacitors
and beads that stand in that way are moved a little (at most MAX_SHIFT mm) or turned, their tracks are drawn again, and KiCad's own
rule check decides: the change stays only when fewer connections are open and no new fault came with it. All of it is undone otherwise.

Never moved: chips, connectors, crystals, inductors, diodes, test points, mounting holes, parts on radio, clock and switch nets, sense
resistors, and the parts of the brief's placement table (unless the brief allows them to move a little: "slack" in the hints). When only
such a table part stands in the way, it is put back and named in the report, so the user can change the table.
"""
import json
import math
import os
import re
import shutil
import time

import pcbnew

MAX_SHIFT = 1.0           # mm, from where the placer put the part
FAULTS = ("shorting_items", "tracks_crossing", "clearance", "hole_clearance", "hole_to_hole", "copper_edge_clearance", "items_not_allowed",
          "track_width", "courtyards_overlap", "pth_inside_courtyard", "npth_inside_courtyard", "solder_mask_bridge", "annular_width")


class Fixer:
    def __init__(self, pb, path, out_dir, spec, state, layers, seconds, say):
        self.pb, self.path, self.out, self.spec, self.layers, self.say = pb, path, out_dir, spec, layers, say
        self.end = time.time() + seconds
        k = state.get("kinds") or {}
        self.power = set(state.get("power") or [])
        lay = (spec.get("board") or {}).get("layout") or {}
        self.ground = (lay.get("pour") or {}).get("net") or "GND"
        self.rf, self.clock = set(k.get("rf") or []), set(k.get("clock") or [])
        self.switch = set(pb.switch_nets(spec))
        self.usb = {n for p in state.get("usb_pairs") or [] for n in p}
        hints = lay.get("hints") or {}
        self.slack = float(hints.get("slack") or 0)
        free = set(hints.get("free") or [])
        self.pinned = set() if self.slack else set(hints.get("place") or {}) - free
        self.max = min(self.slack, 3.0) if self.slack else MAX_SHIFT
        shunt = {r for r, _ in pb.shunts(spec)}
        quiet = self.rf | self.clock | self.switch | self.usb
        self.small = set()
        for p in spec.get("parts") or []:
            nets = set((p.get("pins") or {}).values())
            if re.match(r"(R|C|FB|RN)\d", p["ref"]) and len(p.get("pins") or {}) == 2 and not nets & quiet and p["ref"] not in shunt:
                self.small.add(p["ref"])
        self.moved, self.wanted, self.boxes, self.home, self.moves = {}, [], {}, {}, []

    # ------------------------------------------------------------ the board in memory
    def load(self):
        pb = self.pb
        pb._ITEMS.clear(), pb._PADS.clear(), pb._BOXES.clear(), pb.REMOVED.clear()
        self.board = pcbnew.LoadBoard(self.path)
        self.fp = {f.GetReference(): f for f in self.board.GetFootprints()}
        self.planes = {z.GetNetname() for z in pb._zones(self.board) if not z.GetIsRuleArea() and z.GetLayer() == pcbnew.In2_Cu} if self.layers >= 4 else set()
        if self.layers >= 4:
            self.planes.add(self.ground)
        self.code = {}
        for f in self.fp.values():
            for p in f.Pads():
                if p.GetNetCode() > 0:
                    self.code[p.GetNetname()] = p.GetNetCode()

    def snapshot(self):
        out = {}
        for k, (t, _, lay) in self.pb._items(self.board)["flat"].items():
            if lay is None:
                c = t.GetPosition()
                out[k] = (t.GetNetname(), None, (c.x, c.y), None, self.pb._via_width(t), t.GetDrillValue(), t.IsLocked())
            else:
                a, b = t.GetStart(), t.GetEnd()
                out[k] = (t.GetNetname(), lay, (a.x, a.y), (b.x, b.y), t.GetWidth(), 0, t.IsLocked())
        return out

    def restore(self, snap, places):
        pb = self.pb
        flat = pb._items(self.board)["flat"]
        for k in [k for k in flat if k not in snap]:
            pb._rm(self.board, flat[k][0])
        for k, (net, lay, a, b, w, d, locked) in snap.items():
            if k in flat:
                continue
            info = self.board.FindNet(net)
            if lay is None:
                t = pb._new_via(self.board, 0, 0, info)
                t.SetPosition(pcbnew.VECTOR2I(*a))
                t.SetWidth(w)
                t.SetDrill(d)
            else:
                t = pb._new_track(self.board, pcbnew.VECTOR2I(*a), pcbnew.VECTOR2I(*b), info, pcbnew.ToMM(w), lay)
            t.SetLocked(locked)
        for ref, (x, y, rot) in places.items():
            self.put(ref, x, y, rot)

    def where(self, ref):
        f = self.fp[ref]
        p = f.GetPosition()
        return p.x, p.y, f.GetOrientationDegrees()

    def put(self, ref, x, y, rot):
        f = self.fp[ref]
        f.SetOrientationDegrees(rot)
        f.SetPosition(pcbnew.VECTOR2I(int(x), int(y)))
        self.pb._PADS.clear()

    # ------------------------------------------------------------ measuring
    def drc(self, path=None):
        """(faults by kind, open connections, nets of those, ids of the pads in them)"""
        work = os.path.join(self.out, "fix")
        os.makedirs(work, exist_ok=True)
        got = self.pb.drc(path or self.path, work)
        if "error" in got:
            return None
        data = json.load(open(os.path.join(work, "drc.json"), encoding="utf-8"))
        kinds = {}
        if os.environ.get("FIX_DEBUG") == "2":
            for v in data.get("violations", []):
                if v["type"] in ("shorting_items", "tracks_crossing", "clearance"):
                    print("  !", v["type"], re.sub(r".*;", "", v["description"])[:60], [(i["description"], i["pos"]["x"], i["pos"]["y"]) for i in v["items"]], flush=True)
        for v in data.get("violations", []):
            if v["type"] in FAULTS:
                kinds[v["type"]] = kinds.get(v["type"], 0) + 1
        nets, pads = set(), set()
        for u in data.get("unconnected_items", []):
            for i in u.get("items", []):
                pads.add(i.get("uuid"))
                m = re.search(r"\[([^\]]+)\]", i.get("description", ""))
                if m:
                    nets.add(m[1])
        return kinds, len(data.get("unconnected_items", [])), nets, pads

    def close(self, nets, seconds, ghost=(), explain=None, only=None, push=True):
        pb = self.pb
        every = {str(n) for n in self.board.GetNetsByName().keys()}
        firm = {self.ground} | self.planes | self.rf | self.clock | self.usb
        return pb.close_open(self.board, every - set(nets), self.rf | self.switch, self.planes, pb.FINE[2], seconds=max(1.0, seconds), margin=6.0,
                             fixed=firm if push else None, ghost=ghost, explain=explain, only=only)

    def gaps(self, net):
        """Pieces of a net that still have to be joined."""
        gs = [g for g in self.pb._islands(self.board, self.code[net]) if any(k == "pad" for k, *_ in g)]
        if net in self.planes:
            return sum(1 for g in gs if not any(k == "via" or len(lay) > 2 for k, _, lay, _ in g))
        return 0 if net == self.ground else len(gs) - 1       # two layers: the pours join the ground, KiCad's check counts it

    # ------------------------------------------------------------ moving one part
    def pads(self, ref):
        return [(p, self.pb._pad_rect_abs(p)) for p in self.fp[ref].Pads()]

    def free_tracks(self, ref):
        """Takes out the tracks from the part's pads up to the next pad, via with more on it, or branch. Returns the nets."""
        pb, nets = self.pb, set()
        for p, r in self.pads(ref):
            code = p.GetNetCode()
            nets.add(p.GetNetname())
            ends = {}
            for t in pb._net_tracks(self.board, code):
                for q in (t.GetStart(), t.GetEnd()):
                    ends.setdefault((q.x, q.y), []).append(t)
            others = [pb._pad_rect_abs(q) for f in self.fp.values() for q in f.Pads() if q.GetNetCode() == code and f.GetReference() != ref]
            vias = {(v.GetPosition().x, v.GetPosition().y): v for v in pb._vias(self.board) if v.GetNetCode() == code}
            inside = lambda q, r: r[0] <= q[0] <= r[2] and r[1] <= q[1] <= r[3]
            todo, seen = [q for q in ends if inside(q, r)] + [q for q in vias if inside(q, r)], set()
            while todo:
                q = todo.pop()
                if q in seen:
                    continue
                seen.add(q)
                for t in ends.get(q, []):
                    if pb._uid(t) in pb.REMOVED:
                        continue
                    a, b = t.GetStart(), t.GetEnd()
                    far = (b.x, b.y) if (a.x, a.y) == q else (a.x, a.y)
                    pb._rm(self.board, t)
                    live = [u for u in ends.get(far, []) if pb._uid(u) not in pb.REMOVED]
                    if any(inside(far, o) for o in others) or len(live) > 1:
                        continue
                    todo.append(far)
                if q in vias and not any(pb._uid(u) not in pb.REMOVED for u in ends.get(q, [])) and not any(inside(q, o) for o in others):
                    pb._rm(self.board, vias[q])
        return nets

    def clear_way(self, ref):
        """Can the part stand here? Other pads, parts, holes and the board edge decide. Tracks and vias of others under its pads are taken
        out when they may be drawn again. Returns the nets to draw again, or None."""
        pb, nets, gone, side = self.pb, set(), [], self.fp[ref].GetLayer()
        if not self.room(ref):
            return None
        cl = pcbnew.FromMM(pb.FINE[2])
        firm = {self.ground} | self.planes | self.rf | self.clock | self.usb | self.switch
        for p, r in self.pads(ref):
            c = p.GetPosition()
            for z in pb._zones(self.board):
                if z.GetIsRuleArea() and z.IsOnLayer(side) and (z.GetDoNotAllowTracks() or z.GetDoNotAllowPads()) and z.Outline().Contains(c):
                    return None
            for k, (t, code, lay) in list(pb._items(self.board)["flat"].items()):
                if lay not in (None, side):
                    continue
                if lay is None:
                    v = t.GetPosition()
                    a, b, hw = (v.x, v.y), (v.x, v.y), pb._via_width(t) / 2
                else:
                    a, b, hw = (t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y), t.GetWidth() / 2
                if code == p.GetNetCode() and lay is not None:
                    continue
                if pb._rect_seg_dist(r, a, b) < hw + (cl if code != p.GetNetCode() else pcbnew.FromMM(0.05)):
                    if t.GetNetname() in firm and not (lay is None and t.GetNetname() in self.planes) or lay is not None and t.GetWidth() > pcbnew.FromMM(0.3):
                        return None
                    gone.append(t)
        for t in gone:
            nets.add(t.GetNetname())
            pb._rm(self.board, t)
        return nets

    def room(self, ref):
        """Is the part clear of the other parts, holes and the board edge where it stands now?"""
        pb, f = self.pb, self.fp[ref]
        side, me = f.GetLayer(), pb._box(f)
        w, h = pb.BOARD_WH
        if me[0] < 0.3 or me[1] < 0.3 or me[2] > w - 0.3 or me[3] > h - 0.3:
            return False
        for r, o in self.fp.items():
            if r == ref or r.startswith(("TP", "FID")) and o.GetLayer() != side:
                continue
            if o.GetLayer() != side and not any(q.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH) for q in o.Pads()):
                continue
            b = self.boxes.setdefault(r, pb._box(o)) if r not in self.small else pb._box(o)
            if me[0] < b[2] - 0.01 and b[0] < me[2] - 0.01 and me[1] < b[3] - 0.01 and b[1] < me[3] - 0.01:
                return False
        return True

    def shifts(self, ref, way):
        """New places for the part that leave the way free, nearest first."""
        pb, (x0, y0, rot0) = self.pb, self.where(ref)
        side, cl = self.fp[ref].GetLayer(), pcbnew.FromMM(pb.FINE[2] + 0.01)
        home = self.home.setdefault(ref, (x0, y0))
        rel = [((r[0] - x0, r[1] - y0, r[2] - x0, r[3] - y0), p.GetNetname()) for p, r in self.pads(ref)]
        turned = lambda r, k: r if k == 0 else (r[1], -r[2], r[3], -r[0]) if k == 1 else (-r[2], -r[3], -r[0], -r[1]) if k == 2 else (-r[3], r[0], -r[1], r[2])
        segs = [(a, b, w / 2) for lay, a, b, w in way["way"] if lay in (None, side)]
        out = []
        for k in (0, 1, 2, 3):
            pads = [(turned(r, k), n) for r, n in rel]
            for i in range(0, 1 + int(self.max / 0.1)):
                d = pcbnew.FromMM(0.1 * i)
                for j in range(8 if i else 1):
                    a = math.pi / 4 * j
                    x, y = x0 + d * math.cos(a), y0 + d * math.sin(a)
                    if math.hypot(x - home[0], y - home[1]) > pcbnew.FromMM(self.max) + 10:
                        continue
                    if all(n == way["net"] or all(pb._rect_seg_dist((r[0] + x, r[1] + y, r[2] + x, r[3] + y), s, e) >= hw + cl for s, e, hw in segs) for r, n in pads):
                        out.append((0.1 * i + (0.35 if k else 0), x, y, (rot0 + 90 * k) % 360))
        out.sort(key=lambda t: t[0])
        keep, seen = [], set()                               # the nearest one of every direction first
        for t in out:
            key = (t[3], round(math.degrees(math.atan2(t[2] - y0, t[1] - x0)) / 45) if t[0] else 0)
            keep.append((key in seen, t))
            seen.add(key)
        return [t for _, t in sorted(keep, key=lambda u: (u[0], u[1][0]))]

    def in_the_way(self, way, among):
        """References of the parts whose pads the way comes too close to."""
        pb, cl, out = self.pb, pcbnew.FromMM(self.pb.FINE[2]), []
        for ref in among:
            side = self.fp[ref].GetLayer()
            if any(p.GetNetname() != way["net"] and pb._rect_seg_dist(r, a, b) < w / 2 + cl
                   for lay, a, b, w in way["way"] if lay in (None, side) for p, r in self.pads(ref)):
                out.append(ref)
        return out

    # ------------------------------------------------------------ one open connection
    def attempt(self, way, refs, budget):
        """Moves the parts, draws everything again. True when the net is whole and nothing else came apart (the board is left changed)."""
        pb, t1 = self.pb, time.time() + budget
        snap, places = self.snapshot(), {r: self.where(r) for r in refs}
        lists = [self.shifts(r, way)[:40] for r in refs]
        if not all(lists):
            return None
        base = {}
        tries = 0
        for n in range(max(len(l) for l in lists)):
            if time.time() > min(t1, self.end) or tries >= 10:
                break
            nets, ok = {way["net"]}, True
            for ref, l in zip(refs, lists):
                if n >= len(l):
                    ok = len(refs) > 1 and ok
                _, x, y, rot = l[min(n, len(l) - 1)]
                nets |= self.free_tracks(ref)
                self.put(ref, x, y, rot)
                more = self.clear_way(ref)
                if more is None:
                    ok = False
                    break
                nets |= more
            if ok:
                tries += 1
                nets = {m for m in nets if m in self.code}
                for m in nets - set(base):                   # how whole these nets were before
                    base[m] = None
                left = max(2.0, min(t1, self.end) - time.time())
                self.close({way["net"]}, left / 2)
                if self.gaps(way["net"]) < self.before[way["net"]]:
                    self.close(nets, left)
                    if sum(self.gaps(m) for m in nets) < sum(self.before.setdefault(m, self.count(snap, places, m)) for m in nets):
                        return {r: self.where(r) for r in refs}
            self.restore(snap, places)
            snap = self.snapshot()
        return None

    def count(self, snap, places, net):
        """Gaps of this net on the board as it was before the trial."""
        now, here = self.snapshot(), {r: self.where(r) for r in places}
        self.restore(snap, places)
        n = self.gaps(net)
        self.restore(now, here)
        return n

    def accept(self, best):
        """KiCad's own check has the last word. Saves the board when it is better, else goes back to the file."""
        pb = self.pb
        trial = os.path.join(self.out, "fix", os.path.basename(self.path))
        os.makedirs(os.path.dirname(trial), exist_ok=True)
        pro = os.path.splitext(self.path)[0] + ".kicad_pro"
        if os.path.exists(pro):
            shutil.copy(pro, os.path.join(self.out, "fix", os.path.basename(pro)))
        pb.fill_zones(self.board)
        pcbnew.SaveBoard(trial, self.board)
        got = self.drc(trial)
        if got is None:
            return best, False
        worse = [k for k in got[0] if got[0][k] > best[0].get(k, 0)]
        if worse and got[1] <= best[1]:                      # tracks that touch: take them out and draw them another way
            def again(board, nets):
                pb.close_open(board, {str(n) for n in board.GetNetsByName().keys()} - set(nets), self.rf | self.switch, self.planes, pb.FINE[2],
                              seconds=40.0, fixed={self.ground} | self.planes | self.rf | self.clock | self.usb)
            pb._ITEMS.clear(), pb._PADS.clear()
            pb.no_shorts(trial, os.path.join(self.out, "fix"), again, self.rf | self.clock | self.usb)
            got = self.drc(trial) or got
            worse = [k for k in got[0] if got[0][k] > best[0].get(k, 0)]
        if got[1] < best[1] and not worse:
            shutil.copy(trial, self.path)
            return got, True
        self.why = f"{got[1]} open" + (f", new faults: {', '.join(worse)}" if worse else "")
        return best, False

    def run(self):
        best = self.drc()
        if os.environ.get("FIX_DEBUG"):
            print(best and (best[0], best[1], best[2]), flush=True)
        if best is None:
            return {"note": "no rule check, nothing moved"}
        first, t0 = best[1], time.time()
        tabu, rounds = set(), 0
        if not first:
            return {"open_before": 0, "open_after": 0}
        self.say(f"{first} connections are open: looking for small parts that stand in their way")
        while best[1] and time.time() < self.end and rounds < 60:
            rounds += 1
            self.load()
            nets = {n for n in best[2] if n in self.code and n not in tabu}
            if not nets:
                break
            self.before = {n: self.gaps(n) for n in nets}
            loose, ways = {r for r in self.small if r in self.fp}, []
            closed, _ = self.close(nets, min(120.0, self.end - time.time()), ghost=loose, explain=ways, only=best[3])
            if closed:                                       # a way was still free
                was = best[1]
                best, ok = self.accept(best)
                if os.environ.get("FIX_DEBUG"):
                    print("free ways", closed, ok, getattr(self, "why", ""), flush=True)
                if ok:
                    closed = was - best[1]
                    self.say(f"{closed} more closed without moving a part, {best[1]} still open")
                    continue
                self.load()
                self.before = {n: self.gaps(n) for n in nets}
                ways = []
                self.close(nets, min(120.0, self.end - time.time()), ghost=loose, explain=ways, only=best[3])
            done = False
            if os.environ.get("FIX_DEBUG"):
                for w in ways:
                    print("way", w["net"], bool(w["way"]), len(w["way"]), self.in_the_way(w, loose), [[f"{p.GetParentFootprint().GetReference()}.{p.GetNumber()}" for p in e][:4] for e in w["ends"]], round(self.end - time.time()), flush=True)
            for way in sorted((w for w in ways if w["way"]), key=lambda w: len(self.in_the_way(w, loose))):
                refs = self.in_the_way(way, loose)
                if not refs:                                 # only tracks in the way: another place for the part at its end may do
                    refs = sorted({p.GetParentFootprint().GetReference() for g in way["ends"] for p in g} & loose - self.pinned)[:1]
                if time.time() > self.end:
                    break
                if not refs or len(refs) > 4:
                    tabu.add(way["net"])
                    continue
                pinned = [r for r in refs if r in self.pinned]
                got = self.attempt(way, refs, 60.0)
                if got is None:
                    if os.environ.get("FIX_DEBUG"):
                        print("no place", refs, way["net"], round(self.end - time.time()), flush=True)
                    tabu.add(way["net"])
                    continue
                moves = "; ".join(f"{r} {math.hypot(x - self.home[r][0], y - self.home[r][1]) / 1e6:.1f} mm" + (", turned" if abs(rot - self.board_rot(r)) > 1 else "")
                                  for r, (x, y, rot) in got.items())
                if pinned:                                   # the brief's table fixes it: only tell the user
                    self.wanted.append({"net": way["net"], "parts": {r: [round(x / 1e6 - self.pb.ORIGIN[0], 2), round(y / 1e6 - self.pb.ORIGIN[1], 2), rot]
                                                                     for r, (x, y, rot) in got.items()}})
                    tabu.add(way["net"])
                    self.load()
                    done = True
                    break
                new, ok = self.accept(best)
                if os.environ.get("FIX_DEBUG"):
                    print("trial", moves, way["net"], ok, getattr(self, "why", ""), flush=True)
                if ok:
                    best = new
                    for r in got:
                        self.moved[r] = moves
                    self.say(f"moved {moves}: {way['net']} is connected, {best[1]} still open")
                    self.moves.append(f"{moves} (for {way['net']})")
                    tabu.clear()
                else:
                    tabu.add(way["net"])
                done = True                                  # the board in memory has changed: read it again
                break
            if not done:
                break
        shutil.rmtree(os.path.join(self.out, "fix"), ignore_errors=True)
        out = {"open_before": first, "open_after": best[1], "moved": self.moves, "seconds": round(time.time() - t0)}
        if self.wanted:
            out["would_help"] = self.wanted
        if best[1]:
            out["next"] = self.next_try(best)
        return out

    def next_try(self, best):
        """What another round of placing and routing should do differently: the parts that stand in the way of the open connections, or crowd
        the pins they start from, a little further away, and those nets drawn first."""
        self.load()
        nets = {n for n in best[2] if n in self.code}
        loose, ways = {r for r in self.small if r in self.fp} - self.pinned, []
        self.before = {n: self.gaps(n) for n in nets}
        self.close(nets, 90.0, ghost=loose, explain=ways, only=best[3])
        moved = {}
        for way in ways:
            for ref in self.in_the_way(way, loose) if way["way"] else ():
                if ref not in moved:
                    self.step_aside(ref, self.shifts(ref, way), moved)
            for g in way["ends"]:
                for p in g:
                    chip = p.GetParentFootprint()
                    if len(list(chip.Pads())) < 5:
                        continue
                    c = p.GetPosition()
                    for ref in sorted(loose - set(moved)):   # room at the chip's pin: small parts within 2.5 mm go 0.4 mm further out
                        f = self.fp[ref]
                        x, y, rot = self.where(ref)
                        d = math.hypot(x - c.x, y - c.y)
                        if f.GetLayer() == chip.GetLayer() and 0 < d < 2.5e6:
                            here = self.home.setdefault(ref, (x, y))
                            to = [(0, x + (x - c.x) / d * e, y + (y - c.y) / d * e, rot) for e in (4e5, 2.5e5)]
                            self.step_aside(ref, [t for t in to if math.hypot(t[1] - here[0], t[2] - here[1]) <= self.max * 1e6 + 10], moved)
        place = {}
        for p in self.spec.get("parts") or []:
            if p["ref"] in self.fp:
                x, y, rot = self.where(p["ref"])
                place[p["ref"]] = [round(x / 1e6 - self.pb.ORIGIN[0], 4), round(y / 1e6 - self.pb.ORIGIN[1], 4), rot % 360, "B" if self.fp[p["ref"]].IsFlipped() else "T"]
        quiet = self.planes | self.power | {self.ground}
        return {"place": place, "free": sorted(set(place) - self.pinned), "first": sorted(n for n in nets if n not in quiet), "moved": sorted(moved)}

    def step_aside(self, ref, places, moved):
        old = self.where(ref)
        for _, x, y, rot in places[:12]:
            self.put(ref, x, y, rot)
            if self.room(ref):
                moved[ref] = (x, y, rot)
                return
        self.put(ref, *old)

    def board_rot(self, ref):
        return self.rot0.get(ref, self.fp[ref].GetOrientationDegrees())


def run(pb, path, out_dir, spec, state, layers, seconds, say):
    f = Fixer(pb, path, out_dir, spec, state, layers, seconds, say)
    f.rot0 = {}
    b = pcbnew.LoadBoard(path)
    for fp in b.GetFootprints():
        f.rot0[fp.GetReference()] = fp.GetOrientationDegrees()
    return f.run()


def stage(pb, spec, width, height, layers, out_dir):
    """By hand, for a finished board: pcb_build.py spec.json W H LAYERS OUT fix"""
    path = os.path.join(out_dir, spec["name"] + ".kicad_pcb")
    state = json.load(open(os.path.join(out_dir, "place_state.json")))
    pb.BOARD_WH[0], pb.BOARD_WH[1] = width, height
    pb.WIDTHS.update(state.get("widths") or {})
    return run(pb, path, out_dir, spec, state, layers, float(os.environ.get("FIX_SECONDS", 600)), pb.step)
