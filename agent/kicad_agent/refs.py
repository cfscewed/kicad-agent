"""Places on the board (J1, F1, U1) in a brief's part lists, and answers to part questions (plan-fix v1.16).

A brief may name a part only by its place, "J1". That is no part number: looking it up finds other parts (J1 found the
datasheets of MMBFJ111), and making it from a datasheet can't work. Here code reads from the brief which part is at that
place, or the question says that the brief doesn't tell. An answer may use the place or the part number, in normal words.

Fuses, battery holders, headers and USB sockets have no pin table to read, so they aren't made from a datasheet either: the
library's own footprint for that part number is used with the standard symbol.
"""
import json
import re

REF = re.compile(r"(?:U|J|F|Q|D|K|L|R|C|X|Y|P|S|T|SW|JP|CN|TB|TP|FB|IC|BT|BAT|LED|ANT|RV|CON|XTAL|VR|MK|LS|BZ)\d{1,3}", re.I)
_LIBID = re.compile(r"[A-Za-z0-9_.+\-]+:[A-Za-z0-9_.,+\-]+")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-.+/#]*")
_VALUE = re.compile(r"\d+(?:\.\d+)?(?:[a-zµμΩ%]{1,4}|[VAWRKMF])\d*(?:[/\-].*)?$", re.I)
_PACKAGE = re.compile(r"(?:SOT|SOIC|SOP?|SSOP|TSSOP|MSOP|QFN|DFN|U?QFN|VQFN|WSON|VSON|SON|LQFP|TQFP|QFP|BGA|LGA|DPAK|TO|SOD|SMA|SMB|SMC|"
                      r"HSOIC|DIP|USB|RJ|IEC|IPC|AEC|RS|WS|UL|ISO|KICAD)-?[\d.]*(?:-\d+)*[A-Z]?$|USB.?C|USB\d|[A-Z]{3}7628|[A-Z]{3}[0-3]\d{4}H(?:-\d{3,4}[A-Z]?)?$", re.I)
ROWS = {}        # part number -> (symbol, footprint): standard parts found in the libraries in this run
REF_OF = {}      # part number (upper case) -> its place on the board, for the questions


def is_ref(name):
    return bool(REF.fullmatch((name or "").strip()))


def is_mpn(t):
    """A word that looks like a part number: not a value, a package, a pin list or a place."""
    if len(t) < 5 or "_" in t or not re.search(r"[A-Z]", t) or not re.search(r"\d", t):
        return False
    if is_ref(t) or _VALUE.match(t) or _PACKAGE.match(t):
        return False
    return len(t.split("/")[0]) >= 5


def _cells(line):
    return [c.strip().strip("`*") for c in line.strip().strip("|").split("|")]


def _first_mpn(text):
    for m in _TOKEN.finditer(text):
        t = m.group(0).strip(".,-/")
        if is_ref(t):
            return ""                                   # the next place on the board: its part isn't ours
        if is_mpn(t):
            return t
    return ""


def in_brief(ref, idea):
    """Part numbers the brief gives for this place, e.g. ['MF-R200']. More than one: the brief contradicts itself."""
    found, word = [], re.compile(rf"(?<![\w-]){re.escape(ref)}(?![\w-])", re.I)
    for line in idea.splitlines():
        if not word.search(line):
            continue
        if line.lstrip().startswith("|"):
            cells = _cells(line)
            if any(ref.upper() in [x.strip().upper() for x in c.split(",")] for c in cells[:2]):
                ids = [c for c in cells if _LIBID.fullmatch(c)]
                hit = next((t for c in cells if c not in ids and "=" not in c for t in [_first_mpn(c)] if t), "")
                found += [hit] if hit else ids[:1]
                continue
            pieces = [p for c in cells for p in re.split(r"[;]|\. ", c)]
        else:
            pieces = re.split(r"[;]|\. ", line)
        for p in pieces:
            for m in word.finditer(p):
                hit = _first_mpn(p[m.end():m.end() + 90])
                if not hit:                              # "MF-R200 (F1)", "MF-R200 as F1"
                    b = re.search(r"([A-Za-z0-9][\w\-.+/#]*)\s*(?:\(|as |for )\s*$", p[:m.start()])
                    hit = b.group(1) if b and is_mpn(b.group(1)) else ""
                if hit:
                    found.append(hit)
    out = []
    for f in sorted(dict.fromkeys(found), key=len, reverse=True):      # TPS62840 and TPS62840DLCR are one part
        if not any(o.upper().startswith(f.upper()) for o in out):
            out.append(f)
    return out


def _rename(m, old, new):
    """Part `old` of a module becomes `new` ("" = left out), in its list and in what the brief's table asks for."""
    parts = []
    for n in m.get("parts") or []:
        n = new if n.upper() == old.upper() else n
        if n and n.upper() not in [x.upper() for x in parts]:
            parts.append(n)
    m["parts"] = parts
    need = m.get("need")
    if need:
        for k in [k for k in need if k.upper() == old.upper()]:
            k_n = need.pop(k)
            if new:
                need[new] = max(need.get(new, 0), k_n)


def resolve(p, idea, answers, log):
    """Put part numbers in the place of J1, F1, ... in the plan. -> the brief, with your answers added to it."""
    ROWS.clear()
    REF_OF.clear()
    places = p.setdefault("places", {})                   # kept with the saved plan for a resumed run
    notes = [f"{r} is {n}." if n else f"Leave out {r}: it is not on this board." for r, n in places.items()]
    REF_OF.update({n.upper(): r for r, n in places.items() if n})
    for m in p.get("modules") or []:
        for ref in [n for n in m.get("parts") or [] if is_ref(n)]:
            a = answers.get(ref.upper())
            if a is not None:
                new = a[1:] if a.startswith("=") else a.partition(":")[2]
                log(f"[parts] {ref}: " + (f"{new} (your answer)" if new else "left out (your answer)"))
                notes.append(f"{ref} is {new}." if new else f"Leave out {ref}: it is not on this board.")
            else:
                hits = in_brief(ref, idea)
                if len(hits) != 1:
                    continue
                new = hits[0].partition(":")[2] or hits[0]
                log(f"[parts] {ref}: the brief says {new}")
                notes.append(f"{ref} is {new}.")
            places[ref.upper()] = new
            if new:
                REF_OF[new.upper()] = ref.upper()
            _rename(m, ref, new)
            m["prompt"] = (m.get("prompt") or "").rstrip() + " " + notes[-1]
    return idea.rstrip() + "\n\n## Part choices\n" + "\n".join(f"- {n}" for n in dict.fromkeys(notes)) + "\n" if notes else idea


def why_stuck(ref, idea):
    hits = in_brief(ref, idea)
    return (f"the brief names more than one part for this place ({', '.join(hits[:3])})" if hits else
            "the brief gives only this place on the board, no part number")


# ---------------------------------------------------------------- standard parts that are in the libraries already

def _symbol_for(lib, name):
    if lib == "Fuse":
        return "Device:Polyfuse" if re.search(r"Bourns_MF|Polyfuse|PTC|Littelfuse_(?:RUE|RXE|16R|72R|60R|30R)", name, re.I) else "Device:Fuse"
    if lib == "Battery":
        return "Device:Battery_Cell"
    m = re.search(r"_1x(\d\d)(-\d*MP)?_", name)
    if m and lib.startswith(("Connector_JST", "Connector_Molex", "Connector_PinHeader", "Connector_PinSocket")):
        return (f"Connector_Generic_MountingPin:Conn_01x{m.group(1)}_MountingPin" if m.group(2) else
                f"Connector_Generic:Conn_01x{m.group(1)}")
    if lib == "Connector_USB" and name.startswith("USB_C_Receptacle") and "_16P_" in name:
        return "Connector:USB_C_Receptacle_USB2.0_16P"
    return ""


def _shorter(mpn):
    """The part number, then without its packing and plating endings: MF-RHT200/32-AP, MF-RHT200; B2B-PH-K-S, B2B-PH-K."""
    out = [mpn]
    t = mpn.split("/")[0]
    while len(t) >= 6 and re.search(r"\d", t):
        out.append(t)
        if "-" not in t:
            break
        t = t.rpartition("-")[0]
    return list(dict.fromkeys(out))


def standard(mpn, call_tool):
    """('Lib:Symbol', 'Lib:Footprint') when the libraries have exactly one footprint for this part number, else None."""
    for q in _shorter(mpn):
        try:
            r = json.loads(call_tool("search_parts", {"query": q, "kind": "footprint", "limit": 20}))
        except Exception:
            return None
        rx = re.compile(rf"(?<![A-Za-z0-9]){re.escape(q)}(?![A-Za-z0-9])", re.I)
        hits = {f"{h['lib']}:{h['name']}": _symbol_for(h["lib"], h["name"]) for h in (r.get("parts") or [])
                if h.get("kind", "footprint") == "footprint" and rx.search(str(h.get("name", "")))}
        if hits:
            if len(hits) > 1:
                return None
            (fp, sym), = hits.items()
            return (sym, fp) if sym else None
    return None


def from_library(missing, log, call_tool, forget):
    """Takes the standard parts out of the list of missing parts; they go to the parts table of the brief."""
    from . import board_rules as BR
    left = []
    for x in missing:
        hit = None if is_ref(x[0]) else standard(x[0], call_tool)
        if hit:
            ROWS[x[0]] = hit
            log(f"[parts] {x[0]}: in the libraries as {hit[1]} with symbol {hit[0]}")
            BR.set_idea(with_rows(BR.IDEA))
            forget(x[0])
        else:
            left.append(x)
    return left


def with_rows(idea):
    """The brief with a parts table for the standard parts."""
    new = [f"| {n} | {s} | {f} |" for n, (s, f) in ROWS.items() if f"| {n} | {s} |" not in idea]
    if not new:
        return idea
    return idea.rstrip() + "\n\n## Parts to use (from the libraries)\n| Ref / use | Symbol | Footprint |\n|---|---|---|\n" + "\n".join(new) + "\n"


# ---------------------------------------------------------------- answers in normal words

_OUT = r"(?:skip|leave(?:\s+out)?|drop|remove|omit|delete|exclude|don'?t\s+(?:use|need|want|fit)|do\s+not\s+(?:use|need|want|fit)|no\s+need\s+for|without)"
_SAYS = (r"(?:use|using|is|try|swap|change\s+(?:it\s+)?to|replace\s+(?:it\s+)?with|make\s+it|skip|leave|drop|remove|omit|retry|approve|"
         r"datasheet|footprint|package|pin|https?://|no\b|not\s+(?:needed|fitted))")
NEW_BOARD = re.compile(r"\b(?:design|build|create|generate|route|draw|make)\b.{0,60}\b(?:board|pcb|schematic|project|circuit|kicad)\b|\bpcb for\b", re.I)


def read_answers(text, names):
    """[(name, answer)] from a short reply. names: part numbers and places of the open questions."""
    t = (text or "").replace("\u2019", "'")
    if not names:
        return []
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    name = rf"(?<![\w-])(?:{alt})(?![\w-])"
    real = {n.upper(): n for n in names}
    out, taken = {}, []
    if re.fullmatch(rf"\s*(?:please\s+)?{_OUT}\s+(?:them\s+)?(?:all|everything|the\s+rest|the\s+others?|all\s+of\s+them)(?:\s+of\s+them)?(?:\s+out)?[\s.!]*", t, re.I):
        return [(n, "skip") for n in names]
    for m in re.finditer(rf"\b{_OUT}\s+(?:the\s+)?({name}(?:\s*(?:,|and|&|\+|or)+\s*(?:and\s+)?{name})*)", t, re.I):
        for n in re.findall(name, m.group(1), re.I):
            out.setdefault(real[n.upper()], "skip")
        taken.append(m.span())
    # J1: ..., J1 use ..., J1 - leave out ; an answer runs until the next part's answer or the end of the line
    starts = [m for m in re.finditer(rf"({name})\s*(?:[:=]|->|,|-)?\s*(?={_SAYS})|({name})\s*(?:[:=]|->)\s*", t, re.I)
              if not any(a <= m.start() < b for a, b in taken)]
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(t)
        a = re.split(r"[\n;]", t[m.end():end])[0].strip(" ,.")
        a = re.sub(r",?\s+and$", "", a)
        if a:
            out.setdefault(real[(m.group(1) or m.group(2)).upper()], tidy(a))
    m = re.fullmatch(rf"\s*({name})\s+([A-Za-z0-9][\w\-.+/#]{{3,40}})[\s.]*", t, re.I)      # "J1 BK-18650-PC2"
    if m and not out and re.search(r"\d", m.group(2)):
        out[real[m.group(1).upper()]] = "use " + m.group(2)
    return list(out.items())


def tidy(a):
    """One answer in the words parse_answer() knows."""
    a = re.sub(r"(?:\s+(?:please|instead|thanks|then))+[.!]*$", "", a.strip(), flags=re.I)
    if re.match(r"(?:skip|leave|drop|remove|omit|delete|no$|not\s+(?:needed|fitted)|without)", a, re.I):
        return "skip"
    m = re.search(r"https?://\S+", a)
    if m:
        return "datasheet " + re.sub(r"(ti\.com/\S*?)\?\S*$", r"\1", m.group(0))       # TI's tracking text isn't part of the link
    return re.sub(r"^(?:is|using|try|make\s+it|change\s+(?:it\s+)?to|replace\s+(?:it\s+)?with|use)\s+(?:the\s+|an?\s+)?", "use ", a, flags=re.I)
