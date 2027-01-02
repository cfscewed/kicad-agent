"""Spec validation, net-style rules, NAS storage through smbclient, and Forgejo push.

Spec format (JSON):
{
  "name": "sensor-board",
  "description": "optional text",
  "parts": [
    {"ref": "U1", "value": "STM32H563", "symbol": "MCU_ST_STM32H5:STM32H563VIT",
     "footprint": "Package_QFP:LQFP-100_14x14mm_P0.5mm",
     "module": "mcu",
     "pins": {"1": "VDD", "2": "PA0", ...}}
  ]
}

The NAS is reached with smbclient, not a mount. Credentials live in a
user-owned file (chmod 600) at NAS_AUTH. Forgejo settings live in a
user-owned copy of /etc/forgejo.env at FORGEJO_ENV.
"""
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

import httpx

NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
LIB_ID_RE = re.compile(r"[A-Za-z0-9_.+-]+:[A-Za-z0-9_.+ (),-]+")   # agent-rules v4: names like MC_1,5 have commas
# Nets that always get labels: ground, supply rails, and similar.
POWER_RE = re.compile(r"^(GND|AGND|DGND|PGND|VSS|VDD|VCC|VBAT|VBUS|V\d|\+|-)", re.IGNORECASE)
# A net with more pins than this gets labels instead of wires.
MAX_WIRED_PINS = 3

# NAS locations (paths inside the share)
NAS_SHARE = os.environ.get("NAS_SHARE", "//nas.local/share")   # set in machines.env
NAS_AUTH = Path.home() / ".config/kicad-agent/nas.cred"
NAS_OUTPUTS = "clusterhub/kicad-outputs"    # finished project folders
NAS_LIBS = "clusterhub/kicad-libs"          # existing symbol/footprint libraries
NAS_DATASHEETS = "clusterhub/datasheets"

# Forgejo settings (copy of /etc/forgejo.env, readable by this user)
FORGEJO_ENV = Path.home() / ".config/kicad-agent/forgejo.env"

# Local staging folder; each project is a git repo here.
LOCAL_STAGE = Path.home() / "kicad-work"

LS_LINE_RE = re.compile(r"^\s{2}(?P<name>.+?)\s{2,}(?P<attr>[A-Za-z]*)\s+(?P<size>\d+)\s+\w{3}\s")


def validate_spec(spec: dict) -> list[str]:
    """Return a list of problems. An empty list means the spec is usable."""
    errors = []
    name = spec.get("name", "")
    if not NAME_RE.fullmatch(name):
        errors.append("name must be 1-64 characters: letters, digits, _ or -")
    parts = spec.get("parts") or []
    if not parts:
        errors.append("spec has no parts")
    seen = set()
    for p in parts:
        ref = p.get("ref", "")
        if not ref:
            errors.append("a part has no ref")
            continue
        if ref in seen:
            errors.append(f"duplicate ref {ref}")
        seen.add(ref)
        if not LIB_ID_RE.fullmatch(p.get("symbol", "")):
            errors.append(f"{ref}: symbol must look like Library:Name")
        if not LIB_ID_RE.fullmatch(p.get("footprint", "")):
            errors.append(f"{ref}: footprint must look like Library:Name")
        if not p.get("pins") and not str(p.get("symbol", "")).startswith("Mechanical:"):   # agent-rules v1: holes have no pins
            errors.append(f"{ref}: no pins mapped to nets")
    return errors


def classify_nets(spec: dict) -> dict:
    """Decide how each net is drawn: 'power', 'label', or 'wire'."""
    nets = defaultdict(list)
    for part in spec.get("parts", []):
        for pin, net in (part.get("pins") or {}).items():
            nets[net].append({"ref": part["ref"], "pin": pin})
    result = {}
    for net, pins in sorted(nets.items()):
        entry = {"pins": pins, "count": len(pins)}
        if POWER_RE.match(net):
            entry["style"] = "power"
        elif len(pins) > MAX_WIRED_PINS:
            entry["style"] = "label"
        else:
            entry["style"] = "wire"
        if len(pins) < 2:
            entry["warning"] = "only one pin on this net; check for a missing connection"
        result[net] = entry
    return result


def smb(commands: str, timeout: int = 120) -> str:
    """Run smbclient commands on the NAS share. Raises on any NAS error."""
    proc = subprocess.run(
        ["smbclient", NAS_SHARE, "-A", str(NAS_AUTH), "-c", commands],
        capture_output=True, text=True, timeout=timeout,
    )
    out = proc.stdout + proc.stderr
    if proc.returncode != 0 or "NT_STATUS_" in out:
        bad = next((l for l in out.splitlines() if "NT_STATUS_" in l), out.strip())
        raise RuntimeError(f"NAS command failed: {bad}")
    return proc.stdout


def list_remote(path: str) -> list[str]:
    """Names of files and folders directly inside a NAS folder."""
    names = []
    for line in smb(f'cd "{path}"; ls').splitlines():
        m = LS_LINE_RE.match(line)
        if m and m.group("name") not in (".", ".."):
            names.append(m.group("name"))
    return names


def load_forgejo() -> dict:
    """Read the Forgejo settings file. Raises if a value is missing."""
    cfg = {}
    for line in FORGEJO_ENV.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip().strip('"').strip("'")
    missing = [k for k in ("FORGEJO_URL", "FORGEJO_USER", "FORGEJO_TOKEN") if not cfg.get(k)]
    if missing:
        raise RuntimeError(f"missing in forgejo.env: {', '.join(missing)}")
    return cfg


# Forgejo Actions workflow added to every project. It runs on the pi5-kicad
# runner (label "kicad") inside a KiCad 9 container. First version only prints
# the KiCad version; ERC/DRC steps are added once a schematic is generated.
CI_WORKFLOW = '# KiCad build for the ClusterHub Builds page (from picluster stacks/kicad-ci/kicad.yml).\n# Every push builds all *.kicad_pro in the repo on the Pi 5, copies the outputs and SUMMARY.md to\n# /mnt/nas/clusterhub/kicad-outputs/<owner>/<repo>/<date>_<sha>/, and commits renders + BOM to docs/.\n# FAIL_ON is "": ERC and DRC results are listed in SUMMARY.md as warnings and never fail the job.\nname: KiCad build\non:\n  push:\n  workflow_dispatch:\n\npermissions:\n  contents: write\n\njobs:\n  kicad:\n    runs-on: kicad            # label served by the Pi 5 runner -> kicad-ci:latest image\n    if: "!contains(github.event.head_commit.message, \'[skip ci]\')"\n    steps:\n      - uses: https://code.forgejo.org/actions/checkout@v4\n      - name: ERC / DRC / fab outputs\n        run: kicad-build\n        env:\n          FAIL_ON: ""            # ERC/DRC are warnings only; they never fail the job\n      - name: Publish renders + Excel BOM to README and docs/\n        if: success() || failure()\n        run: kicad-publish\n'

# The check script lives in check_libs.py and is copied into each repo.
CI_CHECK_SCRIPT = (Path(__file__).with_name("check_libs.py")).read_text(encoding="utf-8")


def forgejo_publish(name: str, folder: Path) -> str:
    """Create a private Forgejo repo if needed, commit the project files, and push.

    The token is supplied through a git credential helper, so it is not
    written into the repo's .git/config. Returns the repo URL.
    """
    cfg = load_forgejo()
    base = cfg["FORGEJO_URL"].rstrip("/")
    user, token = cfg["FORGEJO_USER"], cfg["FORGEJO_TOKEN"]
    headers = {"Authorization": f"token {token}"}

    with httpx.Client(timeout=30) as client:
        r = client.get(f"{base}/api/v1/repos/{user}/{name}", headers=headers)
        if r.status_code == 404:
            r = client.post(
                f"{base}/api/v1/user/repos",
                headers=headers,
                json={"name": name, "private": True, "auto_init": False},
            )
        r.raise_for_status()

    helper = f"!f() {{ echo username={user}; echo password={token}; }}; f"
    git = [
        "git",
        "-c", f"credential.helper={helper}",
        "-c", "user.name=kicad-agent",
        "-c", "user.email=kicad-agent@localhost",
    ]

    def run(*args: str) -> str:
        proc = subprocess.run([*git, *args], cwd=folder, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {proc.stderr.strip()}")
        return proc.stdout

    if not (folder / ".git").exists():
        run("init", "-b", "main")
        run("remote", "add", "origin", f"{base}/{user}/{name}.git")
    wf = folder / ".forgejo" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "kicad.yml").write_text(CI_WORKFLOW, encoding="utf-8")
    (wf / "kicad-check.yml").unlink(missing_ok=True)       # old workflow, replaced by kicad.yml
    if not any(folder.glob("*.kicad_pro")):                 # kicad-build only builds folders with a project file
        (folder / f"{name}.kicad_pro").write_text(
            json.dumps({"meta": {"filename": f"{name}.kicad_pro", "version": 1}}, indent=2) + "\n",
            encoding="utf-8")
    run("add", "-A")
    if run("status", "--porcelain").strip():
        run("commit", "-m", f"Update {name}")
    # kicad-publish commits docs/ and README.md back after each build; take those first.
    if run("ls-remote", "--heads", "origin", "main").strip():
        run("pull", "--rebase", "origin", "main")
    run("push", "-u", "origin", "main")
    return f"{base}/{user}/{name}"


def name_taken(name: str) -> bool:   # plan-fix v1.6.6
    """True when the NAS or this machine already has a project with this name. An unreachable NAS counts as free: the save tries again."""
    if any((LOCAL_STAGE / name).glob("*.kicad_pcb")):
        return True
    try:
        return name.lower() in {n.lower() for n in list_remote(NAS_OUTPUTS)}
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False


def _tries(step, what: str, waits=(20, 40, 60)):
    """Runs step() until it works, at most four times. The last error is raised without the Forgejo token in it."""
    for wait in (*waits, None):
        try:
            return step()
        except FileExistsError:
            raise
        except Exception as e:
            text = re.sub(r"password=[^;}]*", "password=***", f"{type(e).__name__}: {e}")[:400]
        if wait is None:
            raise RuntimeError(f"{what} failed four times. Last error: {text}")
        print(f"[save] {what} failed, trying again in {wait} s: {text}", file=sys.stderr, flush=True)
        time.sleep(wait)


def store(name: str, folder: Path, new: bool = False) -> str:
    """Copies the finished files of a project to its NAS folder and pushes them to Forgejo. new: the NAS folder must not exist yet."""
    from . import models3d   # plan-fix v1.19: the 3D models go into the board file before it is copied
    models = models3d.for_store(name, folder)
    files = [folder / "spec.json", folder / "nets.json"] + sorted(folder.glob("*.kicad_*")) + sorted(folder.glob("*.csv"))
    old = sorted({f"{name}-pos.csv", *(f.name for k in ("BOM", "CPL") for x in ("xlsx", "csv") for f in folder.glob(f"{name}-{k}-*.{x}"))})   # names from before v1.9
    renamed = (folder / f"{name}-PNP.xlsx").exists()
    if renamed and not (folder / f"{name}-BOM.xlsx").exists():   # plan-fix v1.12: an incomplete BOM is not released, and no older one stays
        old += [f"{name}-BOM.xlsx", f"{name}-BOM.csv"]
    if renamed:   # plan-fix v1.9: the files are called BOM and PNP; the ones of an earlier build under the old names are out of date
        for f in old:
            (folder / f).unlink(missing_ok=True)
        files = [f for f in files if f.name not in old]
    files += [folder / "review.md", folder / "simulation.md"]   # plan-fix v1.11
    files += sorted({*folder.glob("*-BOM.xlsx"), *folder.glob("*-PNP.xlsx"), *folder.glob("*-BOM-*.xlsx"), *folder.glob("*-CPL-*.xlsx")})
    state = {"new": new}

    def make():
        try:
            smb(f'cd "{NAS_OUTPUTS}"; mkdir "{name}"')
        except RuntimeError as e:
            if "COLLISION" not in str(e):
                state["new"] = False                     # the folder may have been made before the error: it is ours
                raise
            if state["new"]:
                raise FileExistsError(f"a project named {name} already exists on the NAS") from None
        except subprocess.TimeoutExpired:
            state["new"] = False
            raise

    lost = []
    puts = "; ".join(f'put "{f}" "{f.name}"' for f in files if f.exists())
    try:
        _tries(make, "making the NAS folder")
        _tries(lambda: smb(f'cd "{NAS_OUTPUTS}/{name}"; {puts}', timeout=600), "copying to the NAS")
        report = f"NAS: {NAS_SHARE}/{NAS_OUTPUTS}/{name}"
        if renamed and not new:
            try:
                smb(f'cd "{NAS_OUTPUTS}/{name}"; ' + "; ".join(f'del "{f}"' for f in old))
            except (RuntimeError, OSError, subprocess.SubprocessError):
                pass                                     # they were not there
    except RuntimeError as e:
        lost.append(str(e))
        report = "NAS: NOT complete"
    try:
        report += f"\nForgejo: {_tries(lambda: forgejo_publish(name, folder), 'the push to Forgejo')}"
    except RuntimeError as e:
        lost.append(str(e))
        report += "\nForgejo: NOT pushed"
    report += models   # plan-fix v1.19
    if lost:
        report += (f"\nThe finished design is in {folder}. To copy it again without building it: "
                   f"python3 rebuild_pcb.py {name} --save-only\n" + "\n".join(lost))
    return report


def save_project(spec: dict, stage: Path = LOCAL_STAGE) -> str:
    """Write spec.json and nets.json locally, push them to the NAS, then to Forgejo.

    Fails if a project folder with the same name already exists on the NAS.
    Returns a short report with the NAS path and the Forgejo repo URL.
    """
    errors = validate_spec(spec)
    if errors:
        raise ValueError("; ".join(errors))
    name = spec["name"]
    folder = stage / name
    folder.mkdir(parents=True, exist_ok=True)
    spec_file = folder / "spec.json"
    nets_file = folder / "nets.json"
    spec_file.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    nets_file.write_text(json.dumps(classify_nets(spec), indent=2), encoding="utf-8")

    return store(name, folder, new=True)   # plan-fix v1.6.6
