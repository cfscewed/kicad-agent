"""Writes the design brief (.md) in the form the KiCad agent reads. No model here: tables come from checked data."""
import re

SIZES = {"0402": "1005", "0603": "1608", "0805": "2012", "1206": "3216", "1210": "3225", "2512": "6332", "1812": "4532"}
ORDER = ["0402", "0603", "0805", "1206", "1210", "1812"]


def clean(t):
    """Text for a table cell or a line: no table marks, and no arrows (the agent reads 'A -> B' as a part swap)."""
    t = re.sub(r"\s*(?:<?[-=]+>|→|⇒|➜)\s*", " to ", str(t or ""))
    return re.sub(r"\s+", " ", t.replace("|", "/")).strip()


def value(v):
    v = clean(v).replace("µ", "u").replace("μ", "u").replace("Ω", "R").replace("Ω", "R")
    v = re.sub(r"(?i)\bohms?\b", "R", v)
    v = re.sub(r"(?i)^(\d+(?:\.\d+)?)\s*([kM])R\b", r"\1\2", v)
    v = re.sub(r"^(\d+(?:\.\d+)?)\s+([pnumkMR])", r"\1\2", v)
    return "DNP" if re.search(r"(?i)\b(DNP|not fitted|do not (fit|populate))\b", v) else v


def rename(net, pairs):
    """As the agent does it when it copies a module: one replacement after the other."""
    for p in pairs:
        net = net.replace(p["old"], p["new"])
    return net


def ref_prefix(symbol, part=None):
    lib, _, name = symbol.partition(":")
    if lib == "Device":
        for start, pre in (("Fuse", "F"), ("Polyfuse", "F"), ("Crystal", "Y"), ("Resonator", "Y"), ("LED", "D"), ("D_", "D"),
                           ("Q_", "Q"), ("R", "R"), ("C", "C"), ("L", "L"), ("Ferrite", "FB"), ("Battery", "BT"),
                           ("Buzzer", "BZ"), ("Speaker", "LS"), ("Microphone", "MK"), ("Thermistor", "TH"), ("Varistor", "RV")):
            if name.startswith(start) or name == start.rstrip("_"):
                return pre
    for start, pre in (("Conn", "J"), ("Switch", "SW"), ("Transistor", "Q"), ("Diode_Bridge", "D"), ("Diode", "D"), ("LED", "D"),
                       ("Oscillator", "Y"), ("Jumper", "JP"), ("Relay", "K"), ("Transformer", "T"), ("Battery", "BT"),
                       ("Mechanical", "H"), ("Fuse", "F")):
        if lib.startswith(start):
            return "TP" if name.startswith("TestPoint") else pre
    return "U"


def _farad(v):
    m = re.match(r"(\d+(?:\.\d+)?)\s*([pnum]?)F", v)
    return float(m[1]) * {"p": 1e-6, "n": 1e-3, "u": 1, "m": 1e3, "": 1e6}[m[2]] if m else 0.0


def _volt(v, rail):
    m = re.search(r"(\d+(?:\.\d+)?)\s*V\b", v)
    return float(m[1]) if m else 1.25 * rail


def footprint(kind, v, a="", b="", rail=0.0, size="0603"):
    """A standard footprint that parts of this value and rating are really sold in."""
    size = size if size in ORDER else "0603"

    def smd(lib, pre, code):
        return f"{lib}:{pre}_{code}_{SIZES[code]}Metric"

    def least(code):
        return max(size, code, key=ORDER.index)
    if kind == "TestPoint":
        return "TestPoint:TestPoint_Pad_D1.0mm"
    if kind == "LED":
        return smd("LED_SMD", "LED", least("0603"))
    if kind == "FerriteBead":
        return smd("Inductor_SMD", "L", least("0603"))
    if kind == "R":
        w = re.search(r"(\d+(?:\.\d+)?)\s*W\b", v)
        w = float(w[1]) if w else 0.0
        if w > 0.5 or re.match(r"\d+(?:\.\d+)?m(?![A-Za-z])|0\.0\d", v):
            return smd("Resistor_SMD", "R", "2512")
        if w > 0.25:
            return smd("Resistor_SMD", "R", "1210")
        if w > 0.125 or (re.match(r"0R?\b", v) and rail):
            return smd("Resistor_SMD", "R", "1206")
        return smd("Resistor_SMD", "R", size)
    if kind == "C":
        uf, volt = _farad(v), _volt(v, rail)
        if uf <= 0.1:
            code = least("0805" if volt > 50 else "0402")
        elif uf <= 1:
            code = least("0805" if volt > 25 else "0603")
        elif uf <= 4.7:
            code = least("1210" if volt > 50 else "1206" if volt > 25 else "0805")
        elif uf <= 10:
            code = least("1210" if volt > 25 else "1206" if volt > 10 else "0805")
        elif uf <= 22:
            code = least("1210" if volt > 25 else "1206")
        else:
            code = least("1210")
        return smd("Capacitor_SMD", "C", code)
    if kind == "C_polarized":
        uf, volt = _farad(v), _volt(v, rail)
        for u, x, can in ((47, 25, "6.3x5.4"), (100, 25, "6.3x7.7"), (220, 25, "8x10.5"), (22, 50, "6.3x7.7"), (47, 63, "8x10.5"),
                          (100, 50, "8x10.5"), (470, 25, "10x10.5"), (220, 50, "10x10.5"), (47, 100, "10x12.5"),
                          (470, 50, "16x17.5"), (220, 100, "16x17.5")):
            if uf <= u and volt <= x:
                return f"Capacitor_SMD:CP_Elec_{can}"
        return "Capacitor_SMD:CP_Elec_18x22"
    if kind == "L":
        if re.match(r"\d+(?:\.\d+)?\s*[pn]H", v):
            return smd("Inductor_SMD", "L", size if size in ("0402", "0603") else "0603")
        amp = re.search(r"(\d+(?:\.\d+)?)\s*(m?)A\b", v)
        amp = float(amp[1]) * (1e-3 if amp[2] else 1) if amp else 1.0
        if amp <= 0.3:
            return smd("Inductor_SMD", "L", least("0603"))
        return "Inductor_SMD:" + ("L_Bourns-SRN4018" if amp <= 1.2 else "L_Bourns-SRN6028" if amp <= 2.5 else
                                  "L_Coilcraft_XAL6060-XXX" if amp <= 8 else "L_Coilcraft_XAL1010-XXX")
    raise ValueError(kind)


def netlist(rows):
    """The rows as short text for the model."""
    out = []
    for q in rows:
        names = q.get("names") or {}
        if q["symbol"] == "Device:LED":
            pins = f"anode {q['pins'].get('2')}, cathode {q['pins'].get('1')}"
        elif q["symbol"] == "Device:C_Polarized":
            pins = f"+ {q['pins'].get('1')}, - {q['pins'].get('2')}"
        elif names:
            pins = "; ".join(f"{k} {n}".strip() + f" = {q['pins'].get(k, 'OPEN')}" for k, n in names.items())
        else:
            pins = " to ".join(q["pins"].values())
        out.append(f"{q['ref']} {q['value']}: {pins}" + (f"  ({q['why']})" if q.get("why") else ""))
    return "\n".join(out)


def read_rows(md):
    """{module: rows} of the Connections table of a brief."""
    out, on = {}, False
    for line in md.splitlines():
        c = [x.strip().strip("`") for x in line.strip().strip("|").split("|")] if line.strip().startswith("|") else []
        if [x.lower() for x in c] == ["module", "ref", "value", "lib symbol", "lib footprint", "pins"]:
            on = True
        elif not c:
            on = False
        elif on and len(c) == 6 and not set("".join(c)) <= set("-: "):
            pins = dict(x.strip().split("=", 1) for x in c[5].split(",") if "=" in x)
            out.setdefault(c[0].upper(), []).append({"ref": c[1], "value": c[2], "symbol": c[3], "footprint": c[4],
                                                     "pins": {k.strip(): v.strip() for k, v in pins.items()}})
    return out


def recount(md):
    """The part count in the text, corrected after an edit that added or removed rows."""
    n = sum(map(len, read_rows(md).values()))
    return re.sub(r"\(\d+ parts in this table\)", f"({n} parts in this table)", md)


def block_rows(block, m, index, size="0402"):
    """The rows of a ready block, with this board's refs and nets. Inside nets get the module's name in front."""
    ren, count, rows = {p["old"]: p["new"] for p in m["renames"]}, {}, []

    def net(n):
        if n == "GND" or ren.get(n, n) in m["nets"]:
            return ren.get(n, n)
        return f"{m['name']}_{n}"
    for q in block["rows"]:
        pre = re.sub(r"\d", "", q["ref"])
        count[pre] = count.get(pre, 0) + 1
        v = q["value"]
        if not block.get("exact_sizes") and size != "0402":        # small resistors and capacitors in the chosen size
            q = {**q, "footprint": re.sub(r"^(Resistor_SMD:R|Capacitor_SMD:C)_0402_1005Metric$",
                                          rf"\1_{size}_{SIZES[size]}Metric", q["footprint"])}
        rows.append({**q, "ref": f"{pre}{100 * (index + 1) + count[pre]}", "pins": {k: net(n) for k, n in q["pins"].items()},
                     "value": net(v) if pre == "TP" and v != "GND" else v})
    return rows, {net(n): v for n, v in (block.get("rails") or {}).items()}


def _nets(j, m):
    """Nets of a module that is wired, else the planned ones. A copy follows its original."""
    w = (j.get("wired") or {}).get(m["copy_of"] or m["name"]) or {}
    if not w.get("rows"):
        return list(m["nets"]), False
    src = next((x for x in j["plan"]["modules"] if x["name"] == m["copy_of"]), None)
    have = list(dict.fromkeys(n for q in w["rows"] for n in q["pins"].values()))
    if src:
        shared = set(src["nets"])
        have = [rename(n, m["renames"]) for n in have if n in shared or rename(n, m["renames"]) != n]
    return have, True


def request_lines(text):
    """The request as plain text that can't be mistaken for one of the brief's own tables or headings."""
    out = []
    for line in text.splitlines():
        line = line.rstrip()
        if line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if set("".join(cells)) <= set("-: "):
                continue
            line = "- " + "; ".join(c for c in cells if c)
        line = re.sub(r"^\s*#+\s*(.*)$", r"**\1**", line)
        line = re.sub(r"(?i)design name:", "name:", line)
        line = re.sub(r"\(\d+ parts in this table\)", "", line)
        out.append(re.sub(r"\s*(?:<?[-=]+>|→|⇒|➜)\s*", " to ", line))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()[:12000]


def brief(j, only=None):
    """The .md text. only: a module name; the brief then holds the connections of that module alone (for checking it)."""
    p, wired = j["plan"], dict(j.get("wired") or {})
    if only:
        wired = {only: wired[only]}
    jj = {**j, "wired": wired}
    mods, use = p["modules"], {}
    info = {m["name"]: _nets(jj, m) for m in mods}
    for m in mods:
        for n in info[m["name"]][0]:
            use.setdefault(n, []).append(m["name"])
    shared = {n for n, w in use.items() if len(w) > 1 and n != "GND"}
    given = [m for m in mods if (wired.get(m["name"]) or {}).get("rows")]
    left = [m for m in mods if not (wired.get(m["copy_of"] or m["name"]) or {}).get("rows")]
    L = [f"# PCB design brief: {clean(p['title'])}", "", "## Goal", clean(p["goal"]), "", f"Design name: `{p['name']}`.", "",
         f"Board {p['width_mm']:g} x {p['height_mm']:g} mm, {p['layers']} layers.", "", "## Module plan (read by the agent)",
         "The agent makes one module per row and joins them by the exact net names below. "
         + ("The parts and wiring of the modules are in the Connections table near the end of this brief. " if given else "")
         + "All nets that are not listed here stay inside their module.", "",
         "| Module | Contents | Parts | Provides | Uses |", "|---|---|---|---|---|"]
    first = {}
    for m in mods:
        if m["copy_of"]:
            pairs = ", ".join(f"{r['old']} = {r['new']}" for r in m["renames"])
            L.append(f"| {m['name']} | Copy of {m['copy_of']}: {pairs} | | | |")
            continue
        nets, done = info[m["name"]]
        nets = [n for n in nets if n in shared]
        prov = [n for n in nets if first.setdefault(n, m["name"]) == m["name"]]
        need = {}
        if done:
            for q in wired[m["name"]]["rows"]:
                n = q["symbol"].partition(":")[2]
                if not re.match(r"(Device|Connector|Jumper|Switch|Mechanical)", q["symbol"]) and "," not in n \
                        and not re.search(r"[xX×]\s*\d+\)?$", n):
                    need[n] = need.get(n, 0) + 1
        else:
            for q in m["parts"]:
                n = clean(q["name"]).replace(",", " ")
                need[n] = need.get(n, 0) + q["qty"]
        parts = ", ".join(n if k == 1 else f"{n} x{k}" for n, k in need.items())
        L.append(f"| {m['name']} | {clean(m['contents'])} | {parts} | {', '.join(prov)} | "
                 f"{', '.join([n for n in nets if n not in prov] + ['GND'])} |")
    rails = {r["net"]: r["max_v"] for r in p["rails"]}
    for m in given:
        for n, v in (wired[m["name"]].get("rails") or {}).items():
            rails[n] = max(v, rails.get(n, 0))
    rails = {n: v for n, v in rails.items() if n in use}
    if rails:
        L += ["", "## Rail voltages (highest voltage on each net, for capacitor ratings)", "| Net | Max V |", "|---|---|"]
        L += [f"| {n} | {v:g} |" for n, v in rails.items()]
    if left:
        L += ["", "## Modules the agent designs itself",
              "These modules have no rows in the Connections table: " + ", ".join(m["name"] for m in left) + "."]
    L += ["", "## Mechanical and environment",
          f"- Board {p['width_mm']:g} x {p['height_mm']:g} mm, {p['layers']} layers, rounded corners"
          + (f", {j['opts'].get('holes')} mounting holes." if j["opts"].get("holes") else ".")]
    L += [f"- {clean(x)}" for x in p["mechanical"]]
    L += ["", "## Deliverables", f"KiCad 9 schematic and PCB ({p['layers']}-layer, FR4, 1.6 mm), ERC/DRC reports, BOM with "
          "manufacturer part numbers, Gerbers and drill files."]
    big = [(m, q) for m in given for q in wired[m["name"]]["rows"] if len(q.get("names") or {}) >= 32]
    for m, q in big:
        L += ["", f"## Pins of {q['ref']} {clean(q['value'])}", "| Number | Pin name | Signal |", "|---|---|---|"]
        L += [f"| {k} | {clean(n)} | {q['pins'].get(k, 'open')} |" for k, n in q["names"].items()]
    parts = {}
    for m in given:
        for q in wired[m["name"]]["rows"]:
            parts.setdefault((q["symbol"], q["footprint"]), []).append(q["value"])
    for m in left:
        for q in m["parts"]:
            g = (j.get("parts") or {}).get(q["name"]) or {}
            if g.get("symbol") and g.get("footprint"):
                parts.setdefault((g["symbol"], g["footprint"]), []).append(q["name"])
    if j["opts"].get("holes"):
        parts[("Mechanical:MountingHole", "MountingHole:MountingHole_3.2mm_M3")] = ["mounting holes"]
    if parts:
        L += ["", "## Parts to use (exact KiCad library names; no searching needed)", "| Ref / use | Symbol | Footprint |",
              "|---|---|---|"]
        for (sym, fp), vals in parts.items():
            vals = list(dict.fromkeys(clean(v) for v in vals))
            text = ", ".join(vals[:6]) + (" and others" if len(vals) > 6 else "")
            L.append(f"| {text} | {sym} | {fp} |")
    if given:
        rows = [(m["name"], q) for m in given for q in wired[m["name"]]["rows"]]
        L += ["", "## Connections (read by the agent)",
              f"Every part of these modules with its exact pin connections ({len(rows)} parts in this table). The agent builds "
              "these modules from this table; the model does not design them. Change a value or a connection here and run again. "
              "Pins not listed are left open.", "",
              "| Module | Ref | Value | Lib symbol | Lib footprint | Pins |", "|---|---|---|---|---|---|"]
        L += [f"| {n} | {q['ref']} | {clean(q['value'])} | {q['symbol']} | {q['footprint']} | "
              + ", ".join(f"{k}={v}" for k, v in q["pins"].items()) + " |" for n, q in rows]
    bought = {}                                           # v1.3: part numbers the user typed in; the agent's BOM uses them as they are
    for m in given:
        for q in wired[m["name"]]["rows"]:
            g = next((g for g in (j.get("parts") or {}).values() if g.get("mpn") and value(g["mpn"]) == q["value"]), None)
            if g and g.get("maker"):
                bought[(clean(q["value"]), q["footprint"].partition(":")[2])] = (clean(g["maker"]), clean(g["mpn"]))
    if bought:
        L += ["", "## Part numbers", "| Value | Footprint | Manufacturer | MFG PN |", "|---|---|---|---|"]
        L += [f"| {v} | {fp} | {mk} | {pn} |" for (v, fp), (mk, pn) in bought.items()]
    if p["placement"]:
        L += ["", "## Placement notes (PCB)"] + [f"- {clean(x)}" for x in p["placement"]]
    notes = [clean(x) for x in p["confirm"]]
    for m in given:
        notes += [f"{m['name']}: {clean(x)}" for x in (wired[m["name"]].get("notes") or []) + (wired[m["name"]].get("remarks") or [])]
    if notes:
        L += ["", "## Open items to confirm before ordering"] + [f"- {x}" for x in notes]
    if p["assumptions"]:
        L += ["", "## Decided without being asked"] + [f"- {clean(x)}" for x in p["assumptions"]]
    if not only:
        L += ["", "## The original request", request_lines(j["prompt"])]
        L += [f"- {clean(q['question'])} {clean(q.get('answer') or q['default'])}" for q in j.get("questions") or []]
        L += [f"- Later change ({c['module'] or 'whole board'}): {clean(c['text'])}" for c in j.get("changes") or []]
    return "\n".join(L).rstrip() + "\n"
