"""Pin table model: datasheet rows -> pins with KiCad electrical types and layout roles.

Everything here is deterministic. Pin numbers and names come only from the datasheet rows.
"""
import re
from dataclasses import dataclass, field, asdict

KICAD_TYPES = {"input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified",
               "power_in", "power_out", "open_collector", "open_emitter", "no_connect"}

# datasheet "Type" column codes -> KiCad electrical type
_TYPE_CODES = [
    (r"^(p|pwr|power|s|supply|pi|p\s*in|power\s*in(put)?|pwr\s*in)$", "power_in"),
    (r"^(po|p\s*out|power\s*out(put)?|pwr\s*out)$", "power_out"),
    (r"^(g|gnd|ground)$", "power_in"),
    (r"^(i/o|io|b|bi|bidir|bidirectional|inout|in/out|d\s*i/o|a\s*i/o|i/o/z|dio)$", "bidirectional"),
    (r"^(i|in|input|di|d\s*in|digital\s*in(put)?|i\s*\(?pu\)?|i\s*\(?pd\)?|ipu|ipd|i-pu|i-pd)$", "input"),
    (r"^(o|out|output|do|d\s*out|digital\s*out(put)?|o\s*\(?pp\)?)$", "output"),
    (r"^(od|o/od|open[\s-]*drain|oc|open[\s-]*collector|o\s*\(?od\)?)$", "open_collector"),
    (r"^(oz|o/z|tri[\s-]*state|3[\s-]*state|ts)$", "tri_state"),
    (r"^(a|ai|ao|a\s*in|a\s*out|analog|analogue|rf|a/i|a/o|x|xtal|osc)$", "passive"),
    (r"^(nc|n/c|n\.c\.|dnc|no\s*connect)$", "no_connect"),
]

GROUND_RE = re.compile(r"^(~?\{?)(A|D|P|S|R|E|SIG|PWR|DC|RF|CHASSIS)?_?(GND|VSS|VEE|GROUND)(\w|/)*$|"
                       r"^(EP|EPAD|E-PAD|PAD|THERMAL[_ ]?PAD|TAB)$|^\w*_GND\w*$", re.I)
POWER_RE = re.compile(r"^(A|D|P|IO|PA|RF|LDO|DCDC)?_?V(DD|CC|BAT|IN|IO|DDIO|DDA|DDD|REG|CORE|CAP|SUP|S|BUS|USB|PP|LED|REF|_?\w*)?\w*(/\w+)?$|"
                      r"^(AVDD|DVDD|IOVDD|PVDD|VPP|PWR|SUPPLY)\w*$", re.I)
EP_NUMBER_RE = re.compile(r"^(0|EP|EPAD|E-PAD|PAD|TAB|THERMAL\s*PAD|GND\s*PAD|EXP(OSED)?(\s*PAD)?|PADDLE)$", re.I)
SUPPLY_DESC = re.compile(r"\b(supply|power supply|output voltage|converter output|regulated (power|output|supply)|"
                         r"ldo output|core voltage)\b", re.I)
RF_RE = re.compile(r"^RF|^ANT", re.I)
NC_NAME_RE = re.compile(r"^(NC|N/C|N\.C\.|DNC|RESERVED|RSVD)\d*$", re.I)


@dataclass
class Pin:
    number: str
    name: str
    type: str = "unspecified"          # KiCad electrical type
    role: str = "other"                # power | ground | input | output | bidir | passive | nc | other
    ds_type: str = ""                  # raw datasheet type cell
    description: str = ""
    page: int = 0                      # 1-based datasheet page the row came from
    ds_number: str = ""                # number as written in the datasheet (differs for EP remaps)
    notes: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def clean_cell(s):
    s = (s or "").replace("–", "-").replace("—", "-").replace(" ", " ").replace("ﬁ", "fi")
    return re.sub(r"[ \t]+", " ", s).strip()


def clean_name(s):
    """Pin name from a table cell: joins lines broken after '/', '_' or '-', drops footnote marks and a trailing
    '(alternate name)' line (ST: 'PC14-OSC32_IN (OSC32_IN)' -> 'PC14-OSC32_IN')."""
    s = clean_cell(s)
    if "(" in s and not s.startswith("("):
        s = re.sub(r"\s*\(\s*[^()]*\)\s*$", "", s)
    s = re.sub(r"-\s*\n\s*", "-", s)
    s = re.sub(r"\s*([/_])\s*\n\s*", r"\1", s)
    s = re.sub(r"\s*\n\s*([/_])\s*", r"\1", s)
    s = s.replace("\n", "")
    s = re.sub(r"\(\d\)$|\[\d\]$|\*+$|†$", "", s).strip()     # footnote markers
    s = re.sub(r"\s+", "", s) if re.fullmatch(r"[A-Za-z0-9_/\-\.\s]+", s) and len(s.split()) <= 2 and \
        not re.search(r"[a-z]{3,}\s+[a-z]{3,}", s) else s
    return s


def type_from_code(code):
    c = clean_cell(code).lower().replace("\n", " ")
    c = re.sub(r"\s*\(.*?\)\s*$", lambda m: m.group(0) if re.search(r"pu|pd|pp|od", m.group(0)) else "", c).strip()
    c = c.strip(" .,;")
    if not c or c in ("-", "--", "n/a"):
        return None
    for rx, t in _TYPE_CODES:
        if re.match(rx, c):
            return t
    return None


def split_numbers(cell):
    """'5, 13, 20' / '13-15' / '0 (EP)' -> list of pin numbers. Returns ([...], note)."""
    c = clean_cell(cell).replace("\n", " ")
    if not c:
        return [], None
    if EP_NUMBER_RE.match(c) or re.match(r"^(0|EP)\s*\(?\s*(EP|exposed\s*pad|paddle)\s*\)?$", c, re.I):
        return ["EP" if not c.startswith("0") else "0"], None
    parts = [p for p in re.split(r"\s*[,;]\s*|\s+and\s+|\s+", c) if p]
    out, note = [], None
    for p in parts:
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", p)
        if m and int(m.group(2)) > int(m.group(1)) and int(m.group(2)) - int(m.group(1)) < 64:
            out += [str(i) for i in range(int(m.group(1)), int(m.group(2)) + 1)]
            note = f"range {p} expanded"
        elif re.fullmatch(r"\d{1,4}|[A-Z]{1,2}\d{1,2}|EP|EPAD|PAD", p, re.I):
            out.append(p.upper() if not p.isdigit() else str(int(p)))
        else:
            return [], f"unreadable pin number cell {c!r}"
    return out, note


def classify(pin):
    """Set role (and type if the datasheet gave none) from datasheet type, name and description."""
    name, desc = pin.name.upper(), pin.description.lower()
    t = type_from_code(pin.ds_type)
    if NC_NAME_RE.match(name):
        pin.type, pin.role = "no_connect", "nc"
        if name.startswith(("DNC", "RES", "RSVD")):
            pin.type = "unspecified"
            pin.notes.append("reserved/DNC: left unconnected, not marked no_connect")
        return pin
    if GROUND_RE.match(name) or (t in ("power_in", None) and re.search(r"\bground\b", desc) and "ground" in desc[:40]
                                 and not POWER_RE.match(name)):
        pin.type, pin.role = "power_in", "ground"
        return pin
    is_out = bool(re.search(r"\b(output|regulat\w* (supply )?output|regulator out|decoupl|ldo out|supply out)\b", desc)) \
        and not re.search(r"\b(input|supply input)\b", desc[:40])
    supply = bool(SUPPLY_DESC.search(desc)) and not RF_RE.match(name) and not desc.startswith("rf ")
    if t in ("power_in", "power_out") or (t is None and POWER_RE.match(name)) or \
            (supply and t in (None, "input", "output")):
        is_out = is_out or t == "output"
        pin.type = "power_out" if (t == "power_out" or is_out) else "power_in"
        pin.role = "power"
        return pin
    if RF_RE.match(name) or desc.startswith("rf "):
        t = "passive"                    # RF ports are passive by KiCad convention
        pin.notes.append("RF port: passive")
    if t is None and pin.ds_type.strip() in ("-", "\u2013", "\u2014"):
        t = "passive"                    # '-' = analog / no direction (Semtech style)
    if t is None:
        t = _type_from_desc(desc) or "unspecified"
        if t == "unspecified":
            pin.notes.append("no datasheet type; marked unspecified")
    pin.type = t
    pin.role = {"input": "input", "output": "output", "bidirectional": "bidir", "tri_state": "output",
                "open_collector": "output", "open_emitter": "output", "passive": "passive",
                "no_connect": "nc"}.get(t, "other")
    return pin


def _type_from_desc(desc):
    if re.search(r"\b(input/output|i/o|bidirectional)\b", desc):
        return "bidirectional"
    if re.search(r"\bopen[- ]drain\b", desc):
        return "open_collector"
    if re.search(r"\b(antenna|rf |rf$|crystal|xtal|oscillator|inductor|coil|analog|capacitor|resistor)\b", desc):
        return "passive"
    if re.search(r"^(digital )?input\b|\binput\b", desc):
        return "input"
    if re.search(r"^(digital )?output\b|\boutput\b", desc):
        return "output"
    return None


def remap_exposed_pad(pins, ep_number):
    """Datasheet 'pin 0' / 'EP' rows -> the footprint's EP pad number (e.g. 25 on QFN-24-1EP)."""
    for p in pins:
        if EP_NUMBER_RE.match(p.number) or (p.number == "0"):
            if ep_number:
                p.notes.append(f"datasheet pin {p.number} (exposed pad) -> footprint pad {ep_number}")
                p.number = str(ep_number)
            if GROUND_RE.match(p.name) or "ground" in p.description.lower() or p.name.upper() in ("EP", "PAD", "EPAD"):
                if p.name.upper() in ("EP", "PAD", "EPAD", "E-PAD"):
                    p.name = "GND"
                    p.notes.append("exposed pad named GND (datasheet describes it as ground)")
                p.type, p.role = "power_in", "ground"
    return pins


_SWAPS = (("0", "O"), ("O", "0"), ("1", "I"), ("I", "1"), ("l", "1"))


def fix_lookalike_names(pins, ds_text):
    """Datasheet typos like 'DI010' for DIO10 (LR2021 rev 1.1, pin 8). A name is changed only when:
    one O/0 or I/1 swap turns it into a member of a bus its neighbours already form (DIO5..DIO11),
    the original name belongs to no bus, and the corrected name is printed elsewhere in the datasheet
    (e.g. the pinout figure). Returns a list of 'old -> new' notes."""
    base = lambda n: re.sub(r"\d+$", "", n.upper())  # noqa: E731
    bases = {}
    for p in pins:
        bases[base(p.name)] = bases.get(base(p.name), 0) + 1
    toks = set(re.findall(r"[A-Za-z0-9_/]+", ds_text))
    fixes = []
    for p in pins:
        if bases.get(base(p.name), 0) > 1:
            continue
        for i, ch in enumerate(p.name):
            for a, b in _SWAPS:
                if ch != a:
                    continue
                v = p.name[:i] + b + p.name[i + 1:]
                if bases.get(base(v), 0) >= 2 and v in toks and not any(q.name == v for q in pins):
                    fixes.append(f"pin {p.number}: datasheet table says {p.name}, pinout/bus says {v}")
                    p.notes.append(f"name corrected from datasheet table typo {p.name!r} (pinout figure and "
                                   f"neighbouring pins say {v})")
                    p.name = v
                    break
            else:
                continue
            break
    return fixes
