"""A look at the whole circuit before the board is made (plan-fix v1.11).

1. Code looks for faults that only show when all modules are together (a gate nobody holds, a bus without pull-ups, two outputs on one net ...).
2. The language model reads the complete netlist and names what it finds. Code throws away every finding that names a part, pin or net that is
   not there or not connected as claimed, and a second reading by the model has to confirm the rest.
The review never changes the design and never stops the board: it writes review.md into the project and the main points into the answer.
Off: KICAD_AGENT_REVIEW=0. A saved design: python3 review_design.py <name>."""
import json
import os
import re
import sys

from . import power_tree as T

GND = T.GND
MOST = 12                                                            # findings of the model that are looked at again
SIZE = 60000                                                         # characters of netlist the model gets
KINDS = {"unspecified": "?", "power_in": "supply in", "power_out": "supply out", "output": "out", "input": "in", "bidirectional": "i/o",
         "open_collector": "open drain", "open_emitter": "open", "tri_state": "out", "passive": "-", "no_connect": "nc", "free": "nc"}
_TYPES = {}


def log(m):
    print(f"[review] {m}", file=sys.stderr, flush=True)


def pin_types(symbol):
    """{pin number: (name, electrical type)} from the symbol; {} when the parts server does not know it."""
    if symbol not in _TYPES:
        out = {}
        try:
            from .parts_mcp import call_parts_tool
            lib, _, name = symbol.partition(":")
            d = json.loads(call_parts_tool("get_part_source", {"kind": "symbol", "lib": lib, "name": name, "full": True}))
            for c in re.split(r"\(pin\s+", d.get("source", "") if isinstance(d, dict) else "")[1:]:
                nm, num = re.search(r'\(name\s+"([^"]*)"', c), re.search(r'\(number\s+"([^"]*)"', c)
                if nm and num:
                    out.setdefault(num[1], (nm[1], re.match(r"\w+", c)[0] if re.match(r"\w+", c) else "?"))
        except Exception:
            pass
        _TYPES[symbol] = out
    return _TYPES[symbol]


class Circuit:
    def __init__(self, spec, types=pin_types, rails=None):
        self.spec, self.rails = spec, rails or {}
        self.parts = {p["ref"]: p for p in spec.get("parts") or [] if p.get("pins") and not re.match(r"DNP\b|DNF\b", str(p.get("value", "")), re.I)}
        self.types = {r: types(p.get("symbol") or "") for r, p in self.parts.items() if not re.match(r"(R|C|L|FB|TP|MH|FID|RN)\d", r)}
        self.nets = {}
        for r, p in self.parts.items():
            for num, n in p["pins"].items():
                if n:
                    self.nets.setdefault(n, []).append((r, str(num)))

    def name(self, ref, pin):
        return (self.types.get(ref) or {}).get(str(pin), ("", "?"))[0]

    def kind(self, ref, pin):
        return (self.types.get(ref) or {}).get(str(pin), ("", "?"))[1]

    def volt(self, net):
        return T.volts(net, self.rails)

    def across(self, letter, net):
        """[(ref, other net)] of the two-pin parts of this kind on the net."""
        out = []
        for r, _ in self.nets.get(net, []):
            if re.match(letter + r"\d", r) and len(self.parts[r]["pins"]) == 2:
                out += [(r, n) for n in self.parts[r]["pins"].values() if n != net]
        return out

    def chips(self, net):
        return [(r, p) for r, p in self.nets.get(net, []) if re.match(r"(U|IC|M|A)\d", r)]


def finding(level, what, why, pins=(), nets=(), by="code"):
    return {"level": level, "what": what, "why": why, "pins": list(pins), "nets": list(nets), "by": by}


def checks(c):
    """Faults that code can prove from the netlist, or that need a look because nothing in the netlist rules them out."""
    out = []
    rail = {n for n in c.nets if GND.match(n) or c.volt(n) or re.match(r"^(V(IN|BAT|SYS|BUS|EXT|CC|DD|MOT|BAY)|PVDD)\w*$", n)}
    for ref, p in c.parts.items():
        pins, t = p["pins"], c.types.get(ref) or {}
        if re.match(r"Q\d", ref) and t:
            gates = [k for k, (n, _) in t.items() if n.upper() in ("G", "GATE", "G1", "G2") and k in pins]
            for g in gates:
                net = pins[g]
                held = c.across("R", net) or net in rail
                drivers = [(r, k) for r, k in c.nets[net] if r != ref and re.match(r"(U|IC|M|A|Q)\d", r)]
                ports = [(r, k) for r, k in drivers if c.kind(r, k) in ("bidirectional", "tri_state", "input", "?", "unspecified", "passive")]
                if not held and drivers and len(ports) == len(drivers) and not re.search(r"GATE|_G\d?$|^[HD]GATE|OR_G", net):
                    out.append(finding("fault", f"The gate of {ref} is not held while the processor starts", f"Net {net} has no resistor to its source or to ground, so the transistor can switch on by itself until {drivers[0][0]} sets the pin.", [f"{ref}.{g}"], [net]))
        if re.match(r"(U|IC)\d", ref) and t:
            for k, (n, kind) in t.items():
                if k not in pins and re.match(r"^(N?EN|~?\{?(SHDN|RESET|RST|NRST|CE|OE|WP|HOLD|STBY)\}?\w?|ENABLE|ON|BOOT0|CS|CSB|~\{CS\})$", n, re.I) and kind != "no_connect":
                    out.append(finding("check", f"Pin {k} ({n}) of {ref} is left open", f"{p.get('value')} has a control input there. Many chips need it tied high or low.", [f"{ref}.{k}"]))
            for k, (n, kind) in t.items():
                net = pins.get(k)
                if kind == "power_in" and net and not GND.match(net) and not re.match(r"^(VSS|GND|EP|PAD)", n, re.I):
                    if not any(GND.match(o) for _, o in c.across("C", net)):
                        out.append(finding("fault", f"The supply {net} of {ref} has no capacitor to ground", f"Pin {k} ({n}) of {p.get('value')} is a supply input. Nothing on this net smooths it.", [f"{ref}.{k}"], [net]))
        if re.match(r"D\d", ref) and re.search(r"\bLED\b", f"{p.get('value')} {p.get('symbol')}", re.I) and len(pins) == 2:
            if not any(c.across("R", n) for n in pins.values() if n not in rail) and not any(re.match(r"(U|IC|Q)\d", r) and c.kind(r, k) != "bidirectional" for n in pins.values() if n not in rail for r, k in c.nets[n]):
                out.append(finding("fault", f"{ref} has no resistor in series", "Nothing limits the current through this LED.", [f"{ref}.{k}" for k in pins], [n for n in pins.values() if n not in rail]))
        if re.match(r"J\d", ref) and "USB_C" in (p.get("symbol") or "") + (p.get("footprint") or ""):
            for k, net in pins.items():
                if re.match(r"CC[12]$", c.name(ref, k)) or re.search(r"(^|_)CC[12]$", net):
                    if not c.across("R", net) and not c.chips(net):
                        out.append(finding("fault", f"{ref} has no resistor on {net}", "Without 5.1 kOhm to ground on both CC pins a USB-C supply gives no power.", [f"{ref}.{k}"], [net]))
    seen = set()
    for net, on in c.nets.items():
        if re.search(r"(^|_)(SDA|SCL)\d?$", net) and len({r for r, _ in on}) > 1 and not c.across("R", net):
            plug = any(r[0] == "J" for r, _ in on)
            out.append(finding("check" if plug else "fault", f"{net} has no pull-up resistor", "An I2C line is only ever pulled low by the chips; something has to pull it high." + (
                " That is right only when the module on the connector has the resistors." if plug else ""), [f"{r}.{k}" for r, k in on[:4]], [net]))
        strong = {r: k for r, k in on if c.kind(r, k) in ("output",) and re.match(r"(U|IC)\d", r)}
        sup = {r: k for r, k in on if c.kind(r, k) == "power_out" and re.match(r"(U|IC)\d", r)}
        for what, who in (("outputs", strong), ("supply outputs", sup)):
            if len(who) > 1:
                out.append(finding("check", f"{' and '.join(sorted(who)[:4])} have {what} on the same net {net}", "Two outputs on one net work against each other, unless one of them can switch off.", [f"{r}.{k}" for r, k in sorted(who.items())], [net]))
        if net in rail:
            continue
        for r, other in c.across("R", net):                          # a signal pulled up above the supply of the chip it goes to
            v = c.volt(other)
            if not v or GND.match(other) or len(c.across("R", net)) > 1:
                continue
            for u, k in c.chips(net):
                own = [c.volt(n) for q, n in c.parts[u]["pins"].items() if c.kind(u, q) == "power_in" and c.volt(n)]
                if own and v > max(own) + 0.4 and c.kind(u, k) in ("bidirectional", "input") and (u, net) not in seen:
                    seen.add((u, net))
                    out.append(finding("check", f"{net} is pulled up to {other}, but {u} runs from {max(own):g} V", f"{r} pulls pin {k} ({c.name(u, k)}) to {v:g} V. That is only right when this pin stands {v:g} V.", [f"{u}.{k}", f"{r}.1"], [net, other]))
    groups = {}                                                      # the same finding on many parts is one finding
    for f in out:
        groups.setdefault((f["what"], tuple(f["nets"])), f)
    return list(groups.values())


# ------------------------------------------------------------ the model reads the netlist
def netlist(c, most=SIZE):
    lines, small = [], []
    for ref, p in c.parts.items():
        if re.match(r"(TP|MH|FID)\d", ref):
            continue
        if ref in c.types and (len(p["pins"]) > 2 or not re.match(r"[DYFJ]\d|JP\d|SW\d", ref)):
            ps = "; ".join(f"{k} {c.name(ref, k)}={n}" for k, n in p["pins"].items())
            lines.append(f"{ref} {p.get('value')} [{p.get('module') or '-'}]: {ps}")
        else:
            small.append((ref, str(p.get("value")), sorted(set(p["pins"].values()), key=lambda n: bool(GND.match(n)))))
    caps, rest = {}, []
    for ref, v, ns in small:
        if ref[0] == "C" and len(ns) == 2 and GND.match(ns[1]):
            caps.setdefault(ns[0], []).append(f"{ref} {v}")
        else:
            rest.append(f"{ref} {v}: {' - '.join(ns)}")
    text = "CHIPS, TRANSISTORS AND CONNECTORS (pin number, pin name = net)\n" + "\n".join(lines) + "\n\nOTHER PARTS (value: net - net)\n" + "\n".join(rest) \
        + "\n\nCAPACITORS TO GROUND, BY NET\n" + "\n".join(f"{n}: {', '.join(v)}" for n, v in caps.items())
    return text if len(text) <= most else text[:most] + "\n(cut here)"


SCHEMA = {"type": "object", "properties": {"findings": {"type": "array", "maxItems": MOST, "items": {"type": "object", "properties": {
    "level": {"type": "string", "enum": ["fault", "check"]}, "what": {"type": "string", "maxLength": 160}, "why": {"type": "string", "maxLength": 400}, "breaks": {"type": "string", "maxLength": 200},
    "pins": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 24}}, "nets": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 48}}},
    "required": ["level", "what", "why", "breaks", "pins", "nets"]}}}, "required": ["findings"]}
VERDICTS = {"type": "object", "properties": {"verdicts": {"type": "array", "maxItems": MOST, "items": {"type": "object", "properties": {
    "number": {"type": "integer"}, "reason": {"type": "string", "maxLength": 300}, "holds": {"type": "boolean"}, "normal": {"type": "boolean"}}, "required": ["number", "reason", "holds", "normal"]}}}, "required": ["verdicts"]}
SYSTEM = """You are a senior hardware engineer who reviews a finished circuit before the board is ordered. You get the complete netlist.
Name only faults that would make the board fail, misbehave or break a part, and that you can prove from the netlist. Look above all at what
crosses from one module to another: supply order and voltage levels, transmit and receive crossed or not, chip selects shared by accident,
enable and reset lines nobody drives, wrong polarity of transistors and diodes, feedback dividers that give another voltage than the net name
says, protection parts on the wrong side of a fuse, signals that go to a pin that can't do that job.
Do not report: layout, part choice by taste, missing test points, missing documentation, better values, things you are not sure of, or things the
brief asks for. A net name is no proof. Unused pins are left out of the netlist on purpose.
Do not describe how the circuit works. These are normal and no finding: a pull-down or pull-up that keeps a part off until the processor starts,
a converter that switches on by itself as soon as it has power, a processor supply that is always on.
what: the fault in one short sentence, under 140 characters. why: the proof. breaks: what goes wrong on the real board because of it. In English.
Quote part values exactly as they are in the netlist. pins: every pin your finding is about, written REF.PIN with the pin NUMBER, for example U3.12. nets: the net names, copied exactly.
level: fault = proven; check = a person should look. Return {"findings": []} when you find nothing. Plain short sentences."""
SECOND = """You check the findings of another reviewer. For each finding you get the facts: every net it is about with all pins on it. Try to prove the
finding wrong. holds is true only when the facts show the fault AND the board would fail, misbehave or be damaged because of it. A finding that
only describes how the circuit works, or that names no harm, does not hold. normal is true when this is a usual way to build such a circuit, for
example a pull-down that keeps a supply off until the processor starts, or a converter that switches on by itself. Give the reason first, in one
sentence. Answer for every number."""


def ask(messages, schema, name, most=6000):
    import httpx
    from . import agent as A
    headers = {"Authorization": f"Bearer {A.LLAMA_KEY}"} if getattr(A, "LLAMA_KEY", "") else {}
    body = {"messages": messages, "temperature": 0.2, "max_tokens": most, "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
            "chat_template_kwargs": {"enable_thinking": False}}
    with httpx.Client(timeout=900) as h:
        r = h.post(f"{A.LLAMA_URL}/v1/chat/completions", json=body, headers=headers)
        if r.status_code == 400:                                     # a server without JSON schemas
            body["response_format"] = {"type": "json_object"}
            r = h.post(f"{A.LLAMA_URL}/v1/chat/completions", json=body, headers=headers)
        r.raise_for_status()
    ch = r.json()["choices"][0]
    if ch.get("finish_reason") == "length":
        raise ValueError("the answer was cut off")
    text = ch["message"].get("content") or ""
    m = re.search(r"\{.*\}", text, re.S)
    got = json.loads(m[0] if m else text)
    if not isinstance(got, dict):
        raise ValueError("the answer is not a JSON object")
    return got


def grounded(f, c):
    """Why this finding can't be used, or None. Every part, pin and net in it must be in the design, and each pin must be on one of the nets."""
    if not isinstance(f, dict) or not str(f.get("what") or "").strip() or not f.get("pins"):
        return "names no pin"
    nets = [str(n) for n in f.get("nets") or []]
    for n in nets:
        if n not in c.nets:
            return f"net {n} is not in the design"
    for x in f["pins"]:
        ref, _, pin = str(x).partition(".")
        if ref not in c.parts:
            return f"{ref} is not in the design"
        got = {str(k): v for k, v in c.parts[ref]["pins"].items()}
        if pin not in got:
            if pin in (c.types.get(ref) or {}):                      # a pin that is left open: fine, that can be the finding
                continue
            return f"{ref} has no pin {pin}"
        if nets and got[pin] not in nets:
            return f"{x} is on {got[pin]}, not on {', '.join(nets)}"
    said = set(re.findall(r"\b(?:U|Q|D|R|C|L|J|Y|FB|JP|F|SW)\d{1,4}\b", f"{f['what']} {f.get('why', '')}"))
    lost = said - set(c.parts)
    if lost:
        return f"{', '.join(sorted(lost))} is not in the design"
    text = f"{f['what']} {f.get('why', '')}"
    for a, b in re.findall(r"\b(\d+(?:\.\d+)?\s?[kM])\b[^.;()]{0,40}\(((?:R\d+[ ,/and]*)+)\)", text) + [(b, a) for a, b in re.findall(r"\b(R\d+)\s*\(\s*(\d+(?:\.\d+)?\s?[kM])\b", text)]:
        for ref in re.findall(r"R\d+", b):                            # a resistor with a value it does not have: the model did not read the netlist
            if T._ohm(a.replace(" ", "")) != T._ohm(str(c.parts[ref].get("value"))):
                return f"{ref} is {c.parts[ref].get('value')}, not {a}"
    if "breaks" in f and not str(f["breaks"]).strip():
        return "names no harm"
    return None


def facts(f, c):
    out = []
    nets = list(dict.fromkeys([str(n) for n in f.get("nets") or []] + [c.parts[x.partition('.')[0]]["pins"].get(x.partition('.')[2]) for x in f["pins"]]))
    for n in nets:
        if n and not GND.match(n):
            on = c.nets.get(n, [])
            out.append(f"  net {n}: " + ", ".join(f"{r}.{k} ({c.name(r, k) or c.parts[r].get('value')})" for r, k in on[:24]) + (" ..." if len(on) > 24 else ""))
            out += [f"    {r} {c.parts[r].get('value')} goes on to {o}" for r, o in (c.across("R", n) + c.across("C", n) + c.across("D", n) + c.across("L", n))[:10]]
    for ref in dict.fromkeys(x.partition(".")[0] for x in f["pins"]):
        p = c.parts[ref]
        out.append(f"  {ref} {p.get('value')}: " + "; ".join(f"{k} {c.name(ref, k)}={n}" for k, n in list(p["pins"].items())[:40]))
    return "\n".join(out)


def by_model(c, brief, have, ask=ask):
    known = "\n".join(f"- {f['what']}" for f in have)
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": (f"THE BRIEF (what the user asked for):\n{brief[:14000]}\n\n" if brief else "")
             + f"NETLIST OF {c.spec.get('name')}\n{netlist(c)}\n\n" + (f"Already found by code, do not repeat:\n{known}\n\n" if known else "") + "Return your findings as JSON."}]
    got = [f for f in ask(msgs, SCHEMA, "review").get("findings") or [] if isinstance(f, dict)][:MOST]
    for f in got:                                                    # stray Chinese words of the model
        f.update({k: re.sub(r"[\u3000-\u9fff\uff00-\uffef]+", "", str(f[k])).strip() for k in ("what", "why", "breaks") if k in f})
    good, dropped = [], []
    for f in got:
        why = grounded(f, c)
        (dropped if why else good).append((f, why))
    if good:
        text = "\n\n".join(f"FINDING {i}: {f['what']} {f.get('why', '')} Said to go wrong: {f.get('breaks') or 'nothing named'}\nFACTS\n{facts(f, c)}" for i, (f, _) in enumerate(good, 1))
        v = {x.get("number"): x for x in ask([{"role": "system", "content": SECOND}, {"role": "user", "content": text}], VERDICTS, "verdicts").get("verdicts") or [] if isinstance(x, dict)}
        for i, (f, _) in enumerate(list(good), 1):
            if v.get(i, {}).get("holds") is not True or v[i].get("normal") is True:
                dropped.append((f, "not confirmed: " + str(v.get(i, {}).get("reason") or "no answer")[:200]))
                good[i - 1] = None
    return [finding(f["level"] if f.get("level") in ("fault", "check") else "check", str(f["what"])[:200], (str(f.get("why", "")) + " " + str(f.get("breaks", ""))).strip()[:700], [str(x) for x in f["pins"]], [str(n) for n in f.get("nets") or []], "model")
            for f, _ in filter(None, good)], dropped


def report(name, found, dropped, note=""):
    out = [f"# Review of the circuit: {name}", "", "Made before the board. Nothing in the design was changed. Faults found by code can be read straight from the netlist. "
           "Findings of the language model name parts, pins and nets that code has checked, but the conclusion is the model's: look before you act.", ""]
    if note:
        out += [note, ""]
    for level, head in (("fault", "Faults"), ("check", "Worth a look")):
        mine = [f for f in found if f["level"] == level]
        if mine:
            out += [f"## {head}", ""] + [f"- **{f['what']}** {f['why']} ({', '.join(f['pins'][:8])}; found by {'the language model' if f['by'] == 'model' else 'code'})" for f in mine] + [""]
    if not found:
        out += ["Nothing found.", ""]
    if dropped:
        out += ["## Thrown out", "", "Said by the model, but not supported by the netlist or not confirmed the second time.", ""] + [f"- {f.get('what') if isinstance(f, dict) else f}: {w}" for f, w in dropped] + [""]
    return "\n".join(out)


def run(spec, brief="", rails=None, ask=ask, types=pin_types):
    """(text for review.md, one line for the answer). Never raises."""
    if os.environ.get("KICAD_AGENT_REVIEW", "1") == "0":
        return "", ""
    found, dropped, note = [], [], ""
    try:
        c = Circuit(spec, types, rails)
        log(f"reading the whole circuit: {len(c.parts)} parts, {len(c.nets)} nets")
        found = checks(c)
        log(f"{len(found)} found by code")
    except Exception as e:
        log(f"the checks by code did not run: {str(e)[:200]}")
        return "", f"the review of the circuit did not run: {str(e)[:120]}"
    try:
        more, dropped = by_model(c, brief, found, ask)
        found += more
        log(f"{len(more)} more found by the model, {len(dropped)} of its findings thrown out")
    except Exception as e:
        note = f"The language model did not review this circuit ({str(e)[:160]}). Only the checks by code ran."
        log(note)
    found.sort(key=lambda f: f["level"] != "fault")
    for f in found[:8]:
        log(f"{f['level']}: {f['what']}")
    line = f"review of the whole circuit: {sum(f['level'] == 'fault' for f in found)} faults, {sum(f['level'] == 'check' for f in found)} to look at (review.md)" \
        + (": " + "; ".join(f["what"] for f in found[:6]) if found else "")
    return report(spec.get("name"), found, dropped, note), line
