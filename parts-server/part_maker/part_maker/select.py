"""Pick real parts for a function the design names without a part number (v1.9), e.g. "80V sync buck 5V 2A".

Candidates come from DigiKey's catalogue (active, in stock). Every spec is checked by code against DigiKey's own
parameter values (input voltage max, output voltage range, output current, synchronous rectifier) - the model
never picks or invents the part. Packages the footprint builder can't do reliably (BGA, WLCSP, flip-chip QFN,
modules) are left out.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (X11; Linux aarch64) part_maker"
TOKEN_URL = "https://api.digikey.com/v1/oauth2/token"
SEARCH_URL = "https://api.digikey.com/products/v4/search/keyword"
CATEGORY = {"buck": "739", "boost": "739", "buckboost": "739", "ldo": "699"}   # DC DC Switching Regulators / LDO
CATEGORY_NAME = {"buck": "switching regulators", "boost": "switching regulators", "buckboost": "switching regulators",
                 "ldo": "linear"}
KEYWORDS = {"buck": "buck regulator", "boost": "boost regulator", "buckboost": "buck boost regulator",
            "ldo": "LDO regulator"}
FUNCTION = {"buck": "step-down", "boost": "step-up", "buckboost": "step-up/step-down"}
BAD_PKG = re.compile(r"BGA|WLCSP|WLP|CSP|DSBGA|FCQFN|HOTROD|FLIP|MODULE|LGA|DIE|TO-220|TO-3|THROUGH", re.I)
GOOD_PKG = re.compile(r"QFN|DFN|SON|SOIC|SO-8|SO-|SOP|TSSOP|MSOP|SSOP|SOT|TSOT|QFP|POWERPAD|DDA|DGN|DRV|DBV", re.I)
_tok = {"token": "", "exp": 0.0}
DEBUG = {}                                                  # last raw requests/responses (for pm_find_check)


# ------------------------------------------------------------------ values
def num(text, unit):
    """'80V' -> 80, '3V3' -> 3.3, '500mA' -> 0.5, '2A' -> 2, '1.5 A' -> 1.5; None if not a value of that unit."""
    if text is None:
        return None
    t = str(text).replace(" ", "")
    m = re.search(rf"(-?\d+(?:\.\d+)?)(m|k|µ|u)?{unit}(\d+)?", t, re.I)
    if not m:
        return None
    v = float(m.group(1))
    if m.group(3) and "." not in m.group(1):                # 3V3
        v = float(f"{m.group(1)}.{m.group(3)}")
    k = (m.group(2) or "").lower()
    return v * {"m": 1e-3, "k": 1e3, "µ": 1e-6, "u": 1e-6}.get(k, 1.0)


def params(prod):
    return {(p.get("ParameterText") or "").strip().lower(): (p.get("ValueText") or "").strip()
            for p in prod.get("Parameters") or []}


def _pv(pr, *names):
    for n in names:
        for k, v in pr.items():
            if k.startswith(n):
                return v
    return ""


# ------------------------------------------------------------------ the check (code, not the model)
def check(prod, need):
    """(ok, reasons, facts) for one DigiKey product against need = {kind, vin_max, vout, iout, sync}."""
    pr = params(prod)
    kind = need["kind"]
    why, bad = [], []
    vin = num(_pv(pr, "voltage - input (max)"), "V")
    vin_min = num(_pv(pr, "voltage - input (min)"), "V")
    vo_min = num(_pv(pr, "voltage - output (min/fixed)", "voltage - output (min)"), "V")
    vo_max = num(_pv(pr, "voltage - output (max)"), "V")
    io = num(_pv(pr, "current - output"), "A")
    otype = _pv(pr, "output type").lower()
    func = _pv(pr, "function").lower()
    sync = _pv(pr, "synchronous rectifier").lower()
    nout = _pv(pr, "number of outputs")
    pkg = _pv(pr, "supplier device package") or _pv(pr, "package / case")
    freq = freq_max(_pv(pr, "frequency - switching"))
    status = ((prod.get("ProductStatus") or {}).get("Status") or "").lower()
    if status and status != "active":
        bad.append(f"status {status}")
    if kind in FUNCTION and func and FUNCTION[kind] not in func:
        bad.append(f"function {func}")
    if "negative" in _pv(pr, "output configuration").lower():
        bad.append("negative output")
    if nout and nout.strip() not in ("1", ""):
        bad.append(f"{nout} outputs")
    if vin is None or vin < need["vin_max"]:
        bad.append(f"Vin max {vin} V < {need['vin_max']} V")
    else:
        why.append(f"Vin max {vin:g} V")
    if kind in ("buck", "ldo") and vin_min is not None and vin_min >= need["vin_max"]:
        bad.append(f"Vin min {vin_min} V")
    vout = need.get("vout")
    if vout:
        if "fixed" in otype or (vo_max is None and vo_min is not None):
            if vo_min is None or abs(vo_min - vout) > 0.011 * vout:
                bad.append(f"fixed {vo_min} V, not {vout} V")
            else:
                why.append(f"fixed {vo_min:g} V out")
        elif vo_min is not None and vo_max is not None:
            if not (vo_min <= vout <= vo_max):
                bad.append(f"Vout {vo_min}-{vo_max} V doesn't cover {vout} V")
            else:
                why.append(f"Vout {vo_min:g}-{vo_max:g} V adjustable")
        else:
            bad.append("output voltage not listed")
    if io is None or io < need["iout"]:
        bad.append(f"Iout {io} A < {need['iout']} A")
    else:
        why.append(f"Iout {io:g} A")
    if kind != "ldo":
        if need.get("sync") and sync != "yes":
            bad.append("not synchronous")
        elif sync == "yes":
            why.append("synchronous")
    if freq:
        why.append(f"{freq / 1e6:g} MHz" if freq >= 1e6 else f"{freq / 1e3:g} kHz")
    if not pkg or BAD_PKG.search(pkg):
        bad.append(f"package {pkg or '?'} (footprint can't be built reliably)")
    facts = {"mpn": prod.get("ManufacturerProductNumber") or "", "mfr": (prod.get("Manufacturer") or {}).get("Name") or "",
             "description": (prod.get("Description") or {}).get("DetailedDescription")
             or (prod.get("Description") or {}).get("ProductDescription") or "",
             "package": pkg, "vin_max": vin, "vout_min": vo_min, "vout_max": vo_max, "iout": io,
             "fixed": "fixed" in otype, "sync": sync == "yes", "freq": freq, "stock": int(prod.get("QuantityAvailable") or 0),
             "price": float(prod.get("UnitPrice") or 0) or None, "datasheet": _url(prod.get("DatasheetUrl")),
             "url": prod.get("ProductUrl") or "", "source": "DigiKey"}
    return not bad, (why if not bad else bad), facts


def _url(u):
    u = (u or "").strip()
    return "https:" + u if u.startswith("//") else u


KNOWN_MFR = re.compile(r"texas instruments|analog devices|monolithic power|\bmps\b|diodes inc|rohm|richtek|onsemi|"
                       r"on semiconductor|stmicro|infineon|microchip|renesas|vishay|torex|nxp|maxim|semtech|allegro|"
                       r"toshiba|alpha & omega|alpha and omega|silicon labs|nisshinbo|ablic|murata|recom|traco", re.I)


def pins(pkg):
    m = re.match(r"\s*(\d+)", pkg or "")
    if m:
        return int(m.group(1))
    nums = [int(x) for x in re.findall(r"-(\d+)\b", pkg or "") if int(x) <= 100]
    if re.search(r"SOT-?23|SOT-?5\d\d|SOT-?3\d\d", pkg or "", re.I):     # SOT-23-6: the 23 is the outline
        nums = [x for x in nums if x != 23]
    return nums[-1] if nums else 0


def freq_max(text):
    vals = [float(a) * {"k": 1e3, "m": 1e6, "g": 1e9}.get(u.lower(), 1.0)
            for a, u in re.findall(r"(\d+(?:\.\d+)?)\s*([kMG]?)Hz", text or "")]
    return max(vals) if vals else None


def score(f, need):
    """Lower is better. What a designer would pick: buildable package, synchronous, a modern switching frequency
    (not 52 kHz = huge inductor), an established maker, sensible price, few pins, not a 100 V part for a 20 V need."""
    s = 0.0
    if not GOOD_PKG.search(f["package"] or ""):
        s += 100
    if need["kind"] != "ldo" and not f["sync"]:
        s += 15
    if f.get("freq") and f["freq"] < 300e3:
        s += 20
    if not KNOWN_MFR.search(f["mfr"] or ""):
        s += 10
    if f["stock"] < 100:
        s += 5
    if (f["vin_max"] or 999) / max(need["vin_max"], 1) > 2.5:
        s += 8
    s += min(2 * (f["price"] or 15.0), 30)
    s += max(0, pins(f["package"]) - 16) * 0.3
    if need.get("vout") and f["fixed"]:
        s -= 3
    return round(s, 2)


def rank_key(f, need):
    return (score(f, need), -f["stock"])


def _base(mpn):
    """Same part in reel / tape / cut packaging: LMR38020SDDAR and LMR38020SDDA."""
    return re.sub(r"(?:-?T&?R|/TR|-?REEL\d*|R|T)$", "", mpn.upper())


# ------------------------------------------------------------------ DigiKey
def _env():
    import os
    from . import clusterhub as ch
    try:
        ch.load_env()
    except OSError:
        pass
    return os.environ.get("DIGIKEY_CLIENT_ID", ""), os.environ.get("DIGIKEY_CLIENT_SECRET", "")


def _http(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=40) as r:  # noqa: S310 - fixed https endpoints
        return json.loads(r.read())


def _headers():
    cid, sec = _env()
    if not (cid and sec):
        raise RuntimeError("DigiKey not set up: DIGIKEY_CLIENT_ID / DIGIKEY_CLIENT_SECRET missing in /etc/clusterhub.env")
    if time.time() > _tok["exp"] - 60:
        t = _http(TOKEN_URL, urllib.parse.urlencode({"client_id": cid, "client_secret": sec,
                                                     "grant_type": "client_credentials"}).encode(),
                  {"Content-Type": "application/x-www-form-urlencoded"})
        _tok.update(token=t["access_token"], exp=time.time() + int(t.get("expires_in", 600)))
    return {"Authorization": f"Bearer {_tok['token']}", "X-DIGIKEY-Client-Id": cid, "X-DIGIKEY-Locale-Site": "US",
            "X-DIGIKEY-Locale-Language": "en", "X-DIGIKEY-Locale-Currency": "USD", "Content-Type": "application/json"}


def dk_search(body):
    """POST a KeywordSearch; on HTTP 400 drop the optional parts one by one (sort, status, in-stock)."""
    tries = [body]
    b = json.loads(json.dumps(body))
    b.pop("SortOptions", None)
    tries.append(b)
    b = json.loads(json.dumps(b))
    (b.get("FilterOptionsRequest") or {}).pop("StatusFilter", None)
    tries.append(b)
    b = json.loads(json.dumps(b))
    (b.get("FilterOptionsRequest") or {}).pop("SearchOptions", None)
    tries.append(b)
    err = None
    for t in tries:
        try:
            r = _http(SEARCH_URL, json.dumps(t).encode(), _headers())
            DEBUG.setdefault("calls", []).append({"request": t, "products": len(r.get("Products") or []),
                                                  "count": r.get("ProductsCount")})
            return r
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}: {e.read()[:300]!r}"
            DEBUG.setdefault("calls", []).append({"request": t, "error": err})
            if e.code != 400:
                break
    raise RuntimeError(f"DigiKey search failed: {err}")


def _category(resp, kind):
    want = CATEGORY_NAME[kind]
    for c in ((resp.get("FilterOptions") or {}).get("TopCategories") or []):
        cat = c.get("Category") or c
        name = (cat.get("Name") or cat.get("Value") or "").lower()
        if want in name and "controller" not in name and cat.get("Id"):
            return str(cat["Id"])
    return CATEGORY[kind]


def _param_filters(resp, need):
    """From the first answer's ParametricFilters: every value of 'Voltage - Input (Max)' >= need and
    'Current - Output' >= need (+ Synchronous = Yes, Function = Step-Down). DigiKey filters by value ids."""
    out = []
    for f in ((resp.get("FilterOptions") or {}).get("ParametricFilters") or []):
        name = (f.get("ParameterName") or "").lower()
        vals = f.get("FilterValues") or []
        pick = []
        if name.startswith("voltage - input (max)"):
            pick = [v for v in vals if (num(v.get("ValueName"), "V") or 0) >= need["vin_max"]]
        elif name.startswith("current - output") and need["kind"] != "ldo":
            pick = [v for v in vals if (num(v.get("ValueName"), "A") or 0) >= need["iout"]]
        elif name.startswith("synchronous rectifier") and need.get("sync"):
            pick = [v for v in vals if (v.get("ValueName") or "").lower() == "yes"]
        elif name.startswith("function") and need["kind"] in FUNCTION:
            pick = [v for v in vals if (v.get("ValueName") or "").lower() == FUNCTION[need["kind"]]]
        if pick and f.get("ParameterId") is not None:
            out.append({"ParameterId": f["ParameterId"], "FilterValues": [{"Id": str(v.get("ValueId"))} for v in pick]})
    return out


def find(need, n=8, pages=3, search=None):
    """Ranked candidates that pass every check: [{mpn, mfr, description, package, ..., why}]."""
    search = search or dk_search
    kind = need["kind"]
    base = {"Keywords": KEYWORDS[kind], "Limit": 50, "Offset": 0,
            "FilterOptionsRequest": {"CategoryFilter": [{"Id": CATEGORY[kind]}], "StatusFilter": [{"Id": "0"}],
                                     "SearchOptions": ["InStock"]},
            "SortOptions": {"Field": "QuantityAvailable", "SortOrder": "Descending"}}
    r1 = search(base)
    cat = _category(r1, kind)
    prods = list(r1.get("Products") or [])
    pf = _param_filters(r1, need)
    if pf:
        for page in range(pages):
            body = json.loads(json.dumps(base))
            body["Offset"] = 50 * page
            body["FilterOptionsRequest"]["CategoryFilter"] = [{"Id": cat}]
            body["FilterOptionsRequest"]["ParameterFilterRequest"] = {"CategoryFilter": {"Id": cat}, "ParameterFilters": pf}
            try:
                r = search(body)
            except RuntimeError:
                break
            got = r.get("Products") or []
            prods += got
            if len(got) < 50:
                break
    seen, ok, rejected = set(), [], []
    for p in prods:
        good, reasons, f = check(p, need)
        if not f["mpn"] or _base(f["mpn"]) in seen:
            continue
        seen.add(_base(f["mpn"]))
        if good:
            f["why"] = reasons
            ok.append(f)
        else:
            rejected.append((f["mpn"], reasons))
    ok.sort(key=lambda f: rank_key(f, need))
    fam, out = {}, []                          # temperature grades / packaging of one part: keep the best-ranked one
    for f in ok:
        k = (f["mfr"], f["description"], f["package"], f["vin_max"], f["iout"], f["vout_min"], f["vout_max"], f["sync"])
        if k in fam:
            fam[k].setdefault("variants", []).append(f["mpn"])
            continue
        fam[k] = f
        f["score"] = score(f, need)
        out.append(f)
    passed = len(ok)
    ok = out
    DEBUG["rejected"] = rejected[:40]
    return ok[:n], {"searched": len(prods), "passed": passed, "parts": len(ok), "param_filters": len(pf)}


def describe(need):
    s = {"buck": "buck", "boost": "boost", "buckboost": "buck-boost", "ldo": "LDO"}[need["kind"]]
    if need.get("sync") and need["kind"] != "ldo":
        s = "synchronous " + s
    v = f", {need['vout']:g} V out" if need.get("vout") else ""
    return f"{s} rated >= {need['vin_max']:g} V in{v}, >= {need['iout']:g} A"


# ------------------------------------------------------------------ tool (registered in agent_server.py)
def find_parts(kind: str, vin_max: float, vout: float = 0.0, iout: float = 1.0, sync: bool = False, n: int = 8) -> dict:
    """Real, in-stock parts from DigiKey for a regulator the design names without a part number.
    kind: buck | boost | buckboost | ldo. vin_max: lowest allowed rating for the input voltage (V). vout: output (V).
    iout: output current (A). sync: synchronous rectifier required. Every spec is checked against DigiKey's
    parameters by code; packages that can't be built (BGA, WLCSP, flip-chip) are left out.
    Returns {need, candidates: [{mpn, mfr, package, vin_max, vout_min, vout_max, iout, sync, stock, price, why}]}."""
    kind = (kind or "").lower().replace("-", "").replace(" ", "")
    if kind not in CATEGORY:
        raise ValueError("kind must be buck, boost, buckboost or ldo")
    need = {"kind": kind, "vin_max": float(vin_max), "vout": float(vout or 0), "iout": float(iout or 1.0),
            "sync": bool(sync)}
    if need["vin_max"] <= 0:
        raise ValueError("give vin_max (the input voltage rating needed)")
    DEBUG.clear()
    cands, stats = find(need, n=max(1, min(int(n or 8), 20)))
    return {"need": describe(need), "candidates": cands, **stats}
