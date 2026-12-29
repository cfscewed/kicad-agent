"""Power-up, hot plugging and load steps of the supplies, simulated with ngspice before the board is made (plan-fix v1.11).

The circuit comes from the netlist: the connector, the fuses, beads, transistors and diodes the supply runs through, every capacitor on the way,
the converters and the loads of the power tree. The converters are simple models (soft start, current limit, a control loop at a tenth of the
switching frequency), not the maker's. So the results are estimates: they show a wrong divider, too much or too little capacitance, a peak
above a rating or an overloaded converter, not the last ten millivolts. Never raises and never changes the design; writes simulation.md.
Off: KICAD_AGENT_SIMULATE=0. Needs the program ngspice; without it only the calculations by formula are done."""
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import power_tree as T

GND = T.GND
STEP, END = 12e-3, 16e-3                                             # s: every load goes from a tenth to its full current; end
# start of the part number: (highest supply voltage, reference voltage or None, switching frequency in Hz or None for a linear one, soft start in s)
REGULATORS = [(r"LMR516\d\dY", 65, 0.8, 1.1e6, 4e-3), (r"LMR516\d\d", 65, 0.8, 400e3, 4e-3), (r"LMR380\d\d", 80, 1.0, 400e3, 5e-3), (r"LMR336\d\d", 36, 1.0, 400e3, 4e-3),
              (r"LMR140\d\d", 40, 0.75, 500e3, 4e-3), (r"TPS5430", 36, 1.221, 500e3, 8e-3), (r"TPS5433\d", 28, 0.8, 570e3, 3e-3), (r"AP6320[05]?", 32, 0.8, 500e3, 4e-3),
              (r"MP1584", 28, 0.8, 1e6, 1.5e-3), (r"MP2307", 23, 0.925, 340e3, 1e-2), (r"LM2596|LM2576", 40, 1.23, 150e3, 1e-3), (r"XL1509", 40, 1.23, 150e3, 1e-3),
              (r"TLV75[57]", 6.0, None, None, 5e-4), (r"TLV702", 6.0, None, None, 1e-4), (r"TPS7A20", 6.5, None, None, 5e-4), (r"AP2112|AP2114|RT9080", 6.0, None, None, 1e-4),
              (r"LP5907", 6.0, None, None, 1e-4), (r"LP2985|MIC5205|AP2204", 16, None, None, 1e-4), (r"MCP1700|XC6206|ME6211", 6.0, None, None, 1e-4),
              (r"(NCP|AMS|LM|LD|AZ)1117", 15, None, None, 1e-4), (r"L78|LM78|78L05", 30, None, None, 1e-4)]


def log(m):
    print(f"[simulate] {m}", file=sys.stderr, flush=True)


def _unit(text, unit):
    """'4.7uF 10V' -> 4.7e-6, '4u7' -> 4.7e-6"""
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*([pnuµμm]?)" + unit + r"?(\d*)", str(text))
    if not m or not m[2] and not re.search(unit, str(text)):
        return None
    return float(m[1] + ("." + m[3] if m[2] and m[3] and "." not in m[1] else "")) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3}.get(m[2], 1)


def rated(value):
    m = re.search(r"(\d+(?:\.\d+)?)\s*V\b", str(value))
    return float(m[1]) if m else None


class Supply:
    def __init__(self, spec, request="", rails=None, given=None):
        self.t = t = T.Tree(spec, rails)
        self.rails = rails or {}
        self.amps, self.flow = t.solve(given or {})
        self.found, self.table, self.notes = [], [], []

    def two(self, letter, net):
        out = []
        for r in sorted(self.t.pads.get(net, [])):
            p = self.t.by[r]
            if re.match(letter + r"\d", r) and len(p["pins"]) == 2:
                out += [(r, str(p.get("value")), n) for n in p["pins"].values() if n != net]
        return out

    def caps(self, net):
        """[(ref, value in F, rated V)] from the net to ground."""
        return [(r, c, rated(v)) for r, v, o in self.two("C", net) if GND.match(o) and (c := _unit(v, "F")) and c >= 1e-8]

    def reg(self, ref):
        for w in T.name_of(self.t.by[ref]).split():
            for pat, *rest in REGULATORS:
                if re.match(pat, w, re.I):
                    return rest
        return [None, None, 500e3 if self.t.convert[ref]["buck"] else None, 1e-3]

    def source_volts(self, net):
        """Highest normal voltage of a source: the brief, the name, or the protection diode on it."""
        v = T.volts(net, self.rails)
        if v:
            return v, "the brief or the net name"
        if any(self.usb(j) for j in self.t.sources.get(net, [])):
            return 5.0, "USB"
        for r, val, o in self.two("D", net):
            m = re.match(r"(?:P[46]?)?SM[ABCF]J?(\d+(?:\.\d+)?)", val, re.I)
            if m and GND.match(o):
                return float(m[1]), f"the protection diode {r}"
        return None, ""

    def usb(self, j):
        return "USB" in str(self.t.by[j].get("symbol")) + str(self.t.by[j].get("value"))

    def add(self, level, text):
        if (level, text) not in self.found:
            self.found.append((level, text))

    # -------------------------------------------------------- by formula
    def formulas(self):
        t = self.t
        self.made = {}
        for ref, c in t.convert.items():
            top, vref, freq, soft = self.reg(ref)
            want = T.volts(c["out"])                                 # what its name says; the brief's table gives the highest voltage, not the normal one
            got = None
            if vref:                                                 # the feedback divider
                for fb in t.nets(t.by[ref]):
                    up = [(r, T._ohm(v)) for r, v, o in self.two("R", fb) if o == c["out"]]
                    down = [(r, T._ohm(v)) for r, v, o in self.two("R", fb) if GND.match(o)]
                    if len(up) == 1 and len(down) == 1 and up[0][1] and down[0][1]:
                        got = vref * (1 + up[0][1] / down[0][1])
                        if want and abs(got / want - 1) > 0.04:
                            self.add("fault", f"{ref} makes {got:.2f} V on {c['out']}, not {want:g} V ({up[0][0]} {up[0][1] / 1e3:g}k over {down[0][0]} {down[0][1] / 1e3:g}k at {vref:g} V reference)")
            c["volts"] = got or want or T.volts(c["out"], self.rails)
            into = self.source_for(c["in"])
            row = [ref, str(t.by[ref].get("value")), c["in"], c["out"], f"{c['volts']:.2f} V" if c["volts"] else "?", f"{c.get('asked', 0):.2g} of {c['rated']:g} A"]
            if c.get("asked", 0) > c["rated"]:
                self.add("check", f"{ref} may have to give {c['asked']:.2f} A with everything at full current, it is rated {c['rated']:g} A")
            coil = _unit(t.by[c["coil"]].get("value"), "H") if c["coil"] else None
            cout = sum(x[1] for x in self.caps(c["out"]))
            if coil and freq and c["volts"] and into and into > c["volts"]:
                rip = c["volts"] * (1 - c["volts"] / into) / (coil * freq)
                row.append(f"{rip:.2f} A in the coil, {1000 * rip / (8 * freq * max(cout * 0.6, 1e-7)):.1f} mV on the output")
                if rip > 0.6 * c["rated"]:
                    self.add("check", f"{c['coil']} is small for {ref}: {rip:.2f} A of ripple current at {into:g} V input")
            else:
                row.append("-")
            self.table.append(row)
            if cout == 0:
                self.add("fault", f"{c['out']} has no capacitor to ground at {ref}")
        for net in t.supply:
            v = self.net_volts(net)
            for r, _, limit in self.caps(net):
                if v and limit and v > limit:
                    self.add("fault", f"{r} is rated {limit:g} V but {net} can be {v:g} V")
        for ref, a, b in t.link:
            m = re.search(r"(\d+(?:\.\d+)?)\s*(m?)A\b", str(t.by[ref].get("value"))) if re.match(r"F\d", ref) else None
            if m:
                hold = float(m[1]) * (0.001 if m[2] else 1)
                need = max((x[2] for x in self.flow.get(b, {}).get("in", []) + self.flow.get(a, {}).get("in", []) if x[0] == ref), default=0)
                if need > hold:
                    self.add("check", f"{ref} holds {hold:g} A, but the parts behind it may take {need:.2f} A")

    def net_volts(self, net):
        for c in self.t.convert.values():
            if c["out"] == net:
                return c.get("volts") or T.volts(net, self.rails)
        return self.source_volts(net)[0] if net in self.t.sources else T.volts(net) or T.volts(net, self.rails)

    def source_for(self, net):
        """The highest voltage a source can put on this net."""
        best, seen, todo = T.volts(net, self.rails) or 0, {net}, [net]
        while todo:
            n = todo.pop()
            if n in self.t.sources:
                best = max(best, self.source_volts(n)[0] or 0)
            for _, a, b in self.t.link:
                for x, y in ((a, b), (b, a)):
                    if x == n and y not in seen:
                        seen.add(y)
                        todo.append(y)
        return best or None

    # -------------------------------------------------------- ngspice
    def deck(self, src, volt, usb):
        """The circuit from one connector on. Returns (text, {net: node})."""
        t, lines, node, todo, done = self.t, [], {}, [src], set()
        def n(net):
            return node.setdefault(net, f"n{len(node) + 1}")
        lab, rab = (0.5e-6, 0.12) if usb else (0.3e-6, 0.05)
        out = [f"* {src}", f"Vs s0 0 PWL(0 0 10u 0 10.2u {volt})", f"Rs s0 s1 {rab}", f"Ls s1 {n(src)} {lab}", ".model SK D(IS=1e-6 RS=0.05 N=1.05)"]
        k = 0
        while todo:
            net = todo.pop()
            if net in done:
                continue
            done.add(net)
            here = n(net)
            out.append(f"Rl{here} {here} 0 100k")
            for ref, c, limit in self.caps(net):
                v = self.net_volts(net) or volt
                left = 1 - 0.6 * min(1.0, v / limit) if limit and c >= 1e-6 else 0.7 if c >= 1e-6 else 1.0          # ceramic parts lose capacitance under voltage
                esr = 0.3 if re.search(r"CP|Polarized|tant|elec", str(t.by[ref].get("symbol")) + str(t.by[ref].get("value")), re.I) else 0.005
                out += [f"C{ref} {here} x{ref} {c * left:.4g}", f"R{ref} x{ref} 0 {esr}"]
            for ref, val, o in self.two("D", net):
                m = re.match(r"(?:P[46]?)?SM[ABCF]J?(\d+(?:\.\d+)?)", val, re.I)
                if m and GND.match(o):
                    x = float(m[1])
                    out += [f".model TV{ref} D(IS=1e-9 BV={1.11 * x:.2f} IBV=1m RS={0.03 * x:.3f})", f"D{ref} 0 {here} TV{ref}"]
            v = self.net_volts(net) or volt
            for ref, _, a in (self.flow.get(net) or {}).get("out", []):
                if ref in t.convert or any(ref == r for r, _, _ in t.link):
                    continue
                k += 1
                out.append(f"Bload{k} {here} 0 I={a:.4g}*(0.1+0.9*u(time-{STEP}))*0.5*(1+tanh((v({here})-{0.7 * v:.3g})*20))")
            for ref, a, b in t.link:
                other = b if a == net else a if b == net else None
                if other is None or other in done or other in t.sources or other in {c["out"] for c in t.convert.values()}:
                    continue
                if ref.startswith("D"):
                    if str(t.by[ref]["pins"].get("2")) != net:       # pin 2 = anode
                        continue
                    out.append(f"D{ref} {here} {n(other)} SK")
                else:
                    r = T._ohm(t.by[ref].get("value")) if ref[0] == "R" else 0.1 if ref.startswith("FB") else 0.05
                    out.append(f"Rk{ref} {here} {n(other)} {max(r or 0, 1e-3)}")
                todo.append(other)
            for ref, c in t.convert.items():
                if c["in"] != net or c["out"] in done or not c.get("volts"):
                    continue
                top, _, freq, soft = self.reg(ref)
                o, goal = n(c["out"]), c["volts"]
                cap = max(sum(x[1] for x in self.caps(c["out"])) * 0.6, 1e-6)
                fc = min(freq / 10, 60e3) if freq else 60e3
                gp, lim = 2 * math.pi * fc * cap, 1.5 * c["rated"]
                on = max(goal * 1.08, 3.6) if c["buck"] else 1.5
                lost = 1.7 if re.search("78", str(t.by[ref].get("value"))) else 1.1 if "1117" in str(t.by[ref].get("value")) else 0.25       # V a linear regulator needs above its output
                r = ref.lower()
                out += [f"Bss{r} 0 ss{r} I=1u*0.5*(1+tanh((v({here})-{on:.3g})*20))*0.5*(1-tanh((v(ss{r})-1)*50))", f"Css{r} ss{r} 0 {1e-6 * soft:.4g} IC=0", f"Rss{r} ss{r} 0 1G",
                        f"Be{r} e{r} 0 V=" + (f"{goal:.4g}*min(v(ss{r}),1)" if c["buck"] else f"min({goal:.4g}*min(v(ss{r}),1),max(v({here})-{lost},0))") + f"-v({o})",
                        f"Bi{r} 0 i{r} I=1u*v(e{r})*0.25*(1+tanh(({lim}-v(w{r}))*20/{lim}))*(1+tanh((v(w{r})+{0.05 * lim:.4g})*40/{lim}))", f"Ci{r} i{r} 0 {1e-6 / (gp * 2 * math.pi * fc / 6):.4g} IC=0", f"Ri{r} i{r} 0 1G",
                        f"Bw{r} w{r} 0 V={gp:.5g}*v(e{r})+v(i{r})",
                        f"Bl{r} l{r}a 0 V=min(max(v(w{r}),0),{lim})" + (f"*0.5*(1+tanh((v({here})-{goal:.4g})*30))" if c["buck"] else ""), f"Rl{r} l{r}a l{r} 1k", f"Cl{r} l{r} 0 {1 / (2 * math.pi * fc * 4 * 1000):.4g} IC=0",
                        f"Bo{r} 0 {o} I=v(l{r})",
                        f"Bin{r} {here} 0 I=" + (f"v(l{r})*max(v({o}),0)/(0.88*max(v({here}),{0.5 * goal:.3g}))" if c["buck"] else f"v(l{r})")]
                todo.append(c["out"])
        names = [node[x] for x in node if x in done]
        out += [".options reltol=2e-3 abstol=1e-7 vntol=1e-5 itl4=200 method=gear", f".tran 2u {END} 0 2u uic", ".control", "set wr_singlescale", "run",
                "wrdata out.txt " + " ".join(f"v({x})" for x in names), ".endc", ".end"]
        return "\n".join(out) + "\n", {x: node[x] for x in node if x in done}

    def spice(self, src, exe):
        volt, why = self.source_volts(src)
        if not volt:
            self.notes.append(f"{src} ({', '.join(self.t.sources[src])}): voltage not known, not simulated. A row in the brief's table of nets and highest voltages gives it.")
            return None
        usb = any(self.usb(j) for j in self.t.sources[src])
        deck, node = self.deck(src, volt, usb)
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "a.cir"), "w").write(deck)
            p = subprocess.run([exe, "-b", "a.cir"], cwd=d, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
            f = os.path.join(d, "out.txt")
            rows = [[float(x) for x in l.split()] for l in open(f)] if os.path.exists(f) else []
        rows = [r for r in rows if len(r) == len(node) + 1]
        if len(rows) < 100 or rows[-1][0] < 0.98 * END:
            raise RuntimeError("ngspice gave no result: " + " | ".join([l for l in (p.stdout + p.stderr).splitlines() if re.search("error|singular|step too small|abort", l, re.I)][:2])[:200])
        out = []
        for i, net in enumerate(node, 1):
            before = [r[i] for r in rows if STEP - 5e-4 < r[0] < STEP]
            after = [r[i] for r in rows if r[0] >= STEP]
            v0, end = sum(before) / len(before), after[-1]
            t95 = next((r[0] for r in rows if r[i] >= 0.95 * v0), None)
            out.append({"net": net, "peak": max(r[i] for r in rows), "volts": v0, "ready": t95, "dip": v0 - min(after), "end": end})
        return {"source": src, "volts": volt, "why": why, "usb": usb, "rows": out}

    def where(self, src):
        return f"{self.t.sources[src][0]} ({src})"

    def judge(self, src, volt, r, best):
        net, t = r["net"], self.t
        goal = next((c.get("volts") for c in t.convert.values() if c["out"] == net), None)
        for ref, _, limit in self.caps(net):
            if limit and r["peak"] > limit:
                self.add("check", f"plugging {volt:g} V into {self.where(src)}: {net} peaks at {r['peak']:.1f} V, {ref} is rated {limit:g} V")
        for ref, c in t.convert.items():
            top = self.reg(ref)[0]
            if c["in"] == net and top and r["peak"] > top:
                self.add("check", f"plugging {volt:g} V into {self.where(src)}: {net} peaks at {r['peak']:.1f} V, {ref} ({t.by[ref].get('value')}) stands {top:g} V")
        if goal:
            if r["volts"] < 0.95 * goal:
                self.add("fault" if best[net] < 0.9 * goal else "check", f"powered from {self.where(src)} at {volt:g} V, {net} only reaches {r['volts']:.2f} V of {goal:.2f} V")
            else:
                if r["peak"] > 1.08 * goal:
                    self.add("check", f"from {src}, {net} overshoots to {r['peak']:.2f} V at power-up (normally {goal:.2f} V)")
                if r["dip"] > 0.06 * goal:
                    self.add("check", f"from {src}, {net} dips {1000 * r['dip']:.0f} mV when all loads go to full current: more output capacitance would help")


def report(name, s, runs):
    out = [f"# Simulation of the supplies: {name}", "", "Estimates made before the board, from the netlist, typical load currents and simple models of the converters. "
           "Use them to find mistakes, not as measurements. Assumed: a cable of 0.3 uH (USB 0.5 uH) plugged in while live, ceramic capacitors that lose part of their "
           f"value under voltage, every load going from a tenth to its full current after {1000 * STEP:g} ms.", ""]
    for level, head in (("fault", "Faults"), ("check", "Worth a look")):
        mine = [x for l, x in s.found if l == level]
        if mine:
            out += [f"## {head}", ""] + [f"- {x}" for x in mine] + [""]
    if not s.found:
        out += ["Nothing found.", ""]
    if s.table:
        out += ["## Converters", "", "| Part | Type | From | To | Output | Load at most | Ripple |", "|---|---|---|---|---|---|---|"] + ["| " + " | ".join(r) + " |" for r in s.table] + [""]
    for r in runs:
        out += [f"## Power from {r['source']} at {r['volts']:g} V ({r['why']})", "", "| Net | Peak V | Steady V | Ready after ms | Dip at full load mV |", "|---|---|---|---|---|"]
        out += [f"| {x['net']} | {x['peak']:.2f} | {x['volts']:.2f} | {1000 * x['ready']:.2f} | {1000 * max(0, x['dip']):.0f} |" if x["ready"] is not None else f"| {x['net']} | {x['peak']:.2f} | {x['volts']:.2f} | - | - |" for x in r["rows"]] + [""]
    if s.t.notes or s.notes:
        out += ["## Assumed or left out", ""] + [f"- {n}" for n in s.t.notes + s.notes] + [""]
    return "\n".join(out)


def run(spec, request="", rails=None):
    """(text for simulation.md, one line for the answer). Never raises."""
    if os.environ.get("KICAD_AGENT_SIMULATE", "1") == "0":
        return "", ""
    try:
        s = Supply(spec, request, rails, T.currents_given(request))
        if not s.t.convert and not s.t.sources:
            return "", ""
        s.formulas()
        exe, runs = shutil.which(os.environ.get("NGSPICE", "ngspice")), []
        if exe:
            for src in sorted(s.t.sources):
                if not s.flow.get(src):
                    continue
                try:
                    log(f"power-up and load steps from {src}")
                    r = s.spice(src, exe)
                    if r:
                        runs.append(r)
                except Exception as e:
                    s.notes.append(f"{src}: the simulation did not run ({str(e)[:200]})")
                    log(s.notes[-1])
        else:
            s.notes.append("ngspice is not installed (sudo apt install ngspice): power-up and load steps were not simulated, only the formulas ran.")
            log(s.notes[-1])
        best = {}
        for q in runs:
            for r in q["rows"]:
                best[r["net"]] = max(best.get(r["net"], 0), r["volts"])
        for q in runs:
            for r in q["rows"]:
                s.judge(q["source"], q["volts"], r, best)
        for level, x in s.found[:8]:
            log(f"{level}: {x}")
        line = f"simulation of the supplies: {len(runs)} power-ups run, {sum(l == 'fault' for l, _ in s.found)} faults, {sum(l == 'check' for l, _ in s.found)} to look at (simulation.md)" \
            + (": " + "; ".join(x for _, x in s.found[:5]) if s.found else "")
        return report(spec.get("name"), s, runs), line
    except Exception as e:
        log(f"did not run: {str(e)[:200]}")
        return "", f"the simulation did not run: {str(e)[:120]}"
