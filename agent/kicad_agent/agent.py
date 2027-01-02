"""Agent loop: turns an idea into a validated spec and stores it on the NAS.

Runs on LLM-Machine next to llama-server (127.0.0.1:8090). KiCad steps run on
the Pi over SSH in later phases.
"""
import json
import os
import re
import sys

import httpx

from .core import classify_nets, save_project, validate_spec
from .parts_mcp import call_parts_tool, list_parts_tools

LLAMA_URL = os.environ.get("LLAMA_URL", "http://127.0.0.1:8090")
LLAMA_KEY = os.environ.get("LLAMA_API_KEY", "")
MAX_ROUNDS = 35
EXTRA_OUTPUT_FILES: dict = {}   # part_maker v1.2: file name -> text, written into the project at save
REPEATS: dict = {}

SYSTEM = (
    "You design PCB schematics. Turn the user's idea into a spec by calling tools. "
    "Build the spec as JSON with name, description and parts. The name must use only letters, "
    "digits, hyphens or underscores, with no spaces or periods, for example buck-3v3-led. "
    "Each part needs ref, value, symbol (Library:Name), footprint (Library:Name), module, and pins "
    "(pin number to net name). Use only the tools. "
    "Parts workflow: for each part, call search_parts with its function, such as 'LDO 3.3V SOT-223' "
    "or 'temperature sensor I2C'. Use at most two searches per part. Pick the best symbol from the "
    "results and use its exact name, library and footprint. Datasheet tools are optional: skip them if "
    "they return errors or nothing. If two searches find no fit for a part, call create_symbol with save "
    "set to true, and create_footprint with save set to true if the footprint is missing, then use the new "
    "names. Never invent pin numbers or footprints. Before wiring a part, call get_part_source for its symbol and "
    "take pin numbers from the PINS table at the top of the result. Connect every ground, supply and power_in pin, "
    "and put pins that share a name (for example the four GND or four VBUS pins of a USB-C connector) on the same net. Call validate_spec before save_project, and fix any "
    "errors it reports. Single-pin nets are not allowed. "
    "If the user gives a board size and layer count, add board to the spec, for example "
    "\"board\": {\"width_mm\": 50, \"height_mm\": 30, \"layers\": 2}; save_project then also builds "
    "the PCB with parts placed for the user to route. If the user did not give both, leave board out "
    "and, in your final answer, ask for the board size and layer count. Report the pcb result from "
    "save_project in your final answer. "
    "If the user asks for the PCB of a design that is already saved, do not design it again: call "
    "list_projects, pick the matching name, then call build_pcb with the size and layer count they gave. "
    "If they did not give both, ask for them instead of guessing."
)

TOOLS = [
    {"type": "function", "function": {
        "name": "validate_spec",
        "description": "Check a KiCad spec. Returns a list of errors; an empty list means it is valid.",
        "parameters": {"type": "object", "properties": {"spec": {"type": "object"}},
                       "required": ["spec"]}}},
    {"type": "function", "function": {
        "name": "classify_nets",
        "description": "Show how each net will be drawn (power, label, or wire) and any warnings.",
        "parameters": {"type": "object", "properties": {"spec": {"type": "object"}},
                       "required": ["spec"]}}},
    {"type": "function", "function": {
        "name": "save_project",
        "description": "Save a valid spec and its net plan to the NAS project folder.",
        "parameters": {"type": "object", "properties": {"spec": {"type": "object"}},
                       "required": ["spec"]}}},
    {"type": "function", "function": {
        "name": "list_projects",
        "description": "List the names of designs already saved.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "build_pcb",
        "description": ("Build the PCB for a design that is already saved: footprints, nets, placement and "
                        "outline for the user to route, then update the NAS and Forgejo. "
                        "Use the exact saved project name from list_projects."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "width_mm": {"type": "number"},
            "height_mm": {"type": "number"},
            "layers": {"type": "integer"}},
            "required": ["name", "width_mm", "height_mm", "layers"]}}},
]


ACTIVE_TOOLS = list(TOOLS)
PARTS_NAMES: set = set()
PARTS_OUTPUT_LIMIT = 8000
# Lowercase search queries and created part names from the current run.
CHECKED: set = set()
# Times each normalized search query has run in the current run. Capped at two.
SEARCH_COUNTS: dict = {}
MAX_SAME_SEARCH = 2
# Failures per parts tool in the current run. A tool that fails twice is turned off.
TOOL_ERRORS: dict = {}
MAX_TOOL_ERRORS = 2
# Not offered to the agent: downloads from the web. It works from the libraries and saved datasheets.
SKIP_TOOLS = {"fetch_datasheet", "make_part", "make_part_status", "part_decisions", "review_part", "find_parts"}   # part_maker: planner-only tools
# Steps left when the agent is told to stop searching and save.
WRAP_UP_AT = 8


PIN_NAME_RE = re.compile(r'\(name "([^"]*)"')
PIN_NUM_RE = re.compile(r'\(number "([^"]+)"')
GROUND_NAME_RE = re.compile(r"^(GND\w*|\w*GND|VSS\w*|VEE|0V)$", re.IGNORECASE)
SUPPLY_NAME_RE = re.compile(r"^(VBUS|VCC\w*|VDD\w*|VIN|V\+|VBAT|VS\+?)$", re.IGNORECASE)
NO_CONNECT_NAME_RE = re.compile(r"^(NC|DNC|N\.C\.?|~|)$", re.IGNORECASE)


def symbol_pins(lib_id: str, depth: int = 0):
    """Pin number -> (name, electrical type) for a library symbol, following extends.

    Returns None when the symbol can't be read, so the caller can flag it.
    """
    lib, _, name = lib_id.partition(":")
    try:
        data = json.loads(call_parts_tool("get_part_source", {"kind": "symbol", "lib": lib, "name": name, "full": True}))
    except (ValueError, RuntimeError):
        return None
    src = data.get("source") or ""
    if not src:
        return None
    pins = {}
    for block in src.split("(pin ")[1:]:
        num, pname = PIN_NUM_RE.search(block), PIN_NAME_RE.search(block)
        if num:
            pins.setdefault(num.group(1), (pname.group(1) if pname else "", block.split(None, 1)[0]))
    base = re.search(r'\(extends "([^"]+)"', src)
    if base and depth < 3:
        for num, info in (symbol_pins(f"{lib}:{base.group(1)}", depth + 1) or {}).items():
            pins.setdefault(num, info)
    if not pins and "(pin " not in src and not base:   # agent-rules v1: a symbol with no pins (mounting hole)
        return {}
    return pins or None


def symbol_pin_numbers(lib_id: str, depth: int = 0):
    pins = symbol_pins(lib_id)
    return set(pins) if pins else None


def pin_problems(ref: str, symbol: str, used: dict, lib_pins: dict) -> list[str]:
    """Checks one part's connections against the pin names and types in its symbol."""
    problems = []
    used = {str(k): v for k, v in used.items()}
    groups = {}
    for num, (pname, ptype) in lib_pins.items():
        net = used.get(num)
        label = f"{ref} pin {num} ({pname or ptype})"
        is_ground = bool(GROUND_NAME_RE.match(pname))
        is_supply = bool(SUPPLY_NAME_RE.match(pname))
        if net is None:
            if ptype == "power_in" or is_ground or is_supply:
                problems.append(f"{label} is not connected; power and ground pins must be connected")
        elif is_ground and not GROUND_NAME_RE.match(net):
            problems.append(f"{label} is a ground pin but is on net {net}")
        elif is_supply and GROUND_NAME_RE.match(net):
            problems.append(f"{label} is a supply pin but is on ground net {net}")
        if not NO_CONNECT_NAME_RE.match(pname):
            groups.setdefault(pname, []).append((num, net))
    for pname, members in groups.items():
        if len(members) < 2:
            continue
        nets = {net for _, net in members if net is not None}
        missing = [num for num, net in members if net is None]
        if len(nets) > 1:
            problems.append(f"{ref} pins named {pname} are on different nets ({', '.join(sorted(nets))}); "
                            "pins that share a name must be on the same net")
        elif nets and missing:
            problems.append(f"{ref} pins named {pname}: {', '.join(missing)} not connected while others are; "
                            "connect all of them to the same net")
    return problems


def pin_table(lib_id: str) -> str:
    """A short pin list put in front of get_part_source output for the model."""
    pins = symbol_pins(lib_id)
    if not pins:
        return ""
    rows = "; ".join(f"{num} {pname or '-'} {ptype}" for num, (pname, ptype) in pins.items())
    return (f"PINS for {lib_id} (number name type): {rows}\n"
            "Use these pin numbers. Connect every ground, supply and power_in pin, "
            "and put pins that share a name on the same net.\n\n")


def save_gate(spec: dict) -> list[str]:
    """Reasons the spec must not be saved yet. Empty list means it may be saved."""
    problems = []
    for part in spec.get("parts", []):
        ref = part.get("ref")
        terms = {
            (part.get("value") or "").lower(),
            (part.get("symbol") or "").partition(":")[2].lower(),
            (part.get("footprint") or "").partition(":")[2].lower(),
        } - {""}
        if not any(t in c or c in t for t in terms for c in CHECKED if c):
            problems.append(f"{ref} ({part.get('value', '')}) has not been found by search_parts")
        fp = (part.get("footprint") or "").partition(":")[2]
        if not fp:
            problems.append(f"{ref} has no footprint")
        elif fp.lower() not in CHECKED:
            problems.append(f"{ref} footprint {part.get('footprint')} was not found by search_parts")
        lib_pins = symbol_pins(part.get("symbol") or "")
        if lib_pins is None:
            problems.append(f"{ref} symbol {part.get('symbol')} could not be read to check pin numbers")
        else:
            bad = [str(p) for p in (part.get("pins") or {}) if str(p) not in lib_pins]
            for pin in bad:
                problems.append(f"{ref} pin {pin} does not exist on {part.get('symbol')}")
            if not bad:
                problems += pin_problems(ref, part.get("symbol"), part.get("pins") or {}, lib_pins)
                from .part_rules import rule_problems as _rule_problems
                problems += _rule_problems(ref, part, spec)
    for net, info in classify_nets(spec).items():
        if info.get("count", 0) < 2:
            problems.append(f"net {net} has only one pin")
    return problems


MODULE_SINK = None      # a list while one module of a larger board is being designed (planner.py)
MODULE_SHARED = set()   # nets provided by other modules: exempt from the one-pin check meanwhile


def _shared_single(err) -> bool:
    import re as _re
    m = _re.match(r"^net (\S+) has only one pin", str(err))
    return bool(m and m.group(1) in MODULE_SHARED)


def _hint_single(err):
    """Module mode: say what to do with a net that has only one pin."""
    import re as _re
    if MODULE_SINK is None or not _re.match(r"^net \S+ has only one pin", str(err)):
        return err
    names = ", ".join(sorted(n for n in MODULE_SHARED if n != "GND")[:40])
    return (f"{err}: connect it to a part in this module, leave an unused pin out of pins entirely, "
            f"or if it goes to another module use that module's net name ({names})")


def _drop_shared_single(result: str) -> str:
    try:
        r = json.loads(result)
    except ValueError:
        return result
    if isinstance(r, dict) and isinstance(r.get("errors"), list):
        r["errors"] = [_hint_single(e) for e in r["errors"] if not _shared_single(e)]
        return json.dumps(r)
    return result


def run_tool(name: str, args: dict) -> str:
    if name == "search_parts":
        key = " ".join(str(args.get("query", "")).lower().split())
        SEARCH_COUNTS[key] = SEARCH_COUNTS.get(key, 0) + 1
        if SEARCH_COUNTS[key] > MAX_SAME_SEARCH:
            return json.dumps({"error": f"'{key}' was already searched {MAX_SAME_SEARCH} times. "
                                        "Use the best result you have. If the part is in no library, stop and name it as missing; "
                                        "do not invent symbols from memory."})
        CHECKED.add(str(args.get("query", "")).lower())
    if name == "create_symbol" and args.get("name") and name in PARTS_NAMES:
        try:
            _hits = json.loads(call_parts_tool("search_parts", {"query": str(args["name"]), "kind": "symbol",
                                                                "limit": 10})).get("parts", [])
        except Exception:
            _hits = []
        _same = [h for h in _hits if str(h.get("name", "")).lower() == str(args["name"]).lower()]
        if _same:
            return json.dumps({"error": f"{args['name']} already exists as {_same[0].get('lib')}:{_same[0].get('name')}. "
                                        "Use that symbol (call get_part_source for its pins). Do not create a new one."})
    if name in ("create_symbol", "create_footprint") and args.get("save"):
        CHECKED.add(str(args.get("name", "")).lower())
    if name in PARTS_NAMES:
        out = call_parts_tool(name, args)
        if name == "get_part_source" and args.get("kind") == "symbol" and args.get("lib") and args.get("name"):
            from .part_rules import rule_notes as _rule_notes
            out = _rule_notes(f"{args['lib']}:{args['name']}") + pin_table(f"{args['lib']}:{args['name']}") + out
        if name == "search_parts":
            try:
                _o = json.loads(out)
                if not _o.get("parts") and not _o.get("datasheets"):
                    _o["hint"] = ("No match. Footprint names describe the package, not the value "
                                  "(e.g. Crystal_SMD_3225-4Pin_3.2x2.5mm, C_0402_1005Metric). Search by package, "
                                  "or use the standard parts in your instructions. Do not repeat this search.")
                    out = json.dumps(_o)
            except (ValueError, AttributeError):
                pass
        if name == "search_parts":
            try:
                for part in json.loads(out).get("parts", []):
                    CHECKED.update({part.get("name", "").lower(), part.get("value", "").lower(),
                                    part.get("footprint", "").partition(":")[2].lower()} - {""})
            except (ValueError, AttributeError):
                pass
        return out[:PARTS_OUTPUT_LIMIT]
    if name == "list_projects":
        from .pcb import saved_projects
        return json.dumps({"projects": saved_projects()})
    if name == "build_pcb":
        from .pcb import pcb_for_saved, saved_projects
        _saved = {p if isinstance(p, str) else (p or {}).get("name") for p in saved_projects()}
        if str(args.get("name", "")) not in _saved:
            return json.dumps({"error": "that design is not saved yet. Call validate_spec, fix any errors, "
                                        "then save_project; call build_pcb only after save_project succeeds."})
        board = {k: args.get(k) for k in ("width_mm", "height_mm", "layers")}
        return json.dumps({"pcb": pcb_for_saved(str(args.get("name", "")), board)})
    spec = args.get("spec", {})
    if MODULE_SINK is not None and name in ("save_project", "build_pcb"):
        if name == "build_pcb":
            return json.dumps({"error": "this is one module of a larger board: no PCB yet. "
                                        "Call save_project to hand the module in."})
        _probs = [_hint_single(e) for e in save_gate(spec) if not _shared_single(e)]
        if _probs:
            return json.dumps({"error": "not saved: " + "; ".join(str(e) for e in _probs[:12])})
        MODULE_SINK.append(spec)
        return json.dumps({"saved": True, "note": "Module handed in. Reply with a one-line summary and stop."})
    if name == "validate_spec":
        return json.dumps({"errors": validate_spec(spec)})
    if name == "classify_nets":
        return json.dumps(classify_nets(spec))
    if name == "save_project":
        from .core import name_taken   # plan-fix v1.6.6: before the board is built, not after
        if not validate_spec(spec) and name_taken(spec["name"]):
            return json.dumps({"error": f"a project named {spec['name']} already exists, save it under another name"})
        _rules = []   # agent-rules v1: board rules fix what they can, then add the PCB layout hints
        try:
            from . import board_rules as _BR
            _rn, _rp = _BR.apply(spec, CHECKED)
            for _n in _rn:
                print(f"[rules] {_n}", file=sys.stderr, flush=True)
            _rules = _rn + [f"still to fix: {x}" for x in _rp]
            _BR.add_layout(spec)
        except Exception as _e:
            print(f"[rules] skipped: {_e}", file=sys.stderr, flush=True)
        problems = save_gate(spec)
        if problems:
            return json.dumps({"error": "not saved: " + "; ".join(problems)})
        from .progress import say as _say   # plan-fix v1.9
        try:   # bom_pn v1: MFG PN + manufacturer from DigiKey before the schematic is written
            from . import board_rules as _BR0, bom_gate as _gate   # plan-fix v1.12: the part numbers of the brief win
            _rules += [f"parts of the brief: {_n}" for _n in _gate.apply(spec, _BR0.IDEA, lambda m: print(m, file=sys.stderr, flush=True))]
            from .bom_pn_client import fill as _bom_fill
            _bom_note = _bom_fill(spec, call_parts_tool, lambda m: print(m, file=sys.stderr, flush=True))
            if _bom_note:
                _rules.append(_bom_note)
        except Exception as _e:
            print(f"[bom] skipped: {_e}", file=sys.stderr, flush=True)
        try:   # plan-fix v1.12: say it before the hours of routing
            _miss = _gate.missing(spec)
            if _miss:
                print(f"[bom] {len(_miss)} lines still have no manufacturer or part number, so this design gets no BOM until they do: "
                      + "; ".join(_miss)[:600], file=sys.stderr, flush=True)
        except Exception as _e:
            print(f"[bom] check skipped: {_e}", file=sys.stderr, flush=True)
        from .schematic import write_schematic
        from .core import LOCAL_STAGE
        _say("schematic", f"drawing {len(spec.get('parts') or [])} parts")
        write_schematic(spec, LOCAL_STAGE / spec["name"])
        for _fn, _txt in EXTRA_OUTPUT_FILES.items():   # part_maker v1.2: generated-parts report
            (LOCAL_STAGE / spec["name"] / _fn).write_text(_txt, encoding="utf-8")
        from .whole_check import run as _whole   # plan-fix v1.11: review and simulation of the complete circuit
        _checks = _whole(spec, LOCAL_STAGE / spec["name"])
        pcb_note = "not built: no board size and layer count given. Ask the user for them."
        if spec.get("board"):
            from .pcb import make_pcb
            try:
                pcb_note = make_pcb(spec, LOCAL_STAGE / spec["name"])
            except Exception as e:  # the schematic is still saved
                pcb_note = f"PCB build failed: {str(e)[:400]}"
        _say("save", f"copying {spec['name']} to the NAS and Forgejo")
        report = save_project(spec)
        if _rules:   # agent-rules v1
            return json.dumps({"saved_to": report, "pcb": pcb_note, "checks": _checks, "rules": _rules[:30]})
        return json.dumps({"saved_to": report, "pcb": pcb_note, "checks": _checks})
    return json.dumps({"error": f"unknown tool {name}"})


def call_llama(messages: list) -> dict:
    headers = {"Authorization": f"Bearer {LLAMA_KEY}"} if LLAMA_KEY else {}
    body = {"messages": messages, "tools": ACTIVE_TOOLS, "temperature": 0.2,
            "stream": False, "max_tokens": 8192, "dry_multiplier": 0.8, "dry_base": 1.75, "dry_allowed_length": 6, "chat_template_kwargs": {"enable_thinking": False}}
    with httpx.Client(timeout=1800) as c:
        r = c.post(f"{LLAMA_URL}/v1/chat/completions", json=body, headers=headers)
        r.raise_for_status()
    data = r.json()
    ch = data["choices"][0]
    u = data.get("usage") or {}
    print(f"[llm] finish={ch.get('finish_reason')} prompt={u.get('prompt_tokens')} "
          f"completion={u.get('completion_tokens')}", file=sys.stderr, flush=True)
    if ch.get("finish_reason") == "length":
        print("[warn] reply cut off by token/context limit", file=sys.stderr, flush=True)
        open("/tmp/kicad_cutoff.json", "w").write(json.dumps(ch.get("message"), indent=1)[:300000])
    msg = ch["message"]
    msg["_finish"] = ch.get("finish_reason")
    return msg


SPEC_RULES = (
    "\n\nSpec size rules: keep the spec compact. Decoupling: one 100nF per IC supply pin (or pin pair) "
    "and one 10uF bulk capacitor per rail per IC, plus any capacitors the datasheet requires "
    "(e.g. VCAP). Never more than 20 decoupling capacitors in a design. Do not add parts the request "
    "did not ask for (extra LEDs, test points, connectors) unless the circuit needs them to work. "
    "A design with 3 ICs should have well under 40 parts. Number refs once each (C1, C2, ...) and stop. "
    "Leave unused pins out of pins (they become no-connects). A net with only one pin is a mistake: connect it to a real part or remove that pin entry - never add headers, test points or connectors just to give a net a second pin. Name every rail by its voltage (3V3, 5V0). "
    # plan-fix v1.17
    "Differential pairs: give both lines the same name with _P and _N at the end (ETH_TX_P, ETH_TX_N), USB_DP and USB_DM, CAN_H and CAN_L. "
    "Behind a series resistor or capacitor the pair goes on under a new name of the same form (MCU_USB_DP, MCU_USB_DM). Both lines get the same "
    "series parts and the same value. Never end a net that is no pair with _P or _N."
)

STD_PARTS = {
    "capacitor": ("Device:C", ["Capacitor_SMD:C_0402_1005Metric", "Capacitor_SMD:C_0603_1608Metric",
                               "Capacitor_SMD:C_0805_2012Metric"]),
    "resistor": ("Device:R", ["Resistor_SMD:R_0402_1005Metric", "Resistor_SMD:R_0603_1608Metric"]),
    "inductor": ("Device:L", ["Inductor_SMD:L_0402_1005Metric", "Inductor_SMD:L_0603_1608Metric"]),
    "crystal 4-pin (e.g. 32 MHz)": ("Device:Crystal_GND24", ["Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm"]),
    "crystal 2-pin (e.g. 32.768 kHz)": ("Device:Crystal", ["Crystal:Crystal_SMD_2012-2Pin_2.0x1.2mm"]),
    "LED": ("Device:LED", ["LED_SMD:LED_0603_1608Metric"]),
    "antenna connector (U.FL)": ("Connector:Conn_Coaxial", ["Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical"]),
    "2-pin header": ("Connector_Generic:Conn_01x02", ["Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"]),
    "3-pin header": ("Connector_Generic:Conn_01x03", ["Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical"]),
    "4-pin header (I2C, UART)": ("Connector_Generic:Conn_01x04", ["Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical"]),
    "5-pin header": ("Connector_Generic:Conn_01x05", ["Connector_PinHeader_2.54mm:PinHeader_1x05_P2.54mm_Vertical"]),
    "2x10 GPIO header": ("Connector_Generic:Conn_02x10_Odd_Even", ["Connector_PinHeader_2.54mm:PinHeader_2x10_P2.54mm_Vertical"]),
    "tactile button 6x6": ("Switch:SW_Push", ["Button_Switch_SMD:SW_SPST_PTS645Sx43SMTR92"]),
    "SWD debug header (10-pin 1.27 mm)": ("Connector:Conn_ARM_JTAG_SWD_10", ["Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical"]),
    "solder jumper (2-pin, open)": ("Jumper:SolderJumper_2_Open", ["Jumper:SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm"]),
}
SPEC_RULES += (
    "\n\nStandard parts - use these directly, no search needed. Footprint names describe the package, "
    "never the value, so never search footprints by value (e.g. 'Crystal 32MHz'); put the value in 'value'.\n"
    + "\n".join(f"- {k}: symbol {v[0]}, footprint {' or '.join(v[1])}" for k, v in STD_PARTS.items())
)


def _trim_history(messages, keep_last=10, keep_chars=1500):
    """Shrink old tool results (keeps the PINS table at the top) so long runs don't fill the context."""
    for m in messages[:-keep_last]:
        c = m.get("content")
        if m.get("role") == "tool" and isinstance(c, str) and len(c) > keep_chars and not c.endswith("[trimmed]"):
            m["content"] = c[:keep_chars] + " ...[trimmed]"


def agent_loop(idea: str, model=call_llama) -> str:
    global ACTIVE_TOOLS, PARTS_NAMES
    CHECKED.clear()
    from .part_rules import _PINMAP as _PR_PINMAP
    _PR_PINMAP.clear()
    for _sym, _fps in STD_PARTS.values():
        CHECKED.add(_sym.partition(":")[2].lower())
        CHECKED.update(f.partition(":")[2].lower() for f in _fps)
    try:   # agent-rules v1: exact parts named in the request count as found
        from . import board_rules as _BR
        CHECKED.update(_BR.trusted_names())
    except Exception as _e:
        print(f"[rules] parts table not read: {_e}", file=sys.stderr, flush=True)
    SEARCH_COUNTS.clear()
    TOOL_ERRORS.clear()
    REPEATS.clear()
    try:
        parts = [t for t in list_parts_tools() if t["function"]["name"] not in SKIP_TOOLS]
        ACTIVE_TOOLS = list(TOOLS) + parts
        PARTS_NAMES = {t["function"]["name"] for t in parts}
    except Exception as e:  # parts server down: run with the local tools only
        print(f"[warn] parts tools unavailable: {e}", file=sys.stderr)
        ACTIVE_TOOLS, PARTS_NAMES = list(TOOLS), set()
    messages = [{"role": "system", "content": SYSTEM + SPEC_RULES},
                {"role": "user", "content": idea}]
    for step in range(MAX_ROUNDS):
        left = MAX_ROUNDS - step
        if left == WRAP_UP_AT:
            messages.append({"role": "user", "content": (
                f"Only {left} steps are left. Stop searching. Call validate_spec, fix any errors, "
                "then call save_project with the best parts you have found.")})
            print(f"[round] wrap_up -> {left} steps left, told to validate and save", file=sys.stderr, flush=True)
        _trim_history(messages)
        try:
            msg = model(messages)
        except httpx.HTTPError as e:
            _detail = (f"{e.response.status_code}: {e.response.text[:300]}" if isinstance(e, httpx.HTTPStatusError)
                       else f"{type(e).__name__}: {str(e)[:200]}")
            return f"Stopped: model server error {_detail}"
        if msg.pop("_finish", None) == "length":
            print("[warn] discarded cut-off reply", file=sys.stderr, flush=True)
            import re as _re
            _txt = " ".join(((c.get("function") or {}).get("arguments") or "")
                            for c in (msg.get("tool_calls") or [])) + str(msg.get("content") or "")
            _refs = _re.findall(r'"ref"\s*:\s*"([A-Za-z]+)(\d+)"', _txt)
            _cnt = {}
            for _p, _n in _refs:
                _cnt[_p] = _cnt.get(_p, 0) + 1
            _hint = ""
            if _cnt:
                _p = max(_cnt, key=_cnt.get)
                if _cnt[_p] > 15:
                    _hint = (f" It kept adding {_p} parts ({_p}1..{_p}{max(int(n) for q, n in _refs if q == _p)}"
                             f" before it was cut off). Use far fewer: follow the spec size rules"
                             f" (max 20 decoupling capacitors).")
            print(f"[warn] cut-off reply refs: {_cnt}", file=sys.stderr, flush=True)
            messages.append({"role": "user", "content": (
                f"Your last reply was {len(_txt)} characters, hit the length limit and was discarded.{_hint} "
                "Resend one shorter tool call and do not repeat earlier calls.")})
            continue
        messages.append(msg)
        calls = msg.get("tool_calls") or []
        if not calls:
            return msg.get("content") or ""
        for call in calls:
            fn = call["function"]
            _key = (fn.get("name"), " ".join((fn.get("arguments") or "").split()))
            REPEATS[_key] = REPEATS.get(_key, 0) + 1
            if REPEATS[_key] >= 6:
                return f"Stopped: the model repeated the same {fn.get('name')} call {REPEATS[_key]} times."
            try:
                args, bad_args = json.loads(fn.get("arguments") or "{}"), None
            except ValueError as e:
                args, bad_args = {}, str(e)
            try:
                if REPEATS[_key] >= 3:
                    raise ValueError(f"you already made this exact {fn['name']} call {REPEATS[_key]-1} times "
                                     "and got the same result. Do something different: fix the spec, "
                                     "choose another part, or call save_project.")
                if bad_args:
                    raise ValueError(f"your {fn['name']} arguments were cut off / not valid JSON ({bad_args}). "
                                     "Resend the call, shorter: drop descriptions and comments from the spec.")
                result = run_tool(fn["name"], args)
                if fn["name"] == "validate_spec":
                    try:
                        _r = json.loads(result)
                        _errs = list(_r.get("errors") or [])
                        _extra = [e for e in save_gate(args.get("spec", {})) if e not in _errs]
                        if _extra:
                            _r["errors"] = _errs + _extra
                            result = json.dumps(_r)
                    except (ValueError, AttributeError, TypeError):
                        pass
                if fn["name"] == "validate_spec" and MODULE_SHARED:
                    result = _drop_shared_single(result)
            except Exception as e:  # report the error back to the model
                result = json.dumps({"error": str(e)[:300]})
            name = fn["name"]
            # Count only failures from the parts server, not the agent's own search limit.
            if (name in PARTS_NAMES and result.lstrip().startswith('{"error"')
                    and "already searched" not in result
                    and "you already made this exact" not in result
                    and "were cut off" not in result):
                TOOL_ERRORS[name] = TOOL_ERRORS.get(name, 0) + 1
                if TOOL_ERRORS[name] >= MAX_TOOL_ERRORS:
                    ACTIVE_TOOLS = [t for t in ACTIVE_TOOLS if t["function"]["name"] != name]
                    PARTS_NAMES = PARTS_NAMES - {name}
                    result = json.dumps({"error": f"{name} failed {TOOL_ERRORS[name]} times and is now "
                                                  "turned off for this run. Continue without it."})
            brief_args = " ".join(json.dumps(args).split())[:120]
            brief_result = " ".join(result.split())[:240]
            print(f"[round] {name} -> {brief_args} => {brief_result}", file=sys.stderr, flush=True)
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": result})
    return (f"Stopped after {MAX_ROUNDS} steps without saving a design. "
            "Open Agent steps to see what it found.")


# ---- large boards: plan -> modules -> merge (planner.py). KICAD_AGENT_CHUNKING=0 turns it off.
_single_agent_loop = agent_loop


def agent_loop(idea: str, model=call_llama) -> str:
    import os as _os
    try:   # plan-fix v1.6: "layout rule: ..." is kept for every later board; the layout planner reads the request
        from . import layout_step as _LS
        _saved = _LS.learn(idea)
        if _saved:
            return _saved
        _LS.REQUEST = "\n".join(l for l in idea.splitlines() if not l.lstrip().startswith("|"))
    except Exception as _e:
        print(f"[layout] {_e}", file=sys.stderr, flush=True)
    if _os.environ.get("KICAD_AGENT_CHUNKING", "1") == "0":
        return _single_agent_loop(idea, model)
    from .planner import design
    return design(idea, model)
