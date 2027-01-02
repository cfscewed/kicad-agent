#!/usr/bin/env python3
"""3D models inside the board file (plan-fix v1.19, kicad-ci v4.4).

KiCad's footprints only name a 3D file, such as ${KICAD9_3DMODEL_DIR}/Package_QFP.3dshapes/LQFP-64_10x10mm_P0.5mm.wrl. A computer without
KiCad's 3D library shows a bare board, and so do its STEP file and its pictures. Here every named model is fetched as STEP and stored in
the .kicad_pcb itself (KiCad 9: "embedded files"). The board then shows its parts everywhere: KiCad on any computer, kicad-cli, the build server.

Where the files come from: this project, the cache on this machine, the libraries on the Pi (models of your own), KiCad's public library.
A part whose model is in none of them gets a plain block in the size of its outline, and the report names it. When a server can't be
reached the link stays as it was: no block takes the place of a real model.

The same file runs in the agent and on the build server. Only Python's own library is used.
  python3 models3d.py <board.kicad_pcb> [<output.kicad_pcb>]
Settings: KICAD_AGENT_3D=0 switches it off, KICAD_3D_CACHE, KICAD_3D_URL."""
import base64
import ctypes
import ctypes.util
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CACHE = Path(os.environ.get("KICAD_3D_CACHE") or Path.home() / ".cache/kicad-agent/3dmodels")
URL = os.environ.get("KICAD_3D_URL", "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/{version}/{path}")
VERSIONS = ("9.0.6", "master")      # some models were added after 9.0
STANDARD = re.compile(r"\$\{(?:KICAD\d*_3DMODEL_DIR|KISYS3DMOD)\}/(.+)")
EMBED = "kicad-embed://"
NO_BODY = re.compile(r"(Fiducial|TestPoint|MountingHole|Jumper|NetTie|Symbol|Logo)", re.I)      # nothing stands on these
NO_BODY_REF = re.compile(r"(TP|FID|MH|H|JP|SB|NT|LOGO|REF\*)", re.I)
MODEL = re.compile(r'\(model\s+(?:"((?:[^"\\]|\\.)*)"|([^\s()]+))')
HEIGHTS = ((r"LQFP|TQFP|QFP", 1.5), (r"QFN|DFN|SON|LGA", 0.85), (r"BGA|CSP", 1.0), (r"TSSOP|MSOP|VSSOP", 1.1), (r"SOIC|SOP", 1.75), (r"SOT|TSOT|SC-", 1.1),
           (r"Crystal", 0.6), (r"Oscillator", 0.9), (r"Balun|RF_|Filter", 0.8), (r"Fuse", 2.5), (r"Inductor|^L_", 2.8), (r"Relay", 10.0),
           (r"CP_|Electrolytic", 6.0), (r"Connector|JST|USB|XT\d0|Header", 5.0), (r"RF_Module|Module", 3.2))


# ------------------------------------------------------------- KiCad's format for a file inside a board

def _zstd():
    for n in (ctypes.util.find_library("zstd"), "libzstd.so.1"):
        try:
            z = ctypes.CDLL(n) if n else None
        except OSError:
            z = None
        if z:
            z.ZSTD_compress.restype = z.ZSTD_compressBound.restype = ctypes.c_size_t
            z.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
            z.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
            return z
    return None


def compress(data, z=None):
    """A zstd frame. Without the zstd library on this machine: a valid frame that is not compressed."""
    z = z or _zstd()
    if z:
        room = z.ZSTD_compressBound(len(data))
        buf = ctypes.create_string_buffer(room)
        n = z.ZSTD_compress(buf, room, data, len(data), 19)
        if 0 < n <= room:
            return buf.raw[:n]
    return raw_frame(data)


def raw_frame(data):
    out = [b"\x28\xb5\x2f\xfd\xe0", len(data).to_bytes(8, "little")]
    step = 1 << 17
    for i in range(0, max(len(data), 1), step):
        b = data[i:i + step]
        out += [((len(b) << 3) | (i + step >= len(data))).to_bytes(3, "little"), b]
    return b"".join(out)


def entry(name, data):
    text = base64.b64encode(compress(data)).decode()
    lines = [text[i:i + 76] for i in range(0, len(text), 76)]
    return (f'\t\t(file\n\t\t\t(name "{name}")\n\t\t\t(type model)\n\t\t\t(data |' + "\n\t\t\t\t".join(lines)
            + f'|\n\t\t\t)\n\t\t\t(checksum "{hashlib.sha256(data).hexdigest()}")\n\t\t)\n')


# ------------------------------------------------------------- where the models come from

def _step(data):
    return data if data and data.lstrip()[:12].startswith(b"ISO-10303-21") else None


def _wrl(data):
    """A real .wrl model. The blocks that ClusterHub made itself don't count: a STEP block replaces them."""
    return data if data and data.startswith(b"#VRML") and b"generated placeholder" not in data[:400] else None


def _web(rel):
    """(bytes or None, could the library be asked?)"""
    for version in VERSIONS:
        url = URL.format(version=version, path=urllib.parse.quote(rel))
        for wait in (0, 2, None):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "kicad-models"}), timeout=30) as r:
                    data = _step(r.read(80_000_000))
                if not data:
                    return None, False              # something else answered, such as a sign-in page
                return data, True
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break
            except (OSError, ValueError):
                pass
            if wait is None:
                return None, False
            time.sleep(wait)
    return None, True


def standard(rel):
    """A model of KiCad's own library, by its path below 3dmodels/."""
    rel = re.sub(r"\.\w+$", ".step", rel)
    if ".." in rel or not re.fullmatch(r"[^/\\]+\.3dshapes/[^/\\]+\.step", rel):
        return None, True
    kept = CACHE / rel
    if kept.is_file():
        data = _step(kept.read_bytes())
        if data:
            return data, True
    data, asked = _web(rel)
    if data:
        try:
            kept.parent.mkdir(parents=True, exist_ok=True)
            tmp = kept.with_suffix(f".{os.getpid()}")
            tmp.write_bytes(data)
            tmp.replace(kept)
        except OSError:
            pass
    return data, asked


FIND = r'''
import io, json, os, sys, tarfile
want = {n.lower(): k for k, n in json.loads(sys.argv[1]).items()}
best = {}
for root in ("/mnt/nas/clusterhub/kicad-libs", "/opt/kicad-libs", "/mnt/nas/clusterhub/kicad-3d-cache"):
    for d, sub, files in os.walk(root):
        sub[:] = [s for s in sub if not s.startswith(".") and not s.endswith(".pretty")]
        for f in files:
            base, ext = os.path.splitext(f)
            if ext.lower() in (".step", ".stp", ".wrl") and base.lower() in want:
                k = want[base.lower()], ext.lower() == ".wrl"
                best.setdefault(k, os.path.join(d, f))
tar = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
for (k, wrl), f in best.items():
    if wrl and (k, False) in best: continue
    b = open(f, "rb").read(); i = tarfile.TarInfo(k); i.size = len(b); tar.addfile(i, io.BytesIO(b))
tar.close()
'''


def from_pi(paths, pi):
    """STEP files with these names from the libraries on the Pi: models of your own, and of libraries that are not KiCad's. (found, asked?)"""
    if not pi or not paths:
        return {}, not paths
    keys = {str(n): p for n, p in enumerate(paths)}
    want = {k: re.sub(r"\.\w+$", "", re.split(r"[/\\]", p)[-1]) for k, p in keys.items()}
    try:
        got = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", pi, f"python3 -c {shlex.quote(FIND)} {shlex.quote(json.dumps(want))}"],
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
        if got.returncode:
            return {}, False
        out = {}
        with tarfile.open(fileobj=io.BytesIO(got.stdout)) as t:
            for m in t.getmembers():
                data = t.extractfile(m).read()
                data = _step(data) or _wrl(data)
                if data and m.name in keys:
                    out[keys[m.name]] = data
        return out, True
    except (OSError, subprocess.SubprocessError, tarfile.TarError):
        return {}, False


# ------------------------------------------------------------- the plain block

def outline(block):
    """The body of a footprint in its own coordinates as seen from its side (x0, y0, x1, y1), from the fab, courtyard or pads."""
    flip = -1 if re.search(r'^\s*\(layer "B\.Cu"\)', block, re.M) else 1       # KiCad mirrors a bottom part's drawing up and down
    shapes = re.findall(r"^(\t\t|    )(\(fp_(?:line|rect|poly|circle|arc)\b.*?)^\1\)", block, re.M | re.S)
    for layer in (".Fab", ".CrtYd"):
        pts = []
        for _, g in shapes:
            if layer + '"' not in g:
                continue
            p = [(float(a), float(b)) for a, b in re.findall(r"\((?:start|mid|end|center|xy) (-?[\d.]+) (-?[\d.]+)\)", g)]
            if g.startswith("(fp_circle") and len(p) == 2:
                r = ((p[0][0] - p[1][0]) ** 2 + (p[0][1] - p[1][1]) ** 2) ** 0.5
                p = [(p[0][0] - r, p[0][1] - r), (p[0][0] + r, p[0][1] + r)]
            pts += p
        if pts:
            break
    else:
        pts = [(float(a), float(b)) for a, b in re.findall(r'\(pad "[^"]*" \w+ \w+\s*\(at (-?[\d.]+) (-?[\d.]+)', block)]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] * flip for p in pts]
    box = [min(xs), min(ys), max(xs), max(ys)]
    for a, b in ((0, 2), (1, 3)):
        if box[b] - box[a] < 0.3:
            box[a] -= 0.25
            box[b] += 0.25
    return box


def height(name):
    m = re.search(r"_H(\d+(?:\.\d+)?)(?:mm)?(?:_|$)", name) or re.search(r":[A-Z]{3,}\d\w*?X(\d{2,4})(?=[-_A-Z]|$)", name)      # also names after IPC-7351, height in 0.01 mm
    if m:
        return float(m[1]) if m[0].startswith("_H") else int(m[1]) / 100
    return next((h for pat, h in HEIGHTS if re.search(pat, name)), 1.0)


def block_step(name, box, h):
    """A STEP file with one dark grey block. STEP: millimetres, Y up; footprints: Y down."""
    x0, y0, x1, y1 = box[0], -box[3], box[2], -box[1]
    rows = []

    def put(text):
        rows.append(text)
        return f"#{len(rows)}"

    f = lambda v: f"{v:.5f}"
    xyz = lambda p: "(" + ",".join(f(v) for v in p) + ")"
    point = lambda p: put(f"CARTESIAN_POINT('',{xyz(p)})")
    way = lambda p: put(f"DIRECTION('',{xyz(p)})")
    corners = [(x, y, z) for z in (0.0, h) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    vertex = [put(f"VERTEX_POINT('',{point(c)})") for c in corners]
    edges = {}

    def edge(a, b):
        if (b, a) in edges:
            return put(f"ORIENTED_EDGE('',*,*,{edges[b, a]},.F.)")
        d = [q - p for p, q in zip(corners[a], corners[b])]
        n = sum(v * v for v in d) ** 0.5
        line = put(f"LINE('',{point(corners[a])},{put(f'VECTOR({chr(39)}{chr(39)},{way([v / n for v in d])},1.)')})")
        edges[a, b] = put(f"EDGE_CURVE('',{vertex[a]},{vertex[b]},{line},.T.)")
        return put(f"ORIENTED_EDGE('',*,*,{edges[a, b]},.T.)")

    faces = []
    for loop, normal, along in (((0, 3, 2, 1), (0, 0, -1), (1, 0, 0)), ((4, 5, 6, 7), (0, 0, 1), (1, 0, 0)), ((0, 1, 5, 4), (0, -1, 0), (1, 0, 0)),
                                ((1, 2, 6, 5), (1, 0, 0), (0, 1, 0)), ((2, 3, 7, 6), (0, 1, 0), (1, 0, 0)), ((3, 0, 4, 7), (-1, 0, 0), (0, 1, 0))):
        es = [edge(loop[i], loop[(i + 1) % 4]) for i in range(4)]
        bound = put(f"FACE_OUTER_BOUND('',{put(f'EDGE_LOOP({chr(39)}{chr(39)},({chr(44).join(es)}))')},.T.)")
        place = put(f"AXIS2_PLACEMENT_3D('',{point(corners[loop[0]])},{way(normal)},{way(along)})")
        faces.append(put(f"ADVANCED_FACE('',({bound}),{put(f'PLANE({chr(39)}{chr(39)},{place})')},.T.)"))
    solid = put(f"MANIFOLD_SOLID_BREP('body',{put(f'CLOSED_SHELL({chr(39)}{chr(39)},({chr(44).join(faces)}))')})")
    mm, rad, sr = put("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))"), put("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))"), put("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    near = put(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-05),{mm},'distance_accuracy_value','')")
    room = put(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({near}))GLOBAL_UNIT_ASSIGNED_CONTEXT(({mm},{rad},{sr}))REPRESENTATION_CONTEXT('',''))")
    zero = put(f"AXIS2_PLACEMENT_3D('',{point((0, 0, 0))},{way((0, 0, 1))},{way((1, 0, 0))})")
    shape = put(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',({zero},{solid}),{room})")
    app = put("APPLICATION_CONTEXT('automotive design')")
    put(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{app})")
    product = put(f"PRODUCT('{name}','{name}','plain block, not the real shape',({put(f'PRODUCT_CONTEXT({chr(39)}{chr(39)},{app},{chr(39)}mechanical{chr(39)})')}))")
    form = put(f"PRODUCT_DEFINITION_FORMATION('','',{product})")
    definition = put(f"PRODUCT_DEFINITION('design','',{form},{put(f'PRODUCT_DEFINITION_CONTEXT({chr(39)}part definition{chr(39)},{app},{chr(39)}design{chr(39)})')})")
    put(f"SHAPE_DEFINITION_REPRESENTATION({put(f'PRODUCT_DEFINITION_SHAPE({chr(39)}{chr(39)},{chr(39)}{chr(39)},{definition})')},{shape})")
    fill = put(f"FILL_AREA_STYLE('',({put(f'FILL_AREA_STYLE_COLOUR({chr(39)}{chr(39)},' + put(f'COLOUR_RGB({chr(39)}{chr(39)},0.2,0.2,0.22)') + ')')}))")
    side = put(f"SURFACE_SIDE_STYLE('',({put(f'SURFACE_STYLE_FILL_AREA({fill})')}))")
    style = put(f"PRESENTATION_STYLE_ASSIGNMENT(({put(f'SURFACE_STYLE_USAGE(.BOTH.,{side})')}))")
    put(f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',({put(f'STYLED_ITEM({chr(39)}color{chr(39)},({style}),{solid})')}),{room})")
    return ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('plain block'),'2;1');\nFILE_NAME('" + name + "','2027-01-01T00:00:00',(''),(''),'','','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
            + "".join(f"#{n + 1}={r};\n" for n, r in enumerate(rows)) + "ENDSEC;\nEND-ISO-10303-21;\n").encode()


# ------------------------------------------------------------- the board

def _footprints(text):
    """(start, end) of every footprint in the file."""
    for m in re.finditer(r"^(\t|  )\(footprint ", text, re.M):
        end = text.find(f"\n{m[1]})", m.start())
        if end > 0:
            yield m.start(), end


def embed(pcb, out=None, pi=None):
    """Stores the 3D models of a board in the board. Returns {"parts", "embedded", "blocks": [..], "missing": [..], "unreached": [..]}."""
    pcb = Path(pcb)
    text = pcb.read_text(encoding="utf-8")
    fps = []                # start, end, reference, library name, is it a part with a body, [(model match)]
    for a, b in _footprints(text):
        block = text[a:b]
        lib = re.match(r'\s*\(footprint\s+"([^"]*)"', block)
        ref = re.search(r'\(property "Reference" "([^"]*)"', block)
        lib, ref = lib[1] if lib else "", ref[1] if ref else "?"
        attr = re.search(r"^\s*\(attr ([^)]*)\)", block, re.M)
        body = not (NO_BODY.match(lib) or NO_BODY_REF.match(ref) and re.fullmatch(r"[A-Za-z*]+\d*", ref) and NO_BODY_REF.fullmatch(re.sub(r"\d+$", "", ref))
                    or attr and re.search(r"exclude_from_bom|board_only", attr[1]))
        fps.append((a, b, ref, lib, body, list(MODEL.finditer(text, a, b))))
    named = {}              # path -> original text of the path
    for *_, models in fps:
        for m in models:
            p = (m[1] if m[1] is not None else m[2]).replace("\\\\", "/").replace("\\", "/")
            if not p.startswith(EMBED):
                named[p] = None
    asked, unreached = {}, set()

    def local(p):
        rest = re.sub(r"^\$\{KIPRJMOD\}/?", "", p)
        if rest == p and ("$" in p or p.startswith("/")):
            f = Path(p)
        else:
            f = pcb.parent / rest
        for c in (f.with_suffix(".step"), f.with_suffix(".stp"), f.with_suffix(".STEP")):
            if c.is_file():
                return _step(c.read_bytes())
        return None

    def one(p):
        m = STANDARD.match(p)
        if m:
            return p, *standard(m[1])
        return p, local(p), True
    with ThreadPoolExecutor(8) as ex:
        for p, data, ok in ex.map(one, sorted(named)):
            asked[p] = data
            if not ok:
                unreached.add(p)
    own = [p for p, d in asked.items() if d is None and p not in unreached]      # models of your own, and links that KiCad's library lacks
    if own and pi:
        found, ok = from_pi(own, pi)
        asked.update(found)
        if not ok:
            unreached |= {p for p in own if not STANDARD.match(p)}
    elif own:
        unreached |= {p for p in own if "CLUSTERHUB" in p}                       # nobody to ask here: leave the link alone

    files, names = {}, {}   # name in the board -> bytes; bytes' hash -> name
    have = set(re.findall(r'^\t\t\t\(name "([^"]+)"\)', text, re.M)) if "(embedded_files" in text else set()

    def store(path, data):
        key = hashlib.sha256(data).hexdigest()
        if key not in names:
            stem = re.sub(r"[^A-Za-z0-9._-]", "_", re.sub(r"\.\w+$", "", path.split("/")[-1]))[:120]
            end = ".step" if _step(data) else ".wrl"
            n, name = 1, stem + end
            while name in files or name in have:
                n += 1
                name = f"{stem}_{n}{end}"
            names[key], files[name] = name, data
        return names[key]

    edits, done, blocks, missing, late, parts = [], 0, {}, {}, {}, 0
    for a, b, ref, lib, body, models in fps:
        good = bad = wait = 0
        for m in models:
            p = (m[1] if m[1] is not None else m[2]).replace("\\\\", "/").replace("\\", "/")
            if p.startswith(EMBED):
                good += 1
            elif asked.get(p):
                edits.append((m.start(), m.end(), f'(model "{EMBED}{store(p, asked[p])}"'))
                good += 1
            elif p in unreached:
                wait += 1
            else:
                bad += 1
        if not body and not models:
            continue
        parts += 1
        short = lib.split(":")[-1]
        if good:
            done += 1
        elif wait:
            late.setdefault(short, []).append(ref)
        elif body:
            box = outline(text[a:b])
            if not box:
                missing.setdefault(short, []).append(ref)
                continue
            name = store("block_" + (short or ref), block_step(re.sub(r"[^A-Za-z0-9._-]", "_", short or ref), box, height(lib)))
            node = (f'(model "{EMBED}{name}"\n\t\t\t(offset\n\t\t\t\t(xyz 0 0 0)\n\t\t\t)\n\t\t\t(scale\n\t\t\t\t(xyz 1 1 1)\n\t\t\t)\n\t\t\t(rotate\n\t\t\t\t(xyz 0 0 0)\n\t\t\t)\n\t\t)')
            for m in models:                                     # the dead links go
                e = re.compile(r"\n(?:\t\t|    )\)").search(text, m.end(), b)
                if e:
                    edits.append((m.start(), e.end(), ""))
            edits.append((b, b, "\n\t\t" + node))
            blocks.setdefault(short, []).append(ref)
            done += 1
        else:
            parts -= 1
    if files:
        new = "".join(entry(n, d) for n, d in sorted(files.items()))
        m = re.search(r"^(?:\t|  )\(embedded_files\b", text, re.M)
        if m:
            edits.append((m.end(), m.end(), "\n" + new.rstrip("\n")))
        else:
            end = text.rstrip().rfind(")")
            edits.append((end, end, "\t(embedded_files\n" + new + "\t)\n"))
        for a, b, t in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            text = text[:a] + t + text[b:]
    if files or out:
        to = Path(out or pcb)
        tmp = to.with_name(f".{to.name}.{os.getpid()}")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(to)
    return {"parts": parts, "embedded": done, "blocks": blocks, "missing": missing, "unreached": late, "files": len(files)}


def sentence(r):
    """One line for the report."""
    some = lambda d: ", ".join(f"{'/'.join(sorted(v)[:4])}{' and more' if len(v) > 4 else ''} ({k})" for k, v in sorted(d.items()))
    s = f"3D: {r['embedded']} of {r['parts']} parts have their 3D model inside the board file"
    if r["blocks"]:
        s += f"; plain block, because KiCad's library has no model (size from the outline, height is a guess): {some(r['blocks'])}"
    if r["missing"]:
        s += f"; no model and no outline: {some(r['missing'])}"
    if r["unreached"]:
        s += f"; not fetched, the library did not answer: {some(r['unreached'])}"
    return s


def for_store(name, folder):
    """Called before a design is saved. Never stops the save."""
    board = Path(folder) / f"{name}.kicad_pcb"
    if os.environ.get("KICAD_AGENT_3D", "1") == "0" or not board.is_file():
        return ""
    try:
        from .pcb import PI
        return "\n" + sentence(embed(board, pi=PI))
    except Exception as e:
        return f"\n3D: the models were not added ({type(e).__name__}: {str(e)[:160]})"


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    print(sentence(embed(*sys.argv[1:])))
