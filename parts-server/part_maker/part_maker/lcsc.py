"""LCSC / EasyEDA land pattern for a part number (cross-check source for the IPC footprint).

  part_search(mpn)      parts search (anonymous) -> LCSC number(s) whose manufacturer part = mpn
  easyeda_pads(lcsc)    EasyEDA component API -> footprint pads in mm, centred, KiCad axes (+y down)
  land_summary(pads)    pitch, pads per side, outer span, land width/length, exposed pad size

Same endpoints and unit conversion as easyeda2kicad 1.0.1. Answers are cached on disk; a failed lookup
returns {"error": ...} and the footprint goes to review - it never blocks or guesses.
"""
import gzip
import json
import math
import os
import re
import time
import urllib.request

SITE = "https://jlcpcb.com"          # the web address of the parts search, needed as it is
SEARCH = SITE + "/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
EASYEDA = "https://easyeda.com/api/products/{lcsc}/components"
HEADERS = {"Accept": "application/json, text/javascript, */*; q=0.01", "Accept-Encoding": "gzip, deflate",
           "User-Agent": "Mozilla/5.0 (X11; Linux aarch64) ClusterHub part_maker", "Referer": "https://easyeda.com/"}
UNIT_MM = 10 * 0.0254          # EasyEDA footprint unit = 10 mil


def _cache_dir():
    d = os.environ.get("PM_LCSC_CACHE") or os.path.join(os.environ.get("PM_DATA_DIR", "/tmp"), "part_maker_lcsc")
    os.makedirs(d, exist_ok=True)
    return d


def _get(url, data=None, headers=None, cache_key=None, max_age=30 * 86400):
    off = os.environ.get("PM_LCSC_OFFLINE")                  # tests: answers from fixture files only
    if off:
        p = os.path.join(off, re.sub(r"[^A-Za-z0-9_.-]", "_", cache_key or "x") + ".json")
        if not os.path.isfile(p):
            raise FileNotFoundError(f"offline: no {os.path.basename(p)}")
        return json.load(open(p))
    if cache_key:
        p = os.path.join(_cache_dir(), re.sub(r"[^A-Za-z0-9_.-]", "_", cache_key) + ".json")
        if os.path.isfile(p) and time.time() - os.path.getmtime(p) < max_age:
            return json.load(open(p))
    req = urllib.request.Request(url, data=data, headers={**HEADERS, **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https endpoints
        raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    js = json.loads(raw.decode("utf-8"))
    if cache_key:
        json.dump(js, open(p, "w"))
    return js


def part_search(mpn):
    """[{lcsc, model, brand, package}] whose model equals the MPN (or starts with it: SX1280 -> SX1280IMLTRT)."""
    body = json.dumps({"keyword": mpn, "currentPage": 1, "pageSize": 20}).encode()
    js = _get(SEARCH, data=body, headers={"Content-Type": "application/json", "Origin": SITE,
                                               "Referer": SITE + "/parts"}, cache_key=f"part_{mpn}")
    items = ((js.get("data") or {}).get("componentPageInfo") or {}).get("list") or []
    out = [{"lcsc": i.get("componentCode", ""), "model": i.get("componentModelEn", ""),
            "brand": i.get("componentBrandEn", ""), "package": i.get("componentSpecificationEn", ""),
            "datasheet": i.get("dataManualUrl", "") or ""} for i in items]
    out = [o for o in out if not placeholder(o)]
    up = mpn.upper()
    exact = [o for o in out if o["model"].upper() == up]
    return exact or [o for o in out if o["model"].upper().startswith(up)]


def placeholder(o):
    """'Consigned part' listings (brand '... Assembly', C99... numbers) have no real footprint."""
    return (o.get("brand") or "").upper().find("PCB ASSEMBLY") >= 0 or bool(re.match(r"^C99\d{6,}$", o.get("lcsc") or ""))


def easyeda_pads(lcsc):
    js = _get(EASYEDA.format(lcsc=lcsc), cache_key=f"ee_{lcsc}")
    res = js.get("result") or {}
    pkg = res.get("packageDetail") or {}
    ds = pkg.get("dataStr") or {}
    pads = []
    for line in ds.get("shape") or []:
        f = line.split("~")
        if f[0] != "PAD" or len(f) < 12:
            continue
        shape, cx, cy, w, h, layer, _net, num, _hole, pts, rot = f[1:12]
        cx, cy, w, h = (float(v or 0) * UNIT_MM for v in (cx, cy, w, h))
        rot = float(rot or 0) % 180
        if shape.upper() == "POLYGON" and pts.strip():
            xy = [float(v) * UNIT_MM for v in pts.split()]
            xs, ys = xy[0::2], xy[1::2]
            w, h = max(xs) - min(xs), max(ys) - min(ys)
        elif abs(rot - 90) < 1:
            w, h = h, w
        elif rot not in (0.0,):
            continue                                       # odd angles: not a QFN/DFN land
        pads.append({"number": num, "x": cx, "y": cy, "w": round(w, 4), "h": round(h, 4), "layer": layer})
    if not pads:
        return {"error": f"no pads in the EasyEDA footprint of {lcsc}"}
    # centre on the terminal pads' bounding box
    xs = [p["x"] for p in pads]
    ys = [p["y"] for p in pads]
    ox, oy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    for p in pads:
        p["x"], p["y"] = round(p["x"] - ox, 4), round(p["y"] - oy, 4)
    return {"lcsc": lcsc, "package": pkg.get("title") or ((ds.get("head") or {}).get("c_para") or {}).get("package", ""),
            "pads": pads}


def land_summary(pads):
    """Exposed pad = the largest pad near the centre. Terminal pads grouped by side."""
    if not pads:
        return {}
    big = max(pads, key=lambda p: p["w"] * p["h"])
    ep = big if abs(big["x"]) < 0.3 and abs(big["y"]) < 0.3 and big["w"] * big["h"] > 4 * sorted(
        p["w"] * p["h"] for p in pads)[len(pads) // 2] else None
    term = [p for p in pads if p is not ep]
    xmax = max(abs(p["x"]) for p in term)
    ymax = max(abs(p["y"]) for p in term)
    sides = {"L": [p for p in term if abs(p["x"] + xmax) < 0.2 and p["w"] >= p["h"]],
             "R": [p for p in term if abs(p["x"] - xmax) < 0.2 and p["w"] >= p["h"]],
             "T": [p for p in term if abs(p["y"] + ymax) < 0.2 and p["h"] > p["w"]],
             "B": [p for p in term if abs(p["y"] - ymax) < 0.2 and p["h"] > p["w"]]}
    pitches = []
    for k, ps in sides.items():
        coord = sorted(p["y"] if k in "LR" else p["x"] for p in ps)
        pitches += [round(b - a, 3) for a, b in zip(coord, coord[1:])]
    lr = sides["L"] + sides["R"]
    tb = sides["T"] + sides["B"]
    out = {"pads": len(pads), "terminals": len(term), "per_side": {k: len(v) for k, v in sides.items()},
           "pitch": max(set(pitches), key=pitches.count) if pitches else None,
           "ep": (round(ep["w"], 3), round(ep["h"], 3)) if ep else None, "ep_number": ep["number"] if ep else None}
    if lr:
        out["span_x"] = round(max(p["x"] + p["w"] / 2 for p in lr) - min(p["x"] - p["w"] / 2 for p in lr), 3)
        out["land_len"] = round(sum(p["w"] for p in lr) / len(lr), 3)
        out["land_w"] = round(sum(p["h"] for p in lr) / len(lr), 3)
    if tb:
        out["span_y"] = round(max(p["y"] + p["h"] / 2 for p in tb) - min(p["y"] - p["h"] / 2 for p in tb), 3)
    return out


def match_pads(ours, theirs, tol=0.3):
    """Pad k of our footprint vs pad k of LCSC's, allowing a 90/180/270 degree rotation of theirs.
    Returns (worst distance mm, rotation) for the best rotation; numbering errors give large distances."""
    a = {p["number"]: p for p in ours}
    b = {p["number"]: p for p in theirs}
    common = [n for n in a if n in b]
    if not common:
        return math.inf, None
    best = (math.inf, None)
    for rot in (0, 90, 180, 270):
        c, s = round(math.cos(math.radians(rot))), round(math.sin(math.radians(rot)))
        worst = max(math.hypot(a[n]["x"] - (c * b[n]["x"] - s * b[n]["y"]), a[n]["y"] - (s * b[n]["x"] + c * b[n]["y"]))
                    for n in common)
        if worst < best[0]:
            best = (round(worst, 3), rot)
    return best
