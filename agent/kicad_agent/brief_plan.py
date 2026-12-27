"""Plan a large board from the design brief itself (plan-fix v1).

A brief may carry these tables. Each one is read by code, so nothing depends on the model repeating it:

  | Module | Contents | Parts | Provides | Uses |     the module plan: used as is, no planning call.
        Parts:    library symbols or part numbers this module must contain, "LTC4412 x3" for three of them.
        Contents: "Copy of RADIO_A: SPI1_ = SPI2_, RFA_ = RFB_" copies a finished module with its nets renamed.
  | Pin | Port | Net |                                 the MCU pin map: put on the MCU as given.
  | Net | Max V |                                      highest voltage per net, for capacitor ratings.
  | Module | Ref | Value | Lib symbol | Lib footprint | Pins |     exact connections ("1=VBUS, 2=GND"): a module with
        rows here is built from them by code; the model does not design it.

A part number that appears in the brief's parts table (Symbol / Footprint) resolves to that symbol.
"""
import difflib
import json
import re

from . import board_rules as BR

BRIEF_LIMIT = 40000        # characters of the brief given to each module (about 12k tokens)
_NUM_X = re.compile(r"^(.*?)\s*(?:\(?[x×]\s*(\d+)\)?)?$")


def _tables(text):
    """[(lower-case header cells, [row cells])] for every markdown table."""
    out, head, rows = [], None, []
    for line in (text or "").splitlines() + [""]:
        s = line.strip()
        if not s.startswith("|"):
            if head:
                out.append((head, rows))
            head, rows = None, []
            continue
        if set(s) <= set("|-: "):
            continue
        cells = [c.strip().strip("`") for c in s.strip("|").split("|")]
        if head is None:
            head = [c.lower() for c in cells]
        else:
            rows.append(cells + [""] * (len(head) - len(cells)))
    return out


def _table(text, *cols):
    for head, rows in _tables(text):
        if all(c in head for c in cols):
            idx = [head.index(c) for c in cols]
            return [[r[i] for i in idx] for r in rows]
    return []


def _list(cell):
    return [x.strip() for x in cell.split(",") if x.strip()]


def pin_map(idea):
    """{pin number: net} from the brief's MCU pin map."""
    return {p: n for p, _port, n in _table(idea, "pin", "port", "net") if re.fullmatch(r"[A-Z]?\d+", p) and n}


def pin_ports(idea):
    return {p: port for p, port, _n in _table(idea, "pin", "port", "net") if port}


def rail_volts(idea):
    out = {}
    for net, v in _table(idea, "net", "max v"):
        m = re.match(r"\d+(?:\.\d+)?", v)
        if m:
            out[net] = float(m.group(0))
    return out


def table_symbol(name, idea=None):
    """'Lib:Symbol' of the parts-table row naming this part, if it exists in the libraries."""
    q = re.escape(name.strip())
    rows = BR.parts_table(idea)
    tests = (lambda r: r["symbol"].partition(":")[2].lower() == name.strip().lower(),
             lambda r: re.search(rf"(?<![A-Za-z0-9-]){q}(?![A-Za-z0-9-])", r["use"], re.I),
             lambda r: len(name.strip()) >= 5 and r["symbol"].partition(":")[2].lower().startswith(name.strip().lower()))
    for t in tests:
        for r in rows:
            if t(r) and BR._exists("symbol", r["symbol"]):
                return r["symbol"]
    return ""


def table_name(kind, lib, name):
    """The parts-table name in this library that a misspelled symbol or footprint name must mean, or ""."""
    names = {i.partition(":")[2] for r in BR.parts_table()
             for i in ([r["symbol"]] if kind == "symbol" else r["footprints"]) if i.partition(":")[0] == lib}
    if name in names:
        return ""
    hit = difflib.get_close_matches(name, names, 1, 0.85)
    return hit[0] if hit else ""


def _board(idea):
    w = h = n = None
    for line in idea.splitlines():
        if w is None and re.search(r"board|layer", line, re.I):
            m = re.search(r"(?<![\d.])(\d{2,3}(?:\.\d+)?)\s*[x×]\s*(\d{2,3}(?:\.\d+)?)\s*mm", line)
            if m:
                w, h = float(m.group(1)), float(m.group(2))
        if n is None:
            m = re.search(r"\b(\d)[\s-]*layers?\b", line, re.I)
            if m:
                n = int(m.group(1))
    return {"width_mm": w, "height_mm": h, "layers": n} if w and n else {}


def rename(net, pairs):
    for a, b in pairs:
        net = net.replace(a, b)
    return net


def plan(idea, clean, log):
    """The planner's plan dict from the brief's module table, or None when the brief has none.
    Raises ValueError when the table is there but does not add up."""
    rows = _table(idea, "module", "contents", "parts", "provides", "uses")
    if not rows:
        return None
    mods, extra = [], {}
    for name, contents, parts, prov, uses in rows:
        key = name.upper()
        m = re.match(r"copy of ([\w-]+)\s*:?\s*(.*)$", contents, re.I)
        if m:
            src = next((x for x in mods if x["name"] == m.group(1).upper()), None)
            if not src or "copy_of" in extra[src["name"]]:
                raise ValueError(f"module {name} is a copy of {m.group(1)}, which is not a module above it")
            pairs = [tuple(x.strip() for x in re.split(r"=", p)) for p in _list(m.group(2))]
            if any(len(p) != 2 or not p[0] for p in pairs):
                raise ValueError(f"module {name}: write its net changes as 'RFA_ = RFB_, SPI1_ = SPI2_'")
            mods.append({"name": key, "prompt": f"Copy of {src['name']}", "parts": list(src["parts"]),
                         "provides": [rename(n, pairs) for n in src["provides"]],
                         "uses": [rename(n, pairs) for n in src["uses"]]})
            extra[key] = {"copy_of": src["name"], "pairs": [list(p) for p in pairs]}
            continue
        need = {}
        for p in _list(parts):
            nm, k = _NUM_X.match(p).groups()
            need[nm] = need.get(nm, 0) + int(k or 1)
        mods.append({"name": key, "prompt": contents, "parts": list(need), "provides": _list(prov), "uses": _list(uses)})
        extra[key] = {"need": need}
    names = [m["name"] for m in mods]
    if len(set(names)) != len(names):
        raise ValueError("two modules have the same name")
    where = {}
    for m in mods:
        for n in set(m["provides"] + m["uses"]) - {"GND"}:
            where.setdefault(n, []).append(m["name"])
    lonely = [f"{n} ({w[0]})" for n, w in where.items() if len(w) == 1]
    if lonely:
        raise ValueError("these nets are listed for only one module: " + ", ".join(sorted(lonely)))
    m = re.search(r"design name:\s*`?([\w-]+)", idea, re.I)
    p = clean({"name": m.group(1) if m else "board", "board": _board(idea), "modules": mods})
    if [m["name"] for m in p["modules"]] != names:
        raise ValueError(f"only {len(p['modules'])} of the {len(names)} modules could be used")
    for m in p["modules"]:
        m.update(extra[m["name"]])
    p["exact"] = True
    log(f"[plan] module plan read from the brief: {len(names)} modules, no planning call needed")
    return p


def given_modules(idea):
    """{module: [parts]} from the brief's connection table. Raises ValueError when a row can't be used."""
    out, seen, bad = {}, set(), []
    for mod, ref, value, sym, fp, pins in _table(idea, "module", "ref", "value", "lib symbol", "lib footprint", "pins"):
        d = {}
        for x in _list(pins):
            k, eq, n = x.partition("=")
            if not (eq and k.strip() and n.strip()) or k.strip() in d:
                bad.append(f"{ref}: can't read pin '{x}'")
            d[k.strip()] = n.strip()
        if ref in seen:
            bad.append(f"{ref} is listed twice")
        if ":" not in sym or ":" not in fp or not d:
            bad.append(f"{ref}: needs a symbol, a footprint and pins")
        seen.add(ref)
        out.setdefault(mod.upper(), []).append(
            {"ref": ref, "value": value, "symbol": sym, "footprint": fp, "module": mod.upper(), "pins": d})
    m = re.search(r"\((\d+) parts in this table\)", idea)
    if m and int(m.group(1)) != len(seen):
        bad.insert(0, f"the brief says {m.group(1)} parts but {len(seen)} arrived, so the file was cut off or changed")
    if bad:
        raise ValueError("; ".join(bad[:10]))
    return out


def is_given(part):
    """True when this part is in the brief's connection table, or in a module copied from one there."""
    names = {r[0].upper() for r in _table(BR.IDEA, "module", "ref", "value", "lib symbol", "lib footprint", "pins")}
    for name, contents in _table(BR.IDEA, "module", "contents"):
        m = re.match(r"copy of ([\w-]+)", contents, re.I)
        if m and m.group(1).upper() in names:
            names.add(name.upper())
    return str(part.get("module", "")).upper() in names


def check_given(given, p, symbol_pins):
    """What is wrong with the connection table: names, pins, and the parts and nets the module plan asks for."""
    mods = {m["name"]: m for m in p["modules"]}
    out = [f"module {n} of the connection table is not a designed module of the plan" for n in given
           if n not in mods or mods[n].get("copy_of")]
    libs, info = {}, {}
    for parts in given.values():
        for q in parts:
            for kind, key in (("symbol", "symbol"), ("footprint", "footprint")):
                libs.setdefault((kind, q[key]), q["ref"])
    for (kind, name), ref in libs.items():
        if kind == "symbol":
            info[name] = symbol_pins(name)
        if not (info.get(name) if kind == "symbol" else BR._exists(kind, name)):
            out.append(f"{ref}: {kind} {name} is not in the libraries")
    for n, parts in given.items():
        for q in parts:
            have = info.get(q["symbol"])
            wrong = [k for k in q["pins"] if have and k not in have]
            if wrong:
                out.append(f"{q['ref']}: {q['symbol']} has no pin {', '.join(wrong)}")
        if n in mods and not mods[n].get("copy_of"):
            m = mods[n]
            out += [f"{n}: {x}" for x in module_problems(m, {"parts": parts}, {k: table_symbol(k) for k in m.get("need") or {}})]
    return out


def brief_for_module(idea):
    """The brief without the module table and the parts table (both are given to the module separately)."""
    text = re.sub(r"(?ms)^## Module plan.*?(?=^## )", "", idea)
    text = re.sub(r"(?ms)^## Parts to use.*?(?=^## |\Z)", "", text)
    text = re.sub(r"(?ms)^## Connections.*?(?=^## |\Z)", "", text)
    text = re.sub(r"(?ms)^## Placement notes.*?(?=^## |\Z)", "", text)
    return text.strip()[:BRIEF_LIMIT]


def module_text(m, idea):
    lines = ["", "THE FULL DESIGN BRIEF follows. Take the exact values, pin numbers and connections of THIS module from "
             "it; ignore everything that belongs to other modules. Every part the brief gives this module is wanted, "
             "also test points, 0 ohm links and not-fitted footprints (value DNP); this overrides the general spec "
             "size rules. Give net names to all inside nets that do not look like another module's net. A capacitor on a net above 10 V has "
             "its voltage rating in its value, at least 1.25 x the net voltage (100nF 50V)."]
    if m.get("need"):
        lines.append("This module must contain: " + ", ".join(f"{k} x{v}" for k, v in m["need"].items()) + ".")
    return "\n".join(lines + ["--- BRIEF ---", brief_for_module(idea), "--- END OF BRIEF ---"])


def apply_pin_map(part, idea, info):
    """Put the brief's pin map on the MCU part. info: pin number -> (name, alternates) of its symbol."""
    pm, ports = pin_map(idea), pin_ports(idea)
    bad = [f"{k} ({ports.get(k)})" for k in pm if k not in info
           or (ports.get(k) and not re.match(rf"{re.escape(ports[k])}(?![0-9])", info[k][0], re.I))]
    if bad:
        return [], bad
    pins, moved = part.setdefault("pins", {}), []
    nets = {n: k for k, n in pm.items()}
    for k in list(pins):                                # a mapped net on any other pin of the MCU is a mistake
        if pins[k] in nets and nets[pins[k]] != str(k):
            moved.append(f"{pins[k]} {k}->{nets[pins[k]]}")
            del pins[k]
    for k, n in pm.items():
        if pins.get(k) != n:
            if k in pins:
                moved.append(f"pin {k} {pins[k]}->{n}")
            pins[k] = n
    return moved, []


def module_problems(m, spec, symbols):
    """What the brief's plan asks of this module and the spec does not have yet."""
    parts = spec.get("parts") or []
    out = []
    for name, k in (m.get("need") or {}).items():
        sym = symbols.get(name)
        have = sum(1 for p in parts if p.get("symbol") == sym)
        if sym and have < k:
            out.append(f"this module needs {k} x {sym} ({name}) but has {have}: add what is missing")
    have = {n for p in parts for n in (p.get("pins") or {}).values()}
    for n in dict.fromkeys(m["provides"] + m["uses"]):
        if n not in have:
            out.append(f"net {n} is planned for this module but no pin is on it: connect it as the brief says, "
                       f"with exactly this name")
    return out


def copy_module(m, src_spec, src, shared, is_rail):
    """The finished spec of module `src` with nets and references changed for its copy `m`."""
    spec = json.loads(json.dumps(src_spec))
    pairs = [tuple(x) for x in m["pairs"]]
    shift = m["ref_base"] - src["ref_base"]
    keep = {n for n in src["provides"] + src["uses"] if rename(n, pairs) == n} | {"GND"}
    for part in spec.get("parts", []):
        part["module"] = m["name"]
        part["ref"] = re.sub(r"(\d+)$", lambda x: str(int(x.group(1)) + shift), str(part.get("ref", "")))
        own = part.get("value")
        for k, n in (part.get("pins") or {}).items():
            new = rename(n, pairs)
            if new == n and n not in keep and not is_rail(n):
                new = f"{m['name']}_{n}"                  # an inside net: its own name in the copy
            part["pins"][k] = new
            if own == n:                                  # a test point named after its net (plan-fix v1.6)
                part["value"] = new
    return spec
