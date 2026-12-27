"""Per-part connection rules (kicad_agent/part_rules.json).

rule_notes(symbol_name)      -> text put in front of get_part_source output for the model
rule_problems(ref, part, spec) -> list of problems, added to save_gate (validate_spec + save_project)

Rule keys (pin names may be fnmatch patterns, e.g. "VCAP*"):
  join:          [[pinA, pinB], ...]            pins must be on the same net
  connected:     [pin, ...]                     pin must be on a real net (not missing / NC)
  on_net:        {pin: [net patterns]}          pin's net must match one of the patterns
  forbid_nets:   {pin: [net patterns]}          pin's net must not match any pattern
  max_voltage:   {pin: volts}                   voltage parsed from the net name (3V3, 5V0, VBUS...) must not exceed
  two_terminal:  [{a, b, ref_prefix, what}]     a part with that ref prefix must bridge net(a) and net(b)
  cap_on:        [{pin, min_uF, what}]          capacitors on the pin's net must total >= min_uF
  anyout:        {base, out_pin, in_pin, gnd_nets, pins} TPS7A47-style ANY-OUT check
  private:       [pin, ...]                     net may not be shared with another instance of the same part
  net_has_part:  [{pin, ref_prefix, what}]      the pin's net must include a part with one of these ref prefixes
  forbid_resistor_to: {pin: [net patterns]}     no resistor from the pin's net to these nets (e.g. NRST pull-down)
  crystal_caps:  [{pin, what}]                  if a crystal (Y/X) is on the pin's net, a capacitor to GND must be too
  when:          {pin: [net patterns]}          the rule only applies when the pin's net matches (e.g. BME280 in I2C mode)
  apart:         [[pinA, pinB], ...]            pins must NOT be on the same net (e.g. RON straight to VIN)
  net_only:      {pin: [ref prefixes]}          other parts on the pin's net may only have these ref prefixes
  fet:           {gate, source, drain, what}    the FET whose gate is on net(gate) must have S on net(source), D on net(drain)
  fb_divider:    {pin, vref}                    resistor divider on FB must give the output rail's voltage (from its name)
  bridge:        [{a, b, what}]                 no 2-pin part may sit directly across net(a) and net(b)
  any_connected: [pin, ...]                     at least one of these pins must be connected
  net_forbid_part: {pin: [ref prefixes]}        no part with these ref prefixes on the pin's net
  series_r:      [{pins, what}]                 one of these pins' nets must hold only this part and one resistor
                                                (an LED's current-limit resistor in series, not a pull-up beside it)
  polarity:      {a, k}                         LED: follow the series resistor - the K side must not lead to a supply,
                                                the A side must not lead to GND (catches a reversed LED with an
                                                innocent-looking net name)
  mcu_function:  {pin: [function patterns]}      the pin's net, where it reaches an MCU pin, must reach one with one of
                                                these alternate functions (RO -> *ART*_RX); independent of net names
  refclk:        {xtal, out, func}              PHY clocking: with a crystal (Y/X) on xtal, the out pin (REFCLKO) must
                                                feed the MCU's func pin and the crystal net must not reach the MCU
  min_r:         [{pins, ohms, what}]           pull/strap resistors from these pins' nets to a rail/GND must be >= ohms
  r_value:       [{pin, ohms, tol, what}]       a resistor from the pin's net to GND within tol of ohms (e.g. RBIAS)
  one_on:        [{pins, nets, what}]           at least one of these pins must be on a net matching nets (card-detect to GND)
  pull_if_mcu:   [{pin, to, what}]              if the pin's net goes to an MCU pin, a resistor from it to net 'to' is
                                                needed (the pin must not float while the MCU is in reset)
  forbid_why:    {pin: text}                    reason added to a forbid_nets message
  pinmux:        true                           MCU: a net named after a peripheral function (SPI1_SCK, I2C1_SDA, USART1_TX,
                                                FDCAN1_RX, QSPI_IO0, USB_DP, SWDIO...) must be on a pin that has that
                                                alternate function in the KiCad symbol
A symbol pattern may map to one rule or to a list of rules. A pattern with ':' matches 'Lib:Name'
(e.g. "Diode:*", "Device:D*"); without one it matches the symbol name only. Pin patterns ignore case.
"""
import json
import os
import re
from fnmatch import fnmatch

from .parts_mcp import call_parts_tool

_RULES_FILE = os.path.join(os.path.dirname(__file__), "part_rules.json")
_PINMAP: dict = {}
_NC = {"", "nc", "no_connect", "noconnect", "none", "unconnected"}
_KNOWN_V = {"vbus": 5.0, "usb_vbus": 5.0}
_PIN_RE = re.compile(r'\(pin\s+\w+\s+\w+.*?\(name\s+"([^"]*)".*?\(number\s+"([^"]*)"', re.S)


def _rules():
    try:
        with open(_RULES_FILE, encoding="utf-8") as f:
            return {k: v for k, v in json.load(f).items() if not k.startswith("_")}
    except (OSError, ValueError):
        return {}


def _rules_for(symbol_name):
    full = symbol_name or ""
    name = full.partition(":")[2] or full
    out = []
    for pat, r in _rules().items():
        if fnmatch(full if ":" in pat else name, pat):
            out.extend(r if isinstance(r, list) else [r])
    seen, uniq = set(), []                             # overlapping patterns (MAX3485*, MAX348*) give a rule once
    for r in out:
        key = json.dumps(r, sort_keys=True)
        if key not in seen:
            seen.add(key)
            uniq.append(r)
    return uniq


def rule_notes(symbol_name):
    rules = _rules_for(symbol_name)
    notes = [r["notes"] for r in rules if r.get("notes")]
    text = ("CONNECTION RULES (checked by validate_spec): " + " ".join(notes) + "\n") if notes else ""
    if any(r.get("pinmux") for r in rules) and ":" in (symbol_name or ""):
        table = function_table(symbol_name)
        if table:
            text += ("PIN FUNCTIONS (name peripheral nets after the function, e.g. SPI1_SCK, USART1_TX, I2C1_SDA, "
                     "FDCAN1_RX, QSPI_IO0, USB_DP, and put them ONLY on these pins): " + table + "\n")
    return text


def _pin_map(symbol):
    """pin number -> pin name for a 'Lib:Name' symbol (full symbol source, cached)."""
    if symbol not in _PINMAP:
        lib, _, name = symbol.partition(":")
        src = ""
        try:
            d = json.loads(call_parts_tool("get_part_source",
                                           {"kind": "symbol", "lib": lib, "name": name, "full": True}))
            src = d.get("source", "") if isinstance(d, dict) else ""
        except Exception:
            pass
        _PINMAP[symbol] = {num: nm for nm, num in _PIN_RE.findall(src)}
    return _PINMAP[symbol]


_PININFO: dict = {}


def _pin_info(symbol):
    """pin number -> (pin name, [alternate functions]) for a 'Lib:Name' symbol."""
    if symbol not in _PININFO:
        lib, _, name = symbol.partition(":")
        src = ""
        try:
            d = json.loads(call_parts_tool("get_part_source",
                                           {"kind": "symbol", "lib": lib, "name": name, "full": True}))
            src = d.get("source", "") if isinstance(d, dict) else ""
        except Exception:
            pass
        info = {}
        for chunk in re.split(r"\(pin\s+", src)[1:]:
            nm = re.search(r'\(name\s+"([^"]*)"', chunk)
            num = re.search(r'\(number\s+"([^"]*)"', chunk)
            if nm and num:
                info.setdefault(num.group(1), (nm.group(1), re.findall(r'\(alternate\s+"([^"]+)"', chunk)))
        _PININFO[symbol] = info
    return _PININFO[symbol]


def wanted_functions(net):
    """Alternate-function patterns a net name asks for ([] = plain GPIO / not a peripheral net)."""
    n = (net or "").upper().replace("-", "_")
    m = re.match(r"^(?:LP)?U(?:S)?ART(\d+)_(TX|RX|CTS|RTS|CK)$", n)
    if m:
        return [f"USART{m[1]}_{m[2]}", f"UART{m[1]}_{m[2]}", f"LPUART{m[1]}_{m[2]}"]
    m = re.match(r"^(?:FD)?CAN(\d+)_(TX|RX)$", n)
    if m:
        return [f"FDCAN{m[1]}_{m[2]}", f"CAN{m[1]}_{m[2]}"]
    m = re.match(r"^SPI(\d+)_(SCK|MISO|MOSI)$", n)      # NSS is often a plain GPIO (software chip select)
    if m:
        return [f"SPI{m[1]}_{m[2]}"]
    m = re.match(r"^I2C(\d+)_(SDA|SCL|SMBA)$", n)
    if m:
        return [f"I2C{m[1]}_{m[2]}"]
    m = re.match(r"^(?:QUAD|Q|OCTO)SPI\d?_(?:BK1_)?(SCK|CLK)$", n)
    if m:
        return ["QUADSPI_CLK", "OCTOSPI*_CLK"]
    m = re.match(r"^(?:QUAD|Q|OCTO)SPI\d?_(?:BK1_)?IO(\d)$", n)
    if m:
        return [f"QUADSPI_BK1_IO{m[1]}", f"QUADSPI_BK2_IO{m[1]}", f"OCTOSPI*_IO{m[1]}"]
    m = re.match(r"^(?:QUAD|Q|OCTO)SPI\d?_(?:BK1_)?N?(?:CS|SS)$", n)
    if m:
        return ["QUADSPI_BK1_NCS", "QUADSPI_BK2_NCS", "OCTOSPI*_NCS"]
    m = re.match(r"^USB(?:_OTG)?(?:_FS)?_(DP|DM|D\+|D_)$", n.replace("D+", "DP").replace("D-", "DM"))
    if m:
        sig = "DP" if m[1] in ("DP", "D+") else "DM"
        return [f"USB_OTG_FS_{sig}", f"USB_OTG_HS_{sig}", f"USB_{sig}"]
    if n in ("SWDIO", "SWD_IO", "SWDIO_TMS"):
        return ["*SWDIO*"]
    if n in ("SWCLK", "SWD_CLK", "SWCLK_TCK"):
        return ["*SWCLK*"]
    if n in ("SWO", "TRACESWO", "SWO_TDO"):
        return ["*SWO*"]
    m = re.match(r"^(?:ETH_|RMII_|ETH_RMII_)+(REF_?CLK|CRS_?DV|RXD[01]|TX_?EN|TXD[01]|MDIO|MDC)$", n)
    if m:
        sig = m[1].replace("REFCLK", "REF_CLK").replace("CRSDV", "CRS_DV").replace("TXEN", "TX_EN")
        return [f"ETH_{sig}"] if sig in ("MDIO", "MDC") else [f"ETH_RMII_{sig}", f"ETH_{sig}"]
    if n in ("MDIO", "MDC"):
        return [f"ETH_{n}"]
    m = re.match(r"^SD(?:MMC)?(\d?)_(CK|CLK|CMD|D(?:AT)?[0-7])$", n)
    if m:
        sig = {"CLK": "CK"}.get(m[2], m[2].replace("DAT", "D"))
        inst = [m[1]] if m[1] else ["1", "2"]
        return [f"SDMMC{i}_{sig}" for i in inst]
    if n in ("LSE_IN", "OSC32_IN", "XTAL32_IN"):
        return ["RCC_OSC32_IN"]
    if n in ("LSE_OUT", "OSC32_OUT", "XTAL32_OUT"):
        return ["RCC_OSC32_OUT"]
    if n in ("HSE_IN", "OSC_IN", "XTAL_IN"):
        return ["RCC_OSC_IN"]
    if n in ("HSE_OUT", "OSC_OUT", "XTAL_OUT"):
        return ["RCC_OSC_OUT"]
    return []


def _pin_label(num, name):
    return f"{name}({num})" if name != num else num


def function_table(symbol, max_pins=6):
    """Compact 'FUNCTION: pins' table for the peripheral functions the agent names nets after."""
    info = _pin_info(symbol)
    fams = re.compile(r"^(SPI\d+_(SCK|MISO|MOSI|NSS)|I2C\d+_(SDA|SCL)|(LP)?U(S)?ART\d+_(TX|RX)|FDCAN\d+_(TX|RX)|"
                      r"QUADSPI_(CLK|BK1_IO\d|BK1_NCS)|USB_OTG_FS_(DP|DM)|.*SWDIO.*|.*SWCLK.*|.*SWO.*|"
                      r"ETH_(MDIO|MDC|RMII_\w+|REF_CLK|CRS_DV|RXD[01]|TX_EN|TXD[01])|SDMMC\d_(CK|CMD|D[0-3]))$")
    funcs = {}
    for num, (name, alts) in info.items():
        for a in alts:
            if fams.match(a):
                funcs.setdefault(a, []).append(_pin_label(num, name))
    return "; ".join(f"{f}: {' '.join(sorted(p)[:max_pins])}" for f, p in sorted(funcs.items()))


def _ohms(value):
    v = (value or "").strip().upper().replace("Ω", "").replace("OHM", "").replace(" ", "")
    m = re.match(r"^(\d+)([RKM])(\d+)$", v)          # 4K7, 10R0
    if m:
        num, unit = float(f"{m[1]}.{m[3]}"), m[2]
    else:
        m = re.match(r"^(\d+(?:\.\d+)?)([RKM]?)$", v)
        if not m:
            return None
        num, unit = float(m[1]), m[2]
    return num * {"": 1, "R": 1, "K": 1e3, "M": 1e6}[unit]


def _mcu_pins_on(net, parts):
    """[(mcu ref, pin number, pin name, alternates, symbol)] for MCU pins (pinmux parts with alternate data) on net."""
    out = []
    for p in parts:
        sym = p.get("symbol") or ""
        if not any(r.get("pinmux") for r in _rules_for(sym)):
            continue
        info = _pin_info(sym)
        if not any(a for _n, a in info.values()):
            continue
        for num, v in (p.get("pins") or {}).items():
            if v == net and str(num) in info:
                nm, alts = info[str(num)]
                out.append((p.get("ref"), str(num), nm, alts, sym))
    return out


def _valid_pins(sym, pats, limit=6):
    info = _pin_info(sym)
    return sorted({_pin_label(k, v[0]) for k, v in info.items() if any(fnmatch(a, w) for a in v[1] for w in pats)})[:limit]


def _r_other_ends(net, parts, skip_ref=None):
    """[(resistor ref, value, net at the other end)] for 2-pin resistors on net."""
    out = []
    for p in parts:
        ref = str(p.get("ref", ""))
        pn = list((p.get("pins") or {}).values())
        if ref != skip_ref and ref.upper().startswith("R") and len(pn) == 2 and net in pn:
            out.append((ref, p.get("value", ""), pn[1] if pn[0] == net else pn[0]))
    return out


def _volts(net):
    n = (net or "").strip().lstrip("+").lower()
    if n in _KNOWN_V:
        return _KNOWN_V[n]
    m = re.search(r'(\d+)v(\d+)', n) or re.search(r'(\d+)\.(\d+)v', n)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r'(?<![\d.])(\d+)v(?![\d])', n)
    return float(m.group(1)) if m else None


def _uf(value):
    v = (value or "").strip().lower().replace("µ", "u").replace(" ", "")
    m = re.match(r'^(\d+)([pnu])(\d+)', v)  # 2u2, 4n7
    if m:
        num, unit = float(f"{m.group(1)}.{m.group(3)}"), m.group(2)
    else:
        m = re.match(r'^(\d+(?:\.\d+)?)([pnu]?)f?', v)
        if not m:
            return 0.0
        num, unit = float(m.group(1)), m.group(2) or "u"
    return num * {"p": 1e-6, "n": 1e-3, "u": 1.0}[unit]


def _match(name, pat):
    return fnmatch(name, pat) or fnmatch(name.upper(), pat.upper())


def _clock_through(net, ref, parts, hops=4):   # plan-fix v1.4
    """True when a crystal / oscillator (Y or X ref) is reached from net through 2-pin R, C or L parts in series."""
    seen, front = {net}, {net}
    for _ in range(hops):
        nxt = set()
        for p in parts:
            pn = list((p.get("pins") or {}).values())
            if p.get("ref") == ref or len(pn) != 2 or str(p.get("ref", "")).upper()[:1] not in ("R", "C", "L"):
                continue
            for a, b in (pn, pn[::-1]):
                if a in front and b and b not in seen and not fnmatch(b.upper(), "*GND*") and _volts(b) is None:
                    nxt.add(b)
        if any(str(p.get("ref", "")).upper()[:1] in ("Y", "X") and nxt & set((p.get("pins") or {}).values()) for p in parts):
            return True
        seen |= nxt
        front = nxt
    return False


def _bead_between(na, nb, parts):
    """True when one ferrite bead has one end on a net of na and the other end on a net of nb."""
    for p in parts:
        if "ferritebead" not in str(p.get("symbol", "")).lower().replace("_", ""):
            continue
        nets = [n for n in (p.get("pins") or {}).values() if n]
        if len(nets) == 2 and ((nets[0] in na and nets[1] in nb) or (nets[1] in na and nets[0] in nb)):
            return True
    return False


def rule_problems(ref, part, spec):
    rules = _rules_for(part.get("symbol"))
    if not rules:
        return []
    pmap = _pin_map(part.get("symbol") or "")
    if not pmap:
        return []
    pins = {str(k): (v or "") for k, v in (part.get("pins") or {}).items()}

    def nets_of(pat):
        """nets of every pin whose name matches pat ('' for pins missing from the spec)."""
        return [(nm, pins.get(num, "")) for num, nm in pmap.items() if _match(nm, pat)]

    def real(net):
        return net and net.strip().lower() not in _NC

    parts = spec.get("parts", []) or []
    out = []
    for r in rules:
        if r.get("when") and not all(any(real(n) and fnmatch(n.upper(), w.upper()) for _, n in nets_of(pin) for w in pats)
                                     for pin, pats in r["when"].items()):
            continue
        for a, b in r.get("join", []):
            if not nets_of(a) or not nets_of(b):
                continue                                   # this symbol variant has no such pin
            na = {n for _, n in nets_of(a) if real(n)}
            nb = {n for _, n in nets_of(b) if real(n)}
            if not na or not nb or not (na & nb or (r.get("join_bead") and _bead_between(na, nb, parts))):
                out.append(f"{ref}: {a} and {b} must be on the same net (now {a}={sorted(na) or 'unconnected'}, "
                           f"{b}={sorted(nb) or 'unconnected'})")
        for pat in r.get("connected", []):
            for nm, n in nets_of(pat):
                if not real(n):
                    out.append(f"{ref}: pin {nm} must be connected")
        for pat, allowed in r.get("on_net", {}).items():
            for nm, n in nets_of(pat):
                if real(n) and not any(fnmatch(n, a) for a in allowed):
                    out.append(f"{ref}: pin {nm} must be on {' or '.join(a.strip('*') for a in allowed)}, not {n}")
        for pat, bad in r.get("forbid_nets", {}).items():
            for nm, n in nets_of(pat):
                if real(n) and any(fnmatch(n, b) or fnmatch(n.lower(), b.lower()) for b in bad):
                    why = r.get("forbid_why", {}).get(pat, "")
                    out.append(f"{ref}: pin {nm} must not be on {n}" + (f" - {why}" if why else ""))
        for pat, vmax in r.get("max_voltage", {}).items():
            for nm, n in nets_of(pat):
                v = _volts(n) if real(n) else None
                if v is not None and v > vmax:
                    out.append(f"{ref}: pin {nm} is on {n} ({v:g} V) but its maximum is {vmax:g} V")
        for t in r.get("two_terminal", []):
            na = {n for _, n in nets_of(t["a"]) if real(n)}
            nb = {n for _, n in nets_of(t["b"]) if real(n)}
            ok = any(str(p.get("ref", "")).upper().startswith(t.get("ref_prefix", "").upper())
                     and na & set((p.get("pins") or {}).values()) and nb & set((p.get("pins") or {}).values())
                     for p in parts)
            if not ok:
                out.append(f"{ref}: needs a {t.get('what', t.get('ref_prefix', 'part'))} between {t['a']} and {t['b']}")
        for c in r.get("cap_on", []):
            for nm, n in nets_of(c["pin"]):
                if not real(n):
                    out.append(f"{ref}: pin {nm} needs a {c.get('what', 'capacitor')}")
                    continue
                total = sum(_uf(p.get("value")) for p in parts
                            if str(p.get("ref", "")).upper().startswith("C") and n in (p.get("pins") or {}).values())
                if total < c["min_uF"]:
                    out.append(f"{ref}: pin {nm} (net {n}) has {total:g} uF of capacitance; needs a "
                               f"{c.get('what', 'capacitor')} of at least {c['min_uF']:g} uF")
        ao = r.get("anyout")
        if ao:
            outs = [n for _, n in nets_of(ao["out_pin"]) if real(n)]
            ins = [n for _, n in nets_of(ao.get("in_pin", "IN")) if real(n)]
            grounded = {pn for pn in ao["pins"] for nm, n in nets_of(pn) if real(n) and n in ao["gnd_nets"]}
            vout = round(ao["base"] + sum(ao["pins"][pn] for pn in grounded), 2)
            target = _volts(outs[0]) if outs else None
            vin = _volts(ins[0]) if ins else None
            need, rest = [], round((target or 0) - ao["base"], 2)
            for pn, val in sorted(ao["pins"].items(), key=lambda kv: -kv[1]):
                if target and val <= rest + 1e-9:
                    need.append(pn)
                    rest = round(rest - val, 2)
            hint = (f"; for {target:g} V tie only {', '.join(need)} to GND and leave the other ANY-OUT pins open"
                    if target and abs(rest) < 0.01 else "")
            if outs and target is None:
                out.append(f"{ref}: name the OUT net by its voltage (e.g. 3V3), not {outs[0]}; the grounded "
                           f"ANY-OUT pins now set {vout:g} V")
            elif target is not None and abs(vout - target) > 0.05:
                out.append(f"{ref}: the grounded ANY-OUT pins set {vout:g} V but OUT is on {outs[0]} ({target:g} V){hint}")
            if vin is not None and vout > vin:
                out.append(f"{ref}: output set to {vout:g} V is above the input {ins[0]} ({vin:g} V){hint}")
        for pat in r.get("private", []):
            for nm, n in nets_of(pat):
                if not real(n) or n in ("GND",):
                    continue
                others = [p.get("ref") for p in parts if p.get("ref") != ref and p.get("symbol") == part.get("symbol")
                          and n in (p.get("pins") or {}).values()]
                if others:
                    out.append(f"{ref}: pin {nm} shares net {n} with {', '.join(others)}; each "
                               f"{(part.get('symbol') or '').partition(':')[2]} needs its own net (e.g. {ref}_{nm})")
        for pat, bad_nets in r.get("forbid_resistor_to", {}).items():
            for nm, n in nets_of(pat):
                if not real(n):
                    continue
                for p in parts:
                    pn = set((p.get("pins") or {}).values())
                    if str(p.get("ref", "")).upper().startswith("R") and n in pn and \
                            any(fnmatch(o, b) for o in pn - {n} for b in bad_nets):
                        where = "any net" if "*" in bad_nets else "/".join(b.rstrip("*") for b in bad_nets)
                        out.append(f"{ref}: pin {nm} (net {n}) must not have a resistor to {where} ({p.get('ref')}); remove it")
        for t in r.get("crystal_caps", []):
            for nm, n in nets_of(t["pin"]):
                if not real(n):
                    continue
                on = [p for p in parts if n in (p.get("pins") or {}).values()]
                if not any(str(p.get("ref", "")).upper().startswith(("Y", "X")) for p in on):
                    continue
                if not any(str(p.get("ref", "")).upper().startswith("C")
                           and any(fnmatch(o, "GND*") for o in (p.get("pins") or {}).values()) for p in on):
                    out.append(f"{ref}: pin {nm} (net {n}) has a crystal but no {t.get('what', 'load capacitor to GND')}")
        for pat, prefixes in r.get("net_only", {}).items():
            for nm, n in nets_of(pat):
                if not real(n):
                    continue
                bad = [p.get("ref") for p in parts if p.get("ref") != ref and n in (p.get("pins") or {}).values()
                       and not str(p.get("ref", "")).upper().startswith(tuple(x.upper() for x in prefixes))]
                if bad:
                    out.append(f"{ref}: only {'/'.join(prefixes)} parts may be on {nm} (net {n}); remove or move {', '.join(bad)}")
        for a, b in r.get("apart", []):
            na = {n for _, n in nets_of(a) if real(n)}
            nb = {n for _, n in nets_of(b) if real(n)}
            if na & nb:
                out.append(f"{ref}: {a} must not be tied straight to {b} (both on {', '.join(sorted(na & nb))})")
        fet = r.get("fet")
        if fet:
            g = {n for _, n in nets_of(fet["gate"]) if real(n)}
            src = {n for _, n in nets_of(fet["source"]) if real(n)}
            drn = {n for _, n in nets_of(fet["drain"]) if real(n)}
            for p in parts:
                if not str(p.get("ref", "")).upper().startswith("Q") or not g & set((p.get("pins") or {}).values()):
                    continue
                pm = _pin_map(p.get("symbol") or "")
                by = {}
                for num, net in (p.get("pins") or {}).items():
                    nm = (pm.get(str(num)) or "").upper()
                    by[nm[:1]] = net
                if by.get("G") in g and (by.get("S") not in src or by.get("D") not in drn):
                    out.append(f"{ref}: {p.get('ref')} is the wrong way round - its source must be on "
                               f"{'/'.join(sorted(src)) or fet['source']} and its drain on {'/'.join(sorted(drn)) or fet['drain']} "
                               f"(now S={by.get('S')}, D={by.get('D')}). {fet.get('what', '')}".strip())
        fb = r.get("fb_divider")
        if fb:
            for nm, n in nets_of(fb["pin"]):
                if not real(n):
                    continue
                top = bot = None
                for p in parts:
                    pn = list((p.get("pins") or {}).values())
                    if not str(p.get("ref", "")).upper().startswith("R") or n not in pn or len(pn) != 2:
                        continue
                    other = pn[1] if pn[0] == n else pn[0]
                    ohm = _ohms(p.get("value"))
                    if ohm is None:
                        continue
                    if fnmatch(other.upper(), "GND*"):
                        bot = (p.get("ref"), ohm)
                    elif _volts(other) is not None:
                        top = (p.get("ref"), ohm, other)
                if top and bot:
                    vout = fb["vref"] * (1 + top[1] / bot[1])
                    target = _volts(top[2])
                    if abs(vout - target) > 0.05 * target:
                        want = top[1] / (target / fb["vref"] - 1)
                        out.append(f"{ref}: FB divider {top[0]}/{bot[0]} gives {vout:.2f} V but the output rail {top[2]} is "
                                   f"{target:g} V (Vref {fb['vref']} V); for {top[1] / 1e3:g}k on top use about "
                                   f"{want / 1e3:.3g}k to GND")
                elif not (top and bot):
                    out.append(f"{ref}: {nm} needs a resistor divider from the output rail to GND")
        for t in r.get("bridge", []):
            na = {n for _, n in nets_of(t["a"]) if real(n)}
            nb = {n for _, n in nets_of(t["b"]) if real(n)}
            for p in parts:
                pn = set((p.get("pins") or {}).values())
                if p.get("ref") != ref and len(p.get("pins") or {}) == 2 and pn & na and pn & nb:
                    out.append(f"{ref}: {p.get('ref')} sits directly across {t['a']}/{t['b']}. {t.get('what', '')}".strip())
        anyc = r.get("any_connected")
        if anyc and not any(real(n) for pat in anyc for _, n in nets_of(pat)):
            out.append(f"{ref}: none of {', '.join(anyc)} is connected - at least one is needed")
        for pat, prefixes in r.get("net_forbid_part", {}).items():
            for nm, n in nets_of(pat):
                if not real(n):
                    continue
                bad = [p.get("ref") for p in parts if p.get("ref") != ref and n in (p.get("pins") or {}).values()
                       and str(p.get("ref", "")).upper().startswith(tuple(x.upper() for x in prefixes))]
                if bad:
                    out.append(f"{ref}: {', '.join(bad)} must not be on {nm} (net {n})")
        if r.get("pinmux"):
            info = _pin_info(part.get("symbol") or "")
            if not any(alts for _n, alts in info.values()):
                info = {}                                  # symbol has no alternate-function data: nothing to check
            for num, net in pins.items():
                want = wanted_functions(net)
                if not want or num not in info:
                    continue
                name, alts = info[num]
                if any(fnmatch(a, w) for a in alts + [name] for w in want):
                    continue
                valid = sorted({_pin_label(k, v[0]) for k, v in info.items()
                                if any(fnmatch(a, w) for a in v[1] for w in want)})
                if valid:                                  # skip functions the symbol does not list at all
                    out.append(f"{ref}: net {net} is on pin {_pin_label(num, name)}, which has no {want[0]} function; "
                               f"use one of: {', '.join(valid[:8])}")
        for t in r.get("series_r", []):
            count = {}
            for p in parts:
                for v in (p.get("pins") or {}).values():
                    count[v] = count.get(v, 0) + 1
            ok = False
            for pat in t["pins"]:
                for nm, n in nets_of(pat):
                    if not real(n) or count.get(n, 0) != 2:
                        continue
                    if any(p.get("ref") != ref and str(p.get("ref", "")).upper().startswith("R")
                           and n in (p.get("pins") or {}).values() for p in parts):
                        ok = True
            if not ok:
                now = ", ".join(f"{nm}={n or 'open'}" for pat in t["pins"] for nm, n in nets_of(pat))
                a_net = next((n for _nm, n in nets_of("A") if real(n)), "LED_NET")
                out.append(f"{ref}: needs a {t.get('what', 'series resistor')} - one of its pins must connect ONLY to "
                           f"a resistor (MCU pin/supply - R - {ref} - GND/sink); now {now}. Wire it like this: the "
                           f"resistor's pins = {{1: \"{a_net}\", 2: \"{ref}_A\"}}, {ref} A = \"{ref}_A\", K = \"GND\" "
                           f"(net {ref}_A holds only the resistor and the LED)")
        pol = r.get("polarity")
        if pol:
            def through_r(net):
                """nets reached from net through one 2-pin resistor, with the resistor ref."""
                res = []
                for p in parts:
                    pn = list((p.get("pins") or {}).values())
                    if p.get("ref") != ref and str(p.get("ref", "")).upper().startswith("R") and len(pn) == 2 and net in pn:
                        res.append((p.get("ref"), pn[1] if pn[0] == net else pn[0]))
                return res

            def supply(n):
                return bool(n) and not fnmatch(n.upper(), "GND*") and (
                    _volts(n) is not None or any(fnmatch(n.upper(), x) for x in ("VCC*", "VDD*", "VBUS*", "VBAT*", "+*")))
            for nm, n in nets_of(pol["k"]):
                if real(n) and not fnmatch(n.upper(), "GND*"):   # plan-fix v1: a cathode on GND is right
                    for rr, o in through_r(n):
                        if supply(o):
                            out.append(f"{ref}: the LED is reversed - its cathode ({nm}) reaches the supply {o} through {rr}, so it "
                                       f"never lights. Swap A and K: the anode goes toward the supply/resistor, the cathode "
                                       f"toward GND or the sinking MCU pin")
                            break
            for nm, n in nets_of(pol["a"]):
                if real(n):
                    for rr, o in through_r(n):
                        if fnmatch(o.upper(), "GND*"):
                            out.append(f"{ref}: the LED is reversed - its anode ({nm}) goes to GND through {rr}. Swap A and K")
                            break
        for pat, funcs in r.get("mcu_function", {}).items():
            for nm, n in nets_of(pat):
                if not real(n):
                    continue
                hits = _mcu_pins_on(n, parts)
                if hits and not any(fnmatch(a, f) for _r, _k, pn, alts, _s in hits for a in alts + [pn] for f in funcs):
                    mref, num, pn, _a, sym = hits[0]
                    out.append(f"{ref}: pin {nm} (net {n}) reaches {mref} pin {_pin_label(num, pn)}, which has no "
                               f"{funcs[0]} function - wire {nm} to one of: {', '.join(_valid_pins(sym, funcs)) or 'a pin with that function'}")
        rc = r.get("refclk")
        if rc:
            xn = [n for _nm, n in nets_of(rc["xtal"]) if real(n)]
            on = [n for _nm, n in nets_of(rc["out"]) if real(n)]
            xname = next((nm for nm, _n in nets_of(rc["xtal"])), rc["xtal"])
            oname = next((nm for nm, _n in nets_of(rc["out"])), rc["out"])
            xtal_here = any(str(p.get("ref", "")).upper()[:1] in ("Y", "X") and xn and xn[0] in (p.get("pins") or {}).values()
                            for p in parts)
            if xtal_here:
                if xn and _mcu_pins_on(xn[0], parts):
                    out.append(f"{ref}: the crystal net {xn[0]} on {xname} also goes to the MCU - with a crystal the PHY "
                               f"makes the reference clock itself: the MCU's REF_CLK pin goes to {oname}, not to the crystal")
                hits = _mcu_pins_on(on[0], parts) if on else []
                if not any(fnmatch(a, rc["func"]) for _r, _k, pn, alts, _s in hits for a in alts + [pn]):
                    out.append(f"{ref}: with a crystal on {xname}, pin {oname} must drive the MCU's REF_CLK pin "
                               f"(now {on[0] if on else 'unconnected'})")
        for t in r.get("min_r", []):
            for pat in t["pins"]:
                for nm, n in nets_of(pat):
                    if not real(n):
                        continue
                    for rref, val, other in _r_other_ends(n, parts, ref):
                        ohm = _ohms(val)
                        if ohm is not None and ohm < t["ohms"] and (fnmatch(other.upper(), "GND*") or _volts(other) is not None):
                            out.append(f"{ref}: {rref} ({val}) from pin {nm} to {other} shorts the signal - "
                                       f"{t.get('what', 'a strap/pull resistor must be')} >= {t['ohms']:g} ohm")
        for t in r.get("r_value", []):
            for nm, n in nets_of(t["pin"]):
                rs = [(rref, val) for rref, val, other in _r_other_ends(n, parts, ref) if fnmatch(other.upper(), "GND*")]
                ok = any(_ohms(v) is not None and abs(_ohms(v) - t["ohms"]) <= t.get("tol", 0.02) * t["ohms"] for _r, v in rs)
                if not ok:
                    now = ", ".join(f"{a} {v}" for a, v in rs) or "none"
                    out.append(f"{ref}: pin {nm} needs {t.get('what', 'a resistor to GND')} of {t['ohms']:g} ohm (now {now})")
        for t in r.get("one_on", []):
            cand = [(nm, n) for pat in t["pins"] for nm, n in nets_of(pat)]
            if cand and not any(real(n) and any(fnmatch(n.upper(), w.upper()) for w in t["nets"]) for _nm, n in cand):
                now = ", ".join(f"{nm}={n or 'open'}" for nm, n in cand)
                out.append(f"{ref}: {t.get('what', 'one of these pins must go to ' + '/'.join(t['nets']))} (now {now})")
        for t in r.get("pull_if_mcu", []):
            for nm, n in nets_of(t["pin"]):
                if real(n) and _mcu_pins_on(n, parts):
                    if not any(fnmatch(o.upper(), t["to"].upper()) for _r, _v, o in _r_other_ends(n, parts, ref)):
                        out.append(f"{ref}: pin {nm} (net {n}) is driven by an MCU pin, which floats during reset - "
                                   f"add {t.get('what', 'a 10k resistor to ' + t['to'])}")
        for t in r.get("net_has_part", []):
            for nm, n in nets_of(t["pin"]):
                ok = real(n) and any(str(p.get("ref", "")).upper().startswith(tuple(x.upper() for x in t["ref_prefix"]))
                                     and n in (p.get("pins") or {}).values() for p in parts)
                if not ok and real(n) and {"Y", "X"} & {x.upper() for x in t["ref_prefix"]}:   # plan-fix v1.4
                    ok = _clock_through(n, ref, parts)
                if not ok:
                    out.append(f"{ref}: pin {nm} needs a {t.get('what', 'part')} on its net")
    return out
