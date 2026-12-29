"""The language model plans the PCB layout, sees how the placed board measures up, and corrects its plan (plan-fix v1.6).

1. The model reads LAYOUT_GUIDE.md, the user's own rules, the user's request and the netlist, and writes a layout plan (JSON).
2. Code checks the plan: unknown parts, chips on the bottom and similar are thrown out.
3. KiCad places the board with the plan and measures it against the rules (pcb_check.py): a score and a list of findings.
4. The model gets the findings and changes the plan. A change stays only when the score gets better; a plan that makes the board worse is
   taken apart and its changes are tried one by one.
The board without any plan is always one of the candidates, so the model can improve a board but not make it worse.
"""
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUIDE = HERE / "LAYOUT_GUIDE.md"
MY_RULES = Path(os.environ.get("KICAD_LAYOUT_RULES", HERE.parent / "my_layout_rules.md"))
ROUNDS = int(os.environ.get("KICAD_LAYOUT_ROUNDS", "3"))
KINDS = ("rf", "clock", "high_current", "sensitive", "slow")
SIDES = ("left", "right", "top", "bottom")
PLACES = ("top left", "top right", "bottom left", "bottom right") + SIDES
REQUEST = ""                                            # what the user typed, set by agent.py
GIVEN = {}                                              # the placement, exemption and track tables of the brief, set by learn()

_S = {"type": "string"}
_N = {"type": "number"}


def _obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _list(item, most):
    return {"type": "array", "items": item, "maxItems": most}


# only a few changes at a time (plan-fix v1.6.3): a long plan got cut off, and nobody could tell which part of it did the damage
SCHEMA = _obj(why={"type": "string", "maxLength": 500},
              nets=_list(_obj(net=_S, kind={"enum": list(KINDS)}), 6),
              near=_list(_obj(ref=_S, to=_S, mm=_N), 6),
              apart=_list(_obj(a=_S, b=_S, mm=_N), 3),
              edges=_list(_obj(ref=_S, side={"enum": list(SIDES)}), 8),
              areas=_list(_obj(what=_S, where={"enum": list(PLACES)}), 8),
              top=_list(_S, 6), bottom=_list(_S, 6))
TRIALS = int(os.environ.get("KICAD_LAYOUT_TRIALS", "10"))        # boards placed at most, the first one included


def log(msg):
    print(f"[layout] {msg}", file=sys.stderr, flush=True)


def enabled(spec):
    lay = (spec.get("board") or {}).get("layout") or {}
    return os.environ.get("KICAD_AGENT_LAYOUT_LLM", "1") != "0" and os.environ.get("KICAD_AGENT_PLACER", "1") != "0" \
        and not lay.get("pico") and (len(spec.get("parts") or []) >= 80 or "place" in GIVEN or bool((lay.get("hints") or {}).get("place")))


# -------------------------------------------------------- the user's own rules

def my_rules():
    try:
        return MY_RULES.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def learn(text):
    """"layout rule: ..." typed by the user is kept for every later board. Returns the answer, or None for other requests."""
    GIVEN.clear()
    try:
        GIVEN.update(tables(text))
    except ValueError as e:
        return f"Nothing was built: {e}"
    m = re.match(r"\s*(?:please\s+)?(?:remember\s+(?:this\s+)?)?layout\s+rules?\s*:\s*(\S.*)", text or "", re.I | re.S)
    if not m or len(m.group(1)) > 2000:
        return None
    new = [re.sub(r"\s+", " ", l).strip(" -*") for l in m.group(1).splitlines()]
    have = my_rules()
    known = {l.strip(" -*").lower() for l in have.splitlines()}
    add = [l for l in new if l and l.lower() not in known]
    if add:
        MY_RULES.parent.mkdir(parents=True, exist_ok=True)
        MY_RULES.write_text((have or "# My layout rules") + "\n" + "\n".join(f"- {l}" for l in add) + "\n", encoding="utf-8")
    return ("Layout rule saved for every later board: " + "; ".join(add) if add else "That layout rule was already saved.") \
        + f"\nAll of your rules are in {MY_RULES}."


# -------------------------------------------------------- tables of the brief that code follows to the letter (plan-fix v1.6.9)

EXEMPTIONS = (                                          # words in the Rule column -> (name, lowest value the board maker can make)
    (r"via", "via", None), (r"under", "under_parts", None), (r"edge", "edge", 0.2), (r"corner", "corner", 0.0),
    (r"antenna|\brf\b", "rf_track", 0.1), (r"supply|power", "power_track", 0.1), (r"signal", "signal_track", 0.1),
    (r"track", "track", 0.1), (r"gap|spacing|clearance", "clearance", 0.1))


def _rows(text, heading):
    """The cells of the first table below a heading with this word in it, without its header row."""
    m = re.search(rf"(?mi)^#+[^\n]*\b{heading}\b[^\n]*\n(.*?)(?=^#+\s|\Z)", text or "", re.S)
    rows = [[c.strip().strip("`") for c in l.strip().strip("|").split("|")] for l in (m[1] if m else "").splitlines() if l.lstrip().startswith("|")]
    return [r for r in rows[1:] if not all(re.fullmatch(r":?-+:?", c) for c in r)]


def tables(text):
    """{"place": {ref: [x, y, rotation, "T" or "B"]}, "exempt": {rule: value}, "tracks": [[net, layer, width, [[x, y], ...]]]} from the brief.
    A row that can't be read stops the run: a part in the wrong place would be worse."""
    num = lambda c: [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", c)]
    out, bad = {"place": {}, "exempt": {}, "tracks": []}, []
    for r in _rows(text, "placement table"):
        try:
            side = {"t": "T", "b": "B"}[r[4][:1].lower()]
            out["place"][r[0]] = [float(r[1]), float(r[2]), float(r[3]) % 360, side]
        except (IndexError, KeyError, ValueError):
            bad.append(" | ".join(r))
    for r in _rows(text, "exemptions"):
        name, low = next(((n, l) for w, n, l in EXEMPTIONS if re.search(w, r[0], re.I) and not (n == "via" and re.search("under", r[0], re.I))), (None, None))
        v = num(r[1]) if len(r) > 1 else []
        if name == "under_parts" and len(r) > 1:
            out["exempt"][name] = bool(re.match(r"yes|allow", r[1], re.I))
        elif name == "via" and len(v) == 2 and v[1] >= 0.15 and v[0] - v[1] >= 0.1:
            out["exempt"][name] = v
        elif name and low is not None and len(v) == 1 and v[0] >= low:
            out["exempt"][name] = v[0]
        else:
            bad.append(" | ".join(r[:2]))
    for r in _rows(text, "track table"):
        pts = [num(q) for q in r[3].split()] if len(r) > 3 else []
        if len(r) < 4 or r[1] not in ("F.Cu", "In2.Cu", "In3.Cu", "B.Cu", "via") or any(len(q) != 2 for q in pts) or len(pts) < (1 if r[1] == "via" else 2):
            bad.append(" | ".join(r)[:80])
        else:
            out["tracks"].append([r[0], r[1], num(r[2]), pts])
    if bad:
        raise ValueError("these rows of the brief's layout tables can't be read: " + "; ".join(bad[:5]))
    return {k: v for k, v in out.items() if v}


def slack(text):   # plan-fix v1.11
    """How far the brief lets the parts of its placement table move, in mm: "Parts in the placement table may move up to 0.5 mm"."""
    m = re.search(r"placement table[^.\n]{0,60}\bmay\b[^.\n]{0,20}\bmoved?\b[^.\n]{0,40}?(\d+(?:\.\d+)?)\s*mm", text or "", re.I)
    return min(3.0, float(m[1])) if m else 0


# -------------------------------------------------------- what the model reads

def netlist_text(spec):
    mods = {}
    for p in spec["parts"]:
        mods.setdefault(p.get("module") or "BOARD", []).append(p)
    out = []
    for m, ps in mods.items():
        out.append(f"## {m}")
        for p in ps:
            if p["ref"].startswith(("TP", "MH")):
                continue
            fp = (p.get("footprint") or "").partition(":")[2]
            size = re.search(r"_(\d{4})_", fp)
            pins = ", ".join(f"{k}={n}" for k, n in (p.get("pins") or {}).items())
            out.append(f"{p['ref']} {str(p.get('value', ''))[:24]} [{size.group(1) if size else fp[:32]}] {pins}")
    return "\n".join(out)


def findings_text(check, most=25):
    fs = check.get("findings") or []
    lines = [f"Score {check.get('score')} (0 is perfect), {len(fs)} findings."]
    lines += [f"- {f['points']} points, {f['rule']}: {f['text']}" for f in fs[:most]]
    if check.get("map"):
        lines.append("Where the blocks are now (mm from the top left corner):")
        lines += [f"- {m['ref']} ({m['module']}): x {m['x']}, y {m['y']}" for m in check["map"]]
    return "\n".join(lines)


def system_text():
    own = my_rules()
    return GUIDE.read_text(encoding="utf-8") + (f"\n\n# The user's own rules (they win over the guide)\n{own}" if own else "") \
        + "\n\nAnswer with your changes as one JSON object: only what you want to add to the plan the board was placed with, everything " \
          "else stays. The board is already placed by good rules, so make few changes, one for each finding you want to solve, and leave a " \
          "list empty when you have nothing for it. Never repeat a change that was taken back. Use only refs, pins and net names from the " \
          "netlist. In \"why\", give your reasons in at most two sentences."


# -------------------------------------------------------- the plan

def clean(plan, spec):
    """Keeps what is valid. Returns (hints for the placer, what was thrown out)."""
    parts = {p["ref"]: p for p in spec["parts"]}
    nets = {n for p in spec["parts"] for n in (p.get("pins") or {}).values()}
    bad, out = [], {"nets": {}, "near": [], "apart": [], "edges": {}, "areas": {}, "top": [], "bottom": []}
    rows = lambda k: [x for x in (plan.get(k) or []) if isinstance(x, dict)] if isinstance(plan.get(k), list) else []
    conn = lambda r: r in parts and re.match(r"(Connector|TerminalBlock)", parts[r].get("footprint") or "") and r[0] == "J"
    def num(v, lo, hi, other):
        try:
            return min(hi, max(lo, float(v)))
        except (TypeError, ValueError):
            return other
    for x in rows("nets"):
        n, k = str(x.get("net")), x.get("kind")
        if n in nets and k in KINDS and not re.match(r"^\w?GND", n):
            out["nets"][n] = k
        else:
            bad.append(f"net {n}: {k}")
    for x in rows("near"):
        r, to = str(x.get("ref")), str(x.get("to"))
        chip, _, pin = to.partition(".")
        mine = set((parts[r].get("pins") or {}).values()) if r in parts else set()
        # a part may be pulled only to a part of its own circuit that it is wired to: a series resistor belongs at its own chip
        wired = chip in parts and parts[chip].get("module") == parts.get(r, {}).get("module") \
            and any(n in mine and not re.match(r"^\w?GND", n) for n in (parts[chip].get("pins") or {}).values())
        if wired and r != chip and not r.startswith(("MH", "TP")) and not (r[0] in "UQ" and chip[0] in "RCL") \
                and (not pin or pin in {str(k) for k in parts[chip].get("pins") or {}}) and len(out["near"]) < 40:
            out["near"].append({"ref": r, "to": to, "mm": num(x.get("mm"), 1.0, 40.0, 4.0)})
        else:
            bad.append(f"near {r} -> {to}")
    for x in rows("apart"):
        a, b = str(x.get("a")), str(x.get("b"))
        if a in parts and b in parts and a != b and len(out["apart"]) < 12:
            out["apart"].append({"a": a, "b": b, "mm": num(x.get("mm"), 5.0, 60.0, 15.0)})
        else:
            bad.append(f"apart {a}, {b}")
    for x in rows("edges"):
        r, s = str(x.get("ref")), x.get("side")
        if conn(r) and s in SIDES:
            out["edges"][r] = s
        else:
            bad.append(f"edge {r}: {s}")
    for x in rows("areas"):
        w, s = str(x.get("what")), x.get("where")
        if s in PLACES and (w in parts and w[0] in "UJ" or w in {p.get("module") for p in spec["parts"]}):
            out["areas"][w] = s
        else:
            bad.append(f"area {w}: {s}")
    for k in ("top", "bottom"):
        for r in plan.get(k) if isinstance(plan.get(k), list) else []:
            r = str(r)
            if r in parts and re.match(r"(C|R|FB)\d", r) and len(parts[r].get("pins") or {}) == 2 and r not in out["top"]:
                out[k].append(r)
            elif not (k == "top" and r in parts):           # everything else is on top anyway
                bad.append(f"{r} on the {k}")
    return out, bad


def ask(messages):
    import httpx
    from . import agent as A
    headers = {"Authorization": f"Bearer {A.LLAMA_KEY}"} if getattr(A, "LLAMA_KEY", "") else {}
    body = {"messages": messages, "temperature": 0.2, "max_tokens": 8000, "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": "layout", "strict": True, "schema": SCHEMA}},
            "chat_template_kwargs": {"enable_thinking": False}}
    with httpx.Client(timeout=900) as c:
        r = c.post(f"{A.LLAMA_URL}/v1/chat/completions", json=body, headers=headers)
        if r.status_code == 400:                                # a server without JSON schemas
            body["response_format"] = {"type": "json_object"}
            r = c.post(f"{A.LLAMA_URL}/v1/chat/completions", json=body, headers=headers)
        r.raise_for_status()
    ch = r.json()["choices"][0]
    if ch.get("finish_reason") == "length":
        raise ValueError("the layout plan was cut off")
    text = ch["message"].get("content") or ""
    m = re.search(r"\{.*\}", text, re.S)
    plan = json.loads(m.group(0) if m else text)
    if not isinstance(plan, dict):
        raise ValueError("the layout plan is not a JSON object")
    return plan


TABLES = ("place", "exempt", "tracks", "slack")


def _empty(h):
    return not h or not any(h.get(k) for k in ("nets", "near", "apart", "edges", "areas", "flip", "top", "bottom") + TABLES)


def pieces(h):
    """The single changes in a plan, each as a plan of its own; edges stay together, because connectors move as a set."""
    out = [{"nets": {n: k}} for n, k in (h.get("nets") or {}).items()] + [{"near": [x]} for x in h.get("near") or []] \
        + [{"apart": [x]} for x in h.get("apart") or []] + ([{"edges": h["edges"]}] if h.get("edges") else []) \
        + ([{"areas": h["areas"]}] if h.get("areas") else [])
    small = {k: h[k] for k in ("top", "bottom") if h.get(k)}
    return out + ([small] if small else [])


def merge(h, new):
    """The plan h with the changes in new added; a new wish about the same part replaces the old one."""
    h = h or {}
    refs = {x["ref"] for x in new.get("near") or []}
    ab = {(x["a"], x["b"]) for x in new.get("apart") or []}
    out = {"nets": {**(h.get("nets") or {}), **(new.get("nets") or {})}, "edges": {**(h.get("edges") or {}), **(new.get("edges") or {})},
           "areas": {**(h.get("areas") or {}), **(new.get("areas") or {})},
           "near": [x for x in h.get("near") or [] if x["ref"] not in refs] + (new.get("near") or []),
           "apart": [x for x in h.get("apart") or [] if (x["a"], x["b"]) not in ab] + (new.get("apart") or [])}
    for k in ("flip",) + TABLES:
        if h.get(k):
            out[k] = h[k]
    for k, other in (("top", "bottom"), ("bottom", "top")):
        out[k] = [r for r in h.get(k) or [] if r not in (new.get(other) or [])] + [r for r in new.get(k) or [] if r not in (h.get(k) or [])]
    return out


def name(piece):
    h = as_plan(piece)
    return ", ".join([f"{x['net']} is {x['kind']}" for x in h["nets"]] + [f"{x['ref']} near {x['to']}" for x in h["near"]]
                     + [f"{x['a']} away from {x['b']}" for x in h["apart"]] + [f"{x['ref']} on the {x['side']} edge" for x in h["edges"]]
                     + [f"{x['what']} at the {x['where']}" for x in h["areas"]]
                     + [f"{r} on {k}" for k in ("top", "bottom") for r in h[k]])[:200]


def wishes(text, spec):
    """Lines such as "Place RADIO_A, FEM_A in the bottom right corner" are followed by code, whatever the model plans: {name: place}."""
    names = {str(p.get("module")) for p in spec["parts"] if p.get("module")} | {p["ref"] for p in spec["parts"] if p["ref"][0] in "UJ"}
    out = {}
    for m in re.finditer(r"\b(?:place|put|and)\s+(.{2,300}?)\s+(?:in|at|on|to)\s+the\s+(top|bottom|lower|upper|left|right)(?:[ -]+(left|right))?\b(\s+(?:side|layer)\b)?", text or "", re.I):
        a, b = {"lower": "bottom", "upper": "top"}.get(m[2].lower(), m[2].lower()), (m[3] or "").lower()
        if m[4] and not b and a in ("top", "bottom"):        # "on the bottom side" is a side of the board, not its lower edge
            continue
        for w in re.findall(r"[A-Za-z][A-Za-z0-9_]*", m[1]):
            if w in names:
                out[w] = f"{a} {b}".strip()
    return {w: s for w, s in out.items() if s in PLACES}


def undersides(text, spec):
    """"Place POWER_IN, BUCKS on the bottom side": these whole circuits go on the bottom, chips too. Only the user can ask for this."""
    mods = {str(p.get("module")) for p in spec["parts"] if p.get("module")}
    out = []
    for m in re.finditer(r"\b(?:place|put|and)\s+(.{2,300}?)\s+(?:in|at|on|to)\s+the\s+(?:bottom|second|back|other)\s+side\b", text or "", re.I):
        out += [w for w in re.findall(r"[A-Za-z][A-Za-z0-9_]*", m[1]) if w in mods and w not in out]
    return out


def request_text(most=6000):
    """The request for the model. Of a long one: first the sections about placement and layout, then the beginning."""
    if len(REQUEST) <= most:
        return REQUEST
    parts = re.split(r"(?m)^(?=#{1,4} )", REQUEST)
    about = [s for s in parts if re.match(r"#+ .*(plac|layout|pcb|mechanic|board)", s, re.I)]
    return ("".join(about)[:most * 2 // 3] + "\n" + "".join(s for s in parts if s not in about))[:most]


def ahead(place, todo, best_h, most):   # plan-fix v1.13
    """Places the first changes in todo at the same time, each on its own on top of the same plan. Returns a check or an error for each."""
    from concurrent.futures import ThreadPoolExecutor
    def one(piece):
        try:
            return place(merge(best_h, piece))
        except Exception as e:
            return e
    with ThreadPoolExecutor(max_workers=max(1, most)) as pool:
        return list(pool.map(one, todo[:most]))


def improve(spec, measure, ask=ask, rounds=None, at_once=None):
    """measure(hints) places the board and returns its layout_check.json. Returns (best hints, best check, report lines).
    A whole plan is tried first. When it makes the board worse, its changes are tried one by one and the good ones stay.
    at_once(): how many boards can be placed at the same time (plan-fix v1.13). The changes are still judged in their order and against the
    best board so far, so the result is the same as one after another: when a change is kept, the ones placed beside it are placed again."""
    rounds = ROUNDS if rounds is None else rounds
    report, left = [], [TRIALS]
    start = ((spec.get("board") or {}).get("layout") or {}).get("hints")
    asked = wishes(REQUEST, spec)                            # the user's own words about where things go always win
    low = undersides(REQUEST, spec)
    if low:
        start = {**merge(start, {}), "flip": low}
        log("on the bottom side: " + ", ".join(low))
    if asked:
        start = merge(start, {"areas": asked})
        log("asked for: " + ", ".join(f"{w} at the {s}" for w, s in asked.items()))
    if GIVEN:
        start = {**merge(start, {}), **GIVEN}
    if slack(REQUEST):
        start = {**merge(start, {}), "slack": slack(REQUEST)}
        log(f"parts of the placement table may move up to {start['slack']:g} mm to make room for connections")
    fixed = set((start or {}).get("place") or {})
    if fixed:
        lost = sorted(r for r in fixed - {p["ref"] for p in spec["parts"]} if not r.startswith("FID"))
        log(f"{len(fixed)} positions from the placement table of the brief" + (f"; not in this design: {', '.join(lost)}" if lost else ""))
    best_h = start if not _empty(start) else None
    def place(h):
        left[0] -= 1
        return measure(h)
    best = place(best_h)
    log(f"placed with {'the saved plan' if best_h else 'the built-in rules'}: score {best['score']}")
    worst = sorted(best.get("findings") or [], key=lambda f: -f.get("points", 0))[:4]   # plan-fix v1.9
    if worst:
        log("what costs the most points: " + "; ".join(str(f.get("text", ""))[:140] for f in worst))
    report.append(f"start {best['score']}")
    if fixed >= {p["ref"] for p in spec["parts"]}:           # every part has its place: nothing left to plan
        report.append("every part placed by the brief's table")
        return best_h, best, report
    sys_msg = {"role": "system", "content": system_text()}
    b = spec["board"]
    base = (f"Board: {b['width_mm']} x {b['height_mm']} mm, {b['layers']} layers.\n"
            + (f"The user's request (follow every wish about placement in it):\n{request_text()}\n\n" if REQUEST else "")
            + f"Netlist, by module (ref value [size] pin=net):\n{netlist_text(spec)}")
    failed = []                                              # changes that made the board worse, for the model to read
    for k in range(rounds):
        # nothing left to find: done, but the user's own wishes are always read once
        if left[0] <= 0 or best["score"] <= 0 and (k or not (REQUEST or my_rules())):
            break
        text = base + "\n\n# The board as it is placed now\n" + findings_text(best) \
            + (f"\n\n# The plan it was placed with\n{json.dumps(as_plan(best_h))}" if best_h else "") \
            + ("\n\n# Changes that made the board worse and were taken back\n" + "\n".join(f"- {x}" for x in failed[-20:]) if failed else "") \
            + "\n\nWrite your changes."
        try:
            plan = ask([sys_msg, {"role": "user", "content": text}])
        except Exception as e:
            log(f"round {k + 1}: no usable plan ({type(e).__name__}: {str(e)[:160]})")
            report.append("no usable plan")
            continue
        new, bad = clean(plan, spec)
        for w in asked:
            new["areas"].pop(w, None)
            new["edges"].pop(w, None)
        log(f"round {k + 1}: {str(plan.get('why', ''))[:400]}")
        if bad:
            log(f"round {k + 1}: left out: {'; '.join(bad[:10])}")
        if _empty(new) or merge(best_h, new) == merge(best_h, {}):
            log(f"round {k + 1}: nothing to change")
            break
        parts, todo = pieces(new), [new]
        if len(parts) > 1:
            todo += parts
        done = {}                                               # plan-fix v1.13: placed ahead on top of the present plan
        for i, piece in enumerate(todo):
            if left[0] <= 0:
                log("no more boards to try")
                break
            what = "the whole plan" if i == 0 else name(piece)
            hints = merge(best_h, piece)
            try:
                if i and at_once and i not in done:
                    n = min(at_once(), left[0], len(todo) - i)
                    if n > 1:
                        log(f"round {k + 1}: trying {n} changes at the same time: " + "; ".join(name(x) for x in todo[i:i + n]))
                    done = {i + a: c for a, c in enumerate(ahead(measure, todo[i:], best_h, n))}
                if i in done:
                    left[0] -= 1
                    got = done.pop(i)
                    if isinstance(got, Exception):
                        raise got
                else:
                    got = place(hints)
            except Exception as e:
                log(f"round {k + 1}: could not place {what} ({str(e)[:200]})")
                failed.append(f"{name(piece)}: could not be placed")
                continue
            better = compare(got, best, hints)
            log(f"round {k + 1}: {what}: score {got['score']}, {'kept' if better else 'worse than ' + str(best['score']) + ', taken back'}")
            report.append(f"{got['score']}{'' if better else ' (taken back)'}")
            if better:
                best_h, best, done = hints, got, {}
                if i == 0:
                    break
            elif i or len(todo) == 1:
                worst = max(got.get("findings") or [{"text": ""}], key=lambda f: f.get("points", 0))
                failed.append(f"{name(piece)}: score {got['score']}, worst: {worst['text'][:160]}")
    return best_h, best, report


def compare(got, best, hints):
    """Better? The plan's own wishes are not held against it, or a plan with more wishes could never win."""
    rules = lambda c: sum(f["points"] for f in c.get("findings") or [] if f["rule"] != "wish")
    return rules(got) < rules(best) - 0.5 or (rules(got) <= rules(best) + 0.5 and got["score"] <= rules(got) + 6 and not _empty(hints))


def as_plan(h):
    """The placer's hints in the form the model writes them."""
    h = h or {}
    return {"nets": [{"net": n, "kind": k} for n, k in (h.get("nets") or {}).items()], "near": h.get("near") or [],
            "apart": h.get("apart") or [], "edges": [{"ref": r, "side": s} for r, s in (h.get("edges") or {}).items()],
            "areas": [{"what": w, "where": s} for w, s in (h.get("areas") or {}).items()],
            "top": h.get("top") or [], "bottom": h.get("bottom") or []}
