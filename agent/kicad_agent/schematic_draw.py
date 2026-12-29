"""Draws a schematic the way a person does: parts wired together around their chip, signals running
left to right, supplies pointing up, ground pointing down, one titled frame per module.

build(spec) returns {file name: text} like schematic.build_pages, which calls it and falls back to the plain
"label on every pin" drawing when this one cannot draw a design or its own netlist check fails.

How it works (all positions are whole steps of 1.27 mm, y points down):
  1. Every pin of a chip or connector (an "anchor") starts a row. The row follows the net: capacitors and
     resistors to ground hang below the wire, pull-ups stand on it, series parts sit in it, and the net behind
     a series part goes on the same way. Nets of other modules end in a global label.
  2. A row is one rigid drawing. The cheapest free spot beside its pin is searched (length, bends, crossings).
     Several orders are tried per chip and the best one is kept.
  3. Parts no chip pin leads to (matching networks, filters, capacitor banks) become rows of their own.
  4. Chips and rows of a module are packed into its frame, and trunks of one net in it are joined by a wire if
     a short clean path exists. Otherwise the net name on both wires joins them.
  5. Frames are packed on ANSI A or B sheets.
  6. check() reads the finished drawing back as a netlist and compares it with the spec.
"""
import heapq
import itertools
import math
import random
import re
from functools import lru_cache

from . import schematic as S

U = 1.27                     # mm per step
BIAS = 700                   # bit offset, so that negative x fits in the masks
CW = 0.93                    # steps per character of 1.27 mm text
GND_RE = re.compile(r"^(GND|AGND|DGND|PGND|SGND|VSS)(_?\w*)$", re.I)
SUPPLY_RE = re.compile(r"^(\+?\d+V\d*(_\w+)?|\+?V(IN|OUT|BUS|BAT|SYS|CC|DD|EE|EXT|MOT|IO|AA|PP|USB|REG)\w*)$", re.I)
V_NET_RE = re.compile(r"^\+?V[A-Z0-9_]+$", re.I)          # a supply only if a supply pin of a chip is on it
NOT_SUPPLY_RE = re.compile(r"(SENSE|DIV|DET|REF|FB|_EN|ADC|MON|CAP)", re.I)
IN_LINE_RE = re.compile(r"(^Device:(L|Fuse|FerriteBead|Polyfuse|D|D_Schottky)(_|$)|^Diode:|^Jumper:|InductorS?)", re.I)
MAX_ROW = 130                # steps, a row longer than this goes on as a row of its own
CROSS = 9                    # what a wire crossing costs, in steps
MAX_HANG = 4                 # up to this many capacitors hang on a chip's supply pin, more become a bank
GND_SYM, SUP_SYM, FLAG_SYM = "power:GND", "power:VCC", S.FLAG_SYMBOL


class CannotDraw(Exception):
    pass


def tw(text):
    return int(math.ceil(len(str(text)) * CW + 0.4))


# ------------------------------------------------------------------ symbols

def _forms(text):
    return re.finditer(r'\(symbol\s+"([^"]+)_(\d+)_(\d+)"', text)


@lru_cache(maxsize=None)
def units(sid):
    """{unit: (pins, body)}: pins = [(number, x, y, angle, length, hidden)] in steps, y up; body box in steps."""
    text = CHIPS.get(sid) or S.symbol_chain(sid)[-1][1]
    pins, pts = {}, {}
    for m in _forms(text):
        u, style = int(m.group(2)), int(m.group(3))
        if style > 1:
            continue
        blk = S._balanced(text, m.start())
        for pm in re.finditer(r"\(pin\s", blk):
            p = S._balanced(blk, pm.start())
            at = re.search(r"\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+(-?[\d.]+))?\)", p)
            ln = re.search(r"\(length\s+(-?[\d.]+)\)", p)
            num = re.search(r'\(number\s+"([^"]*)"', p)
            x, y = float(at[1]) / U, float(at[2]) / U
            if abs(x - round(x)) > 0.02 or abs(y - round(y)) > 0.02:
                raise CannotDraw(f"{sid} pin {num[1]} is off the 1.27 mm grid")
            pins.setdefault(u, []).append((num[1], round(x), round(y), int(float(at[3] or 0)) % 360,
                                           float(ln[1]) / U if ln else 0.0,
                                           bool(re.search(r"\(hide yes\)|\shide[\s)]", p.split("(name")[0]))))
        gfx = blk
        for pm in reversed(list(re.finditer(r"\((pin|text)\s", blk))):
            gfx = gfx.replace(S._balanced(blk, pm.start()), "")
        for x, y in S.GRAPHIC_PT_RE.findall(gfx):
            pts.setdefault(u, []).append((float(x) / U, float(y) / U))
        for c in re.finditer(r"\(circle\s+\(center\s+(-?[\d.]+)\s+(-?[\d.]+)\)\s+\(radius\s+([\d.]+)\)", gfx):
            x, y, r = (float(v) / U for v in c.groups())
            pts.setdefault(u, []).extend([(x - r, y - r), (x + r, y + r)])
    ids = sorted(set(u for u in list(pins) + list(pts) if u)) or [1]
    out = {}
    for u in ids:
        ps = pins.get(0, []) + pins.get(u, [])
        g = pts.get(0, []) + pts.get(u, []) or [(-1, -1), (1, 1)]
        out[u] = (ps, (min(p[0] for p in g), min(p[1] for p in g), max(p[0] for p in g), max(p[1] for p in g)))
    return out


CHIPS = {}                   # drawn here: {symbol id: text}


def chip(p):
    """A chip whose library symbol is only a pin row (Conn_01xNN stands in for it) gets a box with pins on all sides:
    supplies on top, ground below, the others in number order down the left and the right side."""
    m = re.match(r"Connector_Generic:Conn_01x(\d+)$", p["symbol"])
    if not m or not re.match(r"(U|IC)\d", p["ref"]) or int(m[1]) < 5:
        return p
    nets = {str(k): v for k, v in (p.get("pins") or {}).items()}
    nums = [str(i + 1) for i in range(int(m[1]))]
    if not set(nets) <= set(nums):
        return p
    gnd = [n for n in nums if nets.get(n) and GND_RE.match(nets[n])]
    sup = [n for n in nums if nets.get(n) and SUPPLY_RE.match(nets[n]) and not NOT_SUPPLY_RE.search(nets[n])]
    side = [n for n in nums if n not in gnd and n not in sup]
    half = (len(side) + 1) // 2
    left, right = side[:half], side[half:][::-1]
    if not side or max(len(gnd), len(sup)) > 14:
        return p
    w = max(8, len(gnd) + 3, len(sup) + 3)              # half width and half height in steps
    w += w % 2
    h = max(len(left), len(right)) + 1
    rows = []

    def pin(n, x, y, a):
        rows.append(f'    (pin passive line (at {round(x * U, 2)} {round(y * U, 2)} {a}) (length {2 * U}) (name "" (effects (font (size 1.27 1.27)))) '
                    f'(number "{n}" (effects (font (size 1.27 1.27)))))')
    for ns, x, a in ((left, -w - 2, 0), (right, w + 2, 180)):
        for i, n in enumerate(ns):
            pin(n, x, h - 1 - 2 * i, a)
    for ns, y, a in ((sup, h + 2, 270), (gnd, -h - 2, 90)):
        for i, n in enumerate(ns):
            pin(n, 2 * i - len(ns) + 1, y, a)
    name = re.sub(r"[^A-Za-z0-9_.+-]+", "_", str(p.get("value") or p["ref"]))
    font = "(effects (font (size 1.27 1.27)))"
    text = "\n".join([f'(symbol "{name}" (exclude_from_sim no) (in_bom yes) (on_board yes)',
                      f'  (property "Reference" "U" (at 0 0 0) {font})', f'  (property "Value" "{name}" (at 0 0 0) {font})',
                      f'  (symbol "{name}_0_1" (rectangle (start {round(-w * U, 2)} {round(h * U, 2)}) (end {round(w * U, 2)} {round(-h * U, 2)}) '
                      "(stroke (width 0.254) (type default)) (fill (type background))))", f'  (symbol "{name}_1_1"', *rows, "  )", ")"])
    sid = f"Agent_Chips:{name}"
    k = 2
    while CHIPS.get(sid, text) != text:                  # the same chip wired differently
        sid = f"Agent_Chips:{name}_{k}"
        k += 1
    if k > 2:
        text2 = text.replace(f'"{name}', f'"{name}_{k - 1}')
        CHIPS[sid] = text2
    else:
        CHIPS[sid] = text
    return dict(p, symbol=sid)


def turn(x, y, rot, mir=False):
    """Symbol point (y up) to sheet offset (y down) for a symbol turned rot degrees, optionally mirrored left-right."""
    y = -y
    if rot == 90:
        x, y = y, -x
    elif rot == 180:
        x, y = -x, -y
    elif rot == 270:
        x, y = -y, x
    return (-x if mir else x), y


def _dir(angle, rot=0, mir=False):
    """Unit step away from the body for a pin with this library angle."""
    dx, dy = {0: (-1, 0), 180: (1, 0), 90: (0, -1), 270: (0, 1)}[angle]
    return turn(dx, dy, rot, mir)


# ------------------------------------------------------------------ canvas

class Canvas:
    """A drawing plus bit masks (one integer per grid row) of what it covers."""
    __slots__ = ("s", "h", "v", "n", "items", "wires", "cost")

    def __init__(self):
        self.s, self.h, self.v, self.n = {}, {}, {}, {}     # bodies and texts, wires -, wires |, nodes
        self.items, self.wires, self.cost = [], [], 0.0

    def copy(self):
        c = Canvas()
        c.s, c.h, c.v, c.n = dict(self.s), dict(self.h), dict(self.v), dict(self.n)
        c.items, c.wires, c.cost = list(self.items), list(self.wires), self.cost
        return c

    @staticmethod
    def _span(a, b):
        return ((1 << (b - a + 1)) - 1) << (a + BIAS)

    def solid(self, x0, y0, x1, y1):
        a, b = math.ceil(x0 - 0.35), math.floor(x1 + 0.35)
        if b < a:
            a = b = round((x0 + x1) / 2)
        m = self._span(a, b)
        lo, hi = math.ceil(y0 - 0.2), math.floor(y1 + 0.2)
        if hi < lo:
            lo = hi = round((y0 + y1) / 2)
        for y in range(lo, hi + 1):
            self.s[y] = self.s.get(y, 0) | m

    def text(self, x0, y, x1):
        """One line of text centred on height y."""
        a, b = math.ceil(x0 - 0.35), max(math.floor(x1 + 0.35), math.ceil(x0 - 0.35))
        for r in range(math.ceil(y - 0.75), math.floor(y + 0.75) + 1):
            self.s[r] = self.s.get(r, 0) | self._span(a, b)

    def node(self, x, y):
        self.n[y] = self.n.get(y, 0) | 1 << (x + BIAS)

    def wire(self, net, x0, y0, x1, y1):
        if (x0, y0) == (x1, y1):
            return
        if x0 != x1 and y0 != y1:
            raise CannotDraw("slanted wire")
        self.wires.append((net, x0, y0, x1, y1))
        if y0 == y1:
            self.h[y0] = self.h.get(y0, 0) | self._span(min(x0, x1), max(x0, x1))
        else:
            for y in range(min(y0, y1), max(y0, y1) + 1):
                self.v[y] = self.v.get(y, 0) | 1 << (x0 + BIAS)
        self.node(x0, y0)
        self.node(x1, y1)

    def box(self):
        x0 = y0 = 10 ** 6
        x1 = y1 = -10 ** 6
        for d in (self.s, self.h, self.v, self.n):
            for y, m in d.items():
                if m:
                    y0, y1 = min(y0, y), max(y1, y)
                    x0 = min(x0, (m & -m).bit_length() - 1 - BIAS)
                    x1 = max(x1, m.bit_length() - 1 - BIAS)
        return x0, y0, x1, y1

    def hits(self, o, dx, dy):
        """None if drawing o fits here moved by (dx, dy), else the number of wire crossings it makes... -1 = no fit."""
        cross = 0
        rows = set(o.s) | set(o.h) | set(o.v) | set(o.n)
        for y in rows:
            Y = y + dy
            As, Ah, Av, An = self.s.get(Y, 0), self.h.get(Y, 0), self.v.get(Y, 0), self.n.get(Y, 0)
            if not (As or Ah or Av or An):
                continue
            s, h, v, n = o.s.get(y, 0), o.h.get(y, 0), o.v.get(y, 0), o.n.get(y, 0)
            if dx >= 0:
                s, h, v, n = s << dx, h << dx, v << dx, n << dx
            else:
                s, h, v, n = s >> -dx, h >> -dx, v >> -dx, n >> -dx
            if s & (As | Ah | Av | An) or (h | v | n) & As or h & Ah or v & Av \
                    or n & (Ah | Av | An) or An & (h | v):
                return -1
            cross += (h & Av).bit_count() + (v & Ah).bit_count()
        return cross

    def add(self, o, dx=0, dy=0):
        for mine, his in ((self.s, o.s), (self.h, o.h), (self.v, o.v), (self.n, o.n)):
            for y, m in his.items():
                mine[y + dy] = mine.get(y + dy, 0) | (m << dx if dx >= 0 else m >> -dx)
        self.wires += [(n, a + dx, b + dy, c + dx, d + dy) for n, a, b, c, d in o.wires]
        self.items += [move(i, dx, dy) for i in o.items]
        self.cost += o.cost


def move(i, dx, dy):
    i = dict(i, x=i["x"] + dx, y=i["y"] + dy)
    if "texts" in i:
        i["texts"] = [(t, x + dx, y + dy, j) for t, x, y, j in i["texts"]]
    if i.get("box"):
        i["box"] = (i["box"][0] + dx, i["box"][1] + dy, i["box"][2])
    return i


# ------------------------------------------------------------------ drawing one part

class Part:
    def __init__(self, p, unit=1, first=True):
        self.p, self.ref, self.sid, self.unit, self.first = p, p["ref"], p["symbol"], unit, first
        self.value = str(p.get("value", ""))
        self.nets = {str(k): v for k, v in (p.get("pins") or {}).items()}
        self.pins, self.body = units(self.sid)[unit]
        seen, self.spots = {}, []
        for num, x, y, a, ln, hid in self.pins:          # stacked pins share one spot
            net = self.nets.get(num)
            if (x, y) in seen:
                s = seen[(x, y)]
                if net and s["net"] and net != s["net"]:
                    raise CannotDraw(f"{self.ref} pins {s['num']} and {num} share a spot but not a net")
                s["net"] = s["net"] or net
                s["nums"].append(num)
                continue
            seen[(x, y)] = s = {"num": num, "nums": [num], "x": x, "y": y, "a": a, "len": ln, "net": net}
            self.spots.append(s)
        self.key = (self.ref, unit)
        self.half = self.half1 = max(1.0, abs(self.body[0]), abs(self.body[2]))      # half width when upright

    def item(self, x, y, rot=0, mir=False, texts=()):
        return {"k": "sym", "part": self, "x": x, "y": y, "rot": rot, "mir": mir, "texts": list(texts)}


def put_symbol(cv, part, x, y, rot=0, mir=False):
    """Body and pin lines of a part on the canvas; texts are added by the caller."""
    bx0, by0, bx1, by1 = part.body
    a, b = turn(bx0, by0, rot, mir), turn(bx1, by1, rot, mir)
    cv.solid(x + min(a[0], b[0]), y + min(a[1], b[1]), x + max(a[0], b[0]), y + max(a[1], b[1]))
    for s in part.spots:
        px, py = turn(s["x"], s["y"], rot, mir)
        dx, dy = _dir(s["a"], rot, mir)
        for k in range(3):                               # graphics may reach past a pin (LED arrows): keep its way out free
            X, Y = x + px + dx * k, y + py + dy * k
            if cv.s.get(Y, 0) >> (X + BIAS) & 1:
                cv.s[Y] ^= 1 << (X + BIAS)
        for k in range(1, int(s["len"] + 0.5) + 1):
            cv.solid(x + px - dx * k, y + py - dy * k, x + px - dx * k, y + py - dy * k)
        cv.node(x + px, y + py)
        if not s["net"]:
            cv.items.append({"k": "nc", "x": x + px, "y": y + py})
            cv.solid(x + px, y + py, x + px, y + py)


def put_power(cv, net, x, y, way=None):
    """A supply or ground symbol whose pin is at (x, y); way 'u', 'd', 'l' or 'r' is where it points."""
    gnd = bool(GND_RE.match(net))
    way = way or ("d" if gnd else "u")
    rot = {"d": {"d": 0, "r": 90, "u": 180, "l": 270}, "u": {"u": 0, "l": 90, "d": 180, "r": 270}}["d" if gnd else "u"][way]
    w = tw(net)
    if way == "d":
        t = (net, x, y + 3, "c")
        cv.solid(x - 1, y + 1, x + 1, y + 1)
        cv.solid(x - w / 2, y + 2, x + w / 2, y + 4)
    elif way == "u":
        t = (net, x, y - 3, "c")
        cv.solid(x - 0.5, y - 2, x + 0.5, y - 1)
        cv.solid(x - w / 2, y - 3, x + w / 2, y - 3)
    elif way == "r":
        t = (net, x + 2.6, y, "l")
        cv.solid(x + 1, y - 1, x + 2, y + 1)
        cv.solid(x + 2, y, x + 2.6 + w, y + 1)
    else:
        t = (net, x - 2.6, y, "r")
        cv.solid(x - 2, y - 1, x - 1, y + 1)
        cv.solid(x - 2.6 - w, y, x - 2, y + 1)
    cv.node(x, y)
    cv.items.append({"k": "pwr", "net": net, "x": x, "y": y, "rot": rot, "mir": False, "texts": [t]})


def put_label(cv, net, x, y, way, glob):
    """A net name at the end of a wire (way = 'l', 'r', 'u' or 'd')."""
    w = tw(net) + (2 if glob else 0)
    if glob:
        box = {"r": (x + 1, y, x + w, y + 1), "l": (x - w, y, x - 1, y + 1), "u": (x, y - w, x, y - 1), "d": (x, y + 1, x, y + w)}[way]
    else:
        box = {"r": (x, y - 1, x + w, y - 1), "l": (x - w, y - 1, x, y - 1), "u": (x - 1, y - w, x - 1, y), "d": (x - 1, y, x - 1, y + w)}[way]
    cv.solid(*box)
    cv.node(x, y)
    cv.items.append({"k": "lab", "net": net, "x": x, "y": y, "way": way, "glob": glob, "box": None})


# ------------------------------------------------------------------ one module

class Module:
    def __init__(self, name, parts, ctx):
        self.name, self.ctx = name, ctx
        self.anchors, self.twos, self.ones, self.loose = [], [], [], []
        for p in parts:
            us = units(p["symbol"])
            if not any(ps for ps, _b in us.values()):
                self.loose.append(Part(p))
                continue
            live = [u for u in us if us[u][0]]
            for i, u in enumerate(live):
                part = Part(p, u, i == 0)
                if len(live) > 1:
                    part.kind = "anchor"
                else:
                    self._classify(part)
                {"two": self.twos, "one": self.ones, "anchor": self.anchors}[part.kind].append(part)
        self.on = {}                                     # net -> two- and one-pin parts of this module
        for t in self.twos:
            for n in t.ends:
                self.on.setdefault(n, []).append(t)
        for t in self.ones:
            self.on.setdefault(t.net, []).append(t)
        self.order = {p["ref"]: i for i, p in enumerate(parts)}
        self.anchor_nets = {}
        for a in self.anchors:
            for s in a.spots:
                if s["net"]:
                    self.anchor_nets.setdefault(s["net"], []).append(a)
        self.hang = {}                                   # (anchor key, rail) -> parts to ground that belong to it
        for t in self.twos:
            rail = next((n for n in t.ends if ctx.supply(n)), None)
            if rail and any(ctx.gnd(n) for n in t.ends):
                own = self.anchor_nets.get(rail)
                if own:
                    before = [a for a in own if self.order[a.ref] < self.order[t.ref]]
                    a = max(before, key=lambda a: self.order[a.ref]) if before else min(own, key=lambda a: self.order[a.ref])
                    self.hang.setdefault((a.key, rail), []).append(t)

    def _classify(self, part):
        """'two': two ends on one line (R, C, L, crystals); 'one': test point, antenna; else 'anchor'."""
        ctx, sp = self.ctx, part.spots
        part.kind = "anchor"
        if any(s["net"] is None for s in sp) and len(sp) <= 2:
            return
        main = sp if len(sp) == 2 else [s for s in sp if s["net"] and not ctx.gnd(s["net"])]
        if len(sp) <= 5 and len(main) == 2 and (len(sp) == 2 or all(ctx.gnd(s["net"] or "GND") for s in sp if s not in main)):
            a, b = main
            if a["net"] != b["net"] and (a["a"] - b["a"]) % 360 == 180 and \
                    ((a["x"] == b["x"] and a["a"] in (90, 270)) or (a["y"] == b["y"] and a["a"] in (0, 180))):
                part.kind, part.ends, part.main = "two", (a["net"], b["net"]), main
                part.span = abs(a["x"] - b["x"]) + abs(a["y"] - b["y"])
                bx0, by0, bx1, by1 = part.body
                flat = a["y"] == b["y"]
                part.half = max(abs(by0 - a["y"]), abs(by1 - a["y"])) if flat else max(abs(bx0 - a["x"]), abs(bx1 - a["x"]))
                part.extra = [s for s in sp if s not in main]
                return
        if len(main) == 1 and len(sp) <= 3 and all(s["net"] for s in sp) and not (part.ref[0] in "UQ"):
            part.kind, part.net, part.main = "one", main[0]["net"], main
            part.extra = [s for s in sp if s not in main]
        elif len(sp) == 1:
            part.kind, part.net, part.main, part.extra = "one", sp[0]["net"], sp, []

    # ---- pieces of a row

    @staticmethod
    def _pose(part, near, far, want):
        """Turn that makes the way from pin near to pin far point along want."""
        for rot in (0, 90, 180, 270):
            a, b = turn(near["x"], near["y"], rot), turn(far["x"], far["y"], rot)
            d = ((b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1]))
            if d == want:
                return rot, a
        raise CannotDraw(f"cannot turn {part.ref}")

    def _ends(self, t, net):
        a, b = t.main
        return (a, b) if a["net"] == net else (b, a)

    def upright(self, cv, t, net, x, y, up):
        """Part t standing on (or hanging from) point (x, y) of net, with its supply or ground symbol."""
        near, far = self._ends(t, net)
        rot, a = self._pose(t, near, far, (0, -1) if up else (0, 1))
        ox, oy = x - a[0], y - a[1]
        put_symbol(cv, t, ox, oy, rot)
        end = y - t.span if up else y + t.span
        mid, tx = (y + end) / 2, x + t.half + 0.7
        lift = 0.5 if up else 0                          # clear of the net name on the wire below
        texts = [(t.ref, tx, mid - 0.8 - lift, "l"), (t.value, tx, mid + 0.8 - lift, "l")]
        cv.solid(tx, math.ceil(mid - 2.3), tx + max(tw(t.ref), tw(t.value)), math.floor(mid + 2.3))
        cv.items.append(t.item(ox, oy, rot, False, texts))
        put_power(cv, far["net"], x, end)
        self._extras(cv, t, ox, oy, rot)

    def _extras(self, cv, t, ox, oy, rot):
        for s in t.extra:
            if not s["net"]:
                continue
            px, py = turn(s["x"], s["y"], rot)
            dx, dy = _dir(s["a"], rot)
            X, Y = ox + px, oy + py
            if dy < 0:                                  # a ground pin on top: lead it to the side
                cv.wire(s["net"], X, Y, X, Y - 1)
                cv.wire(s["net"], X, Y - 1, X + 1, Y - 1)
                put_power(cv, s["net"], X + 1, Y - 1, "r")
            else:
                put_power(cv, s["net"], X, Y, {(0, 1): "d", (1, 0): "r", (-1, 0): "l"}[(dx, dy)])

    def width(self, t):
        return int(math.ceil(t.half + 0.7 + max(tw(t.ref), tw(t.value))))

    def flag(self, cv, x, y):
        """PWR_FLAG standing on (x, y)."""
        cv.solid(x - 1, y - 2, x + 1, y - 1)
        cv.solid(x - 4, y - 3, x + 4, y - 3)
        cv.items.append({"k": "flag", "x": x, "y": y, "rot": 0, "mir": False, "texts": [("PWR_FLAG", x, y - 3, "c")]})

    def one_up(self, cv, t, x, y):
        """A test point (or other one-net part) standing on (x, y)."""
        s = t.main[0]
        for rot in (0, 90, 180, 270):
            if _dir(s["a"], rot) == (0, 1):
                break
        px, py = turn(s["x"], s["y"], rot)
        ox, oy = x - px, y - py
        put_symbol(cv, t, ox, oy, rot)
        top = y - s["len"] - (t.body[3] - t.body[1])
        tx = x + max(1.0, t.half1) + 0.6
        mid = (y + top) / 2 - 0.4
        texts = [(t.ref, tx, mid - 0.8, "l")]
        n = tw(t.ref)
        if t.value and t.value != t.net:
            texts.append((t.value, tx, mid + 0.8, "l"))
            n = max(n, tw(t.value))
        cv.solid(tx, mid - 1.4, tx + n, mid + (1.4 if len(texts) > 1 else 0))
        cv.items.append(t.item(ox, oy, rot, False, texts))
        self._extras(cv, t, ox, oy, rot)

    def one_end(self, cv, t, x, y, d):
        """An antenna connector at the end of a wire that runs in direction d."""
        s = t.main[0]
        mir = _dir(s["a"], 0) != (-d, 0)
        rot = 0
        if _dir(s["a"], 0)[0] == 0:
            for rot in (90, 270):
                if _dir(s["a"], rot) == (-d, 0):
                    break
            mir = False
        px, py = turn(s["x"], s["y"], rot, mir)
        ox, oy = x - px, y - py
        put_symbol(cv, t, ox, oy, rot, mir)
        b0, b1 = turn(t.body[0], t.body[1], rot, mir), turn(t.body[2], t.body[3], rot, mir)
        top = oy + min(b0[1], b1[1])
        cx = ox + (b0[0] + b1[0]) / 2
        texts = [(t.ref, cx, top - 2.4, "c"), (t.value, cx, top - 0.9, "c")]
        w = max(tw(t.ref), tw(t.value)) / 2
        cv.solid(cx - w, top - 3, cx + w, top - 0.6)
        cv.items.append(t.item(ox, oy, rot, mir, texts))
        for e in t.extra:
            px, py = turn(e["x"], e["y"], rot, mir)
            dx, dy = _dir(e["a"], rot, mir)
            put_power(cv, e["net"], ox + px, oy + py, {(0, 1): "d", (0, -1): "u", (1, 0): "r", (-1, 0): "l"}[(dx, dy)])

    # ---- rows

    def size(self, net, seen, used):
        """How many parts hang behind a net (to choose the main line of a row)."""
        if net in seen or self.ctx.rail(net):
            return 0
        seen = seen | {net}
        n = 0
        for t in self.on.get(net, ()):
            if t.key in used:
                continue
            n += 1
            if t.kind == "two":
                far = t.ends[1] if t.ends[0] == net else t.ends[0]
                n += self.size(far, seen, used | {t.key}) if len(seen) < 9 else 0
        return n

    def trunk(self, cv, net, x, y, d, used, x0=None, named=False, caps=None, lead=1):
        """Draw net as a wire from (x, y) in direction d with everything of this module that hangs on it."""
        ctx = self.ctx
        x0 = x if x0 is None else x0
        rail = ctx.supply(net)
        ups, downs, ends, groups = [], [], [], {}
        for t in self.on.get(net, ()):
            if t.key in used or (rail and caps is not None and t.kind == "two" and t not in caps):
                continue
            if t.kind == "one":
                (ups if len(t.spots) == 1 else ends).append(t)
                continue
            far = t.ends[1] if t.ends[0] == net else t.ends[0]
            if ctx.gnd(far):
                downs.append(t)
            elif rail:
                continue
            elif ctx.supply(far) and not ctx.in_line(t):
                ups.append(t)
            else:
                groups.setdefault(far, []).append(t)
        if rail and caps is None:
            downs = []
        for t in ups + downs + ends:
            used.add(t.key)
        if ctx.want_flag(net) and not rail and net not in ctx.flagged and ctx.flag_here(net, self):
            ctx.flagged.add(net)
            ups.append("flag")
        outside = not rail and not named and ctx.outside(net)
        name = not rail and not named and not outside
        chains = sorted(groups.items(), key=lambda g: (-self.size(g[0], {net}, used), -len(g[1]), self.order[g[1][0].ref]))
        if abs(x - x0) > MAX_ROW:
            chains = []
        for _f, ts in chains:
            for t in ts:
                used.add(t.key)
        c = x + d * lead
        last, runs, free = x, [], x
        for i in range(max(len(ups), len(downs))):
            u = ups[i] if i < len(ups) else None
            w = downs[i] if i < len(downs) else None
            wl = 3 if u == "flag" else 2
            wr = max([2] + [self.width(t) for t in (u, w) if t and t != "flag"] + ([5] if u == "flag" else []))
            if u and u != "flag" and u.kind == "two":
                far = u.ends[1] if u.ends[0] == net else u.ends[0]
                wl, wr = max(wl, math.ceil(tw(far) / 2)), max(wr, math.ceil(tw(far) / 2) + 1)
            X = c + wl if d > 0 else c - wr
            c = X + wr if d > 0 else X - wl
            if u == "flag":
                self.flag(cv, X, y)
            elif u and u.kind == "one":
                self.one_up(cv, u, X, y)
            elif u:
                self.upright(cv, u, net, X, y, True)
            if w:
                self.upright(cv, w, net, X, y, False)
            if u:
                runs.append((free, X - d))
                free = X + d
            last = X
        need = tw(net)
        spot = None
        if name:
            goes_on = bool(chains or ends)
            runs.append((free, last if not goes_on else c))
            best = max(runs, key=lambda r: (r[1] - r[0]) * d)
            if (best[1] - best[0]) * d < need:
                best = (free, free + d * need)
                if (best[1] - c) * d > 0:
                    c = best[1]
                if (best[1] - last) * d > 0:
                    last = best[1]
            spot = min(best[0], best[0] + d * need) if d > 0 else best[0] - need
            cv.solid(spot + 0.3, y - 1, spot + need - 0.5, y - 1)
        if rail:
            # supply symbol above the last capacitor, or at the end of the wire
            end = last if (downs or ups) else x + d * lead
            if ups:
                end = c + d * (math.ceil(tw(net) / 2) + 1)
            cv.wire(net, x, y, end, y)
            put_power(cv, net, end, y)
            return end
        branches = []
        main = chains.pop(0) if chains else None
        if outside and (main or ends):
            branches.append("label")
        if main and ends:
            branches += ends
        elif ends:
            branches += ends[1:]
        branches += chains
        posts = []
        for b in branches:
            c += 2 * d
            posts.append((c, b))
            last = c
        if main:
            cv.wire(net, x, y, c, y)
            self.series(cv, net, main, c, y, d, used, x0)
        elif ends:
            c += d
            cv.wire(net, x, y, c, y)
            self.one_end(cv, ends[0], c, y, d)
        elif outside:
            c = c if (ups or downs) else x + d * 2
            cv.wire(net, x, y, c, y)
            put_label(cv, net, c, y, "r" if d > 0 else "l", True)
        else:
            cv.wire(net, x, y, last, y)
        if name:
            cv.items.append({"k": "lab", "net": net, "x": spot, "y": y, "way": "r", "glob": False, "box": (spot, y - 1, need)})
        for X, b in posts:
            sub, before = Canvas(), set(used)
            if b == "label":
                sub.wire(net, 0, 0, d, 0)
                put_label(sub, net, d, 0, "r" if d > 0 else "l", True)
            elif isinstance(b, Part):
                sub.wire(net, 0, 0, d, 0)
                self.one_end(sub, b, d, 0, d)
            else:
                self.series(sub, net, b, 0, 0, d, used, x0 - X)
            for k in sorted(itertools.chain(range(-70, -1), range(2, 71)), key=lambda k: abs(k) + (0 if k < 0 else 0.5)):
                post = Canvas()
                post.wire(net, X, y + (1 if k > 0 else -1), X, y + k)
                probe = cv.hits(sub, X, y + k)
                if probe == 0 and cv.hits(post, 0, 0) == 0:
                    cv.add(sub, X, y + k)
                    cv.wire(net, X, y, X, y + k)
                    break
            else:
                if not isinstance(b, tuple):
                    raise CannotDraw(f"no room for a branch of {net}")
                used.intersection_update(before - {t.key for t in b[1]})        # these become a row of their own
        return c

    def series(self, cv, net, group, x, y, d, used, x0):
        """Parts between net and one other net, in line with the wire; the first in it, the others parallel above."""
        far, ts = group
        slot = max([t.span for t in ts] + [tw(t.ref) for t in ts] + [tw(t.value) for t in ts]) + 1
        X0, X1 = x + d, x + d * (1 + slot)
        step = 0
        for i, t in enumerate(ts):
            if i:
                step += math.ceil(max(1.0, ts[i - 1].half) + max(1.0, t.half) + 3.8)
            Y = y - step
            near, f = self._ends(t, net)
            rot, a = self._pose(t, near, f, (d, 0))
            lead = (slot - t.span) // 2
            xa = X0 + d * lead
            ox, oy = xa - a[0], Y - a[1]
            put_symbol(cv, t, ox, oy, rot)
            xb = xa + d * t.span
            if i:
                cv.wire(net, X0, y, X0, Y)
                cv.wire(far, X1, y, X1, Y)
            cv.wire(net, x if not i else X0, Y, xa, Y)
            cv.wire(far, xb, Y, X1, Y)
            cx, h = (xa + xb) / 2, max(1.0, t.half)
            texts = [(t.ref, cx, Y - h - 1.3, "c"), (t.value, cx, Y + h + 1.3, "c")]
            if t.extra:                                  # a crystal has ground pins above and below
                h = max(abs(turn(s["x"], s["y"], rot)[1] + oy - Y) for s in t.extra) + 3
                texts = [(t.ref, cx, Y - h - 1.6, "c"), (t.value, cx, Y - h, "c")]
            cv.solid(cx, texts[0][2], cx, max(Y, texts[1][2]))      # nothing slips between body and texts
            for s, tx, ty, _j in texts:
                cv.text(tx - tw(s) / 2, ty, tx + tw(s) / 2)
            cv.items.append(t.item(ox, oy, rot, False, texts))
            self._extras(cv, t, ox, oy, rot)
        if self.ctx.gnd(far):
            cv.wire(far, X1, y, X1 + d, y)
            put_power(cv, far, X1 + d, y)
        elif self.ctx.supply(far):
            free = [t for t in self.on.get(far, ()) if t.key not in used and t.kind == "two"
                    and any(self.ctx.gnd(n) for n in t.ends)] if far not in self.anchor_nets else []
            self.trunk(cv, far, X1, y, d, used, x0, caps=free[:5], lead=2)
        else:
            self.trunk(cv, far, X1, y, d, used, x0)

    # ---- chips

    def cell(self, a, used, tries=28):
        """The anchor with its rows, best of several orders."""
        base = Canvas()
        left_only = all(_dir(s["a"]) == (-1, 0) for s in a.spots)
        mir = left_only and len(a.spots) > 1
        put_symbol(base, a, 0, 0, 0, mir)
        bx0, by0, bx1, by1 = a.body
        if mir:
            bx0, bx1 = -bx1, -bx0
        x0, y0, x1, y1 = bx0, -by1, bx1, -by0
        tops = [turn(s["x"], s["y"], 0, mir)[0] for s in a.spots if _dir(s["a"], 0, mir) == (0, -1) and (s["net"])]
        bots = [turn(s["x"], s["y"], 0, mir)[0] for s in a.spots if _dir(s["a"], 0, mir) == (0, 1) and (s["net"])]
        w = max(tw(a.ref), tw(a.value))
        if not tops:
            texts = [(a.ref, x0, y0 - 2.6, "l"), (a.value, x0, y0 - 1.0, "l")]
        elif not bots:
            texts = [(a.ref, x0, y1 + 1.1, "l"), (a.value, x0, y1 + 2.7, "l")]
        elif min(tops) - x0 > w + 1:
            texts = [(a.ref, x0, y0 - 2.6, "l"), (a.value, x0, y0 - 1.0, "l")]
        elif min(bots) - x0 > w + 1:
            texts = [(a.ref, x0, y1 + 1.1, "l"), (a.value, x0, y1 + 2.7, "l")]
        elif max(bots) + 2 < x1 + 2:
            tx = max(max(bots) + 3, x0 + 1)
            texts = [(a.ref, tx, y1 + 1.1, "l"), (a.value, tx, y1 + 2.7, "l")]
        else:
            tx = max(tops) + 3
            texts = [(a.ref, tx, y0 - 2.6, "l"), (a.value, tx, y0 - 1.0, "l")]
        for s, tx, ty, _j in texts:
            base.text(tx, ty, tx + tw(s))
        base.items.append(a.item(0, 0, 0, mir, texts))

        # pins side by side on one net are tied together and start one row
        starts, sides = [], {}
        for s in a.spots:
            if s["net"]:
                dx, dy = _dir(s["a"], 0, mir)
                px, py = turn(s["x"], s["y"], 0, mir)
                sides.setdefault((dx, dy, px if dx else py), []).append((py if dx else px, px, py, s["net"]))
        spots = {turn(s["x"], s["y"], 0, mir) for s in a.spots}
        for (dx, dy, _l), pins in sides.items():
            pins.sort()
            run = [pins[0]]
            for p in pins[1:] + [None]:
                q = run[-1]
                if p and p[3] == q[3] and p[0] - q[0] <= 8 and not any(
                        (q[1], k) in spots if dx else (k, q[2]) in spots for k in range(int(q[0]) + 1, int(p[0]))):
                    run.append(p)
                    continue
                net = run[0][3]
                if len(run) > 1:
                    for b in run:
                        base.wire(net, b[1], b[2], b[1] + dx, b[2] + dy)
                    base.wire(net, run[0][1] + dx, run[0][2] + dy, run[-1][1] + dx, run[-1][2] + dy)
                    e = run[-1] if (self.ctx.gnd(net) and dx) else run[0]
                    alt = [(b[1] + dx, b[2] + dy) for b in run]
                    starts.append({"net": net, "x": e[1] + dx, "y": e[2] + dy, "d": (dx, dy), "alt": alt})
                else:
                    starts.append({"net": net, "x": run[0][1], "y": run[0][2], "d": (dx, dy), "alt": None})
                run = [p]
        self.taken = used
        best = None
        rnd = random.Random(a.ref)
        for n in range(tries):
            if n == 0:
                seq = sorted(starts, key=lambda s: -self._weight(a, s, used))
            elif n == 1:
                seq = sorted(starts, key=lambda s: (-(self._weight(a, s, used) > 0), -s["y"]))
            elif n == 2:
                seq = sorted(starts, key=lambda s: (-(self._weight(a, s, used) > 0), s["y"]))
            elif n in (3, 4):                            # from the middle of each side outwards
                mid = {d: sum(s["y"] for s in starts if s["d"] == d) / max(1, len([1 for s in starts if s["d"] == d])) for d in {s["d"] for s in starts}}
                seq = sorted(starts, key=lambda s: (-(self._weight(a, s, used) > 0), abs(s["y"] - mid[s["d"]])))
            else:
                w = {id(s): -self._weight(a, s, used) + rnd.random() * 6 for s in starts}
                seq = sorted(starts, key=lambda s: w[id(s)])
            flags = set(self.ctx.flagged)
            r = self._cell_try(a, base, seq, set(used), best[0] if best else 1e9, n % 2 == 1)
            if r and (best is None or r[0] < best[0]):
                best = r + (set(self.ctx.flagged),)
            self.ctx.flagged = flags
        if best is None:
            raise CannotDraw(f"no drawing for {a.ref}")
        self.ctx.flagged = best[3]
        used.clear()
        used.update(best[2])
        return best[1]

    def _weight(self, a, s, used):
        if self.ctx.supply(s["net"]):
            return min(MAX_HANG, len([t for t in self.hang.get((a.key, s["net"]), ()) if t.key not in used])) * 1.0
        return self.size(s["net"], frozenset(), used)

    def _cell_try(self, a, base, seq, used, limit, safe):
        cv = base.copy()
        cost = 0.0
        todo = list(seq)
        while todo:
            s = todo.pop(0)
            keep = Canvas()                              # room for the wires of the pins still to come
            for o in todo:
                dx, dy = o["d"]
                far = 3
                if safe or not self.ctx.rail(o["net"]) and not self._weight(a, o, used):
                    far = tw(o["net"]) + 4               # its name must fit here in any case
                keep.solid(min(o["x"], o["x"] + far * dx), min(o["y"], o["y"] + far * dy), max(o["x"], o["x"] + far * dx), max(o["y"], o["y"] + far * dy))
            got = self._row(a, cv, keep, s, used, limit - cost)
            if got is None:
                return None
            cost += got
            if cost >= limit:
                return None
        x0, y0, x1, y1 = cv.box()
        cost += 0.01 * (x1 - x0) * (y1 - y0) + 0.3 * (y1 - y0)
        return cost, cv, used

    def _options(self, a, s, used):
        """Drawings that can start at this pin: (canvas, direction, extra cost, used set, bend rule)."""
        net, (dx, dy), ctx = s["net"], s["d"], self.ctx
        out = []
        if ctx.rail(net):
            up = not ctx.gnd(net)
            caps = [t for t in self.hang.get((a.key, net), ()) if t.key not in used] if up else []
            if caps and len(caps) <= MAX_HANG:
                for d in ([dx] if dx else [1, -1]):
                    c, u = Canvas(), set(used)
                    self.trunk(c, net, 0, 0, d, u, caps=caps, named=True)
                    out.append((c, d, 0, u, "row"))
            c = Canvas()
            put_power(c, net, 0, 0)
            pen = 40 if caps and len(caps) <= MAX_HANG else 0
            out.append((c, dx or 1, pen, used, "drop"))
            if not dx:
                out.append((c, -1, pen, used, "drop"))
            way = {(1, 0): "r", (-1, 0): "l"}.get((dx, dy))
            if way:
                c = Canvas()
                put_power(c, net, 0, 0, way)
                out.append((c, dx, pen + 9, used, "row"))
            else:
                for d, way in ((1, "r"), (-1, "l")):
                    c = Canvas()
                    put_power(c, net, 0, 0, way)
                    out.append((c, d, pen + 9, used, "row"))
            return out
        n = self.size(net, frozenset(), used)
        if n:
            for d in ([dx] if dx else [1, -1]):
                c, u = Canvas(), set(used)
                self.trunk(c, net, 0, 0, d, u)
                out.append((c, d, 0, u, "row"))
        pen = 95 + 8 * n if n else 0
        glob = ctx.outside(net)
        if dx or n:
            for d in ([dx] if dx else [1, -1]):
                c = Canvas()
                if glob:
                    put_label(c, net, 0, 0, "r" if d > 0 else "l", True)
                else:
                    k = tw(net)
                    c.wire(net, 0, 0, d * k, 0)
                    X = 0 if d > 0 else -k
                    c.solid(X + 0.3, -1, X + k - 0.5, -1)
                    c.items.append({"k": "lab", "net": net, "x": X, "y": 0, "way": "r", "glob": False, "box": (X, -1, k)})
                out.append((c, d, pen, used, "row"))
        else:
            c = Canvas()
            if glob:
                put_label(c, net, 0, 0, "u" if dy < 0 else "d", True)
            else:
                k = tw(net)
                c.wire(net, 0, 0, 0, dy * k)
                Y = 0 if dy < 0 else k
                c.solid(-1, Y - k + 0.5, -1, Y - 0.3)
                c.items.append({"k": "lab", "net": net, "x": 0, "y": Y, "way": "u", "glob": False, "box": None})
            out.append((c, 1, pen, used, "drop"))
        return out

    def _row(self, a, cv, keep, s, used, budget):
        net, (dx, dy) = s["net"], s["d"]
        best = None
        wall, hard = _all(cv), dict(cv.s)
        for y, m in keep.s.items():
            wall[y] = wall.get(y, 0) | m
            hard[y] = hard.get(y, 0) | m
        reach = {}

        def free(x, y, ex, ey):
            """Steps a wire can go from (x, y) towards (ex, ey) before something is in the way."""
            if (x, y, ex, ey) not in reach:
                along, k = cv.h if ex else cv.v, 0
                while k < 62:
                    X, Y = x + ex * (k + 1), y + ey * (k + 1)
                    if (hard.get(Y, 0) | along.get(Y, 0) | cv.n.get(Y, 0)) >> (X + BIAS) & 1:
                        break
                    k += 1
                reach[(x, y, ex, ey)] = k
            return reach[(x, y, ex, ey)]

        def clear(path):
            """Quick look at the first two legs of a path."""
            x, y = s["x"], s["y"]
            for (xa, ya), (xb, yb) in list(zip(path, path[1:]))[:2]:
                n = abs(xb - xa) + abs(yb - ya)
                if free(x + xa, y + ya, (xb > xa) - (xb < xa), (yb > ya) - (yb < ya)) < n:
                    return False
            return True

        flags0 = set(self.ctx.flagged)
        options = []
        for o in self._options(a, s, used):
            options.append(o + (self.ctx.flagged - flags0,))
            self.ctx.flagged = set(flags0)
        for c, d, extra, u, rule, fl in options:
            mine = [(y, c.s.get(y, 0), m) for y, m in _all(c).items()]
            for cost, ox, oy, ways in _spots(dx, dy, d, rule):
                if cost + extra >= (best[0] if best else budget):
                    break
                X, Y = s["x"] + ox, s["y"] + oy
                k = 0
                for y, sm, am in mine:                   # quick look before the exact one
                    A = wall.get(y + Y, 0)
                    if A:
                        if X >= 0:
                            sm, am = sm << X, am << X
                        else:
                            sm, am = sm >> -X, am >> -X
                        if sm & A or am & hard.get(y + Y, 0):
                            k = -1
                            break
                        if am & A:
                            k = 1
                if k < 0:
                    continue
                if k:
                    k = cv.hits(c, X, Y)
                    if k < 0:
                        continue
                for more, path in ways:
                    if not clear(path):
                        continue
                    if cost + more + extra + CROSS * k >= (best[0] if best else budget):
                        break
                    w = Canvas()
                    pts = [(s["x"] + px, s["y"] + py) for px, py in path]
                    for (xa, ya), (xb, yb) in zip(pts, pts[1:]):
                        w.wire(net, xa, ya, xb, yb)
                    q = _wire_hits(cv, w, pts)
                    if q < 0 or keep.hits(w, 0, 0) != 0 or _overlap(c, X, Y, w, pts[-1]):
                        continue
                    total = cost + more + extra + CROSS * (k + q)
                    if total < (best[0] if best else budget):
                        best = (total, c, X, Y, w, u, fl)
        if best is None:
            return None
        total, c, X, Y, w, u, fl = best
        cv.add(c, X, Y)
        cv.add(w)
        self.ctx.flagged |= fl
        used |= u
        return total

    # ---- everything no chip pin leads to

    def rest(self, used):
        ctx, out = self.ctx, []
        while True:
            left = [t for t in self.twos + self.ones if t.key not in used]
            sig = {}
            for t in left:
                for n in (t.ends if t.kind == "two" else (t.net,)):
                    if not ctx.rail(n):
                        sig.setdefault(n, []).append(t)
            if not sig:
                break
            # start where the net comes from somewhere else, longest chain first
            def key(n):
                linked = ctx.outside(n) or n in self.anchor_nets
                first = min(self.order[t.ref] for t in sig[n])
                return (not linked, first)
            net = min(sig, key=key)
            cv = Canvas()
            if ctx.outside(net):
                put_label(cv, net, 0, 0, "l", True)
                self.trunk(cv, net, 0, 0, 1, used, named=True)
            else:
                self.trunk(cv, net, 0, 0, 1, used)
            out.append(cv)
        for t in self.twos:                              # between two supplies
            if t.key in used or any(ctx.gnd(n) for n in t.ends):
                continue
            used.add(t.key)
            cv, (n0, n1) = Canvas(), t.ends
            put_power(cv, n0, 0, 0)
            self.series(cv, n0, (n1, [t]), 0, 0, 1, used, 0)
            out.append(cv)
        rails = {}
        for t in self.twos + self.ones:
            if t.key not in used:
                n = t.net if t.kind == "one" else next((n for n in t.ends if ctx.supply(n)), t.ends[0])
                rails.setdefault(n, []).append(t)
        for net, ts in rails.items():
            caps = [t for t in ts if t.kind == "two"]
            pts = [t for t in ts if t.kind == "one"]
            for i in range(0, len(caps), 6):
                cv = Canvas()
                x = 0
                put_power(cv, net, 0, 0)
                last = 0
                for t in caps[i:i + 6]:
                    self.upright(cv, t, net, x, 0, False)
                    last = x
                    x += self.width(t) + 2
                    used.add(t.key)
                cv.wire(net, 0, 0, last, 0)
                out.append(cv)
            for t in pts:
                cv = Canvas()
                used.add(t.key)
                put_power(cv, net, 0, 0)
                if ctx.gnd(net):
                    self.one_up(cv, t, 0, 0) if len(t.spots) == 1 else self.one_end(cv, t, 0, 0, 1)
                else:
                    k = math.ceil(tw(net) / 2) + 2
                    cv.wire(net, 0, 0, k, 0)
                    self.one_up(cv, t, k, 0) if len(t.spots) == 1 else self.one_end(cv, t, k, 0, 1)
                out.append(cv)
        for t in self.loose:
            cv = Canvas()
            put_symbol(cv, t, 0, 0)
            tx = t.body[2] + 0.7
            texts = [(t.ref, tx, -0.8, "l"), (t.value, tx, 0.8, "l")]
            cv.solid(tx, -1.4, tx + max(tw(t.ref), tw(t.value)), 1.4)
            cv.items.append(t.item(0, 0, 0, False, texts))
            out.append(cv)
        return out

    def draw(self):
        used, cells = set(), []
        for a in sorted(self.anchors, key=lambda a: (-(len(a.spots) >= 5), self.order[a.ref], a.unit)):
            cells.append((self.order[a.ref], self.cell(a, used)))
        cells.sort(key=lambda c: c[0])
        return [c for _o, c in cells] + sorted(self.rest(used), key=lambda c: -_h(c))


def _all(c):
    out = dict(c.s)
    for d in (c.h, c.v, c.n):
        for y, m in d.items():
            out[y] = out.get(y, 0) | m
    return out


def _h(c):
    b = c.box()
    return b[3] - b[1]


def _wire_hits(cv, w, pts):
    """Like cv.hits(w), but the wire may start on its own pin."""
    (x, y) = pts[0]
    bit = 1 << (x + BIAS)
    n, h, v = cv.n.get(y, 0), cv.h.get(y, 0), cv.v.get(y, 0)
    cv.n[y], cv.h[y], cv.v[y] = n & ~bit, h & ~bit, v & ~bit
    r = cv.hits(w, 0, 0)
    cv.n[y], cv.h[y], cv.v[y] = n, h, v
    return r


def _overlap(c, X, Y, w, end):
    """True if the lead-in wire touches the row anywhere but at its start."""
    n = dict(c.n)
    h, v = dict(c.h), dict(c.v)
    bit = 1 << (end[0] - X + BIAS)
    y = end[1] - Y
    for m in (n, h, v):
        m[y] = m.get(y, 0) & ~bit
    t = Canvas()
    t.s, t.h, t.v, t.n = c.s, h, v, n
    return t.hits(w, -X, -Y) != 0


@lru_cache(maxsize=None)
def _spots(dx, dy, d, rule):
    """Places for a row relative to its pin, cheapest first: (cost, x, y, [(extra cost, path from the pin)])."""
    out = []
    if dx and rule == "row":
        for k in range(1, 61):
            out.append((k * 0.5, dx * k, 0, ((0, ((0, 0), (dx * k, 0))),)))
            bends = [j for j in sorted({1, 2, 3, 4, 5, 6, 8, 11, 15, k // 2, k}) if 0 < j <= k]
            for v in range(1, 46):
                for s in (1, -1):
                    out.append((k * 0.5 + 0.9 * v + 4, dx * k, s * v, tuple(
                        (0.02 * j, ((0, 0), (dx * j, 0), (dx * j, s * v)) + (((dx * k, s * v),) if j < k else ())) for j in bends)))
    elif dx:                                            # supply or ground symbol: along, then up or down
        for k in range(1, 41):
            for v in range(-30, 31):
                p = [(0, 0), (dx * k, 0)] + ([(dx * k, v)] if v else [])
                out.append((k + abs(v) + (0 if v else 0.5), dx * k, v, ((0, tuple(p)),)))
    elif rule == "row":
        for k in range(1, 46):
            for h in range(0, 50):
                p = [(0, 0), (0, dy * k)] + ([(d * h, dy * k)] if h else [])
                out.append((0.8 * k + 0.5 * h + 3, d * h, dy * k, ((0, tuple(p)),)))
    else:
        for k in range(1, 31):
            for h in range(0, 30):
                p = [(0, 0), (0, dy * k)] + ([(d * h, dy * k)] if h else [])
                out.append((k + 1.5 * h + (3 if h else 0), d * h, dy * k, ((0, tuple(p)),)))
    out.sort(key=lambda o: o[0])
    return out


# ------------------------------------------------------------------ joining trunks in a frame

def join(cv, nets):
    """Wire pieces of the same net together where a short clean path exists, and drop the names no longer needed."""
    for net in nets:
        while True:
            groups = _pieces(cv, net)
            named = [(i["x"], i["y"]) for i in cv.items if i["k"] == "lab" and i["glob"] and i["net"] == net]
            if len(groups) < 2 or all(any(p in g for p in named) for g in groups):
                break                                    # one piece, or each already says where it goes
            best = None
            for g in sorted(groups, key=len)[:-1] if len(groups) < 5 else []:
                others = set().union(*[o for o in groups if o is not g])
                p = _route(cv, net, g, others)
                if p and (best is None or p[0] < best[0]):
                    best = p
            if not best:
                break
            pts = best[1]
            for (xa, ya), (xb, yb) in zip(pts, pts[1:]):
                cv.wire(net, xa, ya, xb, yb)
            _one_name(cv, net)


def _nodes(w):
    _n, x0, y0, x1, y1 = w
    if y0 == y1:
        return {(x, y0) for x in range(min(x0, x1), max(x0, x1) + 1)}
    return {(x0, y) for y in range(min(y0, y1), max(y0, y1) + 1)}


def _pieces(cv, net):
    """Connected groups of this net's wire points."""
    groups = []
    for w in cv.wires:
        if w[0] != net:
            continue
        pts, keep = _nodes(w), []
        for g in groups:
            if g & pts:
                pts |= g
            else:
                keep.append(g)
        groups = keep + [pts]
    return groups


def _one_name(cv, net):
    """One local name per connected piece."""
    groups = _pieces(cv, net)
    seen = set()
    out = []
    for i in cv.items:
        if i["k"] == "lab" and i["net"] == net and not i["glob"]:
            g = next((k for k, g in enumerate(groups) if (i["x"], i["y"]) in g), None)
            if g in seen:
                if i["box"]:
                    x, y, k = i["box"]
                    t = Canvas()
                    t.solid(x + 0.3, y, x + k - 0.5, y)
                    cv.s[y] &= ~t.s[y]
                continue
            seen.add(g)
        out.append(i)
    cv.items[:] = out


def _route(cv, net, src, dst, limit=62):
    pins = {(i["x"], i["y"]) for i in cv.items if i["k"] in ("pwr", "nc")}

    def free_end(p):
        return p not in pins
    dst = {p for p in dst if free_end(p)}
    if not dst:
        return None
    tx0, tx1 = min(p[0] for p in dst), max(p[0] for p in dst)
    ty0, ty1 = min(p[1] for p in dst), max(p[1] for p in dst)

    def h(x, y):
        return max(0, tx0 - x, x - tx1) + max(0, ty0 - y, y - ty1)
    own = {}
    for x, y in src | dst:
        own[y] = own.get(y, 0) | 1 << (x + BIAS)
    heap, best = [], {}
    for x, y in src:
        if free_end((x, y)):
            heapq.heappush(heap, (h(x, y), 0, x, y, 0, None))
    came = {}
    n = 0
    while heap:
        f, g, x, y, way, prev = heapq.heappop(heap)
        if (x, y, way) in came:
            continue
        came[(x, y, way)] = prev
        if (x, y) in dst and way:
            pts, k = [(x, y)], (x, y, way)
            while came[k]:
                k = came[k]
                pts.append(k[:2])
            pts.reverse()
            out = [pts[0]]
            for a, b in zip(pts[1:], pts[2:]):
                p = out[-1]
                if not ((p[0] == a[0] == b[0]) or (p[1] == a[1] == b[1])):
                    out.append(a)
            out.append(pts[-1])
            return g, out
        n += 1
        if n > 25000:
            return None
        for w, (dx, dy) in ((1, (1, 0)), (1, (-1, 0)), (2, (0, 1)), (2, (0, -1))):
            X, Y = x + dx, y + dy
            bit = 1 << (X + BIAS)
            c = g + 1 + (8 if way and w != way else 0)
            if own.get(Y, 0) & bit:
                if (X, Y) not in dst:
                    continue
            else:
                if (cv.s.get(Y, 0) | cv.n.get(Y, 0)) & bit:
                    continue
                along, across = (cv.h, cv.v) if w == 1 else (cv.v, cv.h)
                if along.get(Y, 0) & bit:
                    continue
                if across.get(Y, 0) & bit:
                    c += 7
            # no turning on a wire that is only crossed
            if way and w != way and not own.get(y, 0) >> (x + BIAS) & 1 and (cv.h.get(y, 0) | cv.v.get(y, 0)) >> (x + BIAS) & 1:
                continue
            if c + h(X, Y) > limit or (X, Y, w) in came or best.get((X, Y, w), 1e9) <= c:
                continue
            best[(X, Y, w)] = c
            heapq.heappush(heap, (c + h(X, Y), c, X, Y, w, (x, y, way)))
    return None


# ------------------------------------------------------------------ packing

def pack(sizes, width, gap=2):
    """Skyline packing of (w, h) boxes: positions and total size, or None."""
    sky = [(0, 0, width)]
    pos = []
    for w, h in sizes:
        if w > width:
            return None
        best = None
        for i, (sx, _y, _w) in enumerate(sky):
            if sx + w > width:
                break
            top = max(y for x, y, ww in sky if x < sx + w and x + ww > sx)
            if best is None or (top, sx) < best:
                best = (top, sx)
        if best is None:
            return None
        top, sx = best
        pos.append((sx, top))
        a, b, new = sx, min(width, sx + w + gap), []
        for x, y, ww in sky:
            if x < a:
                new.append((x, y, min(ww, a - x)))
            if x + ww > b:
                q = max(x, b)
                new.append((q, y, x + ww - q))
        new.append((a, top + h + gap, b - a))
        sky = sorted(new)
    return pos, max(p[0] + s[0] for p, s in zip(pos, sizes)), max(p[1] + s[1] for p, s in zip(pos, sizes))


PAD_X, PAD_T, PAD_B = 3, 6, 3       # room between a frame and what is in it


def blocks(cells, max_w, max_h):
    """Ways to arrange a module's cells: [(w, h, [positions])], or None if it needs more than one frame."""
    boxes = [c.box() for c in cells]
    sizes = [(b[2] - b[0] + 1, b[3] - b[1] + 1) for b in boxes]
    widest = max(s[0] for s in sizes)
    side = math.sqrt(sum((s[0] + 4) * (s[1] + 4) for s in sizes))
    out, seen = [], set()
    for f in (0, 0.8, 1.0, 1.25, 1.5, 1.8, 2.2, 2.8, 3.5, 5, 9):
        w = int(min(max_w - 2 * PAD_X, max(widest, side * f)))
        r = pack(sizes, w, 4) if widest <= w else None
        if not r or r[2] + PAD_T + PAD_B > max_h or (r[1], r[2]) in seen:
            continue
        seen.add((r[1], r[2]))
        out.append((r[1] + 2 * PAD_X, r[2] + PAD_T + PAD_B, [(p[0] - b[0] + PAD_X, p[1] - b[1] + PAD_T) for p, b in zip(r[0], boxes)]))
    return out


class Sheet:
    def __init__(self, paper, band=0):
        self.paper = paper
        m = math.ceil(S.MARGIN / U)
        self.x0, self.y0 = m, m + band
        self.x1, self.y1 = math.floor((paper[1] - S.MARGIN) / U), math.floor((paper[2] - S.MARGIN) / U)
        self.tx, self.ty = self.x1 - math.ceil(S.TITLE_W / U), self.y1 - math.ceil(S.TITLE_H / U)
        self.frames = []        # [x, y, w, h, title, canvas, inner offset]

    def free(self, x, y, w, h, skip=None):
        if x < self.x0 or y < self.y0 or x + w > self.x1 or y + h > self.y1 or (x + w > self.tx and y + h > self.ty):
            return False
        return all(f is skip or x + w + 2 <= f[0] or f[0] + f[2] + 2 <= x or y + h + 2 <= f[1] or f[1] + f[3] + 2 <= y for f in self.frames)

    def place(self, variants):
        """Best free corner for any of the arrangements: lowest bottom edge first."""
        xs = sorted({self.x0} | {f[0] + f[2] + 2 for f in self.frames})
        ys = sorted({self.y0} | {f[1] + f[3] + 2 for f in self.frames})
        best = None
        for v in variants:
            for y in ys:
                for x in xs:
                    if self.free(x, y, v[0], v[1]):
                        k = (y + v[1] + 0.15 * (x + v[0]) + 0.004 * v[0] * v[1], y, x)
                        if best is None or k < best[0]:
                            best = (k, x, y, v)
        return best

    def grow(self):
        """Stretch the frames into the gaps beside them, so that their edges line up."""
        for f in sorted(self.frames, key=lambda f: (f[1], f[0])):
            for i in (2, 3):
                g = list(f)
                n = 0
                while n < 400:
                    g[i] += 1
                    if not self.free(g[0], g[1], g[2], g[3], f):
                        g[i] -= 1
                        break
                    n += 1
                room = g[i] - f[i]
                others = any(o is not f and (o[1] < f[1] + f[3] and o[1] + o[3] > f[1] if i == 2 else o[0] < f[0] + f[2] and o[0] + o[2] > f[0])
                             and o[i - 2] > f[i - 2] for o in self.frames)
                if room and (others or i == 2 or room < 25):
                    f[i] = g[i]


# ------------------------------------------------------------------ whole design

class Design:
    def __init__(self, spec):
        self.spec = spec
        self.pins, self.mods = {}, {}
        for p in spec["parts"]:
            m = _module(p)
            for num, net in (p.get("pins") or {}).items():
                self.pins.setdefault(net, []).append((p["ref"], str(num)))
                self.mods.setdefault(net, set()).add(m)
        self.flagged = set()
        self.split = set()                               # modules drawn in more than one frame
        types = {p["ref"]: {} if p["symbol"] in CHIPS else S.pin_types(p["symbol"]) for p in spec["parts"]}
        kinds = {n: {types[r].get(k) for r, k in ps} for n, ps in self.pins.items()}
        self.powered = {n for n, k in kinds.items() if k & {"power_in", "power_out"}}
        # KiCad wants a driver on every net with a supply input; the supply and ground symbols are such inputs too
        self.flags = {n for n, k in kinds.items() if ("power_in" in k or self.rail(n)) and "power_out" not in k}

    @staticmethod
    def gnd(net):
        return bool(net and GND_RE.match(net))

    def supply(self, net):
        """Supplies used by more than one module (or by very many pins) are drawn as supply symbols."""
        return bool(net and (SUPPLY_RE.match(net) or V_NET_RE.match(net) and net in self.powered) and not NOT_SUPPLY_RE.search(net) and not self.gnd(net)
                    and (len(self.mods.get(net, ())) > 1
                         or len(self.pins.get(net, ())) > (4 if re.match(r"\+?\d+V\d*$|\+?V(CC|DD)$", net, re.I) else 12)))

    def rail(self, net):
        return self.gnd(net) or self.supply(net)

    def in_line(self, t):
        return bool(IN_LINE_RE.search(t.sid)) or bool(re.match(r"0(\.0)?\s*(R|ohms?)?\b", t.value, re.I)) \
            or (t.ref[0] == "R" and bool(re.match(r"\d+(\.\d+)?\s*m", t.value)) and "M" not in t.value)

    def outside(self, net):
        return len(self.mods.get(net, ())) > 1

    def want_flag(self, net):
        return net in self.flags

    def flag_here(self, net, _module):
        return True


def _module(p):
    return (p.get("module") or "Main").strip() or "Main"


def build(spec):
    CHIPS.clear()
    units.cache_clear()
    spec = dict(spec, parts=[chip(p) for p in spec["parts"]])
    names, groups = [], {}
    for p in spec["parts"]:
        m = _module(p)
        if m not in groups:
            groups[m] = []
            names.append(m)
        groups[m].append(p)
    ctx = Design(spec)
    drawn = []
    flags = sorted(n for n in ctx.flags if ctx.rail(n))
    for m in names:
        cells = Module(m, groups[m], ctx).draw()
        # the rule check wants one PWR_FLAG per supply, on a page where a part uses that supply
        mine = [n for n in flags if m in ctx.mods[n]]
        flags = [n for n in flags if n not in mine]
        cv, x = Canvas(), 0
        for net in mine:
            w = max(9, tw(net) + 2)
            X = x + w // 2
            c = Module._flag_cell(net, X)
            cv.add(c)
            x += w + 1
        if mine:
            cells.append(cv)
        drawn.append((m, cells))

    memo = {}

    def frames_of(title, cells, mw, mh, paper):
        if (title, mw, mh) not in memo:
            chunks, todo = [], list(cells)
            room = math.ceil((len(title) + 2) * 2.2 / U * 0.95) + 4             # the title must fit too
            while todo:
                for take in range(len(todo), 0, -1):
                    ways = [(max(w, room), h, p) for w, h, p in blocks(todo[:take], mw, mh)]
                    if Sheet(paper).place(ways):         # fits an empty sheet, beside its title block
                        break
                else:
                    raise CannotDraw(f"a part of {title} is larger than the sheet")
                chunks.append((todo[:take], ways))
                todo = todo[take:]
            memo[(title, mw, mh)] = [(title if len(chunks) == 1 else f"{title} ({n + 1} of {len(chunks)})", c, v)
                                     for n, (c, v) in enumerate(chunks)]
        return memo[(title, mw, mh)]

    def lay_order(paper, band, order, most):
        full = Sheet(paper)
        sheets = [Sheet(paper, band)]
        for title, cells in order:
            for name, chunk, vs in frames_of(title, cells, full.x1 - full.x0, full.y1 - full.y0, paper):
                b = next((x for x in ((sh.place(vs), sh) for sh in sheets) if x[0]), None)
                if not b:
                    if len(sheets) >= most:
                        return None
                    sheets.append(Sheet(paper))
                    b = sheets[-1].place(vs), sheets[-1]
                    if not b[0]:
                        raise CannotDraw(f"no room for {title}")
                (_k, x, y, v), sh = b
                sh.frames.append([x, y, v[0], v[1], name, (chunk, v[2])])
        return sheets

    def lay(paper, band):
        """Modules in the order of the design if that takes no more sheets than a shuffled order."""
        best = lay_order(paper, band, drawn, 99)
        rnd = random.Random(1)
        area = {t: min(v[0] * v[1] for _n, _c, vs in frames_of(t, c, Sheet(paper).x1 - Sheet(paper).x0, Sheet(paper).y1 - Sheet(paper).y0, paper) for v in vs) for t, c in drawn}
        found = []
        for n in range(150):
            if len(best) == 1:
                break
            k = {t: area[t] * (rnd.uniform(0.4, 1.6) if n else 1) for t, _c in drawn}
            order = sorted(drawn, key=lambda d: -k[d[0]]) if n % 3 else drawn[:1] + sorted(drawn[1:], key=lambda d: -k[d[0]])
            got = lay_order(paper, band, order, len(best) - (0 if found else 1))
            if got and not any(f[4].split(" (")[0] == drawn[0][0] for f in got[0].frames):
                continue                                 # the first module stays on page 1
            if got and len(got) < len(best):
                best, found = got, [got]
            elif got and found:
                found.append(got)
        if found:                                        # of the shortest ones, the one that keeps the reading order best
            rank = {t: i for i, (t, _c) in enumerate(drawn)}

            def mixed(sheets):
                seq = [rank.get(f[4].split(" (")[0], 99) for sh in sheets for f in sh.frames]
                return sum(1 for i, x in enumerate(seq) for y in seq[i + 1:] if x > y)
            best = min(found, key=mixed)
            best[1:] = sorted(best[1:], key=lambda sh: sum(rank.get(f[4].split(" (")[0], 99) for f in sh.frames) / len(sh.frames))
        for sh in best:
            for f in sh.frames:
                cv = Canvas()
                for c, (px, py) in zip(*f[5]):
                    cv.add(c, px, py)
                f[5] = cv
        return best

    small, big = S.PAPERS
    sheets = None
    try:
        sheets = lay(small, 0)
    except CannotDraw:
        pass
    if sheets is None or len(sheets) > 1:
        sheets = lay(big, 0)
        if len(sheets) > 1:
            sheets = lay(big, math.ceil(S.SHEET_BAND / U))
    for sh in sheets:
        sh.grow()
        for f in sh.frames:
            nets = sorted({w[0] for w in f[5].wires if not ctx.rail(w[0])}, key=lambda n: (len(ctx.pins.get(n, ())), n))
            join(f[5], nets)
    return write(spec, ctx, sheets)


def _flag_cell(net, x):
    c = Canvas()
    if GND_RE.match(net):
        put_power(c, net, x, 0)
        Module.flag(None, c, x, 0)
    else:
        put_power(c, net, x, 0)
        c.wire(net, x, 0, x, 2)
        c.solid(x - 1, 3, x + 1, 4)
        c.solid(x - 4, 5, x + 4, 5)
        c.items.append({"k": "flag", "x": x, "y": 2, "rot": 180, "mir": False, "texts": [("PWR_FLAG", x, 5, "c")]})
    return c


Module._flag_cell = staticmethod(_flag_cell)


# ------------------------------------------------------------------ writing

def mm(v):
    r = round(v * U, 3)
    return int(r) if r == int(r) else r


def _field(name, text, x, y, just, rot, mir, size=1.27):
    """A visible text of a symbol. KiCad turns the text with the symbol, so angle and justification are turned back."""
    ang = 90 if rot in (90, 270) else 0
    if just != "c":
        flip = {0: False, 90: True, 180: True, 270: False}[rot] != bool(mir)
        just = {"l": "r", "r": "l"}[just] if flip else just
    j = {"l": " (justify left)", "r": " (justify right)", "c": ""}[just]
    return f'    (property "{name}" {S._q(text)} (at {mm(x)} {mm(y)} {ang}) (effects (font (size {size} {size})){j}))'


def _instance(lib, ref, value, i, unit, nums, project, path, part=None, power=False):
    x, y, rot = mm(i["x"]), mm(i["y"]), i["rot"]
    val = str(value)
    dnp = "yes" if part and part.p.get("dnp") or re.match(r"(DNP|DNF|not fitted)\b", val, re.I) else "no"
    bom = "no" if power or dnp == "yes" else "yes"
    out = [f"  (symbol (lib_id {S._q(lib)}) (at {x} {y} {rot})" + (" (mirror y)" if i["mir"] else "") + f" (unit {unit})",
           f"    (exclude_from_sim no) (in_bom {bom}) (on_board yes) (dnp {dnp})", f"    (uuid {S._q(S._uid())})"]
    hid = "(effects (font (size 1.27 1.27)) (hide yes))"
    t = i["texts"]
    if power:
        out += [f'    (property "Reference" {S._q(ref)} (at {x} {y} 0) {hid})', _field("Value", val, *t[0][1:], rot, i["mir"])]
    else:
        out.append(_field("Reference", ref, *t[0][1:], rot, i["mir"]))
        out.append(_field("Value", val, *t[1][1:], rot, i["mir"]) if len(t) > 1 else f'    (property "Value" {S._q(val)} (at {x} {y} 0) {hid})')
    p = part.p if part else {}
    extra = {"Footprint": p.get("footprint", ""), "MPN": p.get("mpn"), "Manufacturer": p.get("manufacturer"),
             "DigiKey": p.get("digikey"), "LCSC": p.get("lcsc")}
    out += [f'    (property "{k}" {S._q(str(v))} (at {x} {y} 0) {hid})' for k, v in extra.items() if v or k == "Footprint"]
    out += [f"    (pin {S._q(n)} (uuid {S._q(S._uid())}))" for n in sorted(nums, key=lambda k: (not k.isdigit(), k))]
    out += [f"    (instances (project {S._q(project)} (path {S._q(path)} (reference {S._q(ref)}) (unit {unit}))))", "  )"]
    return out


def _split_wires(wires, pins):
    """Wires cut at every point where something else ends, plus the points that need a junction dot."""
    segs = set()
    by_net = {}
    for net, *w in wires:
        by_net.setdefault(net, []).append(tuple(w))
    dots = set()
    for net, ws in by_net.items():
        unit = set()                                     # one-step pieces, so overlaps vanish
        ends = {}
        for x0, y0, x1, y1 in ws:
            pts = sorted(_nodes((net, x0, y0, x1, y1)))
            unit |= set(zip(pts, pts[1:]))
        for a, b in unit:
            for p, q in ((a, b), (b, a)):
                ends.setdefault(p, []).append((q[0] - p[0], q[1] - p[1]))
        def through(p):
            e = ends[p]
            return len(e) == 2 and e[0][0] == -e[1][0] and e[0][1] == -e[1][1] and p not in pins
        dots |= {p for p, e in ends.items() if len(e) + pins.get(p, 0) >= 3}
        for a, b in sorted(unit):
            if not through(a):
                d = (b[0] - a[0], b[1] - a[1])
                while through(b):
                    b = (b[0] + d[0], b[1] + d[1])
                segs.add((net, a, b))
        lost = {frozenset((a, b)) for a, b in unit}
        for n, a, b in segs:
            if n == net:
                p = sorted(_nodes((n, *a, *b)))
                lost -= {frozenset(z) for z in zip(p, p[1:])}
        if lost:
            raise CannotDraw(f"wire of {net} got lost")
    return segs, dots


def write(spec, ctx, sheets):
    name = spec["name"]
    root = S._uid()
    ids = [root] + [S._uid() for _ in sheets[1:]]
    files = [f"{name}.kicad_sch"] + [f"{name}_p{i + 1}.kicad_sch" for i in range(1, len(sheets))]
    paths = ["/" + root] + [f"/{root}/{u}" for u in ids[1:]]
    page_nets = {}
    for i, sh in enumerate(sheets):
        for f in sh.frames:
            for it in f[5].items:
                if it["k"] == "lab":
                    page_nets.setdefault(it["net"], set()).add(i)
    texts, geo = {}, []
    npwr = nflag = 0
    version = str(((spec.get("board") or {}).get("layout") or {}).get("version") or "").strip()
    for i, sh in enumerate(sheets):
        body, libs, wires, pins, labels, points = [], {}, [], {}, [], []
        titles = [f[4] for f in sh.frames]
        for x, y, w, h, title, cv in sh.frames:
            body.append(f"  (rectangle (start {mm(x)} {mm(y)}) (end {mm(x + w)} {mm(y + h)}) (stroke (width 0.2) (type dash) (color 110 110 110 1)) "
                        f"(fill (type none)) (uuid {S._q(S._uid())}))")
            body.append(f"  (text {S._q(title.replace('_', ' '))} (exclude_from_sim no) (at {mm(x + 1.5)} {mm(y + 2)} 0) "
                        f"(effects (font (size 2.2 2.2) (thickness 0.36) (bold yes) (color 60 60 60 1)) (justify left)) (uuid {S._q(S._uid())}))")
            # centre what is in the frame
            bx = cv.box()
            mx = x + max(0, (w - 2 * PAD_X - (bx[2] - bx[0] + 1)) // 2) + PAD_X - bx[0]
            my = y + max(0, (h - PAD_T - PAD_B - (bx[3] - bx[1] + 1)) // 2) + PAD_T - bx[1]
            for it in cv.items:
                it = move(it, mx, my)
                k = it["k"]
                if k == "sym":
                    p = it["part"]
                    libs.setdefault(p.sid, CHIPS.get(p.sid) and S.embed(p.sid, CHIPS[p.sid]) or S._lib_block(p.sid))
                    body += _instance(p.sid, p.ref, p.value, it, p.unit, [q[0] for q in p.pins], name, paths[i], p)
                    for s in p.spots:
                        a, b = turn(s["x"], s["y"], it["rot"], it["mir"])
                        at = (it["x"] + a, it["y"] + b)
                        pins[at] = pins.get(at, 0) + 1
                        points += [(at, "pin", (p.ref, n)) for n in s["nums"] if n in p.nets] or [(at, "nc", None)]
                elif k in ("pwr", "flag"):
                    if k == "pwr":
                        npwr += 1
                        sid, ref, val = (GND_SYM if ctx.gnd(it["net"]) else SUP_SYM), f"#PWR{npwr:04d}", it["net"]
                        points.append(((it["x"], it["y"]), "name", val))
                    else:
                        nflag += 1
                        sid, ref, val = FLAG_SYM, f"#FLG{nflag:04d}", "PWR_FLAG"
                    libs.setdefault(sid, S._lib_block(sid))
                    body += _instance(sid, ref, val, it, 1, ["1"], name, paths[i], power=True)
                    at = (it["x"], it["y"])
                    pins[at] = pins.get(at, 0) + 1
                elif k == "nc":
                    body.append(f"  (no_connect (at {mm(it['x'])} {mm(it['y'])}) (uuid {S._q(S._uid())}))")
                else:
                    labels.append(it)
            wires += [(n, a + mx, b + my, c + mx, d + my) for n, a, b, c, d in cv.wires]
        wires = _trim(wires, pins, labels)
        for it in labels:
            glob = it["glob"] or len(page_nets[it["net"]]) > 1
            ang = {"r": 0, "u": 90, "l": 180, "d": 270}[it["way"]]
            just, net = "right" if ang in (180, 270) else "left", it["net"]
            head = (f"(global_label {S._q(net)} (shape bidirectional)" if glob else f"(label {S._q(net)}")
            body.append(f"  {head} (at {mm(it['x'])} {mm(it['y'])} {ang}) (effects (font (size 1.27 1.27)) "
                        f"(justify {just}{'' if glob else ' bottom'})) (uuid {S._q(S._uid())}))")
            points.append(((it["x"], it["y"]), "name" if glob else "local", net))
        for p, kind, _v in points:
            if kind != "nc":
                pins.setdefault(p, 0)
        segs, dots = _split_wires(wires, pins)
        for _n, a, b in sorted(segs):
            body.append(f"  (wire (pts (xy {mm(a[0])} {mm(a[1])}) (xy {mm(b[0])} {mm(b[1])})) (stroke (width 0) (type default)) (uuid {S._q(S._uid())}))")
        for x, y in sorted(dots):
            body.append(f"  (junction (at {mm(x)} {mm(y)}) (diameter 0) (color 0 0 0 0) (uuid {S._q(S._uid())}))")
        geo.append((segs, points))
        if i == 0:
            for n in range(1, len(sheets)):
                w, gap = 44.45, 5.08
                x, y, h = round(S.MARGIN + (n - 1) * (w + gap), 2), round(S.MARGIN + 3.81, 2), 10.16
                mods = ", ".join(f[4] for f in sheets[n].frames)
                mods = mods if len(mods) <= 32 else mods[:30].rsplit(",", 1)[0] + " ..."
                body += [f"  (sheet (at {x} {y}) (size {w} {h}) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no)",
                         "    (stroke (width 0.1524) (type solid)) (fill (color 0 0 0 0.0000))", f"    (uuid {S._q(ids[n])})",
                         f'    (property "Sheetname" {S._q(f"Page {n + 1}: {mods}")} (at {x} {round(y - 0.71, 2)} 0) '
                         "(effects (font (size 1.27 1.27)) (justify left bottom)))",
                         f'    (property "Sheetfile" {S._q(files[n])} (at {x} {round(y + h + 0.59, 2)} 0) '
                         "(effects (font (size 1 1)) (justify left top)))",
                         f"    (instances (project {S._q(name)} (path {S._q(paths[0])} (page {S._q(str(n + 1))}))))", "  )"]
        head = ["(kicad_sch", "  (version 20250114)", '  (generator "kicad-agent")', '  (generator_version "0.3")',
                f"  (uuid {S._q(root if i == 0 else S._uid())})", f'  (paper "{sh.paper[0]}")',
                f"  (title_block (title {S._q(name)})" + (f" (rev {S._q(version)})" if version else "")
                + f" (comment 1 {S._q(f'Page {i + 1} of {len(sheets)}: ' + ', '.join(titles))}))", "  (lib_symbols"]
        head += ["    " + line for b in libs.values() for line in b.splitlines()] + ["  )"]
        tail = ["  (sheet_instances", '    (path "/" (page "1"))', "  )"] if i == 0 else []
        texts[files[i]] = "\n".join(head + body + tail + [")"]) + "\n"
    check(spec, geo)
    return texts


def _trim(wires, pins, labels):
    """Cut wire ends that lead nowhere, and move the names of short stubs to the end of their wire."""
    names = {}
    for it in labels:
        names.setdefault((it["net"], it["x"], it["y"]), it)
    links = {}
    for net, *w in wires:
        pts = sorted(_nodes((net, *w)))
        for a, b in zip(pts, pts[1:]):
            links.setdefault((net, *a), set()).add(b)
            links.setdefault((net, *b), set()).add(a)
    under = {}                                           # wire points below a name text: they stay
    for it in labels:
        if it["box"]:
            x, y, k = it["box"]
            for i in range(k + 1):
                under[(it["net"], x + i, y + 1)] = it
    loose = [n for n, l in links.items() if len(l) == 1]
    while loose:
        n = loose.pop()
        if len(links.get(n, ())) != 1 or n[1:] in pins or n in names or n in under:
            continue
        m = (n[0], *links.pop(n).pop())
        links[m].discard(n[1:])
        if len(links[m]) == 1:
            loose.append(m)
    for n, l in links.items():
        it = under.get(n)
        if len(l) == 1 and n[1:] not in pins and it and it["way"] in "rl":
            (x, y), = l
            if y == n[2]:                                # an open end: the name starts there and runs back over the wire
                it["x"], it["way"] = n[1], "l" if x < n[1] else "r"
    return [(n[0], n[1], n[2], *m) for n, l in links.items() for m in l if n[1:] < m]


def check(spec, geo):
    """Read the drawing back as a netlist; raise CannotDraw unless it is exactly the spec's."""
    up = {}

    def find(a):
        while up.setdefault(a, a) != a:
            up[a] = up[up[a]]
            a = up[a]
        return a

    pinsat = {}
    for pg, (segs, points) in enumerate(geo):
        rows, cols = {}, {}
        for _n, a, b in segs:
            up[find((pg, a))] = find((pg, b))
            (rows if a[1] == b[1] else cols).setdefault(a[1] if a[1] == b[1] else a[0], []).append((a, b))
        marks = {p for p, _k, _v in points} | {p for _n, a, b in segs for p in (a, b)}
        for x, y in marks:                               # whatever ends on a wire is joined to it
            for a, b in rows.get(y, ()):
                if min(a[0], b[0]) <= x <= max(a[0], b[0]):
                    up[find((pg, (x, y)))] = find((pg, a))
            for a, b in cols.get(x, ()):
                if min(a[1], b[1]) <= y <= max(a[1], b[1]):
                    up[find((pg, (x, y)))] = find((pg, a))
        for p, kind, v in points:
            if kind == "name":
                up[find((pg, p))] = find(("net", v))
            elif kind == "local":
                up[find((pg, p))] = find(("net", v, pg))
            else:
                pinsat.setdefault((pg, p), []).append((kind, v))
    got = {}
    for at, vs in pinsat.items():
        for kind, v in vs:
            got.setdefault(find(at), set()).add(v if kind == "pin" else ("nc", at))
    want = {}
    for p in spec["parts"]:
        for num, net in (p.get("pins") or {}).items():
            want.setdefault(net, set()).add((p["ref"], str(num)))
    a = {frozenset(g) for g in got.values() if not any(m[0] == "nc" for m in g) or len(g) > 1}
    b = {frozenset(g) for g in want.values()}
    if a != b:
        bad = sorted(n for n, g in want.items() if frozenset(g) not in a)
        raise CannotDraw(f"the drawing does not match the netlist on {', '.join(bad[:6])}")
    names = {}
    for net, g in want.items():                          # every net keeps its name
        r = {find(at) for at, vs in pinsat.items() for k, v in vs if k == "pin" and v in g}
        names[net] = r
    for net, r in names.items():
        roots = {find(("net", net))} | {find(("net", net, pg)) for pg in range(len(geo))}
        if not r & roots:
            raise CannotDraw(f"net {net} lost its name")
