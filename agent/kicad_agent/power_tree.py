"""Who feeds whom, how much current each supply net carries, and how wide its tracks must be (plan-fix v1.11). Plain Python, no KiCad.

plan(spec, request) returns, for spec["board"]["layout"]["copper"]:
  amps     {net: current in A the tracks are made for}
  width    {net: track width in mm for that current}
  rf       width of a 50 ohm line on the top layer, from the layer stack
  stack    the layer stack used, sources, notes (what was assumed: shown to the user)
  flow     {net: {"in": [[ref, pin, A]], "out": [[ref, pin, A]]}} for the voltage drop on the finished copper

The brief can give both as tables, and a table always wins over an estimate:
  ## Current table   | Net | Max A |
  ## Stack-up        | Item | Value |      top dielectric (mm), dielectric constant, outer copper (um), inner copper (um), solder mask (um)
"""
import math
import re

GND = re.compile(r"^(A|P|D|S)?GND\w*$|^VSS\w*$", re.I)
RISE = 10.0                 # degrees C a track may get warmer (IPC-2221)
MARGIN = 1.25               # tracks are made for this much more than the estimate
LEAST, MOST = 0.3, 1.0      # mm, for main supply tracks; wider ones are left to the copper pours

# rated output current (A) of regulators, by the start of the part number
CONVERTERS = [(r"LMR51610", 1.0), (r"LMR51606", 0.6), (r"LMR51625|LMR51625", 2.5), (r"LMR51635", 3.5), (r"LMR38010", 1.0), (r"LMR38020", 2.0), (r"LMR38025", 2.5), (r"LMR33620", 2.0),
              (r"LMR33630", 3.0), (r"LMR14020", 2.0), (r"LMR14030", 3.5), (r"TPS5430", 3.0), (r"TPS54[23]3\d", 3.0), (r"TPS5420", 2.0), (r"TPS5410", 1.0),
              (r"TPS6300\d", 1.2), (r"TPS62[01]\d\d", 0.5), (r"TPS6216\d", 1.0), (r"TPS6217\d", 0.5), (r"TPS6213\d", 3.0), (r"TPS5632\d|TPS5633\d", 3.0), (r"AP6320\d", 2.0), (r"AP3429", 2.0),
              (r"MP1584", 3.0), (r"MP2307", 3.0), (r"MP1540", 1.0), (r"LM2596", 3.0), (r"LM2576", 3.0), (r"LM2675", 1.0), (r"XL1509", 2.0), (r"MCP16331", 0.5), (r"RT8059", 1.0),
              (r"TLV755", 0.5), (r"TLV757", 1.0), (r"TLV702", 0.3), (r"TPS7A20", 0.3), (r"TPS7A47", 1.0), (r"TPS7A8", 2.0), (r"TPS73[67]", 0.4), (r"AP2112", 0.6), (r"AP2114", 1.0), (r"AP7361", 1.0),
              (r"AP2204", 0.15), (r"MIC5504|MIC5501", 0.3), (r"MIC5219", 0.5), (r"MCP1700", 0.25), (r"MCP1825", 0.5), (r"LP5907", 0.25), (r"LP2985", 0.15), (r"XC6206", 0.2), (r"HT7333", 0.25),
              (r"RT9080", 0.6), (r"ME6211", 0.5), (r"NCP1117|AMS1117|LM1117|LD1117|AZ1117", 0.8), (r"L78L|78L05|LM78L", 0.1), (r"L78M", 0.5), (r"L78\d\d|LM78\d\d|7805", 1.0)]
# largest supply current (A) of a chip, all its supply pins together
LOADS = [(r"SKY66122", 0.65), (r"RFX2401|SKY66112", 0.15), (r"SKY66|SE2435|RF6\d\d\d", 0.4), (r"STM32H7", 0.4), (r"STM32F7", 0.3), (r"STM32F4", 0.15), (r"STM32", 0.1), (r"RP2350|RP2040", 0.1), (r"ESP32", 0.5), (r"ESP8266", 0.35),
         (r"NRF52", 0.05), (r"ATSAM|ATMEGA|ATTINY", 0.05), (r"LR20\d\d|LR11\d\d", 0.13), (r"SX12[67]\d|LLCC68|RFM9", 0.13), (r"SX128\d", 0.03), (r"W25Q|GD25|MX25", 0.025), (r"TCAN|SN65HVD|MCP25\d\d|TJA", 0.07),
         (r"W5500", 0.15), (r"LAN87|DP83|KSZ8", 0.11), (r"NEO-|MAX-M|SAM-M|ZED-", 0.1), (r"SIM7|SIM8|BG9|EC2", 2.0), (r"WS2812|SK6812", 0.06), (r"PICO", 0.3)]
SWITCHES = re.compile(r"^(TPS22|TPS259|AP22|AP2[12]\d|SIP32|MIC20|MIC9[04]|LTC4412|LTC4364|LM66|LTC435\d)", re.I)
STACKS = {4: (0.2, 4.6), 6: (0.1, 4.05), 8: (0.1, 4.05), 10: (0.1, 4.05), 12: (0.1, 4.05)}       # mm to layer 2 and its constant: JLCPCB's usual 1.6 mm boards


# ------------------------------------------------------------ the two formulas
def track_width(amps, um=35.0, rise=RISE, inner=False):
    """mm of track for this current (IPC-2221)."""
    area = (max(amps, 0) / ((0.024 if inner else 0.048) * rise ** 0.44)) ** (1 / 0.725)       # square mils
    return area * 0.0254 ** 2 / (um / 1000)


def track_amps(width, um=35.0, rise=RISE, inner=False):
    return (0.024 if inner else 0.048) * rise ** 0.44 * (width * um / 1000 / 0.0254 ** 2) ** 0.725


def impedance(w, h, er, t=0.035, mask=0.015):
    """Ohm of a track w mm wide on an outer layer, h mm above the ground plane (Hammerstad and Jensen, with copper thickness and solder mask)."""
    u = w / h
    if t > 0:                                                # the thickness makes the track look a little wider
        th = t / h
        du = th / math.pi * math.log(1 + 4 * math.e / (th / math.tanh(math.sqrt(6.517 * u)) ** 2))
        u += du * (1 + 1 / math.cosh(math.sqrt(er - 1))) / 2
    a = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)
    if mask > 0:                                             # thin cover: part of the field above runs in it
        k = 1 - math.exp(-2 * mask / h)
        ee += k * (min(er, 3.8) - 1) * (1 - (ee - 1) / (er - 1)) * 0.5
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    return 59.96 * math.log(f / u + math.sqrt(1 + 4 / u ** 2)) / math.sqrt(ee)


def width_for(ohm, h, er, t=0.035, mask=0.015):
    lo, hi = 0.03, 5.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if impedance(mid, h, er, t, mask) > ohm else (lo, mid)
    return lo


# ------------------------------------------------------------ reading the brief
def _table(text, heading):
    m = re.search(rf"(?mi)^#+[^\n]*\b{heading}\b[^\n]*\n(.*?)(?=^#+\s|\Z)", text or "", re.S)
    rows = [[c.strip().strip("`") for c in l.strip().strip("|").split("|")] for l in (m[1] if m else "").splitlines() if l.lstrip().startswith("|")]
    return [r for r in rows[1:] if len(r) > 1 and not all(re.fullmatch(r":?-+:?", c) for c in r)]


def _amps(cell):
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(m?)A?\b", cell or "", re.I)
    return float(m[1]) * (0.001 if m[2] else 1) if m else None


def currents_given(text):
    out = {}
    for r in _table(text, "current table"):
        a = _amps(r[1])
        if a is None or not 0 < a <= 100:
            raise ValueError(f"the current table of the brief can't be read at: {' | '.join(r)[:80]}")
        out[r[0]] = a
    return out


def stack_given(text, layers):
    h, er = STACKS.get(layers, (None, None)) if layers >= 4 else (None, None)
    s = {"h": h, "er": er, "outer_um": 35.0, "inner_um": 15.2, "mask_um": 15.0, "from": "JLCPCB's usual 1.6 mm stack, assumed"}
    from . import fab_rules   # plan-fix v1.15: "2 oz copper" anywhere in the brief
    oz = fab_rules.copper_oz(text)
    if oz:
        s["outer_um"] = min(210.0, max(5.0, 35.0 * oz))
    for r in _table(text, "stack-?up"):
        m = re.search(r"\d+(?:\.\d+)?", r[1])
        name = r[0].lower()
        if re.search(r"\b(board|pcb|total|overall|finished)\b", name):   # the thickness of the whole board is not the height above the ground layer
            continue
        key = "mask_um" if "mask" in name else "er" if re.search(r"constant|\ber\b|dk|εr", name) else "inner_um" if "inner" in name and re.search(r"copper|cu", name) \
            else "outer_um" if re.search(r"copper|cu", name) else "h" if re.search(r"dielectric|prepreg|thick|height|distance", name) else None
        if m and key:
            v = float(m[0]) * (35.0 if key.endswith("_um") and "oz" in r[1].lower() else 1)
            if not {"h": (0.03, 2), "er": (1.5, 12), "outer_um": (5, 210), "inner_um": (5, 210), "mask_um": (0, 60)}[key][0] <= v \
                    <= {"h": (0.03, 2), "er": (1.5, 12), "outer_um": (5, 210), "inner_um": (5, 210), "mask_um": (0, 60)}[key][1]:
                raise ValueError(f"the stack-up table of the brief can't be right at: {' | '.join(r)[:80]}")
            s[key], s["from"] = v, "the brief"
    return s


# ------------------------------------------------------------ the supply tree
def volts(net, given=None):
    if given and net in given:
        return given[net]
    n = (net or "").strip().lstrip("+").lower()
    if n in ("vbus", "usb_vbus"):
        return 5.0
    m = re.search(r"(\d+)v(\d+)", n) or re.search(r"(\d+)\.(\d+)v", n)
    if m:
        return float(f"{m[1]}.{m[2]}")
    m = re.search(r"(?<![\d.a-z])(\d+)v(?!\d)", n)
    return float(m[1]) if m else None


def name_of(p):
    return " ".join(str(p.get(k) or "") for k in ("value", "mpn")) + " " + str(p.get("symbol") or "").partition(":")[2]


def look_up(p, table):
    for word in name_of(p).split():
        for pat, a in table:
            if re.match(pat, word, re.I):
                return a
    return None


def _ohm(v):
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(m|k|M|R|Ω|ohm)?(\d*)", str(v))
    if not m:
        return None
    x = float(m[1] + ("." + m[3] if m[2] and m[3] else ""))
    return x * {"m": 1e-3, "k": 1e3, "M": 1e6}.get(m[2] or "", 1)


class Tree:
    def __init__(self, spec, rails=None):
        self.parts = [p for p in spec.get("parts") or [] if p.get("pins") and not re.match(r"DNP\b|DNF\b", str(p.get("value", "")), re.I)]
        self.rails, self.notes = rails or {}, []
        named = set(((spec.get("board") or {}).get("layout") or {}).get("power_nets") or [])
        self.supply = {n for p in self.parts for n in p["pins"].values() if n and not GND.match(n) and not re.search(r"SENSE|SNS|_EN$|_PG$|ADC", n, re.I) and (n in named or n in self.rails or volts(n) or re.match(
            r"^(VIN|VBAT|VSYS|VBUS|VEXT|VBAY|VMOT|VCC|VDD|V_)\w*$|^\w+_(VIN|VBAT|VCC|VDD|VBUS)\d*$", n))}
        self.kids, self.convert, self.sources = {}, {}, {}
        self._read()

    def nets(self, p):
        out = {}
        for num, n in p["pins"].items():
            if n and not GND.match(n):
                out.setdefault(n, []).append(str(num))
        return out

    def _read(self):
        pads = {}
        for p in self.parts:
            for n in self.nets(p):
                pads.setdefault(n, set()).add(p["ref"])
        by = {p["ref"]: p for p in self.parts}
        coil = {}                                            # switch net -> (inductor, output net)
        for p in self.parts:
            m = re.match(r"\s*(\d+(?:\.\d+)?)\s*[uµμ]H", str(p.get("value", "")), re.I)
            ns = list(self.nets(p))
            if re.match(r"L\d", p["ref"]) and m and len(ns) == 2:
                for a, b in (ns, ns[::-1]):
                    coil.setdefault(a, (p["ref"], b))
        self.link = []                                       # (ref, net, net): a part the supply runs through
        for p in self.parts:
            ref, ns = p["ref"], self.nets(p)
            here = [n for n in ns if n in self.supply]
            rated = look_up(p, CONVERTERS)
            if re.match(r"(U|IC)\d", ref) and rated:
                sw = [n for n in ns if n in coil and coil[n][1] != n and len(pads[n]) <= 5 and coil[n][1] in ns | dict.fromkeys(self.supply)]
                sw = [n for n in sw if n not in self.supply]
                outs = [coil[n][1] for n in sw] if sw else [n for n in here if volts(n, self.rails)]
                if not outs:
                    continue
                out = outs[0] if sw else min(outs, key=lambda n: volts(n, self.rails))
                ins = [n for n in here if n != out]
                if not ins:
                    continue
                into = max(ins, key=lambda n: volts(n, self.rails) or 99)
                self.convert[ref] = {"in": into, "out": out, "rated": rated, "buck": bool(sw), "coil": coil[sw[0]][0] if sw else None, "sw": sw[0] if sw else None}
                self.supply |= {into, out}
        grown = True
        while grown:                                         # through fuses, beads, jumpers, MOSFETs, sense resistors and load switches
            grown, self.link = False, []
            for p in self.parts:
                ref, ns, val = p["ref"], self.nets(p), str(p.get("value", ""))
                if ref in self.convert or len(ns) < 2:
                    continue
                pair = None
                if re.match(r"(F|FB|JP)\d", ref) or re.match(r"L\d", ref) and ref not in {c["coil"] for c in self.convert.values()} and re.match(r"\s*[\d.]+\s*nH", val, re.I) and any(n in self.supply for n in ns) or re.match(r"R\d", ref) and (1 if _ohm(val) is None else _ohm(val)) <= 0.1 or re.match(r"D\d", ref) and re.match(r"(SS|B|MBR|SK|PMEG|1N58|BAT\d+)\d", val):
                    pair = [n for n in ns][:2] if len(ns) == 2 else None
                    if ref.startswith("JP") and re.search(r"open", str(p.get("symbol")), re.I):
                        pair = None
                    side = re.search(r"Bridged(12|23)", str(p.get("symbol")))
                    if side and len(p["pins"]) == 3:         # the side that is closed when the board leaves the factory
                        pair = [p["pins"].get(k) for k in side[1]]
                elif re.match(r"Q\d", ref):
                    many = sorted(ns, key=lambda n: (n not in self.supply, -len(ns[n])))[:2]
                    gate = p["pins"].get("4") if len(p["pins"]) >= 5 else p["pins"].get("1")
                    pair = many if gate not in many else None
                elif re.match(r"U\d", ref) and SWITCHES.match(val) and not re.match(r"LTC4412|LTC4364", val, re.I):
                    pair = [n for n in ns if n in self.supply][:2]
                    if len(pair) == 1:                       # its output has a name that says nothing: the net with a big capacitor or two of its pins
                        pair += [n for n in ns if n not in pair and not re.search(r"EN|^CT|_CT|ILIM|FLT|FAULT|_PG|QOD", n) and (len(ns[n]) > 1 or any(
                            re.match(r"C\d", r) and re.match(r"\s*(100\s*n|\d+(\.\d+)?\s*[uµμ])F", str(by[r].get("value"))) for r in pads[n]))][:1]
                if pair and len(pair) == 2 and any(n in self.supply for n in pair):
                    self.link.append((ref, *pair))
                    if re.match(r"(Q|F|FB|L|U)\d|R\d", ref) and not all(n in self.supply for n in pair) and (ref[0] == "U" or not any(GND.match(n) for n in p["pins"].values())):
                        self.supply |= set(pair)
                        grown = True
        made = {c["out"] for c in self.convert.values()}
        grown = True
        while grown:                                         # behind a converter: a connector there takes current, it does not give any
            grown = False
            for _, a, b in self.link:
                for x, y in ((a, b), (b, a)):
                    if x in made and y not in made and y not in {c["in"] for c in self.convert.values()}:
                        made.add(y)
                        grown = True
        for p in self.parts:
            if re.match(r"J\d", p["ref"]):
                for n in self.nets(p):
                    if n in self.supply and n not in made:
                        self.sources.setdefault(n, []).append(p["ref"])
        self.by, self.pads = by, pads

    def protected(self, net):
        """The working voltage of the protection diode on a supply whose voltage nothing else gives."""
        for r in self.pads.get(net, ()):
            m = re.match(r"(?:P[46]?)?SM[ABCF]J?(\d+(?:\.\d+)?)", str(self.by[r].get("value")), re.I) if re.match(r"D\d", r) else None
            if m:
                return float(m[1])
        return None

    def solve(self, given=None):
        """Walks from every source to the loads; a net that several sources can feed is counted for each of them (the worst case)."""
        given = given or {}
        own, sinks = {}, {}
        for p in self.parts:                                 # what each chip takes from its supply nets
            ref = p["ref"]
            if not re.match(r"(U|IC|M|A)\d", ref) or ref in self.convert or SWITCHES.match(str(p.get("value", ""))):
                continue
            ns = {n: pins for n, pins in self.nets(p).items() if n in self.supply}
            if not ns:
                continue
            a = look_up(p, LOADS)
            if a is None:
                a = 0.03
            total = sum(len(v) for v in ns.values())
            for n, pins in ns.items():
                own[n] = own.get(n, 0) + a * len(pins) / total
                sinks.setdefault(n, []).append([ref, pins, a * len(pins) / total])
        for p in self.parts:                                 # a supply that leaves the board on a connector
            if re.match(r"J\d", p["ref"]):
                for n, pins in self.nets(p).items():
                    if n in self.supply and n not in self.sources:
                        a = 0.1
                        own[n] = own.get(n, 0) + a
                        sinks.setdefault(n, []).append([p["ref"], pins, a])
                        self.notes.append(f"{n} on {p['ref']}: {a:g} A assumed for what is connected there")
        near = {}
        for ref, a, b in self.link:
            near.setdefault(a, []).append((ref, b))
            near.setdefault(b, []).append((ref, a))
        fed = {}
        for ref, c in self.convert.items():
            fed.setdefault(c["in"], []).append((ref, c))
        amps, flow = {}, {}
        def need(net, seen, came, volt):
            """Current that has to come into this net; the branches it splits into are written down."""
            if net in seen:
                return 0.0
            seen.add(net)
            outs = [[r, pins, a] for r, pins, a in sinks.get(net, [])]
            for ref, other in near.get(net, []):
                if other not in seen and ref != came and other not in self.sources:
                    a = need(other, seen, ref, volt)
                    if a:
                        outs.append([ref, self.pins(ref, net), a])
                        note(other, ref, a)
            for ref, c in fed.get(net, []):
                if c["out"] in seen and c["out"] not in done:
                    continue
                if c["out"] in seen:
                    down = done[c["out"]]
                else:
                    down = need(c["out"], seen, ref, volts(c["out"]) or volts(c["out"], self.rails))
                    done[c["out"]] = down
                    note(c["out"], c["coil"] or ref, down)
                c["asked"] = max(down, c.get("asked", 0))
                c["load"] = min(down, c["rated"])
                if c["buck"]:
                    vi, vo = volt, volts(c["out"]) or volts(c["out"], self.rails)
                    ratio = vo / (0.85 * vi) if vi and vo and vi > vo else 0.8
                    low = 0.7 if (vi or 0) > 6 else 0.9      # the supply may be lower than its highest value
                    a = c["load"] * min(1.2, ratio / low)
                else:
                    a = c["load"]
                outs.append([ref, self.pins(ref, net), a])
            total = sum(o[2] for o in outs)
            if total > sum(o[2] for o in flow.get(net, {}).get("out", [])):
                flow.setdefault(net, {})["out"] = outs
            amps[net] = max(amps.get(net, 0), total)
            return total
        def note(net, ref, a):
            if a and a >= (flow.get(net, {}).get("in") or [[0, 0, 0]])[0][2]:
                flow.setdefault(net, {})["in"] = [[ref, self.pins(ref, net), a]]
        for net, js in self.sources.items():
            done = {}
            a = need(net, set(), None, volts(net) or volts(net, self.rails) or self.protected(net))
            pins = [[j, self.pins(j, net), a / len(js)] for j in js]
            if a:
                flow.setdefault(net, {})["in"] = pins
        for net in {c["out"] for c in self.convert.values()} - set(amps):        # a converter whose source was not found
            done = {}
            a = need(net, set(), None, volts(net))
            c = next(r for r, c in self.convert.items() if c["out"] == net)
            note(net, self.convert[c]["coil"] or c, a)
        for ref, c in self.convert.items():                  # a converter's tracks stand at least half of what it can give
            amps[c["out"]] = max(amps.get(c["out"], 0), 0.5 * c["rated"] / MARGIN)
        for ref, a, b in self.link:                          # and those at a fuse half of what the fuse lets through
            m = re.search(r"(\d+(?:\.\d+)?)\s*(m?)A\b", str(self.by[ref].get("value"))) if re.match(r"F\d", ref) else None
            for n in (a, b) if m else ():
                amps[n] = max(amps.get(n, 0), 0.5 * float(m[1]) * (0.001 if m[2] else 1) / MARGIN)
        amps = {n: a * MARGIN for n, a in amps.items() if a > 0}
        for ref, c in self.convert.items():
            if c["sw"]:
                amps[c["sw"]] = c["rated"]
        for n, a in given.items():
            if n in flow and flow[n].get("out"):
                old = sum(o[2] for o in flow[n]["out"]) or 1
                for side in ("in", "out"):
                    flow[n][side] = [[r, p, x * a / old] for r, p, x in flow[n].get(side, [])]
            amps[n] = a
        return amps, {n: f for n, f in flow.items() if f.get("in") and f.get("out")}

    def pins(self, ref, net):
        return [str(k) for k, v in self.by[ref]["pins"].items() if v == net]


def plan(spec, request="", rails=None, before=None):
    """before = the copper plan saved with the design: its tables count when the request has none."""
    layers = int((spec.get("board") or {}).get("layers") or 2)
    tree = Tree(spec, rails)
    before = before or {}
    given = currents_given(request) or {n: before["amps"][n] for n in before.get("given") or [] if n in before.get("amps", {})}
    unknown = sorted(set(given) - {n for p in tree.parts for n in p["pins"].values()})
    if unknown:
        raise ValueError("the current table of the brief names nets that are not in the design: " + ", ".join(unknown))
    amps, flow = tree.solve(given)
    stack = stack_given(request, layers)
    if stack["from"] != "the brief" and (before.get("stack") or {}).get("from") == "the brief" and before["stack"].get("layers") == layers:
        stack = before["stack"]
    stack["layers"] = layers
    small = {}                                               # nets behind a 0402 bead or smaller feed one pin group of one chip
    for ref, a, b in tree.link:
        if re.search(r"_(0201|0402)_", str(tree.by[ref].get("footprint"))):
            for n in (a, b):
                if len(tree.pads[n]) <= 8 and n not in tree.sources and n not in {c["out"] for c in tree.convert.values()}:
                    small[n] = 1
    width = {}
    for n, a in amps.items():
        w = track_width(a, stack["outer_um"])
        width[n] = round(min(MOST, max(0.2 if n in small else LEAST, w)) + 0.0249, 2) if w <= MOST else MOST
        width[n] = min(MOST, round(math.ceil(width[n] / 0.05 - 0.5) * 0.05, 2))
    rf = round(width_for(50, stack["h"], stack["er"], stack["outer_um"] / 1000, stack["mask_um"] / 1000), 2) if stack["h"] else None
    wide = {n: round(track_width(a, stack["outer_um"]), 2) for n, a in amps.items() if track_width(a, stack["outer_um"]) > MOST}
    return {"amps": {n: round(a, 3) for n, a in amps.items()}, "width": width, "pour": wide, "rf": rf, "stack": stack, "flow": flow, "given": sorted(given),
            "converters": tree.convert, "sources": tree.sources, "notes": tree.notes[:12]}
