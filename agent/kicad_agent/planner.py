"""Large boards: plan -> design each module -> merge -> check -> save.

A local 27B model can write about 3 ICs / 35 parts in one spec before replies get cut off or loop.
So a board prompt is first planned into modules of that size, each module is designed by the normal
agent loop in its own fresh context, and the module specs are merged into one design:

  1. plan     one LLM call (no tools) turns the prompt into modules, each with its own prompt,
              the nets it provides and uses (the shared nets), and a ref block (U101.., U201..).
              A small board comes back as one module and runs exactly as before.
  2. modules  each module runs the normal agent loop with save_project redirected: the module spec
              is checked (all rules) and handed back instead of saved. Shared nets are exempt from
              the "net has only one pin" check while a module is on its own.
  3. merge    parts are joined; refs that clash are renumbered; shared nets keep their names
              (one netlist across all schematic pages); a module-private net name used in two
              modules is prefixed with the module name so unrelated nets never short together.
  4. check    the merged spec goes through save_gate (search check, pins, part rules, one-pin
              nets). Problems are traced to their module, which is redesigned once with the list.
  5. save     the merged spec is saved like any design (schematic pages by module, NAS, Forgejo,
              PCB build). Name clashes get -v2, -v3...

Set KICAD_AGENT_CHUNKING=0 to turn this off.
"""
import json
import os
import re
import sys
import difflib
import time
from fnmatch import fnmatch

import httpx

from . import agent as A
from . import part_step   # part_maker v1.2
from . import board_rules as BR   # agent-rules v1
from . import brief_plan as BP   # plan-fix v1

MAX_IC_PER_MODULE = 3
MAX_PARTS_PER_MODULE = 35
MAX_MODULES = 20   # plan-fix v1: 12 cut the end off a 13-module board
ONE_PIECE_LIMIT = 4000   # plan-fix v1: a longer request is never designed in one piece when planning fails
MODULE_RETRIES = 2

PLAN_SYSTEM = f"""You plan KiCad schematic designs for a design agent that can only design about
{MAX_IC_PER_MODULE} ICs and {MAX_PARTS_PER_MODULE} parts at a time. Split the user's board into modules
that each fit that size, in build order: power input and protection first, then converters and rails,
then the MCU, then each radio/peripheral and its RF front end, then connectors.

Rules:
- A board that fits in one module (at most {MAX_IC_PER_MODULE} ICs, about {MAX_PARTS_PER_MODULE} parts) is ONE module.
- Every connection between modules is a shared net with ONE exact name used by both modules:
  rails by voltage (VBAT_IN, VIN_PROT, 5V0, 3V3, GND), buses by bus and signal (SPI1_SCK, SPI1_MOSI,
  SPI1_MISO, I2C1_SDA), per-device control with a device prefix (RFA_NSS, RFA_BUSY, RFA_NRESET, RFA_DIO1).
  Repeated blocks (two radios) use different prefixes (RFA_, RFB_) and different buses (SPI1, SPI2).
- Each module's prompt names its parts and what it connects to, like a short design request
  ("TPS7A47 LDO from 5V0 to 3V3 with input/output and NR capacitors"). Do not repeat other modules' parts:
  a regulator belongs to one module only; the others just use its rail.
- provides = shared nets this module drives or originates (a regulator output, an MCU's SPI pins);
  uses = shared nets it only consumes. GND is shared by every module.
- List EVERY signal that crosses between modules in provides/uses, one entry per wire: for each device that
  is the MCU's SPI bus (SCK, MOSI, MISO), its chip select, its reset, its busy line and each interrupt/DIO line
  the MCU uses (e.g. RFA_NSS, RFA_NRESET, RFA_BUSY, RFA_DIO9). A pin whose net is missing from these lists
  ends up tied to a rail or left open.
- The MCU module holds only the MCU and what the MCU itself needs: its crystal, decoupling, VCAP, reset, BOOT0,
  SWD header and any LEDs/buttons wired straight to MCU pins. Every peripheral (flash, sensor, transceiver,
  USB connector, radio, GPIO breakout header) is in its own module; the MCU module only puts its pins on the
  shared nets for them. Never list the same part in two modules.
- Only plan what the request asks for. Do not add power-input, protection, buck converters, USB, buttons or LEDs
  unless the request names them; a rail the request says comes from outside (e.g. "from 5V0") enters on a
  2-pin header in the module that uses it.
- parts: the specific part numbers this module uses (ICs, regulators, transceivers, connectors, oscillators
  with a part number), exactly as the user wrote them. Leave out generic passives, LEDs, buttons, generic
  crystals/TCXOs and headers that have no part number.
- Nets between the MCU and a peripheral are named after the MCU peripheral, never after the device: the RS-485
  transceiver on USART3 uses USART3_TX / USART3_RX, a CAN transceiver FDCAN2_TX / FDCAN2_RX, an SPI device SPI1_SCK /
  SPI1_MOSI / SPI1_MISO plus its own chip select (IMU_CS). Only device-specific control lines get a device prefix.
- If the request gives no load current for the input/power path, put a reasonable one in the power module's prompt
  (e.g. "load up to 2 A") so the MOSFET and inductor can be sized.
- Never invent part numbers the user did not give: describe such parts by function in the prompt
  ("100 V N-MOSFET, SO-8") and leave them out of parts.
- Only plan signals a part really has: no interrupt net for a sensor without an INT pin, no enable net for a
  regulator without EN. When unsure, leave the net out.
  Examples of pins that do NOT exist: BME280 interrupt, W25Q flash interrupt, ICM-20602 reset, microSD write-protect.
  Ethernet RMII uses only REF_CLK, MDIO, MDC, CRS_DV, RXD0, RXD1, TX_EN, TXD0, TXD1 (no RXD2/3, TXD2/3, TX_ER).
- name: short lowercase-with-dashes project name.

Reply with JSON only:
{{"name": "...", "board": {{"width_mm": 0, "height_mm": 0, "layers": 0}},
  "modules": [{{"name": "POWER-IN", "prompt": "...", "parts": ["LTC4357"], "provides": ["VIN_PROT"], "uses": ["VBAT_IN", "GND"]}}]}}"""


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- 1. plan

def _chat_json(messages, max_tokens=16000):   # plan-fix v1: was 6000
    headers = {"Authorization": f"Bearer {A.LLAMA_KEY}"} if getattr(A, "LLAMA_KEY", "") else {}
    body = {"messages": messages, "temperature": 0.2, "max_tokens": max_tokens, "stream": False,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False}}
    with httpx.Client(timeout=900) as c:
        r = c.post(f"{A.LLAMA_URL}/v1/chat/completions", json=body, headers=headers)
        r.raise_for_status()
    ch = r.json()["choices"][0]
    text = ch["message"].get("content") or ""
    if ch.get("finish_reason") == "length":   # plan-fix v1
        raise ValueError(f"the plan was cut off at {max_tokens} tokens")
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def _clean_plan(plan):
    mods = []
    for i, m in enumerate(plan.get("modules") or []):
        if not isinstance(m, dict) or not str(m.get("prompt", "")).strip():
            continue
        name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(m.get("name") or f"M{i + 1}")).strip("-").upper() or f"M{i + 1}"
        mods.append({"name": name, "prompt": str(m["prompt"]).strip(),
                     "parts": [str(x).strip() for x in (m.get("parts") or []) if str(x).strip()],
                     "provides": [str(n) for n in (m.get("provides") or []) if str(n).strip()],
                     "uses": [str(n) for n in (m.get("uses") or []) if str(n).strip()]})
    names = set()
    for m in mods:                                     # unique module names
        base, k = m["name"], 2
        while m["name"] in names:
            m["name"] = f"{base}-{k}"
            k += 1
        names.add(m["name"])
    for k, m in enumerate(mods):
        m["ref_base"] = 100 * (k + 1)
    name = re.sub(r"[^a-z0-9-]+", "-", str(plan.get("name") or "board").lower()).strip("-") or "board"
    board = plan.get("board") if isinstance(plan.get("board"), dict) else {}
    return {"name": name, "board": board, "modules": mods[:MAX_MODULES]}


def plan(idea):
    p = BP.plan(idea, _clean_plan, log)   # plan-fix v1: the brief's own module table
    if p:
        return p
    try:
        ask = [{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": idea}]
        for k in range(3):   # plan-fix v1: a cut-off or broken reply is asked for again, shorter
            try:
                raw = _chat_json(ask)
                break
            except ValueError as e:
                if k == 2:
                    raise
                log(f"[plan] reply not usable ({e}); asking again")
                ask = ask[:2] + [{"role": "user", "content": f"Your last plan was not usable ({e}). Send the whole plan "
                                  "again as valid JSON, with each module prompt under 500 characters."}]
        p = _clean_plan(raw)
    except Exception as e:  # planner down / bad JSON: design it the old way
        log(f"[plan] planning failed ({type(e).__name__}: {e}); designing in one piece")
        return None
    if not p["modules"]:
        log("[plan] planner returned no modules; designing in one piece")
        return None
    return p


# ---------------------------------------------------------------- 1b. parts check

ALLOW_MISSING_FLAG = "--allow-missing"
_URL_RE = re.compile(r"https?://\S+?\.pdf\b", re.I)


def _search(query, kind="symbol"):
    try:
        r = json.loads(A.call_parts_tool("search_parts", {"query": query, "kind": kind, "limit": 10}))
        return r if isinstance(r, dict) else {}
    except Exception:
        return {}


_LOOKUP: dict = {}


def lookup_part(name):
    key = name.strip().upper()
    if part_step.refs.is_ref(name):   # plan-fix v1.16: J1 is a place on the board, no part number
        return ("missing", "", "")
    if key not in _LOOKUP:
        _LOOKUP[key] = part_step.validate_lookup(name, _lookup_part(name))   # part_maker v1.6: same part only
    return _LOOKUP[key]


def _lookup_part(name):
    """('exact'|'variant'|'missing', 'Lib:Symbol' or '', note). Tries the name, the name with its last
    character as KiCad's 'x' wildcard, then shorter prefixes (STM32H743VIT6 -> STM32H743VITx)."""
    q = name.strip()
    if " " in q:                                   # a description, not a part number: any hit will do
        hits = _search(q).get("parts", [])
        return ("variant", f"{hits[0]['lib']}:{hits[0]['name']}", "matched by description") if hits else ("missing", "", "")
    _t = BP.table_symbol(q)   # plan-fix v1: the request's parts table names its symbol
    if _t:
        return ("exact", _t, "")
    up = q.upper()
    cands = [q, q[:-1] + "x"] + [q[:n] for n in range(len(q) - 1, max(4, len(q) - 5), -1)]
    seen = set()
    for c in cands:
        if c.upper() in seen:
            continue
        seen.add(c.upper())
        for h in _search(c).get("parts", []):
            if h.get("kind", "symbol") != "symbol":
                continue
            n = str(h.get("name", "")).upper()
            if n == up or n.endswith("_" + up) or f"_{up}_" in n:   # RJ45_Amphenol_RJMG1BD3B8K1ANR
                return ("exact", f"{h['lib']}:{h['name']}", "")
            if len(up) >= 6 and up in n:                  # part number inside a longer symbol name
                return ("variant", f"{h['lib']}:{h['name']}", f"library symbol containing {q}")
            if n.startswith(c.upper()) or c.upper().startswith(n.rstrip("X")):
                return ("variant", f"{h['lib']}:{h['name']}", f"closest library symbol for {q}")
    return ("missing", "", "")


def fetch_prompt_datasheets(idea):
    """Fetch every 'https://....pdf' in the prompt into the datasheet index."""
    got = []
    for url in dict.fromkeys(_URL_RE.findall(idea)):
        try:
            r = json.loads(A.call_parts_tool("fetch_datasheet", {"url": url}))
            if isinstance(r, dict) and not r.get("error"):
                got.append(r.get("file") or url)
                log(f"[parts] fetched datasheet {r.get('file') or url}")
            else:
                log(f"[parts] could not fetch {url}: {r.get('error') if isinstance(r, dict) else r}")
        except Exception as e:
            log(f"[parts] could not fetch {url}: {e}")
    return got


def check_parts(p):
    """Look up every planned part number. Returns (report lines, missing list)."""
    lines, missing = [], []
    seen = {}
    for m in p["modules"]:
        for name in m.get("parts", []):
            if name.upper() not in seen:
                seen[name.upper()] = (name, lookup_part(name), m["name"])
    for _k, (name, (status, sym, note), mod) in seen.items():
        if status == "exact":
            lines.append(f"ok       {name:28} {sym}")
        elif status == "variant":
            lines.append(f"variant  {name:28} {sym}  <- check this is the right part/package")
        else:
            ds = {} if part_step.refs.is_ref(name) else _search(name, "datasheet")   # plan-fix v1.16
            files = [d.get("file") or d.get("name") or d.get("path") for d in ds.get("datasheets", [])][:2]
            missing.append((name, mod, files))
            lines.append(f"MISSING  {name:28} (module {mod})" + (f"  datasheet in index: {', '.join(map(str, files))}" if files else "  no datasheet in index"))
    return lines, missing


def missing_parts_message(p, lines, missing):
    out = [f"Stopped before designing {p['name']}: {len(missing)} part(s) are not in the KiCad libraries.", "",
           "Parts check:"] + [f"  {l}" for l in lines] + ["", "To continue, for each missing part either:",
           "  - make its symbol in a Powell_* library from the datasheet (then 'reindex parts'),",
           "  - or replace it in the prompt with a part from the libraries.",
           "Datasheets: add a line  datasheet: https://.../part.pdf  to the prompt to fetch one into the index.",
           "A datasheet in the index does not create the symbol by itself yet; it is what the symbol is built from.",
           f"Add {ALLOW_MISSING_FLAG} to the prompt to run anyway (the module will stop at the missing part)."]
    return "\n".join(out)


def shared_nets(p):
    nets = {"GND"}
    for m in p["modules"]:
        nets.update(m["provides"])
        nets.update(m["uses"])
    return nets


# ---------------------------------------------------------------- 2. modules

def _module_prompt(p, m, k, feedback=None, pin_text=""):
    others = sorted(set(m["uses"]) | {"GND"})
    lines = [
        m["prompt"],
        "",
        f'This is module {k + 1} of {len(p["modules"])} ("{m["name"]}") of a larger board: {p["name"]}.',
        "Design ONLY this module; other modules build the rest.",
        f"Nets coming from other modules (use these exact names, do not build their circuits): {', '.join(others)}.",
        f"Nets this module must provide to the others (exact names): {', '.join(m['provides']) or 'none'}.",
        "A shared net may have only one pin inside this module; that is expected and is checked after merging.",
        ("Other modules already contain these parts - do NOT add them here, only connect to their shared nets: "
         + "; ".join(f"{o['name']}: {', '.join(o.get('parts') or ['see its name'])}"
                     for o in p["modules"] if o["name"] != m["name"]) + "."),
        "Control and bus pins (reset, busy, chip select, SPI, IRQ/DIO) connect to their shared nets - never tie them to a rail.",
        f'Number every ref from {m["ref_base"] + 1}: U{m["ref_base"] + 1}, U{m["ref_base"] + 2}, C{m["ref_base"] + 1}, '
        f'R{m["ref_base"] + 1}, ... (never below {m["ref_base"] + 1}). Set "module": "{m["name"]}" on every part.',
        "When validate_spec passes, call save_project to hand the module in (no PCB).",
        "Do not look up the other modules' parts or search for datasheets; only find what THIS module needs.",
        "Never create library symbols or footprints here; a part that is in no library is left out and named as missing.",
    ]
    _pt = BR.prompt_text()   # agent-rules v1: the request's exact parts table goes to every module
    if _pt:
        lines += ["", _pt]
    syms = module_symbols(m)
    if syms:
        lines.insert(1, "Parts already found in the libraries (use these symbols, no need to search for them): "
                     + "; ".join(f"{n} = {s}" for n, s in syms.items()) + ".")
    if pin_text:
        lines += ["", pin_text]
    if p.get("exact"):   # plan-fix v1
        lines.append(BP.module_text(m, BR.IDEA))
    if feedback:
        lines += ["", "A previous version of this module had these problems after merging with the others; fix them:"]
        lines += [f"- {f}" for f in feedback[:20]]
    return "\n".join(lines)


# ---------------------------------------------------------------- run cache (resume a long run)

FRESH_FLAG = "--fresh"
RUNS_DIR = os.path.join(os.path.expanduser("~"), "kicad-agent", "runs")


def _run_dir(idea):
    import hashlib
    return os.path.join(RUNS_DIR, hashlib.sha1(" ".join(idea.split()).encode()).hexdigest()[:12])


def _cache_load(d, name):
    try:
        with open(os.path.join(d, f"{name}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _cache_save(d, name, data):
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
    except OSError as e:
        log(f"[cache] could not save {name}: {e}")


def _signal(net):
    """A planned net that must carry a real connection (not a rail / ground)."""
    return bool(net) and not RAIL_RE.match(net)


def _mcu_function(net):
    """True for a net named after an MCU peripheral function (USB_D+, CAN1_TX, SPI1_SCK...), not a bus wire
    such as CAN_H that legitimately stays inside one module."""
    try:
        from .part_rules import wanted_functions
        return bool(wanted_functions(net))
    except Exception:
        return False


def planned_missing(m, spec):
    """Planned signal nets of module m that none of its pins are on."""
    have = {v for part in spec.get("parts", []) for v in (part.get("pins") or {}).values()}
    return [n for n in dict.fromkeys(m["provides"] + m["uses"]) if _signal(n) and n not in have]


def planned_problems(p, specs):
    """After merging: every planned signal net must be on a pin in each module that provides or uses it,
    and must reach at least two modules (a USB pair that only ever reaches the connector is not wired)."""
    out = []
    have = {name: {v for part in spec.get("parts", []) for v in (part.get("pins") or {}).values()}
            for name, spec in specs.items()}
    for m in p["modules"]:
        for n in planned_missing(m, specs.get(m["name"], {})):
            if not _mcu_function(n):                  # other one-sided nets are caught by the one-pin check
                continue
            role = "provide" if n in m["provides"] else "use"
            out.append(f"module {m['name']}: net {n} is planned for this module to {role}, but none of its pins "
                       f"is on it. Connect it (for an MCU, on a pin with that function)")
    for n in sorted({n for m in p["modules"] for n in m["provides"] + m["uses"] if _signal(n) and _mcu_function(n)}):
        mods = [name for name, nets in have.items() if n in nets]
        if len(mods) == 1:
            flagged = {x.split(":")[0][7:] for x in out if f"net {n} " in x}
            listed = [m["name"] for m in p["modules"] if n in m["provides"] + m["uses"] and m["name"] not in mods]
            if not listed and _mcu_function(n):           # e.g. USB_D+ only on the connector: the MCU must drive it
                listed = [m["name"] for m in p["modules"] if "MCU" in m["name"].upper() and m["name"] not in mods]
            for name in (x for x in listed if x not in flagged):
                out.append(f"module {name}: net {n} only reaches {mods[0]}; this module must connect it too")
    return out


# ---------------------------------------------------------------- MCU pin assignment

_NOT_GPIO = re.compile(r"^(NRST|RESET|BOOT\d?|VCAP\w*|VREF\w*|VBAT\w*|VDDA?\w*|PDR_ON)$", re.I)
_RESERVED_PINS = {"PA13", "PA14", "PA15", "PB3", "PB4", "PC14", "PC15", "PH0", "PH1"}   # SWD/JTAG, LSE, HSE


def module_symbols(m):
    """{part number: 'Lib:Symbol'} for the parts the plan gave this module."""
    out = {}
    for name in m.get("parts", []):
        status, sym, _ = lookup_part(name)
        if sym:
            out[name] = sym
    return out


def _mcu_of(m):
    from . import part_rules as PR
    for name, sym in module_symbols(m).items():
        if any(r.get("pinmux") for r in PR._rules_for(sym)):
            return sym
    return None


def assign_pins(sym, nets, extra=()):
    """Conflict-free MCU pin assignment. nets: planned nets of the MCU module.
    Returns ({net: (num, pin name)}, [nets with no possible pin], [free GPIO 'NAME(num)'], [gpio nets])."""
    from . import part_rules as PR
    info = PR._pin_info(sym)
    if not any(alts for _n, alts in info.values()):
        return {}, [], [], []
    func_nets = [n for n in dict.fromkeys(list(nets) + list(extra)) if PR.wanted_functions(n)]
    gpio_nets = [n for n in dict.fromkeys(nets) if _signal(n) and not PR.wanted_functions(n) and not _NOT_GPIO.match(n)]

    def cands(net, first_only):
        pats = PR.wanted_functions(net)
        for k, pat in enumerate(pats):
            c = [num for num, (nm, alts) in info.items() if any(fnmatch(a, pat) for a in alts + [nm])]
            if c and first_only:
                return c
            if not first_only and k == len(pats) - 1:
                return [num for num, (nm, alts) in info.items()
                        if any(fnmatch(a, w) for a in alts + [nm] for w in pats)]
        return []

    def match(first_only):
        cand = {n: cands(n, first_only) for n in func_nets}
        owner = {}

        def place(n, seen):
            for num in cand[n]:
                if num in seen:
                    continue
                seen.add(num)
                if num not in owner or place(owner[num], seen):
                    owner[num] = n
                    return True
            return False
        failed = [n for n in sorted(func_nets, key=lambda n: len(cand[n])) if not place(n, set())]
        return {n: num for num, n in owner.items()}, failed

    got, failed = match(True)                        # first-choice functions (QSPI bank 1, FDCAN, USART) ...
    if failed:
        got2, failed2 = match(False)                 # ... else any listed function
        if len(failed2) < len(failed):
            got, failed = got2, failed2
    used = set(got.values())
    free = sorted((num for num, (nm, _a) in info.items()
                   if re.match(r"^P[A-K]\d+$", nm) and nm not in _RESERVED_PINS and num not in used),
                  key=lambda num: (info[num][0][1], int(info[num][0][2:])))
    return ({n: (num, info[num][0]) for n, num in got.items()}, failed,
            [PR._pin_label(num, info[num][0]) for num in free], gpio_nets)


def pin_plan_text(m):
    """Prompt block with the computed pin assignment for an MCU module ('' when there is no MCU)."""
    sym = _mcu_of(m)
    if not sym:
        return "", {}
    text = (m.get("prompt") or "").upper()
    extra = ["SWDIO", "SWCLK", "HSE_IN", "HSE_OUT"]
    if "SWO" in text:
        extra.append("SWO")
    if "LSE" in text or "32.768" in text or "32,768" in text:
        extra += ["LSE_IN", "LSE_OUT"]
    _pm = BP.pin_map(BR.IDEA)   # plan-fix v1: the brief gives the pins
    if _pm:
        from . import part_rules as PR
        _info = PR._pin_info(sym)
        if BP.apply_pin_map({"pins": {}}, BR.IDEA, _info)[1]:
            log(f"[pins] {m['name']}: the brief's pin map does not match {sym}; not used")
        else:
            log(f"[pins] {m['name']}: {len(_pm)} pins taken from the brief's pin map")
            return ("PIN ASSIGNMENT from the design brief (put on the MCU exactly like this):\n"
                    + "\n".join(f"  {n} -> pin {k} ({_info[k][0]})" for k, n in _pm.items()),
                    {n: (k, _info[k][0]) for k, n in _pm.items()})
    got, failed, free, gpio = assign_pins(sym, m["provides"] + m["uses"], extra)
    if not got:
        return "", {}
    lines = [f"PIN ASSIGNMENT for {sym} (worked out from its alternate functions, conflict-free; use exactly these "
             f"pins and net names, validate_spec checks them):"]
    lines += [f"  {n} -> pin {num} ({nm})" for n, (num, nm) in got.items()]
    if gpio:
        lines.append(f"Plain GPIO nets ({', '.join(gpio)}) and LEDs/buttons go on free GPIO pins, e.g.: "
                     + " ".join(free[:24]))
    if failed:
        lines.append(f"No pin has the function for: {', '.join(failed)} (leave them out and say so).")
        log(f"[pins] {m['name']}: no pin with the function for {', '.join(failed)}")
    log(f"[pins] {m['name']}: {len(got)} function nets assigned on {sym}")
    return "\n".join(lines), got


# ---------------------------------------------------------------- module guards

SEARCH_BUDGET = 14            # search_parts calls per module before the agent is told to build with what it has
DATASHEET_MISSES = 2          # empty datasheet searches before datasheet searching is shut off


def _close_name(kind, lib, name):
    """Closest existing symbol/footprint name in lib (for a mistyped name), or None."""
    names = set()
    for flt in dict.fromkeys([name[:12], name[:8], name[:5]]):
        try:
            r = json.loads(A.call_parts_tool("browse_library",
                                             {"kind": kind, "lib": lib, "filter": flt, "limit": 100}))
            names.update(str(x.get("name")) for x in r.get("parts", []) if isinstance(x, dict))
        except Exception:
            pass
        if names and difflib.get_close_matches(name, names, 1, 0.85):
            break
    hit = difflib.get_close_matches(name, names, 1, 0.85)
    return hit[0] if hit else None


_FP_RE = re.compile(r"^(\S+) footprint (\S+?):(\S+) (?:was|is) not")
_SYM_RE = re.compile(r"^(\S+) symbol (\S+?):(\S+) (?:could not|was not|is not)")


def fix_names(spec, errors):
    """Correct mistyped footprint/symbol names in place (RJMG1BD03B8K1ANR -> RJMG1BD3B8K1ANR).
    Returns notes for the log; the caller re-runs the gate."""
    notes = []
    parts = {p.get("ref"): p for p in spec.get("parts", []) if isinstance(p, dict)}
    for e in errors:
        for rx, kind, field in ((_FP_RE, "footprint", "footprint"), (_SYM_RE, "symbol", "symbol")):
            mm = rx.match(str(e))
            if mm and mm.group(1) in parts:
                hit = BP.table_name(kind, mm.group(2), mm.group(3)) or _close_name(kind, mm.group(2), mm.group(3))   # plan-fix v1.1
                if hit and hit != mm.group(3):
                    parts[mm.group(1)][field] = f"{mm.group(2)}:{hit}"
                    _val = str(parts[mm.group(1)].get("value") or "")
                    if kind == "symbol" and _val != hit and difflib.SequenceMatcher(None, _val, hit).ratio() >= 0.85:
                        parts[mm.group(1)]["value"] = hit
                    notes.append(f"{mm.group(1)} {kind} {mm.group(3)} -> {hit}")
    return notes


def wire_dangling_to_mcu(merged, p):
    """After merging: a planned shared net that only reached a peripheral (IMU_CS, IMU_INT, RS485_RE...) because the
    MCU module named it differently or forgot it is put on a free MCU pin: a pin with the right function for a
    peripheral net (SPI1_MOSI), else a free GPIO. Returns merge notes."""
    from . import part_rules as PR
    mcu = next((part for part in merged.get("parts", [])
                if any(r.get("pinmux") for r in PR._rules_for(part.get("symbol") or ""))), None)
    if not mcu:
        return []
    info = PR._pin_info(mcu["symbol"])
    if not info:
        return []
    count = {}
    for part in merged.get("parts", []):
        for v in (part.get("pins") or {}).values():
            count[v] = count.get(v, 0) + 1
    planned = shared_nets(p)
    pins = mcu.setdefault("pins", {})
    mcu_nets = set(pins.values())
    notes = []
    for part in merged.get("parts", []):
        if part is mcu:
            continue
        for net in list((part.get("pins") or {}).values()):
            if count.get(net) != 1 or net in mcu_nets or net not in planned or not _signal(net):
                continue
            used = set(pins)

            def free(num):
                nm = info[num][0]
                return num not in used and re.match(r"^P[A-K]\d+$", nm) and nm not in _RESERVED_PINS
            want = PR.wanted_functions(net)
            if want:
                cand = [num for num, (nm, alts) in info.items()
                        if free(num) and any(fnmatch(a, w) for a in alts + [nm] for w in want)]
            else:
                cand = sorted((num for num in info if free(num)),
                              key=lambda num: (len(info[num][1]), info[num][0]))   # pins with fewest functions first
            if not cand:
                notes.append(f"net {net} only reaches {part.get('ref')} and no free {mcu['ref']} pin fits it")
                continue
            pins[cand[0]] = net
            mcu_nets.add(net)
            count[net] = 2
            notes.append(f"connected net {net} ({part.get('ref')}) to {mcu['ref']} pin {cand[0]} "
                         f"({info[cand[0]][0]}){' - ' + want[0] if want else ', free GPIO'}: the MCU module had left it out")
    return notes


def drop_pull_only_gpio(merged):
    """After merging: an MCU GPIO net whose only other parts are pull resistors/caps to a logic rail or GND (a planned
    'QSPI_INT' for a flash with no interrupt, 'IMU_RESET' for an IMU with no reset pin) is removed with its passives."""
    from . import part_rules as PR
    parts = merged.get("parts", [])
    on = {}
    for part in parts:
        for num, v in (part.get("pins") or {}).items():
            on.setdefault(v, []).append((part, num))
    notes, drop = [], set()
    for part in parts:
        if not any(r.get("pinmux") for r in PR._rules_for(part.get("symbol") or "")):
            continue
        for num, net in list((part.get("pins") or {}).items()):
            if not _signal(net) or PR.wanted_functions(net) or _NOT_GPIO.match(net):
                continue
            if BP.is_given(part):   # plan-fix v1.5
                continue
            others = [(q, n) for q, n in on.get(net, []) if q is not part]
            if not others:
                continue
            junk = []
            for q, _n in others:
                qn = list((q.get("pins") or {}).values())
                ref = str(q.get("ref", "")).upper()
                other = (qn[1] if qn[0] == net else qn[0]) if len(qn) == 2 else None
                if ref[:1] in ("R", "C") and other and (other.upper().startswith("GND") or
                                                        (PR._volts(other) is not None and PR._volts(other) <= 3.6)):
                    junk.append(q)
                else:
                    junk = None
                    break
            if junk:
                del part["pins"][num]
                drop.update(id(q) for q in junk)
                notes.append(f"removed net {net}: {part.get('ref')} pin {num} only went to "
                             f"{', '.join(str(q.get('ref')) for q in junk)} (pull to a rail) - no part uses it")
    if drop:
        merged["parts"] = [q for q in parts if id(q) not in drop]
    return notes


_VRATING = re.compile(r"(\d+(?:\.\d+)?)\s*V\b", re.I)


def vin_max(idea):
    """Highest input voltage named in the request ('12-48 V', '9 to 36V'), or None."""
    vals = [float(m.group(2)) for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*V\b", idea or "")]
    return max(vals) if vals else None


def board_problems(merged, vmax=None):
    """Checks that need the whole board: capacitor voltage ratings against the rail voltage (input rails from the
    request), and resistor dividers into MCU pins (a 5 V sense divider must land between 2.0 and 3.6 V)."""
    from . import part_rules as PR
    out = []

    rails = BP.rail_volts(BR.IDEA)   # plan-fix v1

    def volts(net):
        if net in rails:
            return rails[net]
        v = PR._volts(net)
        if re.search(r"SENSE|SNS|ADC|DIV", net or "", re.I):   # a measuring net is not the rail itself
            return v
        if v is None and vmax and re.match(r"^(VIN|VBAT|VSYS|VSUP|VIN_PROT|VPWR)", net or "", re.I):
            v = vmax
        return v
    for part in merged.get("parts", []):
        ref = str(part.get("ref", ""))
        if not ref.upper().startswith("C"):
            continue
        m = _VRATING.search(str(part.get("value", "")))
        nets = [n for n in (part.get("pins") or {}).values() if n and not n.upper().startswith("GND")]
        if not nets:
            continue
        v = max((volts(n) or 0) for n in nets)
        if not m:
            if v > 10:
                out.append(f"{ref} ({part.get('value')}) sits on {', '.join(nets)} which reaches {v:g} V - put the voltage "
                           f"rating in its value (e.g. \"{part.get('value')} {50 if v <= 36 else 100}V\")")
            continue
        if v and float(m.group(1)) < 1.25 * v:
            out.append(f"{ref} ({part.get('value')}) sits on {', '.join(nets)} which reaches {v:g} V - use a capacitor "
                       f"rated at least {int(-(-1.25 * v // 1))} V (e.g. {50 if v <= 36 else 100} V)")
    for part in merged.get("parts", []):                  # half of a dual MOSFET as a power switch
        ref = str(part.get("ref", ""))
        if not ref.upper().startswith("Q"):
            continue
        pmap = PR._pin_map(part.get("symbol") or "")
        names = {num: nm.upper() for num, nm in pmap.items()}
        if {"G1", "G2"} <= set(names.values()):
            used = {names.get(str(k)) for k, v in (part.get("pins") or {}).items() if v}
            if ("G1" in used) != ("G2" in used):
                out.append(f"{ref} ({part.get('value') or part.get('symbol')}): only one half of a dual MOSFET is used as a "
                           f"power switch - use a single N-MOSFET rated for the input voltage and the full load current")
    for part in merged.get("parts", []):
        if not any(r.get("pinmux") for r in PR._rules_for(part.get("symbol") or "")):
            continue
        for num, net in (part.get("pins") or {}).items():
            rs = PR._r_other_ends(net, merged.get("parts", []))
            top = [(r, PR._ohms(v), o) for r, v, o in rs if (volts(o) or 0) > 3.6]
            bot = [(r, PR._ohms(v), o) for r, v, o in rs if o.upper().startswith("GND")]
            if len(top) == 1 and len(bot) == 1 and top[0][1] and bot[0][1]:
                vin = volts(top[0][2])
                vout = vin * bot[0][1] / (top[0][1] + bot[0][1])
                if vout > 3.6 or vout < 2.0:
                    out.append(f"{top[0][0]}: the divider {top[0][0]}/{bot[0][0]} from {top[0][2]} into {part.get('ref')} pin {num} (net {net}) "
                               f"gives {vout:.2f} V - " + ("over the 3.6 V pin limit" if vout > 3.6 else
                               "too low to read as a logic high (needs 2.0-3.6 V, e.g. 10k top / 20k bottom from 5 V)"))
    return out


def drop_dangling_gpio(merged):
    """After merging: an MCU pin whose net reaches no other pin and is a plain GPIO net (BME280_INT for a sensor
    with no INT pin, ETH_RXD2 on an RMII board...) is left unconnected instead of blocking the save.
    Peripheral-function nets (SPI1_MOSI, USB_D+...) are kept, so a module that really forgot one is still sent back."""
    from . import part_rules as PR
    count = {}
    for part in merged.get("parts", []):
        for v in (part.get("pins") or {}).values():
            count[v] = count.get(v, 0) + 1
    notes = []
    for part in merged.get("parts", []):
        if not any(r.get("pinmux") for r in PR._rules_for(part.get("symbol") or "")):
            continue
        pins = part.get("pins") or {}
        for num, net in list(pins.items()):
            if count.get(net) == 1 and _signal(net) and not PR.wanted_functions(net) and not _NOT_GPIO.match(net):
                del pins[num]
                notes.append(f"left {part.get('ref')} pin {num} unconnected: net {net} reaches no other part")
    return notes


def run_module(p, m, k, model, feedback=None, done=None):
    """Design one module with the normal agent loop; returns its spec or None.
    Nets exempt from the one-pin check meanwhile: the planned shared nets plus every net already used by
    the modules designed so far (an interface the planner forgot still lines up)."""
    sink = []
    A.MODULE_SINK = sink
    shared = shared_nets(p)
    for name, spec in (done or {}).items():
        if name != m["name"]:
            for part in spec.get("parts", []):
                shared.update(v for v in (part.get("pins") or {}).values() if v)
    A.MODULE_SHARED = shared
    gate = A.save_gate
    pin_text, pins = pin_plan_text(m)

    def module_gate(spec):                            # validate_spec / save_project also check the planned nets
        if pins and BP.pin_map(BR.IDEA):   # plan-fix v1
            from . import part_rules as PR
            for part in spec.get("parts", []):
                if part.get("symbol") == _mcu_of(m):
                    moved, bad = BP.apply_pin_map(part, BR.IDEA, PR._pin_info(part["symbol"]))
                    if moved:
                        log(f"[pins] {m['name']}: put on the brief's pins: {'; '.join(moved)}")
        errs = list(gate(spec))
        fixed = fix_names(spec, errs)
        if fixed:
            log(f"[module] {m['name']}: corrected names {'; '.join(fixed)}")
            errs = list(gate(spec))
        out = []
        for e in errs:
            mm = re.search(r"net (\S+) is on pin", str(e))
            if mm and mm.group(1) in pins:
                num, nm = pins[mm.group(1)]
                e = f"{e} - the pin assignment for this board puts it on pin {num} ({nm})"
            out.append(e)
        if _mcu_of(m):                                # an MCU module must put every planned peripheral net on a pin
            out += [f"net {n} is planned for this module (shared with the other modules) but no pin is on it: "
                    f"connect it" + (f" to pin {pins[n][0]} ({pins[n][1]})" if n in pins else " to the right pin")
                    for n in planned_missing(m, spec) if _mcu_function(n)]
        if p.get("exact"):   # plan-fix v1
            out += [x for x in BP.module_problems(m, spec, module_symbols(m)) if x.split(" is planned")[0]
                    not in {str(o).split(" is planned")[0] for o in out}]
        return out

    tool = A.call_parts_tool
    count = {"search": 0, "ds_miss": 0}

    def module_tool(name, args):                      # keep a module from wandering
        if name in ("create_symbol", "create_footprint", "save_part"):
            return json.dumps({"error": "Do not create library parts while designing a module. Use a library part; "
                                        "if a part is in no library, leave it out and name it as missing in your summary."})
        if name == "search_parts":
            count["search"] += 1
            if count["search"] > SEARCH_BUDGET:
                return json.dumps({"error": f"search budget for this module used up ({SEARCH_BUDGET} searches). "
                                            "Build the spec with the parts you have found and call validate_spec."})
            if (args or {}).get("kind") == "datasheet" and count["ds_miss"] >= DATASHEET_MISSES:
                return json.dumps({"error": "No datasheets are indexed for these parts - stop searching for them and "
                                            "use the pin names from get_part_source."})
        r = tool(name, args)
        if name == "search_parts" and (args or {}).get("kind") == "datasheet" and '"datasheets_total": 0' in str(r):
            count["ds_miss"] += 1
        return r

    A.save_gate = module_gate
    A.call_parts_tool = module_tool
    try:
        summary = A._single_agent_loop(_module_prompt(p, m, k, feedback, pin_text), model)
    except Exception as e:  # a model-server timeout or crash fails this module, not the whole run
        summary = f"module run stopped: {type(e).__name__}: {e}"
        log(f"[module] {m['name']}: {summary[:300]}")
    finally:
        A.save_gate = gate
        A.call_parts_tool = tool
        A.MODULE_SINK = None
        A.MODULE_SHARED = set()
    if not sink:
        log(f"[module] {m['name']}: no spec handed in ({str(summary)[:200]})")
        return None
    spec = sink[-1]
    for part in spec.get("parts", []):
        part["module"] = m["name"]
    return spec


# ---------------------------------------------------------------- 3. merge

_REF_RE = re.compile(r"^([A-Za-z#_]+)(\d+)$")
# Supply rails that may join modules even if the plan did not list them. Not "VTCXO", "VR_PA", ...
RAIL_RE = re.compile(r"^(GND\w*|AGND|DGND|\+?\d+V\d*\w*|VBUS\w*|VBAT\w*|VIN\w*|VCC\w*|VDD\w*|VSYS\w*)$")


def _prefix(net):
    return net.rsplit("_", 1)[0] if "_" in net else ""


def _token(net):
    return net.rsplit("_", 1)[-1]


def unify_interfaces(p, specs, notes):
    """Join interface nets that two modules named differently (e.g. MCU 'RFA_NSS', radio 'SPI1_NSS').

    Only nets with ONE pin in the whole design are candidates. Two of them, in different modules, are the
    same signal when they end in the same word (NSS, BUSY, NRESET, DIO9...) and each one's prefix is
    used elsewhere in the other module (the radio also has RFA_BUSY; the MCU also has SPI1_SCK). A pair
    is joined only when it is the best, unambiguous match for both nets. The planned name wins."""
    count, mods_of, nets_in = {}, {}, {}
    for mname, spec in specs.items():
        for part in spec.get("parts", []):
            for net in (part.get("pins") or {}).values():
                if not net:
                    continue
                count[net] = count.get(net, 0) + 1
                mods_of.setdefault(net, set()).add(mname)
                nets_in.setdefault(mname, set()).add(net)
    single = {n: next(iter(m)) for n, m in mods_of.items() if count[n] == 1 and len(m) == 1 and not RAIL_RE.match(n)}
    prefixes = {m: {_prefix(n) for n in nets} - {""} for m, nets in nets_in.items()}
    provided = {n for m in p["modules"] for n in m["provides"]}
    planned = shared_nets(p)
    pairs = []
    names = sorted(single)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ma, mb = single[a], single[b]
            if ma == mb or _token(a) != _token(b) or not _prefix(a) or not _prefix(b):
                continue
            score = (_prefix(b) in prefixes[ma]) + (_prefix(a) in prefixes[mb])
            if score:
                pairs.append((score, a, b))
    best = {}
    for score, a, b in pairs:
        for n in (a, b):
            best[n] = max(best.get(n, 0), score)
    renames, used = {}, set()
    for score, a, b in sorted(pairs, key=lambda t: -t[0]):
        if a in used or b in used or score < best[a] or score < best[b]:
            continue
        ties = [t for t in pairs if t[0] == score and (a in t[1:] or b in t[1:])]
        if len(ties) > 1:
            continue                                      # ambiguous: leave it for the module feedback
        keep, drop = (a, b) if (a in planned, a in provided) >= (b in planned, b in provided) else (b, a)
        renames[(single[drop], drop)] = keep
        used |= {a, b}
        notes.append(f"joined {drop} ({single[drop]}) to {keep} ({single[keep]}): same signal, two names")
    if not renames:
        return specs
    out = {}
    for mname, spec in specs.items():
        spec = dict(spec)
        spec["parts"] = [dict(part, pins={k: renames.get((mname, v), v) for k, v in (part.get("pins") or {}).items()})
                         for part in spec.get("parts", [])]
        out[mname] = spec
    return out


def merge(p, specs):
    """specs: {module name: spec}. Returns (merged spec, notes)."""
    shared = shared_nets(p)
    notes = []
    specs = unify_interfaces(p, specs, notes)
    rail = RAIL_RE
    # A net name used in more than one module but not planned as shared:
    #  - supply rails (3V3, 5V0, GND...) and interface stubs (one pin in some module) are joined;
    #  - a net that is complete inside every module (e.g. each module's own OSC_IN) is private and is
    #    split, prefixed with the module name, so unrelated circuits never short together.
    users, local = {}, {}
    for mname, spec in specs.items():
        for part in spec.get("parts", []):
            for net in (part.get("pins") or {}).values():
                users.setdefault(net, set()).add(mname)
                local[(mname, net)] = local.get((mname, net), 0) + 1
    rename = {}
    for net, mods in users.items():
        if net in shared or len(mods) < 2:
            continue
        if rail.match(net):
            notes.append(f"net {net} is used by {', '.join(sorted(mods))} but was not planned as shared; kept as one net")
            continue
        if any(local[(m, net)] < 2 for m in mods):
            notes.append(f"net {net} links {', '.join(sorted(mods))} (not in the plan, joined as an interface)")
            continue
        for mname in mods:
            rename[(mname, net)] = f"{mname}_{net}"
        notes.append(f"net {net} appears in {', '.join(sorted(mods))}; kept separate as "
                     + ", ".join(f"{mn}_{net}" for mn in sorted(mods)))
    parts, used = [], set()
    for mname, spec in specs.items():
        base = next((m["ref_base"] for m in p["modules"] if m["name"] == mname), 0)
        for part in spec.get("parts", []):
            part = dict(part)
            part["pins"] = {k: rename.get((mname, v), v) for k, v in (part.get("pins") or {}).items()}
            ref = str(part.get("ref", ""))
            if ref in used:
                mt = _REF_RE.match(ref)
                prefix = mt.group(1) if mt else "X"
                n = base + 1
                while f"{prefix}{n}" in used:
                    n += 1
                notes.append(f"{mname}: {ref} renamed {prefix}{n} (ref already used)")
                ref = f"{prefix}{n}"
                part["ref"] = ref
            used.add(ref)
            parts.append(part)
    merged = {"name": p["name"],
              "description": f"{p['name']}: " + ", ".join(m["name"] for m in p["modules"]),
              "board": p.get("board") or {}, "parts": parts}
    return merged, notes


def _module_of_problem(problem, merged, p):
    """Which modules a merged-design problem belongs to (by ref, or by net: modules using it or planned to)."""
    mm = re.match(r"^module (\S+): ", str(problem))
    if mm:
        return {mm.group(1)}
    ref_mod = {part["ref"]: part.get("module") for part in merged["parts"]}
    m = re.match(r"^([A-Za-z#_]+\d+)\b", str(problem))
    if m and m.group(1) in ref_mod:
        mods = {ref_mod[m.group(1)]}
        r2 = re.search(r"reaches (\S+) pin", str(problem))      # a pin-function problem: the MCU module may move the pin
        if r2 and r2.group(1) in ref_mod:
            mods.add(ref_mod[r2.group(1)])
        return mods
    n = re.match(r"^net (\S+) ", str(problem))
    if n:
        net = n.group(1)
        mods = {part.get("module") for part in merged["parts"] if net in (part.get("pins") or {}).values()}
        mods |= {mm["name"] for mm in p["modules"] if net in mm["provides"] or net in mm["uses"]}
        return mods
    return set()


# ---------------------------------------------------------------- 4/5. check + save

def _save(merged):
    """Save through the normal save_project path. NAS errors come back as text or as exceptions:
    a timeout is retried (20 s, 40 s, 60 s), a name clash moves on to -v2, -v3..."""
    name = merged["name"]
    res = ""
    for k in range(1, 100):
        merged["name"] = name if k == 1 else f"{name}-v{k}"
        for attempt in range(1):   # plan-fix v1.6.6: core.store repeats a failed copy, the board is never built twice
            try:
                res = A.run_tool("save_project", {"spec": merged})
            except Exception as e:  # core.smb raises RuntimeError on any NAS error
                res = json.dumps({"error": f"{type(e).__name__}: {e}"})
            if ("TIMEOUT" in str(res).upper() or "timed out" in str(res)) and attempt < 0:
                log(f"[save] NAS timed out; retrying in {20 * (attempt + 1)} s")
                time.sleep(20 * (attempt + 1))
                continue
            break
        if "COLLISION" not in str(res) and "already exists" not in str(res):
            return merged["name"], res
        log(f"[save] {merged['name']} already exists on the NAS; trying the next version")
    return merged["name"], res


def design(idea, model):
    t0 = time.time()
    _ans = part_step.answer_pending(idea, A.call_parts_tool, log, lookup_part,   # part_maker v1.5
                                    lambda n: _LOOKUP.pop(n.strip().upper(), None))
    if _ans is not None:   # this prompt answered a part question
        if _ans.get("message"):
            return _ans["message"]
        idea = _ans["idea"]
    _idea_asked = idea.replace(FRESH_FLAG, "").strip()   # part_maker v1.5: resumed after an answer
    allow_missing = ALLOW_MISSING_FLAG in idea or os.environ.get("KICAD_AGENT_ALLOW_MISSING") == "1"
    idea = idea.replace(ALLOW_MISSING_FLAG, "").strip()
    make_parts = part_step.enabled(idea)   # part_maker v1.2
    A.EXTRA_OUTPUT_FILES.clear()
    idea = idea.replace(part_step.NO_MAKE_FLAG, "").strip()
    fresh = FRESH_FLAG in idea
    idea = idea.replace(FRESH_FLAG, "").strip()
    BR.set_idea(idea)   # agent-rules v1
    rdir = _run_dir(idea)
    if fresh and os.path.isdir(rdir):
        import shutil
        shutil.rmtree(rdir, ignore_errors=True)
    fetch_prompt_datasheets(idea)
    p = None if fresh else _cache_load(rdir, "plan")
    if p:
        log(f"[cache] resuming: plan and finished modules from {rdir} (add {FRESH_FLAG} to start over)")
    else:
        try:
            log("[plan] reading the brief")   # plan-fix v1.9
            p = plan(idea)
        except ValueError as e:   # plan-fix v1: the brief's own module table is wrong
            return f"Stopped: the module plan in the brief can't be used: {e}."
        if p:
            _cache_save(rdir, "plan", p)
    if make_parts and not (p or {}).get("exact"):   # plan-fix v1; part_maker v1.9.3: pick real parts for functions without a part number (plan or not)
        _pk = part_step.pick_parts(p if p is not None else {"modules": [{"name": "design", "prompt": idea,
                                   "parts": []}]}, idea, rdir, log, A.call_parts_tool, lookup_part,
                                   lambda n: _LOOKUP.pop(n.strip().upper(), None), vin_hint=vin_max(idea))
        if _pk.get("changed"):
            if p is not None:
                _cache_save(rdir, "plan", p)
            if p is None or len(p["modules"]) <= 1:   # designed in one piece from the prompt text
                idea = idea + "\n" + _pk["note"]
        if _pk.get("md"):
            A.EXTRA_OUTPUT_FILES["picked_parts.md"] = _pk["md"]
        if _pk.get("stop"):
            return _pk["stop"]
    if p is None and len(idea) > ONE_PIECE_LIMIT:   # plan-fix v1
        return ("Stopped: the design could not be split into modules, and it is too large to design in one piece. "
                "Nothing was designed or saved. Run the same prompt again, or add a module plan table to the brief.")
    if p is not None:
        idea = part_step.refs.resolve(p, idea, part_step._load_answers(rdir), log)   # plan-fix v1.16: J1 -> its part number
        BR.set_idea(idea)
        log("[parts] looking up every named part in the libraries")   # plan-fix v1.9
        lines, missing = check_parts(p)
        for l in lines:
            log(f"[parts] {l}")
        if missing and make_parts:   # part_maker v1.4: make missing parts from their datasheets
            still, made, md, swaps = part_step.make_missing(
                missing, rdir, log, A.call_parts_tool, lookup_part,
                lambda n: _LOOKUP.pop(n.strip().upper(), None), hints=part_step.footprint_hints(idea))
            if swaps:   # part_maker v1.4: swaps / left-out parts
                part_step.apply_swaps(p, swaps, log)
                idea = part_step.swap_text(idea, swaps)   # part_maker v1.5: one-module designs use the prompt
                _cache_save(rdir, "plan", p)
            idea = part_step.refs.with_rows(idea)   # plan-fix v1.16: fuses, headers and holders from the libraries
            BR.set_idea(idea)
            if md:
                A.EXTRA_OUTPUT_FILES["generated_parts.md"] = md
            lines, missing = check_parts(p)
            for l in lines:
                log(f"[parts] {l}")
            if still and not allow_missing:
                return part_step.ask(made, still, missing_parts_message(p, lines, missing), _idea_asked, rdir)
        if missing and not allow_missing:
            return missing_parts_message(p, lines, missing)
    if p is None or len(p["modules"]) <= 1:
        if p:
            log(f"[plan] fits in one module; designing it directly")
        return A._single_agent_loop(idea, model)

    log(f"[plan] {p['name']}: {len(p['modules'])} modules, shared nets: {', '.join(sorted(shared_nets(p)))}")
    for k, m in enumerate(p["modules"]):
        log(f"[plan]   {k + 1}. {m['name']} (refs {m['ref_base'] + 1}+): {m['prompt'][:160]}")

    specs, checked = {}, set()
    feedback, merged, notes = {}, None, []
    try:   # plan-fix v1.3
        given = BP.given_modules(idea) if p.get("exact") else {}
        _bad = BP.check_given(given, p, A.symbol_pins) if given else []
    except ValueError as e:
        given, _bad = {}, [str(e)]
    if _bad:
        return "Stopped: the connection table in the brief can't be used:\n- " + "\n- ".join(_bad[:20])
    if not fresh:
        for m in p["modules"]:
            if m.get("copy_of") or m["name"] in given:   # plan-fix v1: made again from its source
                continue
            cached = _cache_load(rdir, f"module-{m['name']}")
            if cached:
                specs[m["name"]] = cached.get("spec")
                checked |= set(cached.get("checked", []))
                log(f"[cache] {m['name']}: reusing {len(specs[m['name']].get('parts', []))} parts from the last run")
    for name, parts in given.items():   # plan-fix v1.3
        specs[name] = {"name": p["name"], "description": f"{name}: connections given in the brief", "parts": parts}
        checked |= {q[f].partition(":")[2].lower() for q in parts for f in ("symbol", "footprint")}
        log(f"[module] {name}: {len(parts)} parts, built from the connections in the brief")
    for attempt in range(MODULE_RETRIES + 1):
        last = attempt == MODULE_RETRIES
        todo = [m for m in p["modules"] if (m["name"] not in specs or m["name"] in feedback)
                and not m.get("copy_of")]   # plan-fix v1
        for m in todo:
            k = p["modules"].index(m)
            redo = m["name"] in feedback
            log(f"[module] {k + 1}/{len(p['modules'])} {m['name']}" + (" (redo)" if redo else ""))
            spec = run_module(p, m, k, model, feedback.get(m["name"]), specs)
            checked |= set(A.CHECKED)
            if spec:
                specs[m["name"]] = spec
                _cache_save(rdir, f"module-{m['name']}", {"spec": spec, "checked": sorted(checked)})
                log(f"[module] {m['name']}: {len(spec.get('parts', []))} parts")
        for m in p["modules"]:   # plan-fix v1: channel copies
            if m.get("copy_of") in specs:
                src = next(x for x in p["modules"] if x["name"] == m["copy_of"])
                specs[m["name"]] = BP.copy_module(m, specs[src["name"]], src, shared_nets(p), RAIL_RE.match)
                log(f"[module] {m['name']}: {len(specs[m['name']].get('parts', []))} parts, copied from {src['name']}")
        missing = [m["name"] for m in p["modules"] if m["name"] not in specs and not m.get("copy_of")]
        feedback = {}
        if missing:
            if last:
                break
            for name in missing:
                feedback[name] = ["The module was not handed in last time: keep it to the parts named in its prompt, "
                                  "fix the validate_spec errors, then call save_project."]
            continue
        ordered = {m["name"]: specs[m["name"]] for m in p["modules"]}
        log(f"[merge] joining {len(ordered)} modules and checking every pin against its symbol")   # plan-fix v1.9
        merged, notes = merge(p, ordered)
        notes += wire_dangling_to_mcu(merged, p)
        notes += drop_dangling_gpio(merged)
        notes += drop_pull_only_gpio(merged)
        _bn, _bp = BR.apply(merged, checked)   # agent-rules v1
        notes += _bn
        for n in notes:
            log(f"[merge] {n}")
        A.CHECKED.clear()
        A.CHECKED.update(checked)
        problems = A.save_gate(merged) + planned_problems(p, ordered) + board_problems(merged, vin_max(idea)) + _bp
        log(f"[merge] {len(merged['parts'])} parts, {len(problems)} problem(s) in the combined design")
        if not problems or last:
            break
        dangling = sorted({m.group(1) for m in (re.match(r"^net (\S+) has only one pin", str(x)) for x in problems) if m})
        for prob in problems:
            msg = str(prob)
            mm = re.match(r"^net (\S+) has only one pin", msg)
            if mm and len(dangling) > 1:
                msg += (" - other unconnected nets in the combined design: "
                        + ", ".join(d for d in dangling if d != mm.group(1))
                        + ". If one of them is the same signal, use that exact name.")
            _src = {m["name"]: m["copy_of"] for m in p["modules"] if m.get("copy_of")}   # plan-fix v1
            for mname in _module_of_problem(prob, merged, p):
                if mname in _src:                     # fixed in the module it was copied from
                    if any(_src[mname] == x for x in _module_of_problem(prob, merged, p)):
                        continue
                    feedback.setdefault(_src[mname], []).append(f"{msg} (seen in {mname}, the copy of this module)")
                    continue
                feedback.setdefault(mname, []).append(msg)
        for mname in [n for n in feedback if n in given]:   # plan-fix v1.3: the model never changes these
            log(f"[merge] {mname} is given in the brief, left as it is: {'; '.join(feedback.pop(mname)[:5])}")
        if not feedback:
            break
        for mname, probs in feedback.items():
            log(f"[merge] {mname} will be redesigned for: {'; '.join(probs[:5])}")

    missing = [m["name"] for m in p["modules"] if m["name"] not in specs]
    if missing or merged is None:
        return (f"Stopped: module(s) {', '.join(missing)} could not be designed. "
                f"The {len(specs)} finished module(s) are kept in {rdir}: run the SAME prompt again to resume "
                f"(only the missing modules are designed), or add {FRESH_FLAG} to start over.")

    problems = (A.save_gate(merged) + planned_problems(p, {m["name"]: specs[m["name"]] for m in p["modules"]})
                + board_problems(merged, vin_max(idea)) + BR.apply(merged, A.CHECKED)[1])   # agent-rules v1
    if problems:
        log(f"[merge] {len(problems)} problem(s) remain: " + "; ".join(problems[:10]))
    saved_name, res = _save(merged)
    mins = (time.time() - t0) / 60
    ok = '"error"' not in str(res)
    if not ok:                                         # keep the merged design so nothing is lost
        dump = os.path.join(os.path.expanduser("~"), "kicad-agent", "failed", f"{merged['name']}.json")
        os.makedirs(os.path.dirname(dump), exist_ok=True)
        with open(dump, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=1)
    lines = [f"Designed {p['name']} in {len(p['modules'])} modules ({mins:.0f} min), {len(merged['parts'])} parts.",
             (f"Saved as {saved_name}: {str(res)[:600]}" if ok else
              f"NOT SAVED - the combined design still has problems: {str(res)[:600]}\n"
              f"The merged spec was written to {dump} for inspection."),
             "", "Modules:"]
    from .whole_check import LAST as _checks   # plan-fix v1.11
    if ok and _checks:
        lines[-2:-2] = ["", "Checks of the whole circuit (nothing was changed, look before you order):"] + [f"- {x[:1200]}" for x in _checks]
    for m in p["modules"]:
        n = sum(1 for part in merged["parts"] if part.get("module") == m["name"])
        lines.append(f"- {m['name']}: {n} parts - {m['prompt'][:120]}")
    if notes:
        lines += ["", "Merge notes:"] + [f"- {n}" for n in notes[:20]]
    if problems:
        lines += ["", f"Problems still in the combined design ({len(problems)}):"] + [f"- {x}" for x in problems[:25]]
    return "\n".join(lines)
