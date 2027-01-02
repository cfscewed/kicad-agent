"""3D models for the Altium board: the STEP files that KiCad's footprints name.

Files stored inside the board (KiCad 9's embedded files, kicad-embed://) come first. The others are looked for in KiCad's own folders on this machine, in the cache, then at KiCad's public library (each file is fetched once)."""
import base64
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import zstandard

from .sexpr import all_, one

CACHE = Path(os.environ.get("ALTIUM_AGENT_HOME", Path.home() / "altium-agent")) / "cache" / "3dmodels"
WEB = os.environ.get("ALTIUM_3D_URL", "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/9.0.6")
PLACES = [p for p in (os.environ.get("KICAD_3DMODELS"), "/usr/share/kicad/3dmodels") if p]
POINT = re.compile(rb"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*\)")


def embedded(board):
    """{name: bytes} of the files stored in a board and in its footprints. One that can't be read is left out, and then counts as not found."""
    out = {}
    for holder in [board, *all_(board, "footprint")]:
        for f in all_(one(holder, "embedded_files") or [], "file"):
            name, data = one(f, "name"), one(f, "data")
            if not name or not data:
                continue
            try:
                raw = base64.b64decode("".join(str(x) for x in data[1:]).replace("|", ""))
                out.setdefault(str(name[1]), zstandard.ZstdDecompressor().decompressobj().decompress(raw))
            except (ValueError, zstandard.ZstdError):
                pass
    return out


def fetch(path, folder, stored=None):
    """The bytes of one model, or None."""
    if path.startswith("kicad-embed://"):
        data = (stored or {}).get(path[len("kicad-embed://"):])
        return data if data and data.lstrip().startswith(b"ISO-10303") else None          # Altium takes STEP, not VRML
    rel = re.sub(r"\.(wrl|stp|STEP|STP)$", ".step", re.sub(r"^\$\{[^}]*\}/", "", path))
    tries = []
    if "$" not in path:
        tries += [Path(path).with_suffix(".step"), Path(path)] if path.startswith("/") else [folder / rel]
    elif "KIPRJMOD" in path:
        tries.append(folder / rel)
    standard = re.fullmatch(r"[\w.-]+\.3dshapes/[\w.,+()-]+\.step", rel) and re.match(r"\$\{(KICAD\d*_3DMODEL_DIR|KISYS3DMOD)\}", path)
    if standard:
        tries += [Path(p) / rel for p in PLACES] + [CACHE / rel]
    for f in tries:
        if f.suffix.lower() in (".step", ".stp") and f.is_file():
            return f.read_bytes()
    if not standard or os.environ.get("ALTIUM_3D", "1") == "0":
        return None
    try:
        with urllib.request.urlopen(f"{WEB}/{rel}", timeout=30) as r:
            data = r.read(60_000_000)
    except OSError:
        return None
    if not data.startswith(b"ISO-10303"):
        return None
    f = CACHE / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}")
    tmp.write_bytes(data)
    tmp.replace(f)
    return data


def get(paths, folder, board=None):
    stored = embedded(board) if board and any(p.startswith("kicad-embed://") for p in paths) else {}
    with ThreadPoolExecutor(8) as ex:
        found = dict(zip(paths, ex.map(lambda p: fetch(p, Path(folder), stored), paths)))
    out = {}
    for p, data in found.items():
        if data:
            z = [float(m[3]) for m in POINT.finditer(data)]
            out[p] = {"name": re.sub(r"\.\w+$", ".step", p.split("/")[-1]), "data": data, "top": max(z) if z else 1.0}
    return out
