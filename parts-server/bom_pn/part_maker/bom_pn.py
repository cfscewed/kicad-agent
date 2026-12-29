"""MFG PN + manufacturer for every BOM line, from DigiKey (bom_pn v1).

The KiCad agent sends one entry per BOM line (value, footprint, symbol, rated voltage the part must stand).
Code - never the model - decides what each line is, searches DigiKey (active, in stock) and checks every candidate
against DigiKey's own parameters:
  resistors   resistance equal, package size equal, tolerance <= asked (1 % preferred)
  capacitors  capacitance equal, package size equal, rated voltage >= vmin, X5R/X7R/C0G-class dielectric
  PTC fuses   hold current within 10 % of the value, package size equal, max voltage >= vmin
  inductors   chip inductors with a value in nH or uH (v1.8): inductance, package size, tolerance; RF values need 5 % or 0.3 nH
  beads       ferrite beads with an impedance as value (v1.8): ohms at 100 MHz, package size, at least 0.5 A
  crystals    frequency, body size and the load capacitance written in the value ("32MHz 10ppm CL 10pF"), tolerance (v1.8)
  pin headers / sockets   positions, rows, 2.54, 2.00 or 1.27 mm pitch, male/female, vertical/right angle, through hole
  named parts the value or footprint is a part number (SS14, BAT54S, SM04B-SRSS-TB, MC 1,5/3-G-3,5, USB4125-xx-x):
              the manufacturer number must start with that number (or match its family pattern) and the package must
              match the footprint
A named part that DigiKey lists as active but has none of is still that part: it comes back with stock 0 (v1.8).
Anything that can't be matched that way comes back with no part number and the reason, so nothing is invented.
"""
import json
import os
import re
import time

from . import select as S

CACHE_FILE = os.environ.get("BOM_PN_CACHE", "/opt/clusterhub/data/bom_pn_cache.json")
CACHE_DAYS = float(os.environ.get("BOM_PN_CACHE_DAYS", "14"))
DETAILS_URL = "https://api.digikey.com/products/v4/search/{}/productdetails"
KNOWN = re.compile(r"yageo|samsung|murata|kemet|tdk|panasonic|vishay|bourns|littelfuse|stackpole|koa|walsin|rohm|"
                   r"uniroyal|taiyo|kyocera|avx|wurth|würth|sullins|samtec|amphenol|harwin|molex|\bte\b|phoenix|jst|"
                   r"gct|global connector|on semi|onsemi|diodes|nexperia|texas instruments|stmicro|infineon|"
                   r"hirose|omron|coilcraft|ecs inc|epson|ndk|abracon|eaton|semtech|skyworks|johanson|"
                   r"micro commercial|taiwan semi|comchip|lite-on|kingbright|everlight|wago|adam tech|4ucon", re.I)
PARAM_SHOW = {"connector type", "contact type", "number of positions", "number of rows", "pitch - mating", "mounting type",
              "style", "shrouding", "package / case", "tolerance", "voltage - rated", "temperature coefficient"}
SKIP = re.compile(r"SolderJumper|NetTie|MountingHole|Fiducial|TestPoint", re.I)
DEBUG = {}


# ------------------------------------------------------------------ values
def size_code(fp):
    """'Resistor_SMD:R_0603_1608Metric' -> '0603'; 'Fuse_1206_3216Metric' -> '1206'."""
    m = re.search(r"(?:^|[_:])(?:R|C|L|LED|Fuse|D)_(\d{4})_(\d{4})Metric", fp or "")
    return m.group(1) if m else ""


def pkg_has_size(pkg, code):
    """The inch size only: DigiKey calls 01005 parts '01005 (0402 Metric)' and 0201 parts '0201 (0603 Metric)'."""
    pkg = re.sub(r"\(?\b\d{4,5}\s*Metric\)?", " ", pkg or "", flags=re.I)
    return bool(code) and bool(re.search(rf"(?<!\d){code}(?!\d)", pkg or ""))


def ohms(text):
    """'10k' 10e3, '4.7k', '330R', '5.1k 1%', '1k', '2R2', '0R' -> float; None if not a resistance."""
    t = ((text or "").strip().split() or [""])[0].replace("Ω", "R").replace("ohm", "R").replace("Ohm", "R")
    m = re.match(r"^(\d+(?:\.\d+)?)([RkKmMG]?)(\d*)", t)
    if not m:
        return None
    a, u, frac = m.groups()
    if frac and "." not in a:
        a = f"{a}.{frac}"
    return float(a) * {"": 1, "R": 1, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6, "G": 1e9}[u]


def dk_ohms(text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*([kKmMG]?)\s*Ohm", text or "")
    if not m:
        return None
    return float(m.group(1)) * {"": 1, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6, "G": 1e9}[m.group(2)]


def farads(text):
    """'10uF', '100nF', '4u7', '22pF', '0.1µF', '10 µF' -> float."""
    t = ((text or "").strip().split() or [""])[0].replace("µ", "u").replace("μ", "u")
    m = re.match(r"^(\d+(?:\.\d+)?)([pnum])(\d*)F?", t)
    if not m:
        return None
    a, u, frac = m.groups()
    if frac and "." not in a:
        a = f"{a}.{frac}"
    return float(a) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[u]


def dk_farads(text):
    t = (text or "").replace("µ", "u").replace("μ", "u")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([pnum]?)F", t)
    if not m:
        return None
    return float(m.group(1)) * {"": 1, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[m.group(2)]


def henries(text):
    """'12nH', '4.7uH', '3n9', '10 µH' -> H; None if not an inductance."""
    t = re.sub(r"(?<=\d)\s+(?=[pnumµμ]?H)", "", (text or "").strip()).split()
    t = (t or [""])[0].replace("µ", "u").replace("μ", "u")
    m = re.match(r"^(\d+(?:\.\d+)?)([pnum])(\d*)H?$", t)
    if not m:
        return None
    a, u, frac = m.groups()
    if frac and "." not in a:
        a = f"{a}.{frac}"
    return float(a) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[u]


def tol_part(text, value):
    """Tolerance as a part of the value: '±5%' -> 0.05, '±0.1nH' of 1.1 nH -> 0.09."""
    p = tolerance(text)
    if p is not None:
        return p / 100
    h = henries(re.sub(r"[±+/-]", "", text or ""))
    return h / value if h and value else None


def hertz(text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*([kM])Hz", text or "", re.I)
    return float(m.group(1)) * (1e3 if m.group(2) in "kK" else 1e6) if m else None


def amps(text):
    t = (text or "").replace(" ", "")
    m = re.search(r"(\d+(?:\.\d+)?)(m?)A(?![a-z])", t)
    return float(m.group(1)) * (1e-3 if m.group(2) else 1) if m else None


def tolerance(text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", text or "")
    return float(m.group(1)) if m else None


def close(a, b, rel=0.005):
    return a is not None and b is not None and abs(a - b) <= rel * max(abs(a), abs(b), 1e-15)


def norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def volts(text):
    """The rating written in a value: '4.7uF 100V' -> 100.0; 0 when there is none."""
    m = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*V(?:DC)?\b", text or "", re.I)
    return float(m.group(1)) if m else 0.0


def part_number(text):
    """The word of a value that is a part number ('15uH XAL6060-153' -> 'XAL6060-153'), or ''."""
    for w in (text or "").split():
        if len(w) >= 6 and re.fullmatch(r"[A-Z0-9][A-Z0-9.\-/+#]*", w, re.I) and re.search(r"\d", w) and re.search(r"[A-Z]{2}", w, re.I) \
                and not re.fullmatch(r"\d+(?:\.\d+)?[a-z\u00b5]{1,4}", w, re.I):
            return w
    return ""


# ------------------------------------------------------------------ what a line is
def classify(line):
    """-> (kind, need) or ('skip', reason)."""
    val, fp, sym = line.get("value") or "", line.get("footprint") or "", line.get("symbol") or ""
    lib_fp = fp.split(":", 1)[-1]
    if SKIP.search(f"{val} {fp} {sym}"):
        return "skip", "copper-only part, nothing to buy"
    if line.get("mpn"):
        return "named", {"pn": line["mpn"], "pattern": None, "fp": lib_fp}
    sym_name = sym.split(":", 1)[-1]
    code = size_code(lib_fp)
    if re.match(r"^R(_|$)", sym_name) and code:
        return "resistor", {"ohms": ohms(val), "tol": tolerance(val), "size": code}
    if re.match(r"^C(_|$|_Polarized)", sym_name) and code:
        c0g = bool(re.search(r"C0G|NP0", val, re.I)) or (farads(val) or 1) <= 100.5e-12      # up to 100 pF: always C0G
        return "capacitor", {"farads": farads(val), "size": code, "c0g": c0g,
                             "vmin": max(float(line.get("vmin") or 0), volts(val))}
    if code and (re.match(r"^(Ferrite|L)", sym_name) or re.search(r"(^|:)L_", fp)) and re.match(r"^\d+(?:\.\d+)?k?(R|\s*ohm|Ω)?(@100\s*MHz)?$", val.strip(), re.I) \
            and not henries(val):
        return "bead", {"ohms": ohms(val.split("@")[0]), "size": code}
    if re.match(r"^L(_|$)", sym_name) and code and henries(val) and not part_number(val):
        return "inductor", {"henries": henries(val), "size": code, "tol": tolerance(val)}
    m = re.search(r"Crystal_SMD_\w*?-?4Pin_(\d+\.\d+)x(\d+\.\d+)mm", lib_fp)
    if m and hertz(val) and not part_number(re.sub(r"\S*Hz|\S*pF|\S*ppm", "", val, flags=re.I)):
        cl = re.search(r"(\d+(?:\.\d+)?)\s*pF", val, re.I)
        if not cl:
            return "skip", "crystal without a load capacitance in its value (write e.g. '32MHz 10ppm CL 10pF')"
        ppm = re.search(r"(\d+(?:\.\d+)?)\s*ppm", val, re.I)
        return "crystal", {"hertz": hertz(val), "cl": float(cl.group(1)), "ppm": float(ppm.group(1)) if ppm else 30.0,
                           "body": (float(m.group(1)), float(m.group(2)))}
    if re.match(r"^(Fuse|L)(_|$)", sym_name) and "PTC" not in val.upper():
        pn = part_number(val)                       # 'Fuse 0451003.MRL 3A 125V', '15uH XAL6060-153': exactly that part
        if pn:
            return "named", {"pn": pn, "pattern": None, "fp": lib_fp}
        m = re.search(r"Littelfuse-NANO2-451", lib_fp)
        if m and amps(val) and amps(val) == int(amps(val)):
            return "named", {"pn": f"0451{int(amps(val)):03d}.MRL", "pattern": None, "fp": lib_fp}
        if sym_name.startswith("L") or not code:
            return "skip", "no part number in the value (a fuse or inductor needs one)"
    if re.match(r"^(Polyfuse|Fuse)", sym_name) or "PTC" in val.upper() or "POLYFUSE" in val.upper():
        return "ptc", {"hold": amps(val), "size": code, "vmin": max(float(line.get("vmin") or 0), volts(val))}
    m = re.match(r"^Pin(Socket|Header)_(\d+)x(\d+)_P(2\.54|2\.00|1\.27)mm_(Vertical|Horizontal)$", lib_fp)
    if m:
        return "header", {"female": m.group(1) == "Socket", "rows": int(m.group(2)), "positions": int(m.group(3)),
                          "pitch": m.group(4), "vertical": m.group(5) == "Vertical"}
    m = re.match(r"^PhoenixContact_MC_1,5_(\d+)-(G|GF|V)-3\.5", lib_fp)
    if m:
        return "named", {"pn": f"MC 1,5/{m.group(1)}-{m.group(2)}-3,5", "phoenix": int(m.group(1)), "fp": lib_fp,
                         "pattern": None}
    m = re.search(r"JST_\w+_([SB][MH]?\d\dB-[A-Z]+-[A-Z]+)", lib_fp)
    if m:
        return "named", {"pn": m.group(1), "pattern": None, "fp": lib_fp}
    m = re.search(r"(USB\d{4})-xx-A", lib_fp)
    if m:
        return "named", {"pn": m.group(1), "pattern": rf"^{m.group(1)}-[A-Z0-9]{{2}}-A$", "fp": lib_fp}
    m = re.search(r"Hirose_(U\.FL-R-SMT-1)_", lib_fp) or re.search(r"^SW_SPST_(B3U-[A-Z0-9-]+)$", lib_fp)
    if m:
        pn = m.group(1)
        return "named", {"pn": pn, "pattern": rf"^{re.escape(pn)}(\(\d+\))?$", "fp": lib_fp}
    m = re.search(r"(USB\d{4})-xx-x", lib_fp)
    if m:
        return "named", {"pn": m.group(1), "pattern": rf"^{m.group(1)}-[A-Z0-9]{{2}}-[A-Z0-9]", "fp": lib_fp}
    if re.match(r"^LED", sym_name):
        col = re.search(r"\b(red|green|blue|yellow|orange|white|amber)\b", f"{val} {line.get('description', '')}", re.I)
        if not col or not code:
            return "skip", "LED colour not given (put it in the value, e.g. 'LED red')"
        return "led", {"colour": col.group(1).lower(), "size": code}
    if re.fullmatch(r"[A-Z0-9][A-Z0-9.\-/+#]{2,}", val.strip(), re.I) and re.search(r"\d", val) and re.search(r"[A-Z]", val, re.I):
        return "named", {"pn": val.strip(), "pattern": None, "fp": lib_fp}
    return "skip", "no part number in the value or footprint, and not a resistor, capacitor, fuse or header"


# ------------------------------------------------------------------ checks (code, not the model)
def _facts(prod):
    return {"mpn": prod.get("ManufacturerProductNumber") or "", "mfr": (prod.get("Manufacturer") or {}).get("Name") or "",
            "digikey": ((prod.get("ProductVariations") or [{}])[0] or {}).get("DigiKeyProductNumber") or "",
            "description": (prod.get("Description") or {}).get("ProductDescription") or "",
            "stock": int(prod.get("QuantityAvailable") or 0), "price": float(prod.get("UnitPrice") or 0) or None,
            "datasheet": S._url(prod.get("DatasheetUrl")), "url": prod.get("ProductUrl") or ""}


def _active(prod, stock=True):
    st = ((prod.get("ProductStatus") or {}).get("Status") or "active").lower()
    return st == "active" and (not stock or int(prod.get("QuantityAvailable") or 0) > 0)


def _pkg(pr):
    return S._pv(pr, "package / case") + " " + S._pv(pr, "supplier device package")


FP_PKG = [(r"D_SMA\b|_SMA_", r"\bSMA\b|DO-214AC"), (r"D_SMB\b", r"\bSMB\b|DO-214AA"), (r"D_SMC\b", r"\bSMC\b|DO-214AB"),
          (r"SOT-23-6", r"SOT-23-6|SC-74"), (r"SOT-23-5", r"SOT-23-5|SC-74A|SOT-753"),
          (r"SOT-23(?!-)", r"SOT-23(-3)?\b|TO-236"), (r"SOT-323|SC-70", r"SOT-323|SC-70"),
          (r"SOD-123F", r"SOD-123F"), (r"SOD-123(?!F)", r"SOD-123(?!F)"), (r"SOD-323", r"SOD-323")]


def package_ok(fp, pr):
    """True / False when the footprint names a package we know, None when it doesn't (connectors etc.)."""
    pk = _pkg(pr)
    for fp_re, pk_re in FP_PKG:
        if re.search(fp_re, fp or ""):
            return bool(re.search(pk_re, pk, re.I))
    code = size_code(fp)
    if code:
        return pkg_has_size(pk, code)
    return None


def check(kind, need, prod):
    """(ok, reasons)."""
    pr = S.params(prod)
    bad, why = [], []
    if not _active(prod, stock=kind != "named"):
        return False, ["not active / not in stock"]
    pk = _pkg(pr)
    if kind == "resistor":
        r = dk_ohms(S._pv(pr, "resistance"))
        if not close(r, need["ohms"]):
            bad.append(f"resistance {S._pv(pr, 'resistance')}")
        if not pkg_has_size(pk, need["size"]):
            bad.append(f"package {pk.strip()}")
        t = tolerance(S._pv(pr, "tolerance"))
        lim = need["tol"] if need.get("tol") else 5.0
        if need["ohms"] == 0:                      # a 0 ohm link has no tolerance
            why.append("0 ohm link")
        elif t is None or t > lim:
            bad.append(f"tolerance {t}%")
        else:
            why.append(f"±{t:g}%")
    elif kind == "capacitor":
        c = dk_farads(S._pv(pr, "capacitance"))
        if not close(c, need["farads"], 0.01):
            bad.append(f"capacitance {S._pv(pr, 'capacitance')}")
        if not pkg_has_size(pk, need["size"]):
            bad.append(f"package {pk.strip()}")
        v = S.num(S._pv(pr, "voltage - rated"), "V")
        if v is None or v < need["vmin"]:
            bad.append(f"rated {v} V < {need['vmin']:g} V")
        else:
            why.append(f"{v:g} V")
        tc = S._pv(pr, "temperature coefficient")
        if not re.search(r"C0G|NP0" if need.get("c0g") else r"X5R|X7R|X7S|X6S|X8R|C0G|NP0", tc, re.I):
            bad.append(f"dielectric {tc or '?'}")
        else:
            why.append(tc)
    elif kind == "inductor":
        h = henries(S._pv(pr, "inductance"))
        if not close(h, need["henries"], 0.002):
            bad.append(f"inductance {S._pv(pr, 'inductance') or '?'}")
        if not pkg_has_size(pk, need["size"]):
            bad.append(f"package {pk.strip()}")
        t = tol_part(S._pv(pr, "tolerance"), need["henries"])
        lim = need["tol"] / 100 if need.get("tol") else max(0.05, 0.3e-9 / need["henries"]) if need["henries"] < 1e-6 else 0.20
        if t is None or t > lim + 1e-6:
            bad.append(f"tolerance {S._pv(pr, 'tolerance') or '?'}")
        a = S.num(S._pv(pr, "current rating"), "A")
        if a is None or a < 0.1:
            bad.append(f"current {S._pv(pr, 'current rating') or '?'}")
        why += [f"{S._pv(pr, 'tolerance')}", f"{S._pv(pr, 'current rating')}"]
    elif kind == "bead":
        z = dk_ohms(S._pv(pr, "impedance @ frequency", "impedance"))
        if not close(z, need["ohms"], 0.01) or "100 mhz" not in S._pv(pr, "impedance @ frequency", "impedance").lower():
            bad.append(f"impedance {S._pv(pr, 'impedance') or '?'}")
        if not pkg_has_size(pk, need["size"]):
            bad.append(f"package {pk.strip()}")
        a = S.num(S._pv(pr, "current rating"), "A")
        if a is None or a < 0.5:
            bad.append(f"current {S._pv(pr, 'current rating') or '?'} < 0.5 A")
        why.append(S._pv(pr, "current rating"))
    elif kind == "crystal":
        hz = hertz(S._pv(pr, "frequency"))
        if not close(hz, need["hertz"], 1e-6):
            bad.append(f"frequency {S._pv(pr, 'frequency') or '?'}")
        if "crystal" not in (S._pv(pr, "type") or "crystal").lower():
            bad.append(f"type {S._pv(pr, 'type')}")
        cl = re.search(r"(\d+(?:\.\d+)?)\s*pF", S._pv(pr, "load capacitance"))
        if not cl or abs(float(cl.group(1)) - need["cl"]) > 0.01:
            bad.append(f"load {S._pv(pr, 'load capacitance') or '?'}")
        ppm = re.search(r"(\d+(?:\.\d+)?)\s*ppm", S._pv(pr, "frequency tolerance"))
        if not ppm or float(ppm.group(1)) > need["ppm"]:
            bad.append(f"tolerance {S._pv(pr, 'frequency tolerance') or '?'}")
        mm = sorted((float(x) for x in re.findall(r"(\d+\.\d+)\s*mm", S._pv(pr, "size / dimension"))[:2]), reverse=True)
        if len(mm) != 2 or any(abs(a - b) > 0.06 for a, b in zip(mm, need["body"])):
            bad.append(f"size {S._pv(pr, 'size / dimension') or '?'}")
        if "4-" not in pk:
            bad.append(f"package {pk.strip() or '?'}")
        why += [S._pv(pr, "load capacitance"), S._pv(pr, "frequency tolerance"), S._pv(pr, "esr")]
    elif kind == "ptc":
        h = S.num(S._pv(pr, "current - hold"), "A")
        if not close(h, need["hold"], 0.10):
            bad.append(f"hold {h} A")
        if need.get("size") and not pkg_has_size(pk, need["size"]):
            bad.append(f"package {pk.strip()}")
        v = S.num(S._pv(pr, "voltage - max"), "V")
        if v is None or v < need["vmin"]:
            bad.append(f"max {v} V < {need['vmin']:g} V")
    elif kind == "header":
        f = _facts(prod)
        text = " ".join([f["description"], (prod.get("Description") or {}).get("DetailedDescription") or "",
                         S._pv(pr, "style"), S._pv(pr, "features"), S._pv(pr, "fastening type"), S._pv(pr, "series"),
                         S._pv(pr, "shrouding"), S._pv(pr, "connector type")])
        if S._pv(pr, "number of positions").strip() != str(need["positions"] * need["rows"]):
            bad.append(f"positions {S._pv(pr, 'number of positions')}")
        rows = S._pv(pr, "number of rows").strip()
        if rows != str(need["rows"]):
            bad.append(f"rows {rows or '?'}")
        if need.get("pitch", "2.54") not in S._pv(pr, "pitch"):
            bad.append(f"pitch {S._pv(pr, 'pitch')}")
        ctype = S._pv(pr, "connector type").lower()
        contact = S._pv(pr, "contact type").lower()
        if need["female"]:
            # DigiKey files plain socket strips as "Receptacle" or as "Header" with "Female Socket" contacts (Sullins PPTC)
            if not re.search(r"receptacle|header", ctype) or "socket" not in contact or "female" not in contact:
                bad.append(f"not a female socket ({ctype or '?'} / {contact or '?'})")
            if re.search(r"bottom entry|cat ear|top entry, bottom", ctype + " " + contact):
                bad.append(f"not a plain top-entry socket ({ctype})")
        elif "header" not in ctype or "male" not in contact or "female" in contact:
            bad.append(f"not a male pin header ({ctype or '?'} / {contact or '?'})")
        # plain 0.1" strip only: no friction lock / latch / shroud / polarised wafer families (KK, C-Grid, ...)
        m = re.search(r"friction|lock|latch|polariz|polaris|wafer|\bKK\b|C-GRID|ramp|keyed|boxed|press.?fit|"
                      r"surface mount|\bSMD\b|\bSMT\b", text, re.I)
        if m:
            bad.append(f"not a plain strip ({m.group(0)})")
        shroud = S._pv(pr, "shrouding").lower()
        if "shrouded" in shroud and "unshrouded" not in shroud:
            bad.append("shrouded")
        mount = S._pv(pr, "mounting type").lower()
        if "through hole" not in mount:
            bad.append(f"mounting {mount or '?'}")
        if need["vertical"] and "right angle" in (mount + " " + text.lower()):
            bad.append("right angle")
        if not need["vertical"] and "right angle" not in (mount + " " + text.lower()):
            bad.append("not right angle")
    elif kind == "led":
        col = S._pv(pr, "color").lower()
        if need["colour"] not in col:
            bad.append(f"colour {col}")
        if not pkg_has_size(pk, need["size"]):
            bad.append(f"package {pk.strip()}")
    elif kind == "named":
        f = _facts(prod)
        if need.get("phoenix"):
            text = " ".join([f["description"], (prod.get("Description") or {}).get("DetailedDescription") or "",
                             S._pv(pr, "terminal block type"), S._pv(pr, "header type")])
            if "phoenix" not in f["mfr"].lower():
                bad.append(f"maker {f['mfr']}")
            if S._pv(pr, "number of positions").strip() != str(need["phoenix"]):
                bad.append(f"positions {S._pv(pr, 'number of positions')}")
            pitch = S._pv(pr, "pitch").replace(" ", "")
            if pitch and "3.50" not in pitch and "3.5mm" not in pitch:
                bad.append(f"pitch {S._pv(pr, 'pitch')}")
            series = S._pv(pr, "series").strip()
            if series and not re.search(r"\bMC\b", series):          # DigiKey often leaves Series empty
                bad.append(f"series {series}")
            if not re.search(r"header|\bhdr\b", text, re.I):
                bad.append("not a pin header")
        elif need.get("pattern"):
            if not re.match(need["pattern"], f["mpn"].upper()):
                bad.append(f"{f['mpn']} not in the {need['pn']} family")
        elif not norm(f["mpn"]).startswith(norm(need["pn"])):
            bad.append(f"{f['mpn']} is not {need['pn']}")
        if int(prod.get("QuantityAvailable") or 0) <= 0:
            why.append("active, but DigiKey has none in stock")
        p = package_ok(need.get("fp", ""), pr)
        if p is False:
            bad.append(f"package {pk.strip()} doesn't match {need.get('fp')}")
    return not bad, (why if not bad else bad)


# Samtec headers/sockets first, they are more reliable. Others only when no Samtec part passes.
PREFER = {"header": [m.strip().lower() for m in os.environ.get("BOM_PN_PREFER_HEADER", "samtec").split(",") if m.strip()]}


def prefer_key(kind, f):
    names = PREFER.get(kind) or []
    mfr = (f["mfr"] or "").lower()
    return next((i for i, n in enumerate(names) if n in mfr), len(names))


def rank(f):
    return (0 if KNOWN.search(f["mfr"] or "") else 1, f["price"] or 99.0, -f["stock"])


# ------------------------------------------------------------------ searching
def keywords(kind, need, line):
    """Search words, best first; DigiKey's own description style ('CAP CER 0.1UF ... 0603') first."""
    if kind == "resistor":
        r = need["ohms"]
        if r == 0:
            return [f"RES 0 OHM JUMPER {need['size']}", f"0 ohm jumper resistor {need['size']}"]
        txt = f"{r / 1e6:g}M" if r >= 1e6 else f"{r / 1e3:g}K" if r >= 1e3 else f"{r:g}"
        return [f"RES {txt} OHM {need.get('tol') or 1:g}% {need['size']}", f"{txt} ohm {need['size']} resistor"]
    if kind == "capacitor":
        c = need["farads"]
        dk = f"{c * 1e6:g}UF" if c >= 1e-8 else f"{c * 1e12:g}PF"
        txt = f"{c * 1e6:g}uF" if c >= 1e-6 else f"{c * 1e9:g}nF" if c >= 1e-9 else f"{c * 1e12:g}pF"
        out = [f"CAP CER {dk} {need['size']}"]                  # the rating in the words too: the plain search shows the 50 most stocked ones only
        for v in [x for x in (6.3, 10, 16, 25, 50, 100) if x >= need["vmin"]][:3]:
            out += [f"CAP CER {dk} {v:g}V {d} {need['size']}" for d in (("C0G/NP0",) if need.get("c0g") else ("X5R", "X7R"))]
        return out + [f"{txt} {need['size']} ceramic capacitor"]
    if kind == "inductor":
        h = need["henries"]
        txt = f"{h * 1e6:g}UH" if h >= 0.9995e-6 else f"{h * 1e9:g}NH"
        return [f"FIXED IND {txt} {need['size']}", f"{txt} {need['size']} inductor", f"Murata {txt} {need['size']} inductor"]
    if kind == "bead":
        return [f"FERRITE BEAD {need['ohms']:g} OHM {need['size']} 1LN", f"ferrite bead {need['ohms']:g} ohm {need['size']}"]
    if kind == "crystal":
        f = f"{need['hertz'] / 1e6:.4f}"
        return [f"CRYSTAL {f}MHZ {need['cl']:g}PF SMD", f"{need['hertz'] / 1e6:g}MHz crystal {need['cl']:g}pF {need['body'][0]:g}x{need['body'][1]:g}mm"]
    if kind == "ptc":
        return [f"PTC RESET FUSE {need['hold']:g}A {need.get('size', '')}".strip(),
                f"PTC resettable fuse {need['hold']:g}A {need.get('size', '')}".strip()]
    if kind == "header":
        n = need["rows"] * need["positions"]
        if need.get("pitch", "2.54") != "2.54":
            p = float(need["pitch"])
            return [f"CONN {'RCPT' if need['female'] else 'HEADER'} {'VERT' if need['vertical'] else 'R/A'} {n}POS {p:g}MM",
                    f"{n} position {'socket' if need['female'] else 'header'} {p:g}mm through hole"]
        if need["female"]:
            return [f"CONN HDR {n}POS 0.1 TIN PCB", f"CONN RCPT {n}POS 0.1", f"female header {n} position 2.54mm",
                    f"{n} position receptacle 2.54mm through hole"]
        return [f"CONN HEADER VERT {n}POS 2.54MM" if need["vertical"] else f"CONN HEADER R/A {n}POS 2.54MM",
                f"CONN HEADER {n}POS 0.1", f"{n} position header 2.54mm through hole"]
    if kind == "led":
        return [f"LED {need['colour'].upper()} {need['size']} SMD", f"{need['colour']} LED {need['size']}"]
    if need.get("phoenix"):
        return [need["pn"], need["pn"].replace("/", "/ "), f"MC 1,5 {need['phoenix']}-G 3,5 Phoenix"]
    return [need["pn"]]


HEADER_CAT = {"female": ("315", "female sockets"), "male": ("314", "male pins")}   # Rectangular Connectors - Headers, ...


def _category_id(resp, want):
    for c in ((resp.get("FilterOptions") or {}).get("TopCategories") or []):
        cat = c.get("Category") or c
        name = (cat.get("Name") or cat.get("Value") or "").lower()
        if want in name and cat.get("Id"):
            return str(cat["Id"])
    return None


def _details(pn, http=None):
    http = http or S._http
    try:
        import urllib.parse
        r = http(DETAILS_URL.format(urllib.parse.quote(pn, safe="")), None, S._headers())
        return [r["Product"]] if r.get("Product") else []
    except Exception:                                            # noqa: BLE001 - not an exact DigiKey number
        return []


def lookup(line, search=None, details=None):
    """One BOM line -> {key, mpn, mfr, digikey, stock, price, why, kind}. mpn '' with why = reason when unmatched."""
    search = search or S.dk_search
    details = details or _details
    kind, need = classify(line)
    out = {"key": line.get("key", ""), "kind": kind, "mpn": "", "mfr": ""}
    if kind == "skip":
        out["why"] = [need]
        return out
    for k in ("ohms", "farads", "hold", "henries"):
        if k in need and (need[k] is None or (k != "ohms" and not need[k])):
            out["why"] = [f"can't read the value {line.get('value')!r}"]
            return out
    prods = []
    if kind == "named" and not need.get("pattern") and not need.get("phoenix"):
        prods += details(need["pn"])
    ok, rejected, seen = [], [], set()
    cat = None
    if kind == "header":                 # keep the search inside DigiKey's 0.1" strip categories
        cat = HEADER_CAT["female" if need["female"] else "male"]
    for kw in keywords(kind, need, line):
        body = {"Keywords": kw, "Limit": 50, "Offset": 0,
                "FilterOptionsRequest": {"StatusFilter": [{"Id": "0"}], "SearchOptions": [] if kind == "named" else ["InStock"]},
                "SortOptions": {"Field": "QuantityAvailable", "SortOrder": "Descending"}}
        if cat:
            body["FilterOptionsRequest"]["CategoryFilter"] = [{"Id": cat[0]}]
        try:
            resp = search(body)
            if cat:
                cid = _category_id(resp, cat[1])
                if cid and cid != cat[0]:          # DigiKey renumbered it: use the id it names
                    cat = (cid, cat[1])
                    body["FilterOptionsRequest"]["CategoryFilter"] = [{"Id": cid}]
                    resp = search(body)
                if not resp.get("Products"):       # category filter gave nothing: search without it
                    body["FilterOptionsRequest"].pop("CategoryFilter", None)
                    rejected.append(f"search '{kw}': nothing in category {cat[0]}, searched all")
                    resp = search(body)
            prods += list(resp.get("Products") or [])
        except RuntimeError as e:
            rejected.append(f"search '{kw}': {str(e)[:120]}")
        for p in prods:
            f = _facts(p)
            if not f["mpn"] or (f["mfr"], f["mpn"]) in seen:
                continue
            seen.add((f["mfr"], f["mpn"]))
            good, reasons = check(kind, need, p)
            if good:
                f["why"] = reasons
                f["params"] = {k: v for k, v in S.params(p).items() if k in PARAM_SHOW}
                ok.append(f)
            else:
                rejected.append(f"{f['mpn']}: {', '.join(reasons)}")
        if len(ok) >= 3 or (ok and kind == "named"):
            break
    DEBUG.setdefault("rejected", {})[out["key"]] = rejected[:20]
    if not ok:
        out["why"] = [f"no in-stock DigiKey part passed every check ({len(seen)} looked at)"] + rejected[:3]
        return out
    if kind == "named" and any(f["stock"] > 0 for f in ok):
        ok = [f for f in ok if f["stock"] > 0]
    if kind in ("resistor",):
        ok.sort(key=lambda f: (0 if "1%" in " ".join(f["why"]) else 1,) + rank(f))
    else:
        ok.sort(key=lambda f: (prefer_key(kind, f),) + rank(f))
    best = ok[0]
    out.update({k: best[k] for k in ("mpn", "mfr", "digikey", "stock", "price", "datasheet", "url")})
    out["params"] = best.get("params", {})
    out["why"] = best["why"] + [f"{len(ok)} of {len(seen)} DigiKey parts passed"]
    if need.get("pattern"):
        out["why"].append(f"variant of {need['pn']}: check the plating / colour option")
    return out


# ------------------------------------------------------------------ cache
def _ck(line):
    return json.dumps({k: line.get(k) for k in ("value", "footprint", "symbol", "vmin", "mpn", "description")},
                      sort_keys=True)


def _load_cache():
    try:
        return json.load(open(CACHE_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(c):
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        tmp = CACHE_FILE + ".tmp"
        json.dump(c, open(tmp, "w", encoding="utf-8"))
        os.replace(tmp, CACHE_FILE)
    except OSError:
        pass


# ------------------------------------------------------------------ tool (registered in agent_server.py)
def bom_parts(lines: str) -> dict:
    """MFG PN + manufacturer for BOM lines, from DigiKey (active, in stock), every spec checked by code.
    lines: JSON list of {key, value, footprint, symbol, vmin (V the part must stand, caps/fuses), description,
    mpn (a part number you already have, checked and completed)}. Returns {lines: [{key, mpn, mfr, digikey, stock,
    price, why}]}; mpn is '' with the reason in why when no part passes every check - nothing is guessed."""
    items = json.loads(lines) if isinstance(lines, str) else lines
    if not isinstance(items, list):
        raise ValueError("lines must be a JSON list of BOM lines")
    cache, now, res = _load_cache(), time.time(), []
    for line in items[:200]:
        k = _ck(line)
        hit = cache.get(k)
        if hit and now - hit.get("t", 0) < CACHE_DAYS * 86400 and hit.get("r", {}).get("mpn"):
            r = dict(hit["r"], key=line.get("key", ""), cached=True)
        else:
            r = lookup(line)
            if r.get("mpn"):
                cache[k] = {"t": now, "r": {x: y for x, y in r.items() if x != "key"}}
        res.append(r)
    _save_cache(cache)
    return {"lines": res, "found": sum(1 for r in res if r.get("mpn")), "total": len(res)}
