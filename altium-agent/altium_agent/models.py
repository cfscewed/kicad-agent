"""3D models for the Altium board: the STEP files that KiCad's footprints name.

Looked for in KiCad's own folders on this machine, in the cache, then at KiCad's public library (each file is fetched once)."""
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CACHE = Path(os.environ.get("ALTIUM_AGENT_HOME", Path.home() / "altium-agent")) / "cache" / "3dmodels"
WEB = os.environ.get("ALTIUM_3D_URL", "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/9.0.6")
PLACES = [p for p in (os.environ.get("KICAD_3DMODELS"), "/usr/share/kicad/3dmodels") if p]
POINT = re.compile(rb"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*\)")


def fetch(path, folder):
    """The bytes of one model, or None."""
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


def get(paths, folder):
    with ThreadPoolExecutor(8) as ex:
        found = dict(zip(paths, ex.map(lambda p: fetch(p, Path(folder)), paths)))
    out = {}
    for p, data in found.items():
        if data:
            z = [float(m[3]) for m in POINT.finditer(data)]
            out[p] = {"name": re.sub(r"\.\w+$", ".step", p.split("/")[-1]), "data": data, "top": max(z) if z else 1.0}
    return out
