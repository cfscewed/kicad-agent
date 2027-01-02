"""Differential pairs and controlled impedance (plan-fix v1.17). Plain Python, no KiCad: used by pcb.py and beside pcb_build.py.

plan(spec, brief, stack) returns, for spec["board"]["layout"]["impedance"]:
  pairs    [{"p", "n", "kind", "ohm", "width", "gap", "real", "skew", "must", "from"}]    ohm None = drawn as a pair, no impedance needed
  singles  [{"net", "ohm", "width", "real"}]                                             other lines with an impedance of their own
  notes    what was assumed, and what this layer stack can't do

The brief can give both as tables, and a table always wins over the names of the nets:
  ## Differential pairs   | Positive | Negative | Ohm | Max mismatch mm |      "none" in Ohm = a pair without an impedance
  ## Impedance table      | Net | Ohm |

Impedances come from the field round the tracks (a small finite-difference solver), with copper thickness, solder mask and the
ground pour beside the tracks. It agrees with the textbook formulas to about 2 %.
"""
import functools
import math
import re

POUR = 0.3                  # mm from a track to the ground pour beside it (pour_zone in pcb_build.py)

# kind: (ohm, largest length difference in mm, must be right or the board is not ready, what it is)
KINDS = {"usb": (90, 2.0, False, "USB 2.0"), "usb3": (90, 0.15, True, "USB 3"), "eth": (100, 1.0, True, "Ethernet"), "hdmi": (100, 0.15, True, "HDMI"),
         "pcie": (85, 0.15, True, "PCI Express"), "sata": (100, 0.15, True, "SATA"), "mipi": (100, 0.15, True, "MIPI"), "lvds": (100, 0.5, True, "LVDS"),
         "can": (None, 5.0, False, "CAN"), "rs485": (None, 5.0, False, "RS-485"), "pair": (None, 0.5, False, "differential pair"),
         "sense": (None, 2.0, False, "measuring lines")}


# ------------------------------------------------------------ the field solver
def _lines(points, fine, grow=1.35):
    """Grid lines through all points, close together at each of them and wider in between."""
    out = []
    for a, b in zip(points, points[1:]):
        left, right, step = [a], [b], min(fine, (b - a) / 2)
        while right[-1] - left[-1] > 2.2 * step:
            left.append(left[-1] + step)
            right.append(right[-1] - step)
            step *= grow
        gap = right[-1] - left[-1]
        if gap > 1.3 * step:
            left.append(left[-1] + gap / 2)
        out += left + right[::-1][:-1]
    return out + [points[-1]]


def _field(x, y, metal, eps, wall):
    """Capacitance per length (in units of eps0) of the track (metal 1) against ground (metal 2), half of the cross-section.
    wall: True = the symmetry line is grounded (the two tracks of a pair carry opposite signals), False = no field crosses it."""
    nx, ny = len(x), len(y)
    dx, dy = [b - a for a, b in zip(x, x[1:])], [b - a for a, b in zip(y, y[1:])]
    V, free, N, S, E, W, D = {}, [], {}, {}, {}, {}, {}
    V = [0.0] * (nx * ny)
    links = [None] * (nx * ny)
    for i in range(nx):
        for j in range(ny):
            k = i * ny + j
            e = lambda a, b: eps[a * ny + b] if 0 <= a < nx - 1 and 0 <= b < ny - 1 else 0.0
            hl, hr = dx[i - 1] if i else 0.0, dx[i] if i < nx - 1 else 0.0
            vd, vu = dy[j - 1] if j else 0.0, dy[j] if j < ny - 1 else 0.0
            right = (e(i, j) * vu + e(i, j - 1) * vd) / 2 / hr if hr else 0.0
            left = (e(i - 1, j) * vu + e(i - 1, j - 1) * vd) / 2 / hl if hl else 0.0
            up = (e(i, j) * hr + e(i - 1, j) * hl) / 2 / vu if vu else 0.0
            down = (e(i, j - 1) * hr + e(i - 1, j - 1) * hl) / 2 / vd if vd else 0.0
            links[k] = (left, right, down, up)
            m = metal(x[i], y[j])
            if m == 1:
                V[k] = 1.0
            elif m == 2 or j == 0 or i == nx - 1 or j == ny - 1 or wall and i == 0:
                V[k] = 0.0
            else:
                free.append((k, left, right, down, up, left + right + down + up))
    om, last = 1.9, 0.0
    for turn in range(900):
        big = 0.0
        for k, l, r, d, u, s in free:
            v = ((l * V[k - ny] if l else 0.0) + r * V[k + ny] + d * V[k - 1] + u * V[k + 1]) / s - V[k]
            V[k] += om * v
            if v > big or -v > big:
                big = abs(v)
        if big < 2e-5:
            break
    c = 0.0                                                  # the energy of the field gives the capacitance
    for i in range(nx):
        for j in range(ny):
            k = i * ny + j
            if i < nx - 1:
                c += links[k][1] * (V[k + ny] - V[k]) ** 2
            if j < ny - 1:
                c += links[k][3] * (V[k + 1] - V[k]) ** 2
    return c


@functools.lru_cache(maxsize=None)
def ohms(w, h, er, t=0.035, mask=0.015, gap=None, pour=None, er_mask=3.8):
    """Impedance of a track w mm wide, h mm above its ground plane. gap = distance to the other track of a pair: then the differential
    impedance. pour = distance to ground copper on the same layer, None = no such copper."""
    half = gap / 2 if gap else 0.0
    a, b = (half, half + w) if gap else (0.0, w / 2)
    far = b + max(12 * h, 4 * w, 2.0) if h < 0.6 else b + 5 * h
    top = h + t + max(10 * h, 3 * (w + half), 2.0) if h < 0.6 else h + t + 5 * h
    fine = min(t / 3, w / 10, h / 6, *((gap / 6,) if gap else ()), *((pour / 6,) if pour else ()))
    xs = sorted({0.0, a, b, far} | ({b + pour} if pour else set()))
    ys = sorted({0.0, h, h + t, top} | ({h + t + mask, h + mask} if mask else set()))
    ys = [v for i, v in enumerate(ys) if i == 0 or v - ys[i - 1] > 1e-6]
    x, y = _lines(xs, fine), _lines(ys, fine)
    eps_ = 1e-9
    def metal(u, v):
        if h - eps_ <= v <= h + t + eps_:
            if a - eps_ <= u <= b + eps_:
                return 1
            if pour and u >= b + pour - eps_:
                return 2
        return 0
    real, air = [], []
    for u, u1 in zip(x, x[1:] + [x[-1]]):
        for v, v1 in zip(y, y[1:] + [y[-1]]):
            mu, mv = (u + u1) / 2, (v + v1) / 2
            over = a - mask <= mu <= b + mask or pour and mu >= b + pour - mask
            real.append(er if mv < h else er_mask if mask and mv < (h + t + mask if over else h + mask) else 1.0)
            air.append(1.0)
    c, c0 = _field(x, y, metal, real, bool(gap)), _field(x, y, metal, air, bool(gap))
    z = 1.012 * 376.73 / math.sqrt(c * c0)                   # the coarse grid gives 1.2 % too little, compared with a grid four times finer
    return 2 * z if gap else z / 2


def width_for(ohm, h, er, t=0.035, mask=0.015, gap=None, pour=None, lo=0.06, hi=3.0):
    """Track width for this impedance. Returns (width, impedance); at an end of the range when there is none inside it."""
    f = lambda w: ohms(round(w, 4), h, er, t, mask, gap, pour)
    zl, zh = f(lo), f(hi)
    if ohm >= zl:
        return lo, zl
    if ohm <= zh:
        return hi, zh
    for _ in range(12):
        # the impedance goes with the logarithm of the width, nearly
        k = (zl - ohm) / (zl - zh)
        w = math.exp(math.log(lo) + min(0.9, max(0.1, k)) * (math.log(hi) - math.log(lo)))
        z = f(w)
        if abs(z - ohm) < 0.004 * ohm:
            return w, z
        if z > ohm:
            lo, zl = w, z
        else:
            hi, zh = w, z
    return w, z


# ------------------------------------------------------------ which nets belong together
RAIL = re.compile(r"^(\w?GND\w*|VSS\w*|V(CC|DD|EE|BUS|BAT|IN|OUT|SYS|REF|PP|NN|P|N|M)?\d*|[+-]?\d+V\w*|V\d+\w*)$", re.I)
NOT_PAIRS = re.compile(r"(^|_)(CP|CAP|FLY|BST|BOOT|SW|SNS|SENSE|ISENSE|ISNS|CS|CSA|SHUNT|IN|INP|AIN|ADC|OUT|SPK|RF\w*|ANT\w*|XTAL|OSC|MOT\w*|PWM\w*)(\d*)(_?[PN+-])$|(^|_)C\d+[PN]$", re.I)


def partner_names(net):
    """Names the other line of a pair may have, when this is the positive one: USB_DP -> USB_DM or USB_DN, TX+ -> TX-, CAN_H -> CAN_L ..."""
    out = []
    for m in re.finditer(r"\+", net):
        out.append(net[:m.start()] + "-" + net[m.end():])
    words = re.split(r"(_)", net)
    for i, w in enumerate(words):
        put = lambda new: out.append("".join(words[:i] + [new] + words[i + 1:]))
        if re.search(r"P\d?$", w, re.I) and w.upper() not in ("SDP", "MP", "TP", "STEP", "STOP", "TEMP"):
            cut = len(w) - (2 if w[-1].isdigit() else 1)
            for c in ("N", "M"):
                put(w[:cut] + (c if w[cut].isupper() else c.lower()) + w[cut + 1:])
        if re.search(r"CAN", net, re.I) and re.search(r"(^|N\d?)H$", w, re.I):
            put(w[:-1] + ("L" if w[-1].isupper() else "l"))
        if re.search(r"485|422", net) and re.fullmatch(r"A|[RT]?X?A", w, re.I):
            put(w[:-1] + ("B" if w[-1].isupper() else "b"))
        if re.fullmatch(r"[RT]?D?POS|PLUS", w, re.I):
            put(re.sub("POS", "NEG", re.sub("PLUS", "MINUS", w.upper())))
    return out


def kind_of(p, n, words=""):
    """What runs over this pair, from the names of the nets and of the parts on them."""
    both = f"{p} {n}".upper()
    if re.search(r"SS_?[RT]X|USB3|SSRX|SSTX", both):
        return "usb3"
    if re.search(r"HDMI|TMDS", both):
        return "hdmi"
    if re.search(r"PCIE|(^|_| )PE[RT]\d?[PN]", both):
        return "pcie"
    if "SATA" in both:
        return "sata"
    if re.search(r"MIPI|CSI|DSI", both):
        return "mipi"
    if "LVDS" in both:
        return "lvds"
    if "CAN" in both:
        return "can"
    if re.search(r"485|422", both):
        return "rs485"
    if re.search(r"USB", both) or re.search(r"(^|[_/])D(P|\+)(_|$)", p, re.I) and re.search(r"(^|[_/])D(M|-|N)(_|$)", n, re.I):
        return "usb"
    if re.search(r"ETH|MDI|(^|_| )TRD|(^|_| )(TD|RD|TX|RX)\d?_?[P+]", both) and (re.search(r"ETH|MDI", both) or re.search(r"RJ45|LAN8|DP83|KSZ|W5500|W5100|RTL8", words, re.I)):
        return "eth"
    return "pair"


def _table(text, heading):
    """Rows of the table under this heading, with the names of its columns."""
    m = re.search(rf"(?mi)^#+[^\n]*\b{heading}\b[^\n]*\n(.*?)(?=^#+\s|\Z)", text or "", re.S)
    rows = [[c.strip().strip("`") for c in l.strip().strip("|").split("|")] for l in (m[1] if m else "").splitlines() if l.lstrip().startswith("|")]
    rows = [r for r in rows if not all(re.fullmatch(r":?-*:?", c) for c in r)]
    return ([c.lower() for c in rows[0]], rows[1:]) if rows else ([], [])


def _ohm(cell, row):
    c = (cell or "").strip().lower()
    if re.fullmatch(r"(none|no|any|-|–|n/?a)?", c):
        return None
    m = re.match(r"(\d+(?:\.\d+)?)", c)
    if not m or not 20 <= float(m[1]) <= 200:
        raise ValueError("an impedance table of the brief can't be read at: " + " | ".join(row)[:80])
    return float(m[1])


def given(text, nets):
    """The two tables of the brief: ([(p, n, ohm or "kind", skew or None)], {net: ohm}). A net that is not in the design stops the run."""
    pairs, singles, bad = [], {}, []
    head, rows = _table(text, "differential pairs?")
    col = lambda head, *names: next((i for i, h in enumerate(head) if any(x in h for x in names)), None)
    o, s = col(head, "ohm", "impedance", "Ω"), col(head, "mismatch", "skew", "difference")
    for r in rows:
        if len(r) < 2:
            continue
        bad += [x for x in r[:2] if x not in nets]
        m = re.match(r"(\d+(?:\.\d+)?)", r[s]) if s is not None and s < len(r) else None
        pairs.append((r[0], r[1], _ohm(r[o], r) if o is not None and o < len(r) else "kind", float(m[1]) if m else None))
    head, rows = _table(text, r"(?:controlled )?impedance table")
    o = col(head, "ohm", "impedance", "Ω")
    for r in rows:
        if len(r) < 2:
            continue
        for net in re.split(r"\s*,\s*", r[0]):
            bad += [net] if net not in nets else []
            v = _ohm(r[o if o is not None and o < len(r) else 1], r)
            if v:
                singles[net] = v
    if bad:
        raise ValueError("the impedance tables of the brief name nets that are not in the design: " + ", ".join(sorted(set(bad))))
    return pairs, singles


def find(spec, power=(), rows=()):
    """[(p, n, kind, where from)]. The pairs of the brief, those the names show, and what they become behind series parts (USB_DP -> 22R -> MCU_DP)."""
    on = {}
    for p in spec.get("parts") or []:
        for num, net in (p.get("pins") or {}).items():
            on.setdefault(net, []).append(p)
    word = lambda *nets: " ".join(str(q.get(k) or "") for net in nets for q in on.get(net, []) for k in ("value", "symbol", "footprint"))
    out, used = [], set()
    for r in rows:
        out.append((r[0], r[1], kind_of(r[0], r[1], word(r[0], r[1])), "the brief"))
        used |= {r[0], r[1]}
    rail = lambda n: n in power or RAIL.match(n)
    for p in sorted(on):
        if p in used or rail(p) or NOT_PAIRS.search(p):
            continue
        for n in partner_names(p):
            if n in on and n not in used and not rail(n):
                out.append((p, n, kind_of(p, n, word(p, n)), "the net names"))
                used |= {p, n}
                break
    i = 0
    while i < len(out):                                      # follow the series resistors, capacitors and beads
        p, n, kind, _ = out[i]
        i += 1
        over = lambda net: {str(q.get("value")): next(x for x in q["pins"].values() if x != net) for q in on.get(net, [])
                            if len(q.get("pins") or {}) == 2 and len(set(q["pins"].values())) == 2 and re.match(r"(R|C|L|FB)\d", str(q.get("ref")))}
        a, b = over(p), over(n)
        for v in a:
            x, y = a[v], b.get(v)
            if y and x != y and not {x, y} & used and not rail(x) and not rail(y):
                out.append((x, y, kind, f"behind {p} and {n}"))
                used |= {x, y}
    return out


# ------------------------------------------------------------ width and gap
def geometry(ohm, h, er, t, mask, least, room):
    """(width, gap, impedance) of a pair on the top layer. Close together, but not so close that the tracks get hair-thin."""
    best = None
    for gap in sorted({max(g, least[1]) for g in (0.15, 0.18, 0.2, 0.25, 0.3)}):
        w, z = width_for(ohm, h, er, t, mask, gap, POUR, least[0], room)
        w = round(w, 2) if round(w, 2) >= least[0] else round(w + 0.005, 2)
        z = ohms(w, h, er, t, mask, gap, POUR)
        # a little off from the wanted value costs, a track close to the smallest width costs, and so does a wide pair (pins are 0.5 mm apart)
        cost = 100 * abs(z / ohm - 1) + 60 * max(0, least[0] + 0.03 - w) + 12 * abs(w + gap - 0.4)
        if best is None or cost < best[0]:
            best = cost, w, gap, z
    return best[1:]


def plan(spec, brief, stack, least=(0.127, 0.127), power=()):
    nets = {n for p in spec.get("parts") or [] for n in (p.get("pins") or {}).values()}
    rows, singles = given(brief, nets)
    layers, notes, thin = int((spec.get("board") or {}).get("layers") or 2), [], False
    h, er, t, mask = stack.get("h"), stack.get("er"), stack.get("outer_um", 35) / 1000, stack.get("mask_um", 15) / 1000
    least = (max(0.127, least[0]), max(0.127, least[1]))
    if not h:                                                # two layers: the ground is on the other side of the board
        h, er, thin = 1.5, er or 4.5, True
    out = []
    ask = {(r[0], r[1]): r for r in rows}
    for p, n, kind, source in find(spec, power, rows):
        ohm, skew, must, what = KINDS[kind]
        r = ask.get((p, n))
        if r:
            ohm, skew, must = ohm if r[2] == "kind" else r[2], r[3] or skew, must or r[2] not in ("kind", None)
        if layers < 2 or not ohm:
            w, gap, z = max(0.2, least[0]), max(0.2, least[1]), None
        else:
            w, gap, z = geometry(ohm, h, er, t, mask, least, 0.3 if thin else 0.5)             # not wider than the pins they come from
            if abs(z / ohm - 1) > 0.1:
                notes.append(f"{p}/{n}: {ohm:g} ohm can't be reached on this layer stack, {z:.0f} ohm is the nearest" + (". Use 4 layers" if thin else ""))
            elif thin:
                notes.append(f"{p}/{n}: on 2 layers the {ohm:g} ohm depend on the ground copper right beside both tracks; 4 layers are safer" + (" and needed for this speed" if must else ""))
        out.append({"p": p, "n": n, "kind": kind, "what": what, "ohm": ohm, "width": w, "gap": gap, "real": round(z, 1) if z else None, "skew": skew, "must": bool(must), "from": source})
        if kind == "pair" and not r:
            notes.append(f"{p}/{n} look like a pair: drawn side by side without an impedance. Put them in the brief's table of differential pairs when they need one")
    one = []
    inside = {x for q in out for x in (q["p"], q["n"])}
    for net, ohm in sorted(singles.items()):
        if net in inside:
            notes.append(f"{net} is half of a pair: its line in the impedance table is not used")
            continue
        w, z = width_for(ohm, h, er, t, mask, None, POUR, least[0], 0.5 if thin else 1.0)
        w = max(least[0], round(w, 2))
        z = ohms(w, h, er, t, mask, None, POUR)
        if abs(z / ohm - 1) > 0.1:
            notes.append(f"{net}: {ohm:g} ohm can't be reached on this layer stack, {z:.0f} ohm is the nearest" + (". Use 4 layers" if thin else ""))
        one.append({"net": net, "ohm": ohm, "width": w, "real": round(z, 1)})
    return {"pairs": out, "singles": one, "notes": notes, "h": h, "er": er}


def text(c):
    """One line for the user."""
    out = []
    for q in c.get("pairs") or []:
        out.append(f"{q['p']}/{q['n']} ({q['what']}): " + (f"{q['ohm']:g} ohm = {q['width']:g} mm tracks, {q['gap']:g} mm apart (calculated {q['real']:g})" if q["ohm"] else
                                                          f"side by side, {q['width']:g} mm tracks, {q['gap']:g} mm apart"))
    out += [f"{q['net']}: {q['ohm']:g} ohm = {q['width']:g} mm (calculated {q['real']:g})" for q in c.get("singles") or []]
    return "; ".join(out)
