"""Board-level schematic rules taken from the request (agent-rules v1).

Runs on the merged design before the final check and save, and on one-module designs inside
save_project. Fixes it can make with certainty are applied and noted; anything else is
returned as a problem, which sends the module back to be redesigned.

  parts table    exact Symbol / Footprint names given in the request (a markdown table) are
                 trusted: they count as found by search and are shown to every module.
  TVS            a unidirectional TVS (SMAJ5.0A...) between a rail and GND has its cathode on the rail.
  clamps         a dual series clamp (BAT54S...) on a connector signal clamps to the highest rail on
                 that connector (a 0.5-4.5 V transducer powered from 5 V clamps to 5 V, not 3V3).
  filters        an R + C-to-GND node that reaches nothing is a dead filter output: the MCU or module
                 pin on the resistor's input side is moved onto the filtered node.
  Pico           Raspberry Pi Pico family on two 1x20 sockets: every GND pin is on GND.
  holes          "4 x M3 mounting holes" adds MH1..MH4 (Mechanical:MountingHole), no silk text on the PCB.
  shield         "shield/drain terminal" adds a 2-pin terminal with both pins on GND.
  connectors     terminal/pluggable connectors use the family named in the parts table, same pin count.

Turn off with KICAD_AGENT_BOARD_RULES=0.
"""
import json
import os
import re

from .parts_mcp import call_parts_tool

IDEA = ""          # set by planner.design() for the current run
_SRC: dict = {}    # symbol -> source text
_EXIST: dict = {}  # (kind, lib:name) -> bool


def enabled():
    return os.environ.get("KICAD_AGENT_BOARD_RULES", "1") != "0"


def set_idea(idea):
    global IDEA
    IDEA = idea or ""
    _SRC.clear()


# ---------------------------------------------------------------- request parsing

_LIBID = r"[A-Za-z0-9_.+-]+:[A-Za-z0-9_.,+ ()-]+"


def parts_table(idea=None):
    """Rows of any markdown table with a Symbol and a Footprint column:
    [{"use": text, "symbol": "Lib:Name", "footprints": ["Lib:Name", ...]}]."""
    rows, cols = [], None
    for line in (IDEA if idea is None else idea).splitlines():
        s = line.strip()
        if not s.startswith("|"):
            cols = None
            continue
        cells = [c.strip().strip("`") for c in s.strip("|").split("|")]
        low = [c.lower() for c in cells]
        if "symbol" in low and "footprint" in low:
            cols = (low.index("symbol"), low.index("footprint"))
            continue
        if cols is None or set(s) <= set("|-: "):
            continue
        if max(cols) >= len(cells):
            continue
        sym = cells[cols[0]]
        fps = [f.strip() for f in re.split(r",\s*(?=[A-Za-z0-9_]+:)", cells[cols[1]]) if f.strip()]
        syms = [x.strip() for x in re.split(r",\s*(?=[A-Za-z0-9_]+:)", sym) if x.strip()]
        use = " / ".join(c for i, c in enumerate(cells) if i not in cols)
        for sy in syms:
            if re.fullmatch(_LIBID, sy):
                rows.append({"use": use, "symbol": sy, "footprints": [f for f in fps if re.fullmatch(_LIBID, f)]})
    return rows


def requirements(idea=None):
    t = IDEA if idea is None else idea
    req = {}
    m = re.search(r"(\d+)\s*(?:x|×|\*)\s*M(\d(?:\.\d)?)\b[^.\n]{0,30}?hole", t, re.I) or \
        re.search(r"(\d+)\s+M(\d(?:\.\d)?)\s+(?:mounting\s+)?holes", t, re.I)
    if m:
        req["holes"] = {"count": int(m.group(1)), "size": m.group(2)}
    if re.search(r"shield\s*/\s*drain|drain\s+terminal|shield\s+terminal|shield\s+wire\s+terminal", t, re.I):
        req["shield"] = True
    m = re.search(r"Raspberry\s+Pi\s+Pico\s*(2\s*W|2|W)?\b|\bPico\s*(2\s*W|2|W)\b", t, re.I)
    if m:
        req["pico"] = re.sub(r"\s+", " ", (m.group(1) or m.group(2) or "").upper()).strip()
    # silkscreen pin labels are optional: only when asked for ("add silkscreen pin labels"), never when refused
    if re.search(r"\b(no|without|skip|don'?t)\b[^.\n]{0,25}silk\s*(screen)?\s*(pin\s+)?label", t, re.I):
        req["silk_labels"] = False
    elif re.search(r"silk\s*(screen)?\s*(pin\s+|net\s+)?labels?|pin\s+labels?\s+on\s+the\s+silk", t, re.I):
        req["silk_labels"] = True
    m = re.search(r"\b(?:rev(?:ision)?\.?\s*([A-Z0-9]{1,3})|v(\d+(?:\.\d+)?))\b", t)
    if m:
        req["version"] = ("rev " + m.group(1)) if m.group(1) else "v" + m.group(2)
    return req


def trusted_names(idea=None):
    """Lower-case symbol and footprint names from the request's parts table that exist in the libraries."""
    out = set()
    for r in parts_table(idea):
        if _exists("symbol", r["symbol"]):
            out.add(r["symbol"].partition(":")[2].lower())
        for f in r["footprints"]:
            if _exists("footprint", f):
                out.add(f.partition(":")[2].lower())
    return {n for n in out if len(n) >= 5}     # short names (R, C, LED) would match any search term


def prompt_text(idea=None):
    rows = parts_table(idea)
    if not rows:
        return ""
    lines = ["Parts named exactly in the request (use these symbol and footprint names as given; they are in the "
             "libraries, no search needed):"]
    for r in rows:
        lines.append(f"- {r['use']}: symbol {r['symbol']}, footprint {' or '.join(r['footprints']) or '(any)'}")
    return "\n".join(lines)


def _exists(kind, libid):
    key = (kind, libid)
    if key not in _EXIST:
        lib, _, name = libid.partition(":")
        ok = False
        try:
            r = json.loads(call_parts_tool("get_part_source", {"kind": kind, "lib": lib, "name": name}))
            ok = isinstance(r, dict) and not r.get("error") and bool(r.get("source") or r.get("text") or r.get("name"))
        except Exception:
            ok = False
        if not ok:
            try:
                r = json.loads(call_parts_tool("search_parts", {"query": name, "kind": kind, "limit": 10}))
                ok = any(str(h.get("name", "")).lower() == name.lower() and
                         str(h.get("lib", lib)).lower() == lib.lower() for h in (r.get("parts") or []))
            except Exception:
                ok = False
        _EXIST[key] = ok
    return _EXIST[key]


# ---------------------------------------------------------------- symbol info

def _source(symbol):
    if symbol not in _SRC:
        lib, _, name = symbol.partition(":")
        src = ""
        try:
            d = json.loads(call_parts_tool("get_part_source", {"kind": "symbol", "lib": lib, "name": name, "full": True}))
            src = d.get("source", "") if isinstance(d, dict) else ""
        except Exception:
            pass
        m = re.search(r'\(extends\s+"([^"]+)"\)', src)
        if m and "(pin " not in src:
            src += "\n" + _source(f"{lib}:{m.group(1)}")
        _SRC[symbol] = src
    return _SRC[symbol]


_PIN_RE = re.compile(r'\(pin\s+\w+\s+\w+.*?\(name\s+"([^"]*)".*?\(number\s+"([^"]*)"', re.S)


def pin_names(symbol):
    return {num: nm for nm, num in _PIN_RE.findall(_source(symbol))}


_TVS_NAME = re.compile(r"^(SMAJ|SMBJ|SMCJ|SMDJ|P4SMA|P6SMB|P4KE|P6KE|1\.5KE|1\.5SMC|SM6T|SM4T|SMF|SMLJ|TPSMA|TPSMB)[\d.]+A$", re.I)


def is_uni_tvs(part):
    name = (part.get("symbol") or "").partition(":")[2]
    for n in (name, str(part.get("value", "")).split()[0] if part.get("value") else ""):
        if _TVS_NAME.match(n or ""):
            return True
    src = _source(part.get("symbol") or "")
    return bool(re.search(r'"Description"\s+"[^"]*unidirectional[^"]*(TVS|Transient|Transil)', src, re.I))


_DUAL_SERIES = re.compile(r"^(BAT54S|BAV99|BAT54SW|BAV99W|BAS40-04|BAT54-04|D_Dual_Series\w*)", re.I)


def is_dual_series(part):
    name = (part.get("symbol") or "").partition(":")[2]
    return bool(_DUAL_SERIES.match(name) or _DUAL_SERIES.match(str(part.get("value", ""))))


# ---------------------------------------------------------------- helpers

_GND = re.compile(r"^(GND\w*|\w*GND|VSS\w*|0V)$", re.I)


def _volts(net):
    n = (net or "").strip().lstrip("+").lower()
    if n in ("vbus", "usb_vbus", "vbus_in"):
        return 5.0
    m = re.search(r"(\d+)v(\d+)", n) or re.search(r"(\d+)\.(\d+)v", n)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"(?<![\d.])(\d+)v(?!\d)", n)
    return float(m.group(1)) if m else None


_NOT_RAIL = re.compile(r"ADC|MON|DIV|SENSE|SNS|SIG|FB|_K$|LED|_RAW$|_IN_A|DATA", re.I)


def _is_rail(net):
    return _volts(net) is not None and not _GND.match(net or "") and not _NOT_RAIL.search(net or "")


def _members(spec):
    out = {}
    for part in spec.get("parts", []):
        for pin, net in (part.get("pins") or {}).items():
            out.setdefault(net, []).append((part, str(pin)))
    return out


def _is_connector(part):
    return (part.get("symbol") or "").split(":")[0].startswith("Connector") and \
        re.match(r"^(J|P|M|X|CN|CON)\d", str(part.get("ref", "")), re.I) is not None


def _is_terminal_fp(fp):
    lib = (fp or "").partition(":")[0]
    return lib.startswith("Connector_Phoenix") or lib.startswith("TerminalBlock") or "Terminal" in lib


def _pincount(fp):
    m = re.search(r"_1x(\d+)_|_(\d+)-[GH]-|_(\d+)-H-", fp or "")
    return int(next(g for g in m.groups() if g)) if m else None


def _next_ref(spec, prefix):
    used = {str(p.get("ref")) for p in spec.get("parts", [])}
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def _pico_sockets(spec):
    """(pins 1-20 part, pins 21-40 part) or None."""
    cands = [p for p in spec.get("parts", []) if (p.get("symbol") or "").endswith(":Conn_01x20")
             and re.search(r"pico", f"{p.get('value', '')} {p.get('module', '')}", re.I)]
    if len(cands) != 2:
        return None

    def second(p):
        return bool(re.search(r"right|21|40", str(p.get("value", "")), re.I))
    a, b = sorted(cands, key=lambda p: (second(p), int(re.sub(r"\D", "", str(p["ref"])) or 0)))
    return a, b


PICO_GND = (3, 8, 13, 18, 23, 28, 33, 38)      # 33 is AGND, tied to GND on the carrier


def _pico_pin(sockets, n):
    """Pico physical pin -> (part, socket pin)."""
    return (sockets[0], str(n)) if n <= 20 else (sockets[1], str(n - 20))


def _mcu_like_pins(spec):
    """(part, pin) that are MCU / module inputs: Pico socket pins, or parts with an MCU pinmux rule."""
    out = set()
    socks = _pico_sockets(spec)
    if socks:
        for p in socks:
            for pin in (p.get("pins") or {}):
                out.add((p["ref"], str(pin)))
    try:
        from . import part_rules as PR
        for p in spec.get("parts", []):
            if any(r.get("pinmux") for r in PR._rules_for(p.get("symbol") or "")):
                for pin in (p.get("pins") or {}):
                    out.add((p["ref"], str(pin)))
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- fixes

def _fix_tvs(spec, notes):
    for part in spec.get("parts", []):
        if not str(part.get("ref", "")).upper().startswith("D") or not is_uni_tvs(part):
            continue
        pins = part.get("pins") or {}
        names = pin_names(part.get("symbol") or "")
        k = next((n for n, nm in names.items() if nm.upper() == "K"), None)
        a = next((n for n, nm in names.items() if nm.upper() == "A"), None)
        if not (k and a):
            k, a = "1", "2"        # KiCad TVS symbols (A1/A2): pin 1 is the cathode bar, as on D_SMA pad 1
        nk, na = pins.get(k), pins.get(a)
        if nk and na and _GND.match(nk) and not _GND.match(na):   # plan-fix v1.3: was only for nets named like 5V0
            pins[k], pins[a] = na, nk
            notes.append(f"{part['ref']} ({part.get('value')}): unidirectional TVS was reversed (cathode on {nk}); "
                         f"turned round: pin {k} (K) on {na}, pin {a} (A) on {nk}")


def _dual_pins(part):
    names = {n: nm.upper() for n, nm in pin_names(part.get("symbol") or "").items()}
    k = next((n for n, nm in names.items() if nm == "K"), None)
    a = next((n for n, nm in names.items() if nm == "A"), None)
    c = next((n for n, nm in names.items() if nm in ("COM", "K/A", "A/K", "AK", "KA", "C")), None)
    if not (k and a and c):
        k, a, c = "2", "1", "3"    # BAT54S / BAV99 SOT-23
    return k, a, c


def _fix_clamps(spec, notes, problems):
    members = _members(spec)
    for part in spec.get("parts", []):
        if not is_dual_series(part):
            continue
        pins = part.get("pins") or {}
        k, a, c = _dual_pins(part)
        sig, rail = pins.get(c), pins.get(k)
        if not sig or not rail:
            continue
        best = None
        for other, _pin in members.get(sig, []):
            if other is part or not _is_connector(other):
                continue
            for n in (other.get("pins") or {}).values():
                if _is_rail(n) and (best is None or _volts(n) > _volts(best)):
                    best = n
        if best and (_volts(rail) or 0) < _volts(best):
            pins[k] = best
            notes.append(f"{part['ref']} ({part.get('value')}): clamp on {sig} went to {rail} ({_volts(rail) or 0:g} V) "
                         f"but the connector on that line is powered from {best}; moved the clamp to {best} so it "
                         f"does not clip the signal")
        if pins.get(a) and not _GND.match(pins[a]):
            problems.append(f"{part['ref']} ({part.get('value')}): the clamp's anode pin {a} is on {pins[a]} - "
                            f"it must go to GND")


def _fix_filters(spec, notes, problems):
    members = _members(spec)
    mcu = _mcu_like_pins(spec)
    for net, mem in members.items():
        if _GND.match(net) or _is_rail(net) or len(mem) != 2:
            continue
        refs = {str(p.get("ref", ""))[:1].upper(): (p, pin) for p, pin in mem}
        if set(refs) != {"R", "C"}:
            continue
        rp, rpin = refs["R"]
        cp, cpin = refs["C"]
        if not any(_GND.match(n or "") for pn, n in (cp.get("pins") or {}).items() if pn != cpin):
            continue
        r_in = next((n for pn, n in (rp.get("pins") or {}).items() if pn != rpin), None)
        if not r_in:
            continue
        try:   # plan-fix v1: R + C to GND with a small R is a snubber / gate network, not a filter
            from .part_rules import _ohms
            if (_ohms(str(rp.get("value", "")).split()[0]) or 1e9) <= 150:
                continue
        except Exception:
            pass
        targets = [(p, pin) for p, pin in members.get(r_in, []) if (p.get("ref"), pin) in mcu]
        if len(targets) == 1:
            p, pin = targets[0]
            p["pins"][pin] = net
            notes.append(f"{p['ref']} pin {pin}: was on {r_in} (before the {rp['ref']}/{cp['ref']} filter) and the "
                         f"filtered net {net} went nowhere; moved the pin onto {net}")
        else:
            problems.append(f"net {net} is the output of the {rp['ref']}/{cp['ref']} RC filter but reaches no input "
                            f"pin: connect the MCU pin to {net}, not to {r_in}")


_PASSIVE = re.compile(r"^Device:(R|C|L|FerriteBead|C_Polarized)(_|$)")


def _check_wiring(spec, notes, problems):   # plan-fix v1.3
    members = _members(spec)
    for part in spec.get("parts", []):
        pins = part.get("pins") or {}
        if len(pins) == 2 and len(set(pins.values())) == 1 and _PASSIVE.match(part.get("symbol") or ""):
            problems.append(f"{part['ref']} ({part.get('value')}): both ends are on {next(iter(pins.values()))}, so it does "
                            f"nothing. Give the net on one side its own name and move that side's part pin to it")
        if any(_GND.match(n or "") for n in pins.values()):
            for num, name in pin_names(part.get("symbol") or "").items():
                if re.fullmatch(r"~\{(SHDN|SHUTDOWN|SD)\}", name, re.I) and _GND.match(pins.get(num) or ""):
                    problems.append(f"{part['ref']} pin {num} ({name}) is on GND, which holds {part.get('value')} off: "
                                    f"leave it open or tie it high as its datasheet says")
    for net, mem in members.items():               # R-R, C-C or L-C node: one leg to GND, one to a signal, nothing else
        if len(mem) != 2 or _GND.match(net) or not all(_PASSIVE.match(p.get("symbol") or "") for p, _ in mem):
            continue
        if any(re.search(r"DNP|not fitted", str(p.get("value", "")), re.I) for p, _ in mem):
            continue
        kinds = sorted(p["symbol"].partition(":")[2][0] for p, _ in mem)
        far = [next((n for k, n in p["pins"].items() if str(k) != pin), None) for p, pin in mem]
        if kinds in (["R", "R"], ["C", "C"]) and sum(bool(_GND.match(f or "")) for f in far) == 1:
            problems.append(f"net {net} joins only {mem[0][0]['ref']} and {mem[1][0]['ref']} and goes nowhere else: connect "
                            f"it to the pin or part it is meant to feed")


def _fix_pico(spec, notes, problems):
    socks = _pico_sockets(spec)
    if not socks:
        return
    gnd = next((n for p in spec["parts"] for n in (p.get("pins") or {}).values() if n.upper() == "GND"), "GND")
    for n in PICO_GND:
        part, pin = _pico_pin(socks, n)
        cur = (part.get("pins") or {}).get(pin)
        if cur is None:
            part.setdefault("pins", {})[pin] = gnd
            notes.append(f"{part['ref']} pin {pin} (Pico pin {n}, {'AGND' if n == 33 else 'GND'}) was unconnected; "
                         f"connected to {gnd}")
        elif not _GND.match(cur):
            problems.append(f"{part['ref']} pin {pin} is Pico pin {n} ({'AGND' if n == 33 else 'GND'}) but is on net "
                            f"{cur}: put {cur} on a GPIO pin and this pin on GND")
    for n, what in ((39, "VSYS"), (36, "3V3(OUT)"), (40, "VBUS")):
        part, pin = _pico_pin(socks, n)
        cur = (part.get("pins") or {}).get(pin)
        if cur and _GND.match(cur):
            problems.append(f"{part['ref']} pin {pin} is Pico pin {n} ({what}) but is on {cur}")


def _row_for(kind_re):
    for r in parts_table():
        if re.search(kind_re, r["use"], re.I) or re.search(kind_re, r["symbol"], re.I):
            return r
    return None


def _terminal_fp(count):
    for r in parts_table():
        for f in r["footprints"]:
            if _is_terminal_fp(f) and _pincount(f) == count:
                return f
    return None


def _fix_connectors(spec, notes):
    wanted = {f for r in parts_table() for f in r["footprints"] if _is_terminal_fp(f)}
    if not wanted:
        return
    for part in spec.get("parts", []):
        fp = part.get("footprint") or ""
        if not _is_terminal_fp(fp) or fp in wanted:
            continue
        n = _pincount(fp) or len(pin_names(part.get("symbol") or "")) or None
        new = _terminal_fp(n) if n else None
        if new:
            part["footprint"] = new
            notes.append(f"{part['ref']}: footprint {fp} replaced by {new} (the connector family named in the request)")


def _add_holes(spec, notes, req, checked):
    h = req.get("holes")
    if not h:
        return
    have = [p for p in spec.get("parts", []) if (p.get("symbol") or "").startswith("Mechanical:MountingHole")
            or re.match(r"^M?H\d", str(p.get("ref", "")).upper()) and "MountingHole" in (p.get("footprint") or "")]
    row = _row_for(r"MountingHole|mounting hole")
    fp = next((f for f in (row or {}).get("footprints", []) if "MountingHole" in f), None) or \
        f"MountingHole:MountingHole_{'3.2' if h['size'] == '3' else h['size']}mm_M{h['size']}"
    sym = (row or {}).get("symbol") or "Mechanical:MountingHole"
    added = []
    for _ in range(h["count"] - len(have)):
        ref = _next_ref(spec, "MH")
        spec["parts"].append({"ref": ref, "value": f"M{h['size']}", "symbol": sym, "footprint": fp,
                              "module": "MECHANICAL", "pins": {}})
        added.append(ref)
    if added:
        checked.update({sym.partition(":")[2].lower(), fp.partition(":")[2].lower()})
        notes.append(f"added {', '.join(added)}: M{h['size']} mounting holes ({h['count']} asked for)")


def _add_shield(spec, notes, req, checked):
    if not req.get("shield"):
        return
    for p in spec.get("parts", []):
        if re.search(r"shield|drain", f"{p.get('value', '')}", re.I):
            return
    fp = _terminal_fp(2) or "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
    gnd = next((n for p in spec["parts"] for n in (p.get("pins") or {}).values() if n.upper() == "GND"), "GND")
    ref = _next_ref(spec, "J")
    mod = next((p.get("module") for p in spec["parts"] if re.search(r"pressure|transducer|sensor", str(p.get("value", "")), re.I)), "") \
        or "MECHANICAL"
    spec["parts"].append({"ref": ref, "value": "Shield / drain", "symbol": "Connector_Generic:Conn_01x02",
                          "footprint": fp, "module": mod, "pins": {"1": gnd, "2": gnd}})
    checked.update({"conn_01x02", fp.partition(":")[2].lower()})
    notes.append(f"added {ref}: 2-pin shield/drain terminal ({fp.partition(':')[2]}), both pins on {gnd}")


def apply(spec, checked=None):
    """Fix what can be fixed in place. Returns (notes, problems). Safe to run more than once."""
    if not enabled():
        return [], []
    checked = set() if checked is None else checked
    notes, problems = [], []
    req = requirements()
    for step in (lambda: _fix_tvs(spec, notes),
                 lambda: _fix_clamps(spec, notes, problems),
                 lambda: _fix_filters(spec, notes, problems),
                 lambda: _check_wiring(spec, notes, problems),
                 lambda: _fix_pico(spec, notes, problems),
                 lambda: _fix_connectors(spec, notes),
                 lambda: _add_holes(spec, notes, req, checked),
                 lambda: _add_shield(spec, notes, req, checked)):
        try:
            step()
        except Exception as e:  # a rule must never stop a save
            notes.append(f"board rule skipped ({type(e).__name__}: {e})")
    return notes, problems


# ---------------------------------------------------------------- PCB layout hints (read by pcb_build.py)

_FIELD_LIBS = ("Connector_Phoenix", "TerminalBlock", "Connector_USB", "Connector_Wago", "Connector_Molex_Micro-Fit",
               "Connector_Coaxial", "Connector_RJ")


def layout(spec, req=None):
    """spec["board"]["layout"] for pcb_build.py: holes, Pico sockets, edge connectors, GND pour, wide nets."""
    req = requirements() if req is None else req
    parts = spec.get("parts", [])
    out = {"hole_inset": 3.5, "edge": "bottom"}
    out["holes"] = [p["ref"] for p in parts if (p.get("symbol") or "").startswith("Mechanical:MountingHole")][:4]
    socks = _pico_sockets(spec)
    if socks:
        text = f"{IDEA} {spec.get('description', '')}"
        w = req.get("pico", "")
        antenna = "W" in w or bool(re.search(r"pico\s*2?\s*w\b", text, re.I))
        out["pico"] = {"row1": socks[0]["ref"], "row2": socks[1]["ref"], "antenna": antenna}
    edge = [p for p in parts if (p.get("footprint") or "").partition(":")[0].startswith(_FIELD_LIBS)]
    order = {m: i for i, m in enumerate(dict.fromkeys(p.get("module", "") for p in parts))}
    edge.sort(key=lambda p: (order.get(p.get("module", ""), 99), re.sub(r"\d", "", p["ref"]),
                             int(re.sub(r"\D", "", p["ref"]) or 0)))
    out["edge_parts"] = [p["ref"] for p in edge]
    nets = {n for p in parts for n in (p.get("pins") or {}).values()}
    if "GND" in nets:
        out["pour"] = {"net": "GND", "layer": "B.Cu"}
    out["power_nets"] = sorted(n for n in nets if _is_rail(n) or _GND.match(n) or
                               re.match(r"^(VBUS|VSYS|VIN|VBAT)\w*$", n, re.I))
    if socks:
        out["pico"]["usb_edge"] = "right"          # USB end flush with a board edge, antenna end inboard
    out["hole_keepout"] = 3.5                       # no copper within 3.5 mm of a screw hole (M3 head / washer)
    out["fiducials"] = 3
    out["silk_labels"] = bool(req.get("silk_labels"))
    out["version"] = req.get("version", "v1")
    return out


def route_enabled():
    return os.environ.get("KICAD_AGENT_ROUTE", "1") != "0"


def add_layout(spec):
    """Adds the layout hints to spec["board"] when the spec has a board."""
    if not enabled() or not isinstance(spec.get("board"), dict):
        return
    try:
        spec["board"]["layout"] = layout(spec)
        spec["board"]["route"] = route_enabled()
    except Exception:
        pass
