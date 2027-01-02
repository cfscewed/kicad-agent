"""What the board house can make (plan-fix v1.15): one set of rules for every board.

Each value is the stricter one of MacroFab's and the usual limits of other board makers, so a board can go to either. Standard rules come first. The extended ones are used when the
brief asks for them, or by pcb.py on its own when the standard rules leave errors that the extended ones resolve.

Words the brief can use:
  2 oz copper                    also as "Outer copper | 2 oz" in the stack-up table; without it 1 oz
  Board thickness: 1.0 mm        for the drill ratio; without it 1.6 mm
  finest standard tracks         the standard limits themselves from the start, costs nothing extra (plan-fix v1.21)
  extended manufacturing         finer tracks, gaps and rings from the start (1 oz only, costs extra)
  extended drills                holes under 0.254 mm from the start (costs extra)
  no extended rules              never use them, also not to resolve errors

These are limits, not wishes: a value of the agent that is already more careful stays as it is.
Plain Python: runs on the machine of the agent and beside pcb_build.py. The board is only touched through the pcbnew module handed over.
"""
import math
import re

# mm: smallest track, gap, copper ring of a via, copper to board edge. Key: (copper weight, extended manufacturing).
MACROFAB = {(1, False): (0.127, 0.127, 0.1016, 0.254), (1, True): (0.0762, 0.0762, 0.0762, 0.0762), (2, False): (0.1524, 0.1524, 0.1524, 0.254)}
USUAL = {(1, 2): (0.10, 0.10, 0.05, 0.2), (1, 4): (0.09, 0.09, 0.05, 0.2), (2, 2): (0.16, 0.16, 0.05, 0.2), (2, 4): (0.15, 0.15, 0.05, 0.2)}      # (copper weight, 2 or 4 and more layers)
PART_RING = {(1, 2): 0.18, (1, 4): 0.15, (2, 2): 0.254, (2, 4): 0.254}      # copper ring of a plated hole for a part (usual limit); MacroFab asks for less
PART_HOLE = 0.5             # mm, plated holes from this size on are for part pins, smaller ones are vias
DRILL = {False: 0.254, True: 0.15}          # MacroFab 0.254 and 0.1016, usual limit 0.15
RATIO = {False: 10, True: 16}               # board thickness / hole (MacroFab)
THICK = (0.4, 4.5)          # MacroFab 0.2 to 6.3 mm, usual limit 0.4 to 4.5 mm
HOLE_COPPER = 0.2           # mm, a hole to copper of another net (usual limit)
PASTE = 0.1524              # mm, smallest stencil opening and smallest gap between two (MacroFab, with a stencil)
SILK = 0.15                 # mm, thinnest silkscreen line (usual limit 0.15, MacroFab 0.127)
ROUTE = 1.0                 # mm, narrowest cut-out or slot without copper (both)
PLATED_SLOT = {2: 0.5, 4: 0.35}             # mm (usual limit)
BARE_HOLE = 0.5             # mm, smallest hole without copper (usual limit)


# ------------------------------------------------------------ reading the brief
def _said(text, words):
    """True or False when the text asks for it or refuses it, None when it says nothing."""
    m = re.search(rf"(?i)\b{words}(?:[ \t]*[:|][ \t]*(yes|no)\b)?", text or "")
    if not m:
        return None
    before = re.split(r"[.;,\n]", text[:m.start()])[-1]
    return (m[1] or "").lower() != "no" and not re.search(r"(?i)\b(no|not|without|don'?t|never)\b", before)


def copper_oz(text):
    """Outer copper weight named in the text, None when it names none. Inner layers don't count."""
    got = []
    for line in (text or "").splitlines():
        for part in re.split(r"[;,.](?!\d)|\band\b", line):
            if re.search(r"\binner\b", part, re.I) or not re.search(r"copper|\bcu\b|outer|board|pcb|layer", part, re.I):
                continue
            got += [float(x) for x in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)[\s-]*(?:oz|ounces?)\b", part, re.I)]
    return max(got) if got else None


def thickness(text):
    m = re.search(r"(?i)\b(?:board|pcb)\s+thick(?:ness)?\b[^\d\n]{0,12}(\d+(?:\.\d+)?)\s*mm", text or "") \
        or re.search(r"(?i)(?<![\d.])(\d+(?:\.\d+)?)\s*mm\s+thick\s+(?:board|pcb)", text or "") \
        or re.search(r"(?i)\b(?:board|pcb)\b[^\n.]{0,40}?(?<![\d.])(\d+(?:\.\d+)?)\s*mm\s+thick\b", text or "") \
        or re.search(r"(?im)^.*\b(?:layers?|FR-?4)\b.{0,40}?(?<![\d.])(\d+(?:\.\d+)?)\s*mm\s+thick\b", text or "")
    return float(m[1]) if m else None


def plan(text, old=None, outer_um=None):
    """Copper weight, thickness and options, for spec["board"]["layout"]["fab"]. old = what an earlier build of this design used."""
    old = old or {}
    oz = max([v for v in (copper_oz(text), outer_um / 35.0 if outer_um else None) if v] or [old.get("oz") or 1])
    out = {"oz": 2 if oz > 1.2 else 1, "thick": thickness(text) or old.get("thick") or 1.6}
    if oz > 2.2:
        raise ValueError(f"{oz:g} oz copper needs a quote from the board house first; the agent has rules for 1 oz and 2 oz")
    if not THICK[0] <= out["thick"] <= THICK[1]:
        raise ValueError(f"the board house rules cover boards from {THICK[0]:g} to {THICK[1]:g} mm thick, the brief says {out['thick']:g} mm")
    never = _said(text, r"extended\s+(?:rules?|options?)")
    drills = _said(text, r"extended\s+drills?")
    fine_ = _said(re.sub(r"(?i)extended\s+drills?", "", text or ""), r"(?:macrofab\s+extended|extended\s+(?:manufacturing|mfg|rules?|options?))")
    asked = {} if old.get("auto") else old              # chosen by the agent itself last time: the standard rules get their chance again
    out["drills"] = bool(asked.get("drills") if drills is None else drills)
    out["extended"] = bool(asked.get("extended") if fine_ is None else fine_)
    if re.search(r"(?i)finest\s+standard\s+(?:tracks?|rules?)", text or ""):   # plan-fix v1.21: a full board with a placement table had no way to ask for it
        out["finer"] = True
    out["never"] = bool(old.get("never") if never is None else never is False)
    if out["never"]:
        out["drills"] = out["extended"] = False
    if out["oz"] == 2 and out["extended"]:
        out["extended"], out["note"] = False, "MacroFab has no extended manufacturing for 2 oz copper: the 2 oz rules are used"
    return out


# ------------------------------------------------------------ the limits
def limits(fab, layers=4):
    """The limits in mm, or None for a design from before these rules."""
    if not fab:
        return None
    n, oz = 2 if layers <= 2 else 4, fab["oz"]
    ext, drills = oz == 1 and bool(fab.get("extended")), bool(fab.get("drills"))
    t, g, r, e = (max(a, b) for a, b in zip(MACROFAB[(oz, ext)], USUAL[(oz, n)]))
    return {"track": t, "gap": g, "ring": r, "edge": e, "part_ring": PART_RING[(oz, n)], "slot": PLATED_SLOT[n], "drill": round(max(DRILL[drills], fab["thick"] / RATIO[drills]), 4),
            "drill_min": DRILL[drills], "ratio": RATIO[drills], "thick": fab["thick"], "oz": oz, "extended": ext, "drills": drills, "finer": bool(fab.get("finer") or ext or drills)}


def asked_for(fab, hints, layers):
    """The placement, exemption or track table of the brief names sizes below the standard rules: then those are the user's choice, and the
    extended options that they need are on from the start."""
    if fab.get("never"):
        return fab
    std, ex = limits({**fab, "extended": False, "drills": False}, layers), hints.get("exempt") or {}
    tracks, vias = [], [ex["via"]] if ex.get("via") else []
    for _, layer, size, _p in hints.get("tracks") or []:
        (vias if layer == "via" else tracks).append(size)
    small = min([ex[k] for k in ("track", "signal_track", "power_track", "rf_track") if ex.get(k)] + [t[0] for t in tracks if t] + [9])
    low = lambda v, k: v < std[k] - 1e-6
    out = dict(fab)
    if fab["oz"] == 1 and (low(small, "track") or low(ex.get("clearance") or 9, "gap") or low(ex.get("edge") or 9, "edge") or any(low((v[0] - v[1]) / 2, "ring") for v in vias if len(v) > 1)):
        out["extended"] = True
    if any(low(v[1], "drill_min") for v in vias if len(v) > 1):
        out["drills"] = True
    return out


def next_steps(fab, small=False):
    """[(name, fab)] to try one after the other when the rules used so far leave errors. A small board is drawn with wider tracks and gaps than the
    standard rules ask for, so it first goes down to the standard limits, which costs nothing. 2 oz copper only has the extended drills."""
    out = []
    if not fab:
        return out
    if small and not fab.get("extended") and not fab.get("finer"):
        out.append(("the finest tracks of the standard rules", {**fab, "finer": True}))
    if not fab.get("never") and not fab.get("extended") and fab["oz"] == 1:
        out.append(("extended manufacturing rules", {**fab, "auto": True, "extended": True, "finer": True}))
    elif not fab.get("never") and fab["oz"] == 2 and not fab.get("drills"):
        out.append(("extended drills", {**fab, "auto": True, "drills": True, "finer": True}))
    return out


def left_over(report):
    """Errors on the finished board that finer tracks, gaps and vias can resolve: (number, text)."""
    d, bad = report.get("drc") or {}, ((report.get("routing") or {}).get("fab") or {}).get("cannot_make") or {}
    n, v = d.get("unrouted_connections") or 0, d.get("violations") or {}
    short = v.get("shorting_items", 0) + v.get("tracks_crossing", 0)
    small = sum(len(w) for k, w in bad.items() if re.match(r"tracks|gaps (?!between stencil)|copper rings", k))
    said = [f"{c} {t}" for c, t in ((n, "open connections"), (short, "shorts"), (small, "places under the board house's limits")) if c]
    return n + short + small, ", ".join(said) or "no errors"


def via(lim, size, drill):
    """The via closest to this one that the board house can make: the same pad with a smaller hole, and a larger pad only when that is not enough."""
    if not lim:
        return size, drill
    most = math.floor(round((size - 2 * lim["ring"]) * 100, 4)) / 100
    d = max(lim["drill"], min(drill, most))
    return max(size, math.ceil(round((d + 2 * lim["ring"]) * 100, 4)) / 100), round(d, 4)


def extended_values(lim):
    """(track, (via, hole), gap) the agent works with under the extended rules, a little above the limits. The ring of the via and the gap
    together also keep other copper HOLE_COPPER away from the hole."""
    gap = max(0.1, lim["gap"])
    size, hole = via(lim, *((0.51, 0.2) if lim["oz"] == 2 else (0.4, 0.2)))
    return max(0.1, lim["track"]), (max(size, math.ceil(round((hole + 2 * (HOLE_COPPER - gap)) * 100, 4)) / 100), hole), gap


def fine(lim, values):
    """(track, (via, hole), gap) of the agent, raised to the limits."""
    if not lim:
        return values
    up = lambda v, low: v if v >= low - 1e-6 else math.ceil(round(low * 1000, 4)) / 1000
    return up(values[0], lim["track"]), via(lim, *values[1]), up(values[2], lim["gap"])


# ------------------------------------------------------------ on the board (pcbnew is handed over)
def settings(pcbnew, ds, lim):
    """Writes the limits into the board's own rules, so that KiCad's check reports what the board house can't make."""
    mm = lambda v: pcbnew.FromMM(float(v))
    if not lim:
        return
    ds.m_MinClearance = max(ds.m_MinClearance, mm(lim["gap"]))
    ds.m_TrackMinWidth = max(ds.m_TrackMinWidth, mm(lim["track"]))
    ds.m_ViasMinAnnularWidth = mm(lim["ring"])
    ds.m_MinThroughDrill = mm(lim["drill"])
    ds.m_HoleClearance = max(ds.m_HoleClearance, mm(HOLE_COPPER))
    ds.m_CopperEdgeClearance = max(ds.m_CopperEdgeClearance, mm(lim["edge"]))
    ds.SetBoardThickness(mm(lim["thick"]))
    nc = ds.m_NetSettings.GetDefaultNetclass()
    size, drill = via(lim, pcbnew.ToMM(nc.GetViaDiameter()), pcbnew.ToMM(nc.GetViaDrill()))
    nc.SetViaDiameter(mm(size))
    nc.SetViaDrill(mm(drill))
    ds.m_MinSilkTextThickness = min(ds.m_MinSilkTextThickness, mm(SILK))


def ring_for(hole, lim):
    return max(lim["ring"], lim["part_ring"]) if hole >= PART_HOLE else lim["ring"]


def pads(pcbnew, fp, lim):
    """Plated holes of a footprint (heat vias, connector pins) that the board house can't make: a larger hole or a wider pad.
    Returns [text]. The gap to the neighbours is KiCad's check."""
    out = []
    if not lim:
        return out
    mm, back = lambda v: pcbnew.FromMM(float(v)), pcbnew.ToMM
    for p in fp.Pads():
        if p.GetAttribute() != pcbnew.PAD_ATTRIB_PTH:
            continue
        h, s, o = p.GetDrillSize(), p.GetSize(), p.GetOffset()
        hx, hy, sx, sy = back(h.x), back(h.y), back(s.x), back(s.y)
        if min(hx, hy) <= 0 or o.x or o.y or p.GetShape() == pcbnew.PAD_SHAPE_CUSTOM:
            continue
        nhx, nhy = max(hx, lim["drill"]), max(hy, lim["drill"])
        up, ring = lambda v: math.ceil(round(v * 100, 4)) / 100, ring_for(min(nhx, nhy), lim)
        nsx = sx if (sx - nhx) / 2 >= ring - 1e-6 else up(nhx + 2 * ring)
        nsy = sy if (sy - nhy) / 2 >= ring - 1e-6 else up(nhy + 2 * ring)
        if (nhx, nhy, nsx, nsy) == (hx, hy, sx, sy):
            continue
        p.SetDrillSize(pcbnew.VECTOR2I(mm(nhx), mm(nhy)))
        p.SetSize(pcbnew.VECTOR2I(mm(nsx), mm(nsy)))
        out.append(f"{fp.GetReference()}.{p.GetNumber()} hole {hx:g} to {nhx:.3g}, pad {sx:g} x {sy:g} to {nsx:g} x {nsy:g} mm")
    return out


def check(pcbnew, board, lim):
    """What the board house can't make: {kind: [where, ...]}. Gaps and the board edge are in KiCad's own check."""
    bad = {}
    if not lim:
        return bad
    back, eps = pcbnew.ToMM, 0.0006
    add = lambda kind, where: bad.setdefault(kind, []).append(where)

    def hole(where, drill, ring):
        if drill < lim["drill_min"] - eps:
            add(f"holes under {lim['drill_min']:.3g} mm", f"{where} {drill:.3g}")
        elif lim["thick"] / drill > lim["ratio"] + 0.02:
            add(f"holes deeper than {lim['ratio']} times their width", f"{where} {lim['thick'] / drill:.1f}")
        low = ring_for(drill, lim) if where[:4] != "via " else lim["ring"]
        if ring is not None and ring < low - eps:
            add(f"copper rings under {low:.3g} mm", f"{where} {ring:.3g}")
    for t in board.GetTracks():
        if t.GetClass() in ("PCB_VIA", "VIA"):
            d = back(t.GetDrillValue())
            hole(f"via {t.GetNetname()}", d, (min(back(t.GetWidth(l)) for l in (pcbnew.F_Cu, pcbnew.B_Cu)) - d) / 2)
        elif back(t.GetWidth()) < lim["track"] - eps:
            add(f"tracks under {lim['track']:.3g} mm", f"{t.GetNetname()} {back(t.GetWidth()):.3g}")
    for fp in board.GetFootprints():
        for p in fp.Pads():
            h, s, o = p.GetDrillSize(), p.GetSize(), p.GetOffset()
            if min(h.x, h.y) <= 0:
                continue
            plated = p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and p.GetShape() != pcbnew.PAD_SHAPE_CUSTOM
            ring = min(back(s.x - h.x) / 2 - abs(back(o.x)), back(s.y - h.y) / 2 - abs(back(o.y))) if plated else None
            where, small = f"{fp.GetReference()}.{p.GetNumber()}", back(min(h.x, h.y))
            hole(where, small, ring)
            low = lim["slot"] if h.x != h.y and plated and small >= PART_HOLE * 0.6 else 0 if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH else ROUTE if h.x != h.y else BARE_HOLE
            if small < low - eps:
                add(f"slots or bare holes under {low:.3g} mm", f"{where} {small:.3g}")
    out = pcbnew.SHAPE_POLY_SET()
    if board.GetBoardPolygonOutlines(out):
        for i in range(out.OutlineCount()):
            for k in range(out.HoleCount(i)):
                b = out.Hole(i, k).BBox()
                if back(min(b.GetWidth(), b.GetHeight())) < ROUTE - eps:
                    add(f"cut-outs under {ROUTE:g} mm", f"{back(b.GetWidth()):.3g} x {back(b.GetHeight()):.3g}")
    for side, w, where in silk_lines(pcbnew, board):
        if back(w) < SILK - eps:
            add(f"silkscreen lines under {SILK:g} mm", f"{where} {back(w):.3g}")
    for kind, where in paste(pcbnew, board, False):
        add(kind, where)
    return {k: sorted(set(v)) for k, v in bad.items()}


def silk_lines(pcbnew, board):
    """(item, line width, where) of all lines and texts on the silkscreen."""
    for owner, items in [("board", board.GetDrawings())] + [(f.GetReference(), [f.Reference(), f.Value()] + list(f.GraphicalItems())) for f in board.GetFootprints()]:
        for g in items:
            if g.GetLayer() not in (pcbnew.F_SilkS, pcbnew.B_SilkS):
                continue
            if hasattr(g, "GetTextThickness"):
                if g.IsVisible() and g.GetTextThickness() > 0:
                    yield g, g.GetTextThickness(), owner
            elif hasattr(g, "GetWidth") and g.GetWidth() > 0:
                yield g, g.GetWidth(), owner


def silk(pcbnew, board, lim):
    """Draws thinner silkscreen lines (KiCad's own footprints have 0.12 mm) at the smallest width that both makers print."""
    n = 0
    for g, w, _ in list(silk_lines(pcbnew, board)) if lim else ():
        if w < pcbnew.FromMM(SILK):
            (g.SetTextThickness if hasattr(g, "GetTextThickness") else g.SetWidth)(pcbnew.FromMM(SILK))
            n += 1
    return n


def _seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _inside(p, poly):
    odd = False
    for a, b in zip(poly, poly[1:] + poly[:1]):
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]:
            odd = not odd
    return odd


def _apart(a, b):
    if any(_inside(p, b) for p in a) or any(_inside(p, a) for p in b):
        return 0.0
    return min(min(_seg(p, q, r) for p in a for q, r in zip(b, b[1:] + b[:1])), min(_seg(p, q, r) for p in b for q, r in zip(a, a[1:] + a[:1])))


def paste(pcbnew, board, repair, fixed=None):
    """Stencil openings: none smaller than PASTE and none closer together than PASTE. repair = make openings that stand too close a little smaller.
    Returns [(kind, where)] of what is still wrong; names of the pads made smaller go into the list fixed."""
    back, bad = pcbnew.ToMM, []
    for cu, layer in ((pcbnew.F_Cu, pcbnew.F_Paste), (pcbnew.B_Cu, pcbnew.B_Paste)):
        def look():
            got = []
            for fp in board.GetFootprints():
                for p in fp.Pads():
                    if not p.IsOnLayer(layer) or p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                        continue
                    m = p.GetSolderPasteMargin(layer)
                    small = back(min(p.GetSize().x + 2 * m.x, p.GetSize().y + 2 * m.y))
                    if small <= 0:
                        continue
                    s = pcbnew.SHAPE_POLY_SET()
                    p.TransformShapeToPolygon(s, cu if p.IsOnLayer(cu) else layer, int(min(m.x, m.y)), pcbnew.FromMM(0.01), pcbnew.ERROR_INSIDE)
                    if not s.OutlineCount():
                        continue
                    o = s.Outline(0)
                    pts = [(back(o.CPoint(i).x), back(o.CPoint(i).y)) for i in range(o.PointCount())]
                    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                    got.append((p, f"{fp.GetReference()}.{p.GetNumber()}", small, pts, (min(xs), min(ys), max(xs), max(ys)), m))
            got.sort(key=lambda g: g[4][0])
            close = []
            for i, a in enumerate(got):
                for b in got[i + 1:]:
                    if b[4][0] - a[4][2] >= PASTE:
                        break
                    if max(a[4][1], b[4][1]) - min(a[4][3], b[4][3]) < PASTE:
                        d = _apart(a[3], b[3])
                        if 0.001 < d < PASTE - 0.0006:                 # openings that touch are one opening
                            close.append((a, b, d))
            return got, close
        got, close = look()
        if repair and close:
            less = {}
            for a, b, d in close:
                for g in (a, b):
                    less[id(g)] = (g, max(less.get(id(g), (0, 0))[1], (PASTE - d) / 2 + 0.002))
            for g, cut in less.values():
                p, m = g[0], g[5]
                cut = min(cut, (g[2] - PASTE) / 2)
                if cut <= 0:
                    continue
                if p.IsOnLayer(cu):
                    p.SetLocalSolderPasteMarginRatio(0.0)
                    p.SetLocalSolderPasteMargin(int(min(m.x, m.y)) - pcbnew.FromMM(cut))
                else:
                    p.SetSize(pcbnew.VECTOR2I(p.GetSize().x - 2 * pcbnew.FromMM(cut), p.GetSize().y - 2 * pcbnew.FromMM(cut)))
                if fixed is not None:
                    fixed.append(g[1])
            got, close = look()
        bad += [(f"stencil openings under {PASTE:.3g} mm", f"{g[1]} {g[2]:.3g}") for g in got if g[2] < PASTE - 0.0006]
        bad += [(f"gaps between stencil openings under {PASTE:.3g} mm", f"{a[1]} and {b[1]} {d:.3g}") for a, b, d in close]
    return bad


def gaps(data, lim):
    """From KiCad's check (its JSON file): copper closer to other copper, to a hole or to the board edge than the board house allows."""
    out = {}
    if not lim:
        return out
    for v in data.get("violations", []):
        low, kind = {"clearance": (lim["gap"], "gaps"), "hole_clearance": (HOLE_COPPER, "gaps between a hole and copper"),
                     "copper_edge_clearance": (lim["edge"], "gaps to the board edge")}.get(v.get("type"), (0, ""))
        m = re.search(r"actual (-?[\d.]+) mm", v.get("description", ""))
        parts = [q[1] for q in (re.search(r"\bof (\S+)", i.get("description", "")) for i in v.get("items", [])) if q]
        if v.get("type") == "hole_clearance" and len(parts) == 2 and parts[0] == parts[1]:
            continue                                        # a locating hole beside a pad of the same connector: drawn by its maker
        if low and m and float(m[1]) < low - 0.0006:
            what = " and ".join(re.sub(r"\s+", " ", i.get("description", ""))[:50] for i in v.get("items", [])[:2])
            out.setdefault(f"{kind} under {low:.3g} mm", []).append(f"{what} {m[1]}")
    return out


def text(lim):
    if not lim:
        return ""
    need = [n for n, on in (("Extended Manufacturing", lim["extended"]), ("Extended Drill", lim["drills"])) if on]
    return (f"board house rules, {'extended' if need else 'standard'}, {lim['oz']} oz copper: track {lim['track']:.3g}, gap {lim['gap']:.3g}, "
            f"via ring {lim['ring']:.3g}, hole {lim['drill']:.3g}, board edge {lim['edge']:.3g} mm or more (board {lim['thick']:g} mm, drill ratio up to {lim['ratio']})"
            + (f". Order it with MacroFab's {' and '.join(need)} option{'s' * (len(need) > 1)}, which cost extra" if need else "")
            + (". Order it with 2 oz copper" if lim["oz"] == 2 else ""))
