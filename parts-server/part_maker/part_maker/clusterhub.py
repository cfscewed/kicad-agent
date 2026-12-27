"""ClusterHub adapter (cnat only): datasheet/footprint lookup, KiCad validation and save through partlib.

Import after /etc/clusterhub.env is loaded into os.environ (see load_env), from /opt/clusterhub/app.
"""
import os
import re

ENV_FILE = os.environ.get("PM_ENV_FILE", "/etc/clusterhub.env")
APP_DIR = os.environ.get("PM_APP_DIR", "/opt/clusterhub/app")


def load_env(path=ENV_FILE):
    """Same parsing as the reindex one-liner (values may contain spaces; quotes stripped)."""
    for line in open(path):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def _partlib():
    import sys
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)
    import partlib
    return partlib


def find_datasheet(mpn):
    """Full path of the indexed datasheet for an MPN (partlib picks the shortest matching file name)."""
    return _partlib().datasheet_resolve(mpn)


def find_footprint(ref):
    """'Lib:Name' -> path of the .kicad_mod in the ClusterHub libraries or the standard KiCad folders."""
    lib, name = ref.split(":", 1)
    pl = _partlib()
    for d in pl._find_libs(lib, ".pretty"):
        p = os.path.join(d, name + ".kicad_mod")
        if os.path.isfile(p):
            return p
    extra = [p for p in os.environ.get("STD_FP_DIRS", "").split(":") if p] + ["/usr/share/kicad/footprints"]
    for root in extra:
        p = os.path.join(root, lib + ".pretty", name + ".kicad_mod")
        if os.path.isfile(p):
            return p
    return None


def kicad_check(content, kind="symbol"):
    """Real KiCad load/save/plot (kicad-cli in the kicad-ci container). Returns partlib.check() result."""
    return _partlib().check(kind, content, preview=True)


def save_footprint(text, lib="Powell_Auto", overwrite=False):
    """Save a generated footprint to <lib>.pretty (partlib.save: KiCad check, backup, git, reindex)."""
    if not re.match(r"^Powell_[A-Za-z0-9_.+\-]+$", lib):
        raise ValueError("auto-generated footprints go to a Powell_* library")
    import core
    return _partlib().save("footprint", lib, text, overwrite, core.db, core.now)


def preview_path(preview_id):
    pl = _partlib()
    return os.path.join(pl.PREVIEW_DIR, preview_id + ".png") if preview_id else None


def save(res, lib="Powell_Auto", overwrite=False):
    """Save a PASSED part to a Powell_* library (partlib re-validates, backs up, commits, reindexes)."""
    if not res["summary"]["passed"]:
        raise ValueError(f"{res['name']}: checks failed, not saving: {res['summary']['errors'][:3]}")
    if not re.match(r"^Powell_[A-Za-z0-9_.+\-]+$", lib):
        raise ValueError("auto-generated parts go to a Powell_* library")
    import core
    return _partlib().save("symbol", lib, res["symbol"], overwrite, core.db, core.now)
