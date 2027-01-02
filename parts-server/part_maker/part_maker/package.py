"""Footprint by package: read the package from the datasheet, pick the KiCad standard footprint.

1. package_facts(text, pins)   family + pin count from the package names in the text (QFN24, "24-pin QFN",
                               "QFN 24L"), body "4 x 4 mm", pitch ("0.5 mm pitch", dimension 'e 0.50 BSC'),
                               exposed pad (dimension rows D2 / E2, "exposed pad 2.6 x 2.6"). The pin table's own
                               pin count and pin-0/EP row decide between candidates; the text never adds pins.
2. match(facts, index)         standard footprints of that family with the same pin count, EP yes/no, body and
                               pitch; EP size within 0.15 mm. Exactly one body left -> 'exact'. Several (EP size
                               unknown, two pitches...) -> 'ambiguous' with the candidates -> review.
Nothing is generated here; footprints from package drawings come later.
"""
import os
import re
import shutil
import subprocess

# datasheet word -> KiCad family group
GROUPS = {
    "QFN": "QFN", "VQFN": "QFN", "WQFN": "QFN", "UQFN": "QFN", "TQFN": "QFN", "HVQFN": "QFN", "VFQFN": "QFN",
    "XQFN": "QFN", "MLF": "QFN", "MLPQ": "QFN", "LFCSP": "QFN", "QFN-EP": "QFN",
    "DFN": "DFN", "WDFN": "DFN", "UDFN": "DFN", "TDFN": "DFN", "VDFN": "DFN", "XDFN": "DFN",
    "SON": "SON", "WSON": "SON", "VSON": "SON", "USON": "SON", "X2SON": "SON",
    "SOIC": "SOIC", "SO": "SOIC", "SOP": "SOP",
    "TSSOP": "TSSOP", "HTSSOP": "TSSOP", "MSOP": "MSOP", "VSSOP": "VSSOP", "SSOP": "SSOP",
    "LQFP": "LQFP", "TQFP": "TQFP", "QFP": "QFP",
    "SOT-23": "SOT-23", "SOT23": "SOT-23", "SC-70": "SC-70", "SC70": "SC-70", "SOT-223": "SOT-223",
}
# KiCad family names that belong to each group (first token of the footprint name)
KICAD_FAMS = {
    "QFN": {"QFN", "VQFN", "WQFN", "UQFN", "TQFN", "HVQFN"},
    "DFN": {"DFN", "WDFN", "UDFN", "TDFN", "VDFN"},
    "SON": {"WSON", "VSON", "USON", "SON", "X2SON", "Texas_X2SON"},
    "SOIC": {"SOIC"}, "SOP": {"SOP"}, "TSSOP": {"TSSOP", "HTSSOP"}, "MSOP": {"MSOP"}, "VSSOP": {"VSSOP"},
    "SSOP": {"SSOP"}, "LQFP": {"LQFP"}, "TQFP": {"TQFP"}, "QFP": {"QFP"},
}
_FAM_RX = "|".join(sorted((re.escape(k) for k in GROUPS), key=len, reverse=True))
PKG_A = re.compile(rf"\b({_FAM_RX})[\s\-_]?(\d{{1,3}})(?:[\s\-]?(?:L|LD|PIN|LEAD))?\b", re.I)      # QFN24, QFN-24, QFN 24L
PKG_B = re.compile(rf"\b(\d{{1,3}})[\s\-]?(?:pin|lead|ld|terminal|ball)s?[\s\-]+(?:plastic\s+|thin\s+|very\s+thin\s+)?"
                   rf"({_FAM_RX})\b", re.I)                                                          # 24-pin QFN
BODY = re.compile(r"(\d{1,2}(?:\.\d{1,2})?)\s*(?:mm)?\s*[x×X\*]\s*(\d{1,2}(?:\.\d{1,2})?)\s*(?:[x×X\*]\s*\d(?:\.\d+)?\s*)?mm",
                  re.I)
PITCH = re.compile(r"(\d\.\d{1,3})\s*mm\s*(?:lead\s*|pin\s*|ball\s*)?pitch|pitch\s*(?:of|=|:)?\s*(\d\.\d{1,3})\s*mm", re.I)
DIM_E = re.compile(r"(?m)^\s*e\s+(\d\.\d{1,3})(?:\s+BSC|\s*$)")
DIM_EP = re.compile(r"(?<![A-Za-z0-9])(D2|E2)\s+(\d\.\d{1,3})(?:\s+(\d\.\d{1,3}))?(?:\s+(\d\.\d{1,3}))?")
EP_TXT = re.compile(r"(?:exposed|thermal)\s*(?:die\s*)?(?:attach\s*)?pad[^.\n]{0,40}?(\d\.\d{1,2})\s*(?:mm)?\s*[x×X]\s*"
                    r"(\d\.\d{1,2})\s*mm", re.I)
KICAD_NAME = re.compile(r"^(?P<fam>[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z]+)?)-(?P<pins>\d{1,3})(?:-(?P<nep>\d*)EP)?_"
                        r"(?P<w>\d+(?:\.\d+)?)x(?P<l>\d+(?:\.\d+)?)(?:x\d+(?:\.\d+)?)?mm"
                        r"(?:_P(?P<pitch>\d+(?:\.\d+)?)mm)?(?:_EP(?P<epw>\d+(?:\.\d+)?)x(?P<epl>\d+(?:\.\d+)?)mm)?(?P<rest>.*)$")


# ------------------------------------------------------------------ datasheet text
def full_text(pdf_path, max_pages=None):
    """Whole-document text: pdftotext -layout is fast on 200+ page datasheets; pdfplumber as fallback."""
    if shutil.which("pdftotext"):
        args = ["pdftotext", "-layout"] + (["-l", str(max_pages)] if max_pages else []) + [pdf_path, "-"]
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=120).stdout.split("\f")
        except (OSError, subprocess.TimeoutExpired):
            pass
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        return [(pg.extract_text() or "") for pg in pdf.pages[:max_pages]]


def package_pages(pages):
    """Pages that talk about the package (ordering info, package outline, land pattern)."""
    out = []
    for i, t in enumerate(pages):
        if re.search(r"package\s+(outline|dimension|drawing|information|marking)|land\s*pattern|"
                     r"ordering\s+information|recommended\s+(pcb\s+)?footprint|mechanical\s+(data|drawing)", t, re.I):
            out.append(i + 1)
    return out


def package_facts(pages, n_pins, has_ep):
    """pages: list of page texts. n_pins: pins in the pin table excluding the EP row."""
    text = "\n".join(pages)
    fams = {}
    for m in PKG_A.finditer(text):
        fams.setdefault((GROUPS[_canon(m.group(1))], int(m.group(2))), []).append(m.start())
    for m in PKG_B.finditer(text):
        fams.setdefault((GROUPS[_canon(m.group(2))], int(m.group(1))), []).append(m.start())
    # the pin table decides: only package names with the table's pin count count
    fit = {k: v for k, v in fams.items() if k[1] == n_pins}
    facts = {"family": None, "pins": n_pins, "ep": has_ep, "body": None, "pitch": None, "ep_size": None,
             "seen": sorted(f"{g}{n}x{len(v)}" for (g, n), v in fams.items()), "notes": []}
    if not fit:
        facts["notes"].append(f"no package name with {n_pins} pins in the datasheet text (saw {facts['seen'][:8]})")
        return facts
    groups = {}
    for (g, n), pos in fit.items():
        groups[g] = groups.get(g, 0) + len(pos)
    fam = max(groups, key=groups.get)
    if len(groups) > 1:
        facts["notes"].append(f"several package families with {n_pins} pins: {groups}")
    facts["family"] = fam
    # body: the dimensions written nearest the package names
    bodies = {}
    for pos in fit.get((fam, n_pins), []):
        # a size written right after the name ("LQFP64 (10 x 10 mm)") counts most; nearby text less
        for m in BODY.finditer(text[pos: pos + 45]):
            w, l = float(m.group(1)), float(m.group(2))
            if 0.8 <= w <= 30 and 0.8 <= l <= 30:
                bodies[(w, l)] = bodies.get((w, l), 0) + 5
                break
        for m in BODY.finditer(text[max(0, pos - 80): pos + 120]):
            w, l = float(m.group(1)), float(m.group(2))
            if 0.8 <= w <= 30 and 0.8 <= l <= 30:
                bodies[(w, l)] = bodies.get((w, l), 0) + 1
    if bodies:
        facts["body"] = max(bodies, key=bodies.get)
        if len(bodies) > 1:
            facts["notes"].append(f"body sizes near the package name: {sorted(bodies)}")
    pitches = [float(a or b) for a, b in PITCH.findall(text)] + [float(x) for x in DIM_E.findall(text)]
    pitches = [p for p in pitches if 0.3 <= p <= 2.54]
    if pitches:
        facts["pitch"] = max(set(pitches), key=pitches.count)
    if has_ep:
        ep = {}
        for row in DIM_EP.finditer(text):
            vals = [float(v) for v in row.groups()[1:] if v]
            nom = vals[1] if len(vals) == 3 else vals[0]
            ep[row.group(1)] = nom
        if "D2" in ep or "E2" in ep:
            facts["ep_size"] = (ep.get("D2", ep.get("E2")), ep.get("E2", ep.get("D2")))
        else:
            m = EP_TXT.search(text)
            if m:
                facts["ep_size"] = (float(m.group(1)), float(m.group(2)))
    return facts


def _canon(word):
    w = word.upper().replace("_", "-")
    if w in GROUPS:
        return w
    w2 = w.replace("-", "")
    return w2 if w2 in GROUPS else next(k for k in GROUPS if k.replace("-", "") == w2)


# ------------------------------------------------------------------ KiCad standard footprints
def std_roots():
    env = [p for p in os.environ.get("STD_FP_DIRS", "").split(":") if p]
    if env:
        return env
    write = os.environ.get("LIBS_WRITE_DIR", "")
    libs = [p for p in os.environ.get("PARTS_LIB_DIRS", "").split(":") if p and p != write]
    return libs + ["/usr/share/kicad/footprints"]


_INDEX = {}


def std_index(roots=None):
    """[{name, lib, path, fam, pins, ep, w, l, pitch, epw, epl, rest}] for parseable standard footprint names."""
    roots = tuple(roots or std_roots())
    if roots in _INDEX:
        return _INDEX[roots]
    out = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, dn, fs in os.walk(root):
            dn[:] = [d for d in dn if not d.startswith(".") and not d.endswith(".3dshapes")
                     and d.lower() not in ("3dmodels", "symbols", "templates")]
            if not dp.endswith(".pretty"):
                continue
            lib = os.path.basename(dp)[:-7]
            for f in fs:
                if not f.endswith(".kicad_mod"):
                    continue
                name = f[:-10]
                m = KICAD_NAME.match(name)
                if not m:
                    continue
                g = m.groupdict()
                out.append({"name": name, "lib": lib, "path": os.path.join(dp, f), "fam": g["fam"],
                            "pins": int(g["pins"]), "ep": g["nep"] is not None, "w": float(g["w"]), "l": float(g["l"]),
                            "pitch": float(g["pitch"]) if g["pitch"] else None,
                            "epw": float(g["epw"]) if g["epw"] else None, "epl": float(g["epl"]) if g["epl"] else None,
                            "rest": g["rest"]})
    _INDEX[roots] = out
    return out


def match(facts, index):
    """-> {'status': 'exact'|'ambiguous'|'none', 'footprint': rec or None, 'candidates': [names], 'reason'}"""
    fam = facts.get("family")
    if not fam:
        return {"status": "none", "footprint": None, "candidates": [], "reason": "package not found in datasheet text"}
    kfams = KICAD_FAMS.get(fam, {fam})
    c = [r for r in index if r["fam"] in kfams and r["pins"] == facts["pins"] and r["ep"] == bool(facts["ep"])]
    why = [f"{fam}-{facts['pins']}{'-EP' if facts['ep'] else ''}: {len(c)} standard footprints"]
    if facts.get("body"):
        w, l = facts["body"]
        c = [r for r in c if (abs(r["w"] - w) < 0.06 and abs(r["l"] - l) < 0.06) or
             (abs(r["w"] - l) < 0.06 and abs(r["l"] - w) < 0.06)]
        why.append(f"body {w:g}x{l:g} mm: {len(c)}")
    if facts.get("pitch"):
        c = [r for r in c if r["pitch"] is None or abs(r["pitch"] - facts["pitch"]) < 0.011]
        why.append(f"pitch {facts['pitch']:g} mm: {len(c)}")
    if facts.get("ep") and facts.get("ep_size"):
        ew, el = facts["ep_size"]
        near = [r for r in c if r["epw"] is not None and max(abs(r["epw"] - ew), abs(r["epl"] - el)) <= 0.15]
        if near:
            best = min(max(abs(r["epw"] - ew), abs(r["epl"] - el)) for r in near)
            c = [r for r in near if abs(max(abs(r["epw"] - ew), abs(r["epl"] - el)) - best) < 1e-6]
        else:
            c = []
        why.append(f"EP {ew:g}x{el:g} mm (+-0.15): {len(c)}")
    if not c:
        return {"status": "none", "footprint": None, "candidates": [], "reason": "; ".join(why)}
    # the plain footprint over its land-pattern variants (_ThermalVias, _HandSolder...)
    plain = [r for r in c if not r["rest"]] or c
    bodies = {(r["w"], r["l"], r["pitch"], r["epw"], r["epl"]) for r in plain}   # QFN- and VQFN- same body = same
    plain.sort(key=lambda r: (len(r["rest"]), r["fam"] != fam, r["name"]))
    names = [f"{r['lib']}:{r['name']}" for r in plain]
    if len(bodies) == 1 and facts.get("body"):
        return {"status": "exact", "footprint": plain[0], "candidates": names[:6], "reason": "; ".join(why)}
    if not facts.get("body"):
        why.append("body size not found in datasheet text")
    if facts.get("ep") and not facts.get("ep_size") and len({(r["epw"], r["epl"]) for r in plain}) > 1:
        why.append("exposed pad size not found (D2/E2) - several EP sizes fit")
    return {"status": "ambiguous", "footprint": None, "candidates": names[:8], "reason": "; ".join(why)}


def choose_footprint(pdf_path, n_pins, has_ep, roots=None, pages=None):
    pages = pages if pages is not None else full_text(pdf_path)
    facts = package_facts(pages, n_pins, has_ep)
    res = match(facts, std_index(roots))
    res["facts"] = facts
    res["package_pages"] = package_pages(pages)
    return res


# ------------------------------------------------------------------ which package is this part number? (v1.7)
ST_PINS = {"F": 20, "E": 24, "G": 28, "K": 32, "T": 36, "C": 48, "R": 64, "V": 100, "Z": 144, "I": 176, "B": 208,
           "N": 216}
ST_PKG = {"T": "LQFP", "U": "QFPN", "P": "TSSOP", "Y": "WLCSP", "H": "TFBGA", "I": "UFBGA"}


def st_package(mpn):
    """ST ordering code: STM32C542RCT6 -> pins R=64, package T=LQFP -> 'LQFP64'. None if not an ST code."""
    m = re.match(r"^STM32[A-Z]{1,2}\d{1,3}[A-Z]?([A-Z])([0-9A-Z])([A-Z])\d", mpn.strip().upper())
    if not m or m.group(1) not in ST_PINS or m.group(3) not in ST_PKG:
        return None
    return f"{ST_PKG[m.group(3)]}{ST_PINS[m.group(1)]}"


def lcsc_package(mpn):
    """LCSC's package field for the exact part ('LQFP-64(10x10)' -> 'LQFP64')."""
    try:
        from . import lcsc
        for c in lcsc.part_search(mpn):
            if c["model"].upper() == mpn.strip().upper() and c.get("package"):
                return re.sub(r"[^A-Z0-9]", "", re.sub(r"\(.*?\)", "", c["package"].upper())), c["package"]
    except Exception:  # noqa: BLE001
        pass
    return None, None


def package_hint(mpn):
    """-> (hint like 'LQFP64' or '', note). Two sources must not disagree."""
    st = st_package(mpn)
    lc, raw = lcsc_package(mpn)
    lc = re.sub(r"EP$", "", lc or "")
    if st and lc:
        same = re.sub(r"\D", "", st) == re.sub(r"\D", "", lc) and (st[:-len(re.sub(r'\D', '', st))] in lc)
        if not same:
            return "", f"package unclear: ST code says {st}, LCSC says {raw}"
        return st, f"{st} (ST ordering code, LCSC agrees: {raw})"
    if st:
        return st, f"{st} (ST ordering code)"
    if lc:
        return lc, f"{lc} (LCSC: {raw})"
    return "", "package not known from the part number"
