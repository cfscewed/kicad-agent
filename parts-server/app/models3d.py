"""3D models + previews for the parts index.

- footprint_geometry(path): pads, silkscreen/fab/courtyard outlines and 3D model placements, as JSON for the
  browser viewer (static/viewer3d.js draws the board, pads and silk, then loads each model with KiCad's
  offset / rotation / scale).
- resolve_model(model_path, fp_path): finds the model file. ${KICAD*_3DMODEL_DIR} / ${KISYS3DMOD} point at the
  standard KiCad models: a local install (KICAD_3D_DIRS) or KiCad's GitLab repo, downloaded on first use and
  cached on the NAS (MODEL_CACHE_DIR). ${CLUSTERHUB_3DMODELS} = OWN_3D_DIR (your models on the NAS).
  Relative paths are tried next to the library. Like KiCad, .wrl <-> .step is tried if the named file is missing.
- preview_svg(kind, path, name): 2D preview drawn by KiCad itself (kicad-cli in the kicad-ci image), cached.
- generated_wrl(...): simple body model for footprints with no model anywhere (used by the library check).

Env:
  KICAD_3D_DIRS=/usr/share/kicad/3dmodels        local standard models (apt kicad-packages3d), optional
  MODEL_CACHE_DIR=/mnt/nas/clusterhub/kicad-3d-cache
  OWN_3D_DIR=/mnt/nas/clusterhub/kicad-libs/3dmodels
  KICAD_3D_URL=https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/master/
"""
import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request

import parts

DATA = parts.DATA
_nas = "/mnt/nas/clusterhub"
STD_DIRS = [p for p in os.environ.get("KICAD_3D_DIRS", "/usr/share/kicad/3dmodels:/opt/kicad-3d").split(":") if p]
CACHE_DIR = os.environ.get("MODEL_CACHE_DIR") or (f"{_nas}/kicad-3d-cache" if os.path.isdir(_nas) else os.path.join(DATA, "3dcache"))
_write = os.environ.get("LIBS_WRITE_DIR") or (parts.LIB_DIRS[0] if parts.LIB_DIRS else os.path.join(DATA, "libs-own"))
OWN_DIR = os.environ.get("OWN_3D_DIR") or os.path.join(_write, "3dmodels")
STD_URL = os.environ.get("KICAD_3D_URL", "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/master/")
OWN_VAR = "CLUSTERHUB_3DMODELS"
STD_VAR_RE = re.compile(r"^\$\{(KICAD\d*_3DMODEL_DIR|KISYS3DMOD)\}/?")
PREVIEW2D_DIR = os.path.join(DATA, "preview2d")
RUNNER = os.environ.get("KICAD_RUNNER", "docker")
IMAGE = os.environ.get("KICAD_IMAGE", "kicad-ci:latest")
_missing = {}          # url -> time of last 404, so a missing model isn't re-requested on every view
_dl_lock = threading.Lock()


# ------------------------------------------------------------------ path safety
def lib_roots():
    roots = list(parts.LIB_DIRS)
    gl = os.path.join(DATA, "libs")
    if os.path.isdir(gl):
        roots += [os.path.join(gl, d) for d in os.listdir(gl)]
    return [r for r in roots if os.path.isdir(r)]


def check_lib_path(path):
    """Only files inside the configured library folders may be read through the API."""
    return parts.safe_path(path, lib_roots() or ["/nonexistent"])


# ------------------------------------------------------------------ footprint geometry
def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _child(node, key):
    return next((x for x in node if isinstance(x, list) and x and x[0] == key), None)


def _xy(node, key):
    c = _child(node, key)
    return (_f(c[1]), _f(c[2])) if c and len(c) >= 3 else None


def _xyz(node, key):
    c = _child(node, key)
    if not c:
        return None
    v = _child(c, "xyz")
    return [_f(v[1]), _f(v[2]), _f(v[3])] if v and len(v) >= 4 else None


def _layer(node):
    c = _child(node, "layer")
    return str(c[1]) if c and len(c) > 1 else ""


def _width(node):
    st = _child(node, "stroke")
    w = _child(st, "width") if st else _child(node, "width")
    return _f(w[1], 0.12) if w and len(w) > 1 else 0.12


def _arc3(s, m, e, n=24):
    """Points along the circle through start, mid, end."""
    (x1, y1), (x2, y2), (x3, y3) = s, m, e
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [s, e]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(y - uy, x - ux) for x, y in (s, m, e))
    sweep = (a3 - a1) % (2 * math.pi)
    if (a2 - a1) % (2 * math.pi) > sweep:   # mid isn't on the CCW path -> go the other way
        sweep -= 2 * math.pi
    return [(ux + r * math.cos(a1 + sweep * i / n), uy + r * math.sin(a1 + sweep * i / n)) for i in range(n + 1)]


def _layer_group(layer):
    l = layer.replace("Silkscreen", "SilkS").replace("Courtyard", "CrtYd")
    for g in ("F.SilkS", "F.Fab", "F.CrtYd", "B.SilkS", "B.Fab", "B.CrtYd"):
        if l == g:
            return g
    return None


def parse_models(fp):
    out = []
    for m in fp:
        if not (isinstance(m, list) and m and m[0] == "model" and len(m) > 1):
            continue
        off = _xyz(m, "offset")
        if off is None and _xyz(m, "at"):              # KiCad 5: (at (xyz ...)) in inches
            off = [v * 25.4 for v in _xyz(m, "at")]
        hide = any(x == "hide" for x in m) or bool(_child(m, "hide") and str(_child(m, "hide")[-1]) in ("yes", "hide"))
        op = _child(m, "opacity")
        out.append({"path": str(m[1]), "offset": off or [0, 0, 0], "scale": _xyz(m, "scale") or [1, 1, 1],
                    "rotate": _xyz(m, "rotate") or [0, 0, 0], "hide": hide, "opacity": _f(op[1], 1) if op else 1.0})
    return out


def footprint_geometry(path):
    tree = parts._sexpr(open(path, encoding="utf-8", errors="replace").read())
    fp = next((x for x in tree if isinstance(x, list) and x and x[0] in ("footprint", "module")), [])
    pads, lines = [], {}
    for n in fp:
        if not (isinstance(n, list) and n):
            continue
        k = n[0]
        if k == "pad" and len(n) >= 4:
            at = _child(n, "at") or ["at", 0, 0]
            size = _xy(n, "size") or (0.5, 0.5)
            lay = _child(n, "layers") or []
            dr = _child(n, "drill")
            drill = None
            if dr and len(dr) > 1:
                nums = [_f(x) for x in dr[1:] if not isinstance(x, list) and x != "oval"]
                drill = {"oval": "oval" in dr, "w": nums[0] if nums else 0, "h": nums[1] if len(nums) > 1 else (nums[0] if nums else 0)}
            rr = _child(n, "roundrect_rratio")
            pads.append({"num": str(n[1]), "type": str(n[2]), "shape": str(n[3]), "x": _f(at[1]), "y": _f(at[2]),
                         "rot": _f(at[3]) if len(at) > 3 else 0.0, "w": size[0], "h": size[1],
                         "rratio": _f(rr[1], 0.25) if rr else 0.25, "drill": drill,
                         "layers": [str(x) for x in lay[1:]]})
            continue
        g = _layer_group(_layer(n)) if k in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly") else None
        if not g:
            continue
        w, pl = _width(n), None
        if k == "fp_line":
            pl = [_xy(n, "start"), _xy(n, "end")]
        elif k == "fp_rect":
            (x1, y1), (x2, y2) = _xy(n, "start"), _xy(n, "end")
            pl = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
        elif k == "fp_circle":
            (cx, cy), (ex, ey) = _xy(n, "center"), _xy(n, "end")
            r = math.hypot(ex - cx, ey - cy)
            pl = [(cx + r * math.cos(t * math.pi / 24), cy + r * math.sin(t * math.pi / 24)) for t in range(49)]
        elif k == "fp_arc" and _xy(n, "mid"):
            pl = _arc3(_xy(n, "start"), _xy(n, "mid"), _xy(n, "end"))
        elif k == "fp_arc":   # KiCad 5: start = centre, end = arc start, (angle deg)
            (cx, cy), (sx, sy) = _xy(n, "start"), _xy(n, "end")
            ang = math.radians(_f((_child(n, "angle") or [0, 90])[1]))
            r, a0 = math.hypot(sx - cx, sy - cy), math.atan2(sy - cy, sx - cx)
            pl = [(cx + r * math.cos(a0 + ang * i / 24), cy + r * math.sin(a0 + ang * i / 24)) for i in range(25)]
        elif k == "fp_poly":
            pts = _child(n, "pts") or []
            pl = [(_f(p[1]), _f(p[2])) for p in pts if isinstance(p, list) and p and p[0] == "xy"]
            if pl:
                pl.append(pl[0])
        if pl and all(pl):
            lines.setdefault(g, []).append({"w": w, "pts": [[round(x, 4), round(y, 4)] for x, y in pl]})
    xs, ys = [], []
    for p in pads:
        r = math.hypot(p["w"], p["h"]) / 2
        xs += [p["x"] - r, p["x"] + r]; ys += [p["y"] - r, p["y"] + r]
    for g in ("F.CrtYd", "F.Fab", "F.SilkS"):
        for pl in lines.get(g, []):
            xs += [q[0] for q in pl["pts"]]; ys += [q[1] for q in pl["pts"]]
    bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else [-1, -1, 1, 1]
    models = parse_models(fp)
    for i, m in enumerate(models):
        m["index"] = i
        try:
            src, how = resolve_model(m["path"], path, download=False)
            m["available"], m["source"] = bool(src), how
        except Exception as e:  # noqa: BLE001
            m["available"], m["source"] = False, str(e)
    return {"name": fp[1] if len(fp) > 1 else "", "pads": pads, "lines": lines, "bbox": bbox, "models": models,
            "smd": all(p["type"] == "smd" for p in pads) if pads else True}


# ------------------------------------------------------------------ model resolution
def _alts(rel):
    base, ext = os.path.splitext(rel)
    order = [ext] + [e for e in (".wrl", ".step", ".stp", ".STEP", ".WRL") if e.lower() != ext.lower()]
    return [base + e for e in order]


def _download_std(rel):
    url = STD_URL + "/".join(urllib.request.quote(p) for p in rel.split("/"))
    if time.time() - _missing.get(url, 0) < 6 * 3600:
        return None
    dest = os.path.join(CACHE_DIR, rel)
    with _dl_lock:
        if os.path.isfile(dest):
            return dest
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ClusterHub/1.0 (KiCad model cache)"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(200 * 1024 * 1024)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _missing[url] = time.time()
                return None
            raise
        if data[:15].startswith(b"version https://git-lfs"):
            raise RuntimeError("model is a Git LFS pointer - set KICAD_3D_URL to a mirror with the real files")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest + ".part", "wb") as f:
            f.write(data)
        os.replace(dest + ".part", dest)
        return dest


def resolve_model(model_path, fp_path, download=True, prefer_wrl=False):
    """-> (local file or None, how). how: local / cache / downloaded / own / relative / missing."""
    p = model_path.replace("\\", "/")
    m = STD_VAR_RE.match(p)
    cands = _alts(p)
    if prefer_wrl:
        cands.sort(key=lambda c: 0 if c.lower().endswith(".wrl") else 1)
    if m:
        rels = [STD_VAR_RE.sub("", c) for c in cands]
        for rel in rels:
            for d in STD_DIRS:
                f = os.path.join(d, rel)
                if os.path.isfile(f):
                    return f, "local"
            f = os.path.join(CACHE_DIR, rel)
            if os.path.isfile(f):
                return f, "cache"
        if download:
            for rel in rels:
                if rel.lower().endswith((".wrl", ".step")):
                    f = _download_std(rel)
                    if f:
                        return f, "downloaded"
            return None, "not in KiCad's model library"
        return None, "standard model (fetched on first view)"
    if p.startswith("${" + OWN_VAR + "}"):
        for c in cands:
            f = os.path.join(OWN_DIR, c.split("}", 1)[1].lstrip("/"))
            if os.path.isfile(f):
                return f, "own"
        return None, f"missing in {OWN_DIR}"
    var = re.match(r"^\$\{([^}]+)\}/?(.*)$", p)
    if var:
        base = os.environ.get(var.group(1))
        if base:
            for c in cands:
                f = os.path.join(base, re.sub(r"^\$\{[^}]+\}/?", "", c))
                if os.path.isfile(f):
                    return f, "env"
        return None, f"${{{var.group(1)}}} is not set on the Pi"
    libdir = os.path.dirname(fp_path)
    for c in cands:
        for base in (libdir, os.path.dirname(libdir)):
            f = c if os.path.isabs(c) else os.path.normpath(os.path.join(base, c))
            if os.path.isfile(f):
                return f, "relative"
    return None, "file not found"


def model_file(fp_path, index):
    fp_path = check_lib_path(fp_path)
    tree = parts._sexpr(open(fp_path, encoding="utf-8", errors="replace").read())
    fp = next((x for x in tree if isinstance(x, list) and x and x[0] in ("footprint", "module")), [])
    models = parse_models(fp)
    if not 0 <= index < len(models):
        raise FileNotFoundError("no such model")
    f, how = resolve_model(models[index]["path"], fp_path, download=True, prefer_wrl=True)
    if not f:
        raise FileNotFoundError(how)
    return f


# ------------------------------------------------------------------ 2D previews (KiCad's own plot)
def preview_svg(kind, path, name):
    path = check_lib_path(path)
    st = os.stat(path)
    key = hashlib.sha1(f"{kind}|{path}|{name}|{st.st_mtime_ns}".encode()).hexdigest()[:20]
    os.makedirs(PREVIEW2D_DIR, exist_ok=True)
    out = os.path.join(PREVIEW2D_DIR, key + ".svg")
    if os.path.isfile(out):
        return out
    work = tempfile.mkdtemp(prefix="pv2d-", dir=os.path.join(DATA, "tmp") if os.path.isdir(os.path.join(DATA, "tmp")) else None)
    os.chmod(work, 0o777)
    try:
        if kind == "symbol":
            src, mount = os.path.basename(path), os.path.dirname(path)
            cmd = f'kicad-cli sym export svg -s "$N" -o /out "/lib/{src}"'
        else:
            lib = os.path.dirname(path)
            mount, cmd = os.path.dirname(lib), f'kicad-cli fp export svg --fp "$N" -o /out "/lib/{os.path.basename(lib)}"'
        if RUNNER == "docker":
            full = ["docker", "run", "--rm", "--network", "none", "-u", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/out",
                    "-e", f"N={name}", "-v", f"{mount}:/lib:ro", "-v", f"{work}:/out", IMAGE, "sh", "-c", cmd]
        else:
            full = ["sh", "-c", cmd.replace("/out", work).replace("/lib", mount)]
        env = {**os.environ, "N": name, "HOME": work}
        r = subprocess.run(full, capture_output=True, text=True, timeout=120, env=env)
        svgs = sorted(f for f in os.listdir(work) if f.endswith(".svg"))
        if not svgs:
            raise RuntimeError("kicad-cli made no preview: " + (r.stdout + r.stderr).strip()[-300:])
        shutil.copy(os.path.join(work, svgs[0]), out)
        _prune(PREVIEW2D_DIR, 60 * 86400)
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _prune(d, keep_s):
    now = time.time()
    files = sorted((os.path.getmtime(os.path.join(d, f)), f) for f in os.listdir(d))
    for mt, f in files[:-5000] + [x for x in files[-5000:] if now - x[0] > keep_s]:
        try:
            os.remove(os.path.join(d, f))
        except OSError:
            pass


# ------------------------------------------------------------------ generated body models
HEIGHTS = [  # (regex on footprint name, body height mm)
    (r"^(R|C|L|LED|D|F)_0201", 0.23), (r"^(R|C|L|LED|D|F)_0402", 0.35), (r"^(R|C|L|LED|D|F)_0603", 0.45),
    (r"^(R|C|L|LED|D|F)_0805", 0.6), (r"^(R|C|L|LED|D|F)_(1206|1210|1812|2010|2512)", 0.6),
    (r"^SOT-23", 1.1), (r"^SOT-223", 1.7), (r"^SOT-(89|363|323|353|563|666)", 0.9), (r"^SOD-(123|323|523|923)", 1.0),
    (r"^(SOIC|SO)-", 1.75), (r"^(TSSOP|MSOP|VSSOP|TSOP)", 1.1), (r"^SSOP", 2.0), (r"^(QFN|DFN|VQFN|WQFN|UQFN|LGA)", 0.9),
    (r"^(LQFP|TQFP|QFP)", 1.6), (r"^(BGA|LFBGA|TFBGA|FBGA|WLCSP)", 1.2), (r"^TO-252", 2.3), (r"^TO-263", 4.5),
    (r"^TO-220", 9.0), (r"^TO-92", 4.5), (r"^(SMA|SMB|SMC|D_SMA|D_SMB|D_SMC)", 2.3), (r"^Crystal", 1.0),
]


def guess_height(name):
    m = re.search(r"(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)mm", name)
    if m:
        return float(m.group(3))
    m = re.search(r"_H(\d+(?:\.\d+)?)(?:mm)?(?:_|$)", name)
    if m:
        return float(m.group(1))
    if re.match(r"^[A-Z]{3,}\d", name):           # IPC-7351 names, e.g. SOIC127P600X175-8N, RESC1608X55N
        m = re.findall(r"X(\d{2,4})(?=[-_A-Z]|$)", name)
        if m:
            return int(m[-1]) / 100
    for rx, h in HEIGHTS:
        if re.search(rx, name, re.I):
            return h
    return 1.0


def _box(x0, y0, z0, x1, y1, z1, rgb, s=1 / 2.54):
    """VRML box shape; KiCad reads WRL in units of 0.1 in (2.54 mm)."""
    cx, cy, cz = (x0 + x1) / 2 * s, (y0 + y1) / 2 * s, (z0 + z1) / 2 * s
    return (f"Transform {{ translation {cx:.5f} {cy:.5f} {cz:.5f} children [ Shape {{ appearance Appearance {{ material Material {{ "
            f"diffuseColor {rgb} specularColor 0.2 0.2 0.2 shininess 0.3 }} }} geometry Box {{ size "
            f"{abs(x1 - x0) * s:.5f} {abs(y1 - y0) * s:.5f} {abs(z1 - z0) * s:.5f} }} }} ] }}\n")


def generated_wrl(geom, name):
    """Body box over the fab (or courtyard, or pad) outline + metal terminals over the pads.
    Footprint Y is down; 3D Y is up."""
    def bb(group):
        pts = [q for pl in geom["lines"].get(group, []) for q in pl["pts"]]
        return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)) if pts else None
    pads = [p for p in geom["pads"] if p["type"] != "np_thru_hole"]
    box = bb("F.Fab")
    if not box and pads:
        inner = [p for p in pads]
        box = (min(p["x"] for p in inner), min(p["y"] for p in inner), max(p["x"] for p in inner), max(p["y"] for p in inner))
        if box[2] - box[0] < 0.2 or box[3] - box[1] < 0.2:   # pads in a line: use pad extents
            box = (box[0] - 0.5, box[1] - 0.5, box[2] + 0.5, box[3] + 0.5)
    if not box:
        box = bb("F.CrtYd") or (-1, -1, 1, 1)
    h = guess_height(name)
    x0, y0, x1, y1 = box
    passive = re.match(r"^(R|C|L|F)_\d{4}", name, re.I)
    out = ["#VRML V2.0 utf8\n", f"# ClusterHub generated placeholder for {name} (body {x1 - x0:.2f} x {y1 - y0:.2f} x {h:.2f} mm)\n"]
    body_rgb = "0.82 0.70 0.52" if passive and name.upper().startswith("C") else "0.12 0.12 0.12"
    standoff = 0.0 if geom["smd"] else 0.4
    if passive:
        cap = min(0.35 * (x1 - x0), 0.6)
        out.append(_box(x0 + cap, -y1, 0, x1 - cap, -y0, h, body_rgb))
        out.append(_box(x0, -y1, 0, x0 + cap, -y0, h, "0.75 0.75 0.75"))
        out.append(_box(x1 - cap, -y1, 0, x1, -y0, h, "0.75 0.75 0.75"))
    else:
        out.append(_box(x0, -y1, standoff, x1, -y0, standoff + h, body_rgb))
        lead_h = min(0.2, h / 3)
        for p in pads if geom["smd"] else []:
            w, l = (p["h"], p["w"]) if round(p["rot"]) % 180 == 90 else (p["w"], p["h"])
            w, l = w * 0.7, l * 0.7
            out.append(_box(p["x"] - w / 2, -(p["y"] + l / 2), 0, p["x"] + w / 2, -(p["y"] - l / 2), lead_h, "0.80 0.80 0.82"))
        first = next((p for p in pads if p["num"] in ("1", "A1")), None)
        if first:   # pin-1 dot on top of the body, inset toward pin 1
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            dx = max(min(first["x"] - cx, (x1 - x0) / 2 - 0.5), -(x1 - x0) / 2 + 0.5) * 0.8
            dy = max(min(first["y"] - cy, (y1 - y0) / 2 - 0.5), -(y1 - y0) / 2 + 0.5) * 0.8
            r = max(min(x1 - x0, y1 - y0) * 0.08, 0.15)
            out.append(_box(cx + dx - r, -(cy + dy) - r, standoff + h, cx + dx + r, -(cy + dy) + r, standoff + h + 0.02, "0.9 0.9 0.9"))
    return "".join(out), h
