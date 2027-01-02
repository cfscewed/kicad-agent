"""Board rules from IPC and maker guidelines (plan-fix v1.18), on top of what the board house can make (fab_rules.py).

  S1  gap by voltage (IPC-2221C), above 30 V                    kept by the router, the pours and KiCad's check
  S2  0.5 mm between plated holes                               aimed for; places below it are reported
  S3  smallest strip of solder mask between pads                in the board's own rules
  S4  enough vias for the current                               vias added beside hot ones
  S5  a ground via within 5 mm of a fast signal's layer change  added, missing ones reported
  S6  no fast signal across a gap in the ground                 reported (pairs and impedance lines: pair_route.py)
  S7  distance from fast pairs to other signals                 reported
  S8  both pads of small two-pin parts heat up alike            spokes instead of full copper
  S9  paste under large heat pads in several windows            drawn
  S10 stencil thin enough for the smallest opening              reported
  S11 smallest distance between parts, S12 large parts and the board edge       reported

Plain Python on the machine of the agent; on the board the pcb_build.py module is handed over as pb. KICAD_AGENT_EXTRA_RULES=0 switches S4 to S12 off."""
import json
import math
import os
import re
import shutil

HOLES = 0.5                 # mm between the walls of two plated holes (MacroFab)
RETURN = 5.0                # mm, ground via beside a layer change (TI: 200 mil)
# up to this voltage: gap between tracks under solder mask, and between bare pads, in mm (IPC-2221C table 6-1, B4 and B2)
VOLTS = ((30, 0.0, 0.0), (100, 0.30, 0.64), (150, 0.80, 0.64), (300, 0.80, 1.25), (500, 1.60, 2.50))
MAINS = re.compile(r"(?i)(^|[_/])(mains|ac_?(l|n|line|neutral|live)|(85|100|110|115|120|208|220|230|240|277|400)_?v?ac)($|[_\d/])")
FAST = re.compile(r"(?i)(^|[_/\d])(S?CLK|SCK|SCL?K|MCLK|BCLK|TXC|RXC|REFCLK|XTAL|OSC)(_?[A-Z]?\d*)?($|[_/])")


# ------------------------------------------------------------ on the machine of the agent
def gap_for(volts):
    """(gap under solder mask, gap between bare pads) in mm for a voltage."""
    for top, mask, bare in VOLTS:
        if volts <= top + 1e-6:
            return mask, bare
    raise ValueError(f"{volts:g} V: the agent has no spacing rules above 500 V")


def plan(spec, rails, volts, text=""):
    """Voltages above 30 V and the colour of the solder mask, for spec["board"]["layout"]["extra"]. volts(net) reads a voltage out of a name."""
    nets = sorted({n for p in spec.get("parts") or [] for n in (p.get("pins") or {}).values() if n})
    mains = [n for n in nets if MAINS.search(n)]
    if mains:
        raise ValueError(f"mains voltage on {', '.join(mains[:4])}: this needs a safety standard such as IEC 62368-1 and a person who knows it. The agent does not lay out such a board")
    high = {}
    for n in nets:
        v = (rails or {}).get(n) or volts(n) or 0
        if v > 30:
            high[n] = [v, *gap_for(v)]
    colour = re.search(r"(?i)\b(black|white)\b[^\n.]{0,20}\b(solder\s*mask|solder\s*resist)|\b(?:solder\s*mask|solder\s*resist)\b[^\n.]{0,20}\b(black|white)\b", text or "")
    return {"volts": high, "mask": (colour[1] or colour[3]).lower() if colour else "green"}


def mask_web(extra, oz):
    """Smallest strip of solder mask between two openings (usual limit)."""
    return 0.2 if oz == 2 else 0.13 if (extra or {}).get("mask") in ("black", "white") else 0.1


# ------------------------------------------------------------ S1, S2: router, pours, KiCad's check
def widest(extra):
    """The largest gap any net of this board needs: the pours keep it to everything."""
    return max([v[1] for v in ((extra or {}).get("volts") or {}).values()] or [0.0])


def kicad_rules(extra):
    """KiCad's custom rules (.kicad_dru) for the nets above 30 V. Pad to pad is given by the parts."""
    nets = (extra or {}).get("volts") or {}
    if not nets:
        return ""
    out = ["(version 1)"]
    for n, (v, mask, _) in sorted(nets.items()):
        out.append(f'(rule "{re.sub(chr(34), "", n)} {v:g} V, IPC-2221C"\n  (layer outer)\n  (condition "A.NetName == \'{n}\' && !(A.Type == \'Pad\' && B.Type == \'Pad\')")\n'
                   f'  (constraint clearance (min {mask:g}mm)))')
    return "\n".join(out) + "\n"


def write_rules(path, extra):
    """The custom rules stand beside the board file, where kicad-cli and KiCad look for them."""
    text, f = kicad_rules(extra), os.path.splitext(path)[0] + ".kicad_dru"
    if text:
        with open(f, "w", encoding="utf-8") as h:
            h.write(text)


def _blocks(t, word):
    """(start, end) of every (word ...) in the DSN text."""
    for m in re.finditer(rf"\({word}[\s)]", t):
        depth, i, quoted = 0, m.start(), False
        while i < len(t):
            c = t[i]
            if c == '"':
                quoted = not quoted
            elif not quoted:
                depth += (c == "(") - (c == ")")
            i += 1
            if depth == 0:
                break
        yield m.start(), i


def dsn(path, extra, via, spare=0.0):
    """Router rules: holes of vias HOLES apart, and nets above 30 V in classes of their own with the gap they need. via = (size, hole). spare = mm more than
    the gap, where the router's rounding would fall below what the board house makes."""
    t = open(path, encoding="utf-8").read()
    unit = 1000 if re.search(r"\(unit\s+um\)|\(resolution\s+um", t) else 1
    if spare:
        t = re.sub(r"\(clearance\s+([\d.]+)\)", lambda m: f"(clearance {float(m[1]) + spare * unit:g})", t)
    want = max(0.0, HOLES - (via[0] - via[1]))
    s, e = next(_blocks(t, "structure"))
    rules = [(a, b) for a, b in _blocks(t[s:e], "rule")]
    base = [float(x) for x in re.findall(r"\(clearance\s+([\d.]+)\)", t[s:e])]
    if rules and want * unit > max(base or [0]):
        b = s + rules[0][1] - 1
        t = t[:b] + f"  (clearance {want * unit:g} (type via_via))\n    " + t[b:]
    nets, moved = {n: v[1] for n, v in ((extra or {}).get("volts") or {}).items()}, 0
    for a, b in reversed(list(_blocks(t, "class"))):
        block = t[a:b]
        head = re.match(r'\(class\s+("[^"]*"|\S+)', block)
        k = min(i for i in (block.find("(circuit"), block.find("(rule"), len(block) - 1) if i >= 0)
        names = re.findall(r'"[^"]*"|[^\s()"]+', block[head.end():k])
        mine = [n for n in names if n.strip('"') in nets]
        if not mine:
            continue
        more = []
        for g in sorted({nets[n.strip('"')] for n in mine}):
            part = [n for n in mine if nets[n.strip('"')] == g]
            tail = re.sub(r"\s*\(clearance\s+[\d.]+(\s+\(type [^)]*\))?\)", "", block[k:])
            tail = re.sub(r"\(rule", f"(rule\n        (clearance {g * unit:g})", tail, count=1)
            more.append(f"(class {head[1].strip(chr(34))}_V{round(g * 100)}_{len(more)} {' '.join(part)}\n      {tail}")
            moved += len(part)
        t = t[:a] + block[:head.end()] + " " + " ".join(n for n in names if n not in mine) + "\n      " + block[k:] + "\n    " + "\n    ".join(more) + t[b:]
    open(path, "w", encoding="utf-8").write(t)
    return {"hole_gap": want, "high_voltage_nets": moved}


# ------------------------------------------------------------ on the finished board
def _mm(v):
    return v / 1e6


def _dist(a, b):
    return math.hypot(a.x - b.x, a.y - b.y) / 1e6


def is_via(t):
    return t.GetClass() in ("PCB_VIA", "VIA")


def holes(pb, board):
    """Plated holes of different parts or vias closer than HOLES, wall to wall: [(mm, x, y, nets)]."""
    hs = []
    for t in board.GetTracks():
        if is_via(t):
            hs.append((t.GetPosition().x / 1e6, t.GetPosition().y / 1e6, _mm(t.GetDrillValue()) / 2, t.GetNetname(), None))
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetAttribute() == pb.pcbnew.PAD_ATTRIB_PTH and p.GetDrillSize().x:
                hs.append((p.GetPosition().x / 1e6, p.GetPosition().y / 1e6, _mm(min(p.GetDrillSize().x, p.GetDrillSize().y)) / 2, p.GetNetname(), fp.GetReference()))
    hs.sort()
    out = []
    for i, a in enumerate(hs):
        for b in hs[i + 1:]:
            if b[0] - a[0] > HOLES + 3.5:
                break
            d = math.hypot(a[0] - b[0], a[1] - b[1]) - a[2] - b[2]
            if d < HOLES - 0.006 and (a[4] is None or a[4] != b[4]):
                out.append((round(d, 3), round(a[0] - pb.ORIGIN[0], 1), round(a[1] - pb.ORIGIN[1], 1), a[3] if a[3] == b[3] else f"{a[3]} and {b[3]}"))
    return sorted(out)


def fast_nets(board, kinds, layout):
    """Clocks, RF lines, pairs and impedance lines."""
    z = layout.get("impedance") or {}
    named = {n for c in z.get("pairs") or [] if c.get("ohm") for n in (c["p"], c["n"])} | {c["net"] for c in z.get("singles") or []}
    auto = {str(n) for n in board.GetNetsByName().keys() if FAST.search(str(n))}
    return (named | auto | set((kinds or {}).get("rf") or []) | set((kinds or {}).get("clock") or [])), named


def _filled(board, net):
    """{layer: [zones]} with copper of this net."""
    out = {}
    for z in board.Zones():
        if not z.GetIsRuleArea() and z.GetNetname() == net and not (hasattr(z, "IsTeardropArea") and z.IsTeardropArea()):
            for L in z.GetLayerSet().CuStack():
                out.setdefault(L, []).append(z)
    return out


def _hit(zs, L, p, tol=0):
    return any(z.HitTestFilledArea(L, p, tol) for z in zs.get(L, ()))


def return_vias(pb, board, fast, ground, keep):
    """S5: a ground via near every layer change of a fast signal. Returns (added, [net at x, y] still without one)."""
    net = board.FindNet(ground)
    if net is None:
        return 0, []
    pcbnew, zs = pb.pcbnew, _filled(board, ground)
    mine = [t.GetPosition() for t in board.GetTracks() if is_via(t) and t.GetNetname() == ground]
    mine += [p.GetPosition() for fp in board.GetFootprints() for p in fp.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and p.GetNetname() == ground]
    n, left = 0, []
    need = [L for L in zs if L not in (pcbnew.F_Cu, pcbnew.B_Cu)][:1] or [pcbnew.F_Cu, pcbnew.B_Cu]      # the plane, or both pours on 2 layers
    for v in [t for t in board.GetTracks() if is_via(t) and t.GetNetname() in fast and t.GetNetname() != ground]:
        c = v.GetPosition()
        if any(_dist(c, q) <= RETURN for q in mine):
            continue
        x0, y0, done = _mm(c.x) - pb.ORIGIN[0], _mm(c.y) - pb.ORIGIN[1], False
        for r in [0.9 + 0.3 * k for k in range(14)]:
            for a in range(16):
                x, y = x0 + r * math.cos(a * math.pi / 8), y0 + r * math.sin(a * math.pi / 8)
                q = pb.at(x, y)
                if not all(_hit(zs, L, q) for L in need) or not pb._pad_clear(board, x, y, pb._via_r(0.5), net.GetNetCode(), keep=keep, clearance=max(0.2, pb.FINE[2])):
                    continue
                pb._new_via(board, x, y, net, 0.5, 0.3)
                mine.append(q)
                n, done = n + 1, True
                break
            if done:
                break
        if not done:
            left.append(f"{v.GetNetname()} at {x0:.1f}, {y0:.1f}")
    return n, left


def more_vias(pb, board, copper_plan, keep, passes=3):
    """S4: another via beside every via that carries more than it should. Returns (added, [text] still too hot)."""
    if not (copper_plan or {}).get("flow"):
        return 0, []
    import copper as C
    pcbnew = pb.pcbnew
    stack = copper_plan.get("stack") or {}
    outer, inner = (stack.get("outer_um") or 35.0) / 1000, (stack.get("inner_um") or 15.2) / 1000
    thick = lambda L: outer if L in (pcbnew.F_Cu, pcbnew.B_Cu) else inner
    added, left = 0, []
    for k in range(passes):
        left, new = [], 0
        for name, f in sorted(copper_plan["flow"].items()):
            info = board.FindNet(name)
            vias = {(round(_mm(t.GetPosition().x), 3), round(_mm(t.GetPosition().y), 3)): t for t in board.GetTracks() if is_via(t) and t.GetNetname() == name}
            if info is None or not vias or not f.get("in") or not f.get("out"):
                continue
            net = C.Net(board, name, thick)
            src = {q for ref, pins, _ in f["in"] for p in pins for q in net.pads.get((ref, p), [])}
            loads = {}
            for ref, pins, amps in f["out"]:
                ks = [q for p in pins for q in net.pads.get((ref, p), [])]
                for q in ks:
                    if q not in src:
                        loads[q] = loads.get(q, 0) + amps / len(ks)
            if not src or not loads:
                continue
            amps, hot = net.solve(src, loads)[2], {}
            for i, w in enumerate(net.what):
                if w and w[0] == "via":
                    top = C.track_amps(math.pi * w[3], C.PLATING * 1000)
                    if amps[i] > 1.02 * top:
                        key = (round(w[1], 3), round(w[2], 3))
                        hot[key] = max(hot.get(key, (0, top)), (float(amps[i]), top))
            zs = _filled(board, name)
            for key, (a, top) in sorted(hot.items(), key=lambda q: -q[1][0]):
                left.append(f"{name}: {a:.1f} A through one via at {key[0] - pb.ORIGIN[0]:.1f}, {key[1] - pb.ORIGIN[1]:.1f}, good for {top:.1f} A")
                if k == passes - 1 or key not in vias:
                    continue
                v = vias[key]
                c = v.GetPosition()
                on = [L for L in zs if _hit(zs, L, c)]
                ends = [t for t in board.GetTracks() if not is_via(t) and t.GetNetname() == name and any(math.hypot(c.x - q.x, c.y - q.y) < 2000 for q in (t.GetStart(), t.GetEnd()))]
                tr = {t.GetLayer(): t.GetWidth() for t in ends if t.GetLayer() not in on}
                if len(set(on) | set(tr)) < 2:
                    continue
                for n in range(min(4, math.ceil(a / top) - 1)):
                    if not _beside(pb, board, v, info, zs, on, tr, keep):
                        break
                    new += 1
        if not new:
            break
        added += new
        pb.fill_zones(board)
    return added, left


def _beside(pb, board, v, info, zs, on, tr, keep):
    c, hole = v.GetPosition(), _mm(v.GetDrillValue())
    x0, y0 = _mm(c.x) - pb.ORIGIN[0], _mm(c.y) - pb.ORIGIN[1]
    for r in (HOLES + hole + 0.02, HOLES + hole + 0.25, HOLES + hole + 0.6, HOLES + hole + 1.1):
        for a in range(16):
            x, y = x0 + r * math.cos(a * math.pi / 8), y0 + r * math.sin(a * math.pi / 8)
            q = pb.at(x, y)
            if not all(_hit(zs, L, q) for L in on) or not pb._pad_clear(board, x, y, pb._via_r(0.5), info.GetNetCode(), keep=keep, clearance=max(0.2, pb.FINE[2])):
                continue
            made = [pb._new_track(board, pb._copy(c), q, info, _mm(w), L) for L, w in tr.items()]
            if (made and a % 2) or any(pb._collides(board, t, t.GetLayer(), pb.FINE[2]) for t in made):      # only 0, 45 and 90 degrees
                for t in made:
                    pb._rm(board, t)
                continue
            pb._new_via(board, x, y, info, 0.5, 0.3)
            return True
    return False


def equal_heat(pb, board, rf, skip=()):
    """S8: small resistors and capacitors in a full supply area get spokes, so that solder melts on both pads at the same time."""
    pcbnew, n = pb.pcbnew, 0
    for fp in board.GetFootprints():
        ps = list(fp.Pads())
        if not re.match(r"(C|R)\d", fp.GetReference()) or len(ps) != 2 or any(p.GetAttribute() != pcbnew.PAD_ATTRIB_SMD for p in ps) or {p.GetNetname() for p in ps} & set(rf):
            continue
        if max(_mm(p.GetSize().x) * _mm(p.GetSize().y) for p in ps) > 0.8:          # larger than 0603: too heavy to stand up
            continue
        for p in ps:
            if (fp.GetReference(), str(p.GetNumber())) in skip or p.GetLocalZoneConnection() == pcbnew.ZONE_CONNECTION_FULL:
                continue
            p.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_THERMAL)
            n += 1
    return n


def paste_windows(pb, board):
    """S9: one big paste opening under a chip's heat pad becomes a grid of windows with 65% of the area. Returns the parts."""
    pcbnew, out = pb.pcbnew, []
    for fp in board.GetFootprints():
        ps = list(fp.Pads())
        if not re.match(r"(U|IC|Q)\d", fp.GetReference()) or len(ps) < 4:
            continue
        side = pcbnew.F_Paste if fp.GetLayer() == pcbnew.F_Cu else pcbnew.B_Paste
        for p in ps:
            if p.GetAttribute() != pcbnew.PAD_ATTRIB_SMD or not p.IsOnLayer(side) or not p.IsOnLayer(fp.GetLayer()) or p.GetShape() not in (pcbnew.PAD_SHAPE_RECT, pcbnew.PAD_SHAPE_ROUNDRECT):
                continue
            w, h = _mm(p.GetSize().x), _mm(p.GetSize().y)
            m = p.GetSolderPasteMargin(side)
            if min(w, h) < 2.0 or (w + 2 * _mm(m.x)) * (h + 2 * _mm(m.y)) < 0.8 * w * h:
                continue
            nx, ny = max(2, math.ceil(w / 1.8)), max(2, math.ceil(h / 1.8))
            k = math.sqrt(0.65)
            a, o, c = p.GetOrientation().AsRadians(), p.GetOffset(), p.GetPosition()
            lay = p.GetLayerSet()
            lay.RemoveLayer(side)
            p.SetLayerSet(lay)
            only = pcbnew.LSET()
            only.AddLayer(side)
            for i in range(nx):
                for j in range(ny):
                    x, y = (i - (nx - 1) / 2) * w / nx + _mm(o.x), (j - (ny - 1) / 2) * h / ny + _mm(o.y)
                    q = pcbnew.PAD(fp)
                    q.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
                    q.SetShape(pcbnew.PAD_SHAPE_ROUNDRECT)
                    q.SetRoundRectRadiusRatio(0.15)
                    q.SetSize(pcbnew.VECTOR2I(pb.mm(w / nx * k), pb.mm(h / ny * k)))
                    q.SetLayerSet(only)
                    q.SetNumber("")
                    fp.Add(q)
                    q.SetPosition(pcbnew.VECTOR2I(int(c.x + pb.mm(x * math.cos(a) + y * math.sin(a))), int(c.y + pb.mm(-x * math.sin(a) + y * math.cos(a)))))
                    q.SetOrientation(p.GetOrientation())
            out.append(fp.GetReference())
    return sorted(set(out))


def stencil(pb, board):
    """S10: the thickest usual stencil that lets go of the paste in every opening (area ratio above 0.66). Returns (mm, the pad that decides)."""
    pcbnew, worst = pb.pcbnew, (9.0, "")
    for fp in board.GetFootprints():
        for p in fp.Pads():
            for side in (pcbnew.F_Paste, pcbnew.B_Paste):
                if p.IsOnLayer(side) and p.GetAttribute() != pcbnew.PAD_ATTRIB_NPTH:
                    m = p.GetSolderPasteMargin(side)
                    w, h = _mm(p.GetSize().x + 2 * m.x), _mm(p.GetSize().y + 2 * m.y)
                    if min(w, h) > 0:
                        worst = min(worst, (w * h / (2 * (w + h)) / 0.66, f"{fp.GetReference()}.{p.GetNumber()}".rstrip(".")))
    return next((t for t in (0.15, 0.12, 0.10, 0.08) if t <= worst[0] + 1e-6), None), worst[1]


def no_ground(pb, board, nets, ground, least):
    """S6: {net: mm of track without ground copper on the layer beside it}."""
    pcbnew = pb.pcbnew
    zs = _filled(board, ground)
    stack = list(board.GetEnabledLayers().CuStack())
    out = {}
    for t in board.GetTracks():
        if is_via(t) or t.GetNetname() not in nets:
            continue
        i = stack.index(t.GetLayer())
        beside = [L for L in (stack[i - 1] if i else None, stack[i + 1] if i + 1 < len(stack) else None) if L is not None and L in zs]
        a, b, n = t.GetStart(), t.GetEnd(), max(1, math.ceil(_mm(t.GetLength()) / 0.25))
        for k in range(n):
            f = (k + 0.5) / n
            q = pcbnew.VECTOR2I(int(a.x + (b.x - a.x) * f), int(a.y + (b.y - a.y) * f))
            if not any(_hit(zs, L, q, pb.mm(0.3)) for L in beside):
                out[t.GetNetname()] = out.get(t.GetNetname(), 0) + _mm(t.GetLength()) / n
    return {n: round(v, 1) for n, v in out.items() if v >= least}


def crowd(pb, board, pairs, clocks):
    """S7: other signals that run too close beside a fast pair, away from the pins: [(pair, other net, mm of length, gap wanted)]."""
    out = {}
    tr = [t for t in board.GetTracks() if not is_via(t)]
    for c in pairs:
        own = {c["p"], c["n"]}
        pins = [p.GetPosition() for fp in board.GetFootprints() for p in fp.Pads() if p.GetNetname() in own]
        for t in tr:
            if t.GetNetname() not in own:
                continue
            w, a, b = _mm(t.GetWidth()), t.GetStart(), t.GetEnd()
            n = max(1, math.ceil(_mm(t.GetLength()) / 0.25))
            near = [o for o in tr if o.GetLayer() == t.GetLayer() and o.GetNetname() not in own]
            for k in range(n):
                q = (a.x + (b.x - a.x) * (k + 0.5) / n, a.y + (b.y - a.y) * (k + 0.5) / n)
                if any(math.hypot(q[0] - p.x, q[1] - p.y) < 2.5e6 for p in pins):
                    continue
                for o in near:
                    want = 1.27 if o.GetNetname() in clocks else max(0.76, 5 * w)
                    s, e = o.GetStart(), o.GetEnd()
                    if _mm(pb._seg_dist(q, q, (s.x, s.y), (e.x, e.y)) - o.GetWidth() / 2) - w / 2 < want - 0.005:
                        key = (f"{c['p']}/{c['n']}", o.GetNetname(), want)
                        out[key] = out.get(key, 0) + _mm(t.GetLength()) / n / 2
    return sorted(((p, o, round(v, 1), w) for (p, o, w), v in out.items() if v >= 1.0), key=lambda q: -q[2])


def parts_apart(pb, board, balls, width, height, edge_parts):
    """S11 and S12: (pairs of parts too close: [(a, b, mm, wanted)], large parts near the edge: [(ref, mm)])."""
    pcbnew, rects, close, edge = pb.pcbnew, [], [], []
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        ps = [pb._pad_rect(p) for p in fp.Pads() if p.GetNumber()]
        if not ps or re.match(r"(FID|TP|MH|H\d|JP|NT)", ref):
            continue
        r = [min(q[0] for q in ps), min(q[1] for q in ps), max(q[2] for q in ps), max(q[3] for q in ps)]
        for g in fp.GraphicalItems():                            # the drawn body, if there is one
            if g.GetLayer() in (pcbnew.F_Fab, pcbnew.B_Fab) and hasattr(g, "GetShape") and not hasattr(g, "GetText"):
                b = g.GetBoundingBox()
                r = [min(r[0], _mm(b.GetLeft()) - pb.ORIGIN[0]), min(r[1], _mm(b.GetTop()) - pb.ORIGIN[1]), max(r[2], _mm(b.GetRight()) - pb.ORIGIN[0]), max(r[3], _mm(b.GetBottom()) - pb.ORIGIN[1])]
        rects.append((ref, fp.GetLayer(), r, 1.0 if ref in balls else 0.5 if re.match(r"(J|P|X|Y|CN)\d", ref) else 0.25))
        d = min(r[0], r[1], width - r[2], height - r[3])
        if (r[2] - r[0]) * (r[3] - r[1]) > 25 and d < 3.2 - 0.005 and ref not in edge_parts:
            edge.append((ref, round(d, 1)))
    rects.sort(key=lambda q: q[2][0])
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            want = max(a[3], b[3])
            if b[2][0] - a[2][2] > 1.0:
                continue
            d = math.hypot(max(0, b[2][0] - a[2][2], a[2][0] - b[2][2]), max(0, b[2][1] - a[2][3], a[2][1] - b[2][3]))
            if a[1] == b[1] and d < want - 0.005:
                close.append((a[0], b[0], round(d, 2), want))
    return close, edge


def _cost(pb, got):
    """Open connections and faults in KiCad's check, None when it did not run. Silkscreen and courtyard remarks don't count."""
    if "error" in got:
        return None
    v = got.get("violations") or {}
    return got.get("unrouted_connections", 0), sum(n for k, n in v.items() if k in ("shorting_items", "tracks_crossing", "clearance", "hole_clearance", "hole_to_hole", "copper_edge_clearance",
                                                                                 "items_not_allowed", "track_width", "annular_width", "solder_mask_bridge"))


def _named(path):
    """{(part, pad)} of the pads in KiCad's remarks about spokes and open connections."""
    d = json.load(open(path, encoding="utf-8"))
    text = [i.get("description", "") for v in d.get("violations", []) if v.get("type") == "starved_thermal" for i in v.get("items", [])]
    text += [i.get("description", "") for v in d.get("unconnected_items", []) for i in v.get("items", [])]
    return {(m[2], m[1]) for s in text for m in re.finditer(r"[Pp]ad (\S+) \[[^\]]*\] of (\S+)", s)}


def improve(pb, path, out_dir, spec, state, step=print):
    """S4, S5, S8 and S9 on the routed board. Each change is made on a copy and stays only when KiCad's check finds nothing new."""
    import bga
    layout = (spec.get("board") or {}).get("layout") or {}
    kinds, ground, keep = state.get("kinds") or {}, (layout.get("pour") or {}).get("net") or "GND", [tuple(k) for k in state.get("keep", [])]
    report, work = {}, os.path.join(out_dir, "extra")
    os.makedirs(work, exist_ok=True)
    trial, base = os.path.join(work, os.path.basename(path)), os.path.splitext(path)[0]
    if os.path.exists(base + ".kicad_pro"):
        shutil.copy(base + ".kicad_pro", os.path.join(work, os.path.basename(base) + ".kicad_pro"))
    now = _cost(pb, pb.drc(path, work))

    def returns(board):
        fast, _ = fast_nets(board, kinds, layout)
        n, left = return_vias(pb, board, fast, ground, keep)
        return n, {"return_vias": n, "no_return_via": left}

    def spare(board):
        n = bga.drop_unused(pb, board, pb.FANS)
        report["unused_ball_vias"] = report.get("unused_ball_vias", 0)
        return n, {"unused_ball_vias": report["unused_ball_vias"] + n}

    def loose(board):
        n = bga.trim(pb, board, pb.FANS)
        return n, {"loose_ends_cut": n}

    def currents(board):
        n, left = more_vias(pb, board, layout.get("copper"), keep)
        return n, {"vias_for_current": n, "hot_vias": left}

    weak = set()                                                # pads that would hang on too few spokes: they stay as they are

    def heat(board):
        sense = {(u, str(num)) for _, ends in pb.shunts(spec) for u, num in ends.values()} | weak
        n = equal_heat(pb, board, kinds.get("rf") or [], sense)
        return n, {"pads_with_spokes": n}

    def windows(board):
        got = paste_windows(pb, board)
        return len(got), {"paste_windows": got}
    for name, fn in ((("unused ball vias", spare), ("loose ends", loose), ("unused ball vias", spare)) if pb.FANS else ()) + (("vias for the current", currents), ("ground vias at layer changes", returns), ("spokes", heat), ("spokes", heat), ("spokes", heat), ("paste windows", windows)):
        if name == "spokes" and "pads_with_spokes" in report:
            continue
        try:
            if now is None:
                raise RuntimeError("KiCad's check did not run")
            pb._ITEMS.clear()
            pb.REMOVED.clear()
            pb._BOXES.clear()
            board = pb.pcbnew.LoadBoard(path)
            n, said = fn(board)
            if n:
                pb.fill_zones(board)
                pb.pcbnew.SaveBoard(trial, board)
                new = _cost(pb, pb.drc(trial, work))
                if new is None or new[0] > now[0] or new[1] > now[1]:
                    if name == "spokes":
                        weak |= _named(os.path.join(work, "drc.json"))
                    report[name] = f"taken back: {n} places, KiCad's check went from {now} to {new}"
                    if name == "vias for the current":
                        report["hot_vias"] = more_vias(pb, pb.pcbnew.LoadBoard(path), layout.get("copper"), keep, 1)[1]
                    continue
                shutil.copy(trial, path)
                now = new
            report.update(said)
            if name == "spokes":
                report.pop("spokes", None)
        except Exception as e:
            report[name + " error"] = str(e)[:200]
    pb._ITEMS.clear()
    shutil.rmtree(work, ignore_errors=True)
    if report.get("vias_for_current") or report.get("return_vias"):
        step(f"{report.get('vias_for_current', 0)} vias added for the current, {report.get('return_vias', 0)} ground vias beside fast signals")
    return report


def measure(pb, board, spec, state, width, height, balls, limits):
    """What the rules find on the finished board. Returns (numbers for the report, notes for the user)."""
    layout = (spec.get("board") or {}).get("layout") or {}
    extra, kinds, ground = layout.get("extra") or {}, state.get("kinds") or {}, (layout.get("pour") or {}).get("net") or "GND"
    out, notes = {}, []
    few = lambda v, n=5: ", ".join(v[:n]) + (f" and {len(v) - n} more" if len(v) > n else "")
    def part(name, fn):
        try:
            fn()
        except Exception as e:
            out[name + "_error"] = str(e)[:160]

    def s1():
        if extra.get("volts"):
            out["volts"] = extra["volts"]
            notes.append("spacing by voltage (IPC-2221C): " + ", ".join(f"{n} {v:g} V {m:g} mm" for n, (v, m, _) in sorted(extra["volts"].items())))
            bare = []
            for a in board.GetFootprints():
                for p in a.Pads():
                    want = (extra["volts"].get(p.GetNetname()) or (0, 0, 0))[2]
                    if want:
                        for b in board.GetFootprints():
                            if b is not a and b.GetReference() != a.GetReference() and b.GetLayer() == a.GetLayer():
                                for q in b.Pads():
                                    if q.GetNetCode() != p.GetNetCode():
                                        r, s = pb._pad_rect(p), pb._pad_rect(q)
                                        d = math.hypot(max(0, s[0] - r[2], r[0] - s[2]), max(0, s[1] - r[3], r[1] - s[3]))
                                        if d < want - 0.005:
                                            bare.append(f"{a.GetReference()}.{p.GetNumber()} to {b.GetReference()}.{q.GetNumber()} {d:.2f} mm")
            if bare:
                out["bare_pads"] = sorted(set(bare))
                notes.append("WARNING pads with a high voltage too close to another part: " + few(out["bare_pads"]))
            if max(v[0] for v in extra["volts"].values()) > 60:
                notes.append("WARNING more than 60 V: this spacing is for a working circuit, not for the safety of people. Check the safety standard of your product")

    def s2():
        got = holes(pb, board)
        out["holes_close"] = len(got)
        if got:
            low = [g for g in got if g[0] < 0.2 - 0.006]
            notes.append(f"{'WARNING ' if low else ''}{len(got)} pairs of plated holes are closer than {HOLES:g} mm (smallest {got[0][0]:g} mm, {got[0][3]} at {got[0][1]:g}, {got[0][2]:g}). Most board makers can do 0.2 mm, MacroFab lists 0.5 mm")

    def s6():
        fast, named = fast_nets(board, kinds, layout)
        got = no_ground(pb, board, fast - named - {ground}, ground, 1.0 if board.GetCopperLayerCount() >= 4 else 3.0)
        out["no_ground_mm"] = got
        if got:
            notes.append("WARNING fast signals without ground below: " + few([f"{n} {v:g} mm" for n, v in sorted(got.items(), key=lambda q: -q[1])]))

    def s7():
        pairs = [c for c in (layout.get("impedance") or {}).get("pairs") or [] if c.get("ohm")]
        still = set(layout.get("power_nets") or []) | set(state.get("power") or []) | set(kinds.get("high_current") or []) | {ground, "GND"}      # they don't switch
        got = crowd(pb, board, pairs, set(kinds.get("clock") or []) | {str(n) for n in board.GetNetsByName().keys() if FAST.search(str(n))}) if pairs else []
        got = [g for g in got if g[1] not in still]
        out["close_to_pairs"] = got
        if got:
            notes.append("WARNING other signals close beside a fast pair: " + few([f"{o} beside {p} for {v:g} mm (want {w:g} mm apart)" for p, o, v, w in got], 4))

    def s10():
        t, who = stencil(pb, board)
        out["stencil_mm"], out["stencil_pad"] = t, who
        notes.append(f"stencil: {t:g} mm or thinner, the opening at {who} decides" if t else f"WARNING the opening at {who} is too small for a 0.08 mm stencil")

    def s11():
        edge_parts = {f.GetReference() for f in board.GetFootprints() if pb._is_connector(f)} | set(layout.get("edge_parts") or []) | set(layout.get("holes") or []) | set((layout.get("pico") or {}).values() if isinstance(layout.get("pico"), dict) else [])
        close, edge = parts_apart(pb, board, balls, width, height, edge_parts)
        out["parts_close"], out["near_edge"] = close, edge
        if close:
            notes.append("WARNING parts very close together: " + few([f"{a} and {b} {d:g} mm (want {w:g})" for a, b, d, w in close]))
        if edge:
            notes.append("large parts closer than 3.2 mm to the board edge: " + few([f"{r} {d:g} mm" for r, d in edge]))
    for name, fn in (("volts", s1), ("holes", s2), ("ground", s6), ("pairs", s7), ("stencil", s10), ("parts", s11)):
        part(name, fn)
    return out, notes
