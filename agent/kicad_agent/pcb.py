"""Builds a project's .kicad_pcb on the Pi (KiCad 9 container) over SSH, from LLM-Machine.

The spec needs "board": {"width_mm": W, "height_mm": H, "layers": N}.
Needs a passwordless SSH key from LLM-Machine to the Pi, for a user in the Pi's docker group.
"""
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

from .progress import PiLog, say

PI = os.environ.get("KICAD_PI", "user@cnat.local")   # set in machines.env
IMAGE = os.environ.get("KICAD_IMAGE", "linuxserver/kicad:arm64v8-9.0.6")
BUILDER = Path(__file__).with_name("pcb_build.py")
KEEP = (".kicad_pcb", ".kicad_pro", ".json", ".log")     # files taken back from the Pi
# agent-rules v1: routing with Freerouting in its own Java container on the Pi
FREEROUTING_JAR = os.environ.get("FREEROUTING_JAR", "$HOME/freerouting/freerouting.jar")
JAVA_IMAGE = os.environ.get("FREEROUTING_IMAGE", "eclipse-temurin:25-jre")
ROUTE_PASSES = int(os.environ.get("FREEROUTING_PASSES", "60"))
ROUTE_SECONDS = int(os.environ.get("FREEROUTING_SECONDS", "900"))
KEEP = KEEP + (".csv",)   # agent-rules v4.7: + PnP .csv
KEEP = KEEP + (".xlsx",)   # agent-rules v4.8: + JLCPCB .xlsx
# plan-fix v1.11: connections still open: small parts make room, and when that is not enough the board is placed and routed again
FIX_SECONDS = int(os.environ.get("KICAD_AGENT_FIX_SECONDS", "900"))      # per round, for moving small parts; 0 = off
ROUNDS = max(1, int(os.environ.get("KICAD_AGENT_ROUTE_ROUNDS", "3")))     # at most this many rounds of placing and routing; the best board is kept
LOOP_MINUTES = int(os.environ.get("KICAD_AGENT_LOOP_MINUTES", "240"))    # no new round starts when it would end later than this
LAYER_COUNTS = (1, 2, 4, 6, 8, 10, 12)


def board_errors(board) -> list[str]:
    errors = []
    if not isinstance(board, dict):
        return ['board must look like {"width_mm": 50, "height_mm": 30, "layers": 2}']
    for key in ("width_mm", "height_mm"):
        v = board.get(key)
        if not isinstance(v, (int, float)) or not 5 <= v <= 500:
            errors.append(f"board {key} must be a number from 5 to 500")
    if board.get("layers") not in LAYER_COUNTS:
        errors.append(f"board layers must be one of {', '.join(map(str, LAYER_COUNTS))}")
    return errors


REMOTE = """set -e
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
tar x -C "$d"
mkdir -p "$d/out"
free=$(awk '/MemAvailable/ {{print int($2/1024)}}' /proc/meminfo)
if [ "$free" -lt 1200 ]; then echo "the Pi has only $free MB of free memory, 1200 MB are needed" >&2; exit 1; fi
heap=$((free - 700)); [ $heap -lt 1400 ] || heap=1400
NAS=""; [ -d /mnt/nas/clusterhub/kicad-libs ] && NAS="-v /mnt/nas/clusterhub/kicad-libs:/nas-libs:ro"
KI() {{ docker run --rm --cpu-shares 256 --oom-score-adj 800 --user "$(id -u):$(id -g)" -e HOME=/tmp -e KICAD_FIX_SECONDS={fix} -v "$d:/work" \\
  -v /opt/kicad-libs:/opt/kicad-libs:ro $NAS --entrypoint python3 {image} \\
  /work/pcb_build.py /work/spec.json {w} {h} {layers} /work/out "$@" >&2; }}
KX() {{ docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$d:/work" --entrypoint python3 {image} /work/pcb_build.py "$@" >&2; }}
JAR="{jar}"
if [ "{route}" = check ]; then KI check   # plan-fix v1.6: place and measure only
elif [ "{route}" = 1 ] && [ -f "$JAR" ]; then
 round=1; began=$(date +%s)
 while :; do   # plan-fix v1.11: rounds of placing, routing and making room, until nothing is open
  t0=$(date +%s)
  if ! KI place; then [ $round -gt 1 ] || exit 1; fi
  lim={rsec}; if [ $round -gt 1 ] && [ $lim -gt 2700 ]; then lim=2700; fi   # plan-fix v1.11: later rounds route for at most 45 minutes
  if [ -f "$d/out/route.dsn" ]; then
    echo "step: routing with Freerouting, at most $((lim / 60)) minutes" >&2
    # plan-fix v1.9: the new results in the router's log, every 5 s, and a sign of life every 3 minutes
    ( seen=0; n=0; while sleep 5 2>/dev/null && [ -d "$d/out" ]; do
        n=$((n + 1)); if [ $((n % 36)) = 0 ]; then echo "router: $((n / 12)) minutes" >&2 || exit 0; fi
        grep -aE "Auto-routing pass #.*completed|Optimization stage started|Optimizer pass #[0-9]+:" "$d/out/freerouting.log" >"$d/news" 2>/dev/null || true
        tail -n +$((seen + 1)) "$d/news" >&2 || exit 0
        seen=$(wc -l <"$d/news")
      done ) </dev/null >/dev/null & watch=$!
    timeout $((lim + 90)) docker run --rm --cpu-shares 256 --oom-score-adj 800 --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$d/out:/out" -v "$JAR:/fr.jar:ro" \\
      {java} java -Xmx${{heap}}m -jar /fr.jar -de /out/route.dsn -do /out/route.ses --gui.enabled=false \\
      --usage_and_diagnostic_data.disable_analytics=true --router.autorouter.max_passes={passes} {rflags} \\
      --router.job_timeout=$(printf '%02d:%02d:%02d' $((lim / 3600)) $((lim / 60 % 60)) $((lim % 60))) \\
      >"$d/out/freerouting.log" 2>&1 || echo "freerouting stopped (exit $?)" >>"$d/out/freerouting.log"
    kill $watch 2>/dev/null || true
    grep -a "Auto-routing pass #.*completed" "$d/out/freerouting.log" | tail -n 1 >&2 || true
    tail -n 1 "$d/out/freerouting.log" | grep -a "^freerouting stopped" >&2 || true
  fi
  if ! KI finish; then [ $round -gt 1 ] || exit 1; fi
  if [ $round -gt 1 ]; then
    if KX better /work/best /work/out; then rm -rf "$d/best"; else rm -rf "$d/out"; mv "$d/best" "$d/out"; break; fi
  fi
  now=$(date +%s)
  if [ $round -ge {rounds} ] || [ $((now - began + now - t0)) -gt $(({loop} * 60)) ] || ! KX another /work/spec.json /work/out; then break; fi
  round=$((round + 1)); mv "$d/out" "$d/best"; mkdir -p "$d/out"
  echo "step: round $round of at most {rounds}" >&2
 done
 rm -f "$d/out/next.json"
else
  if [ "{route}" = 1 ]; then echo "routing skipped: $JAR not found" > "$d/out/freerouting.log"; fi
  KI all
fi
tar c -C "$d/out" .
"""


def pack(spec: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        _jlc = BUILDER.with_name("jlcfab.py")   # agent-rules v4.8: JLCPCB BOM/CPL writer, imported by pcb_build.py
        _more = tuple((f, BUILDER.with_name(f).read_bytes()) for f in ("pcb_placer.py", "pcb_check.py", "teardrops.py", "pcb_fix.py", "copper.py", "power_tree.py")   # plan-fix v1.6, v1.10
                      if BUILDER.with_name(f).exists())
        for name, data in ((("spec.json", json.dumps(spec).encode()), ("pcb_build.py", BUILDER.read_bytes())) + _more
                           + ((("jlcfab.py", _jlc.read_bytes()),) if _jlc.exists() else ())):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def unpack(data: bytes, folder: Path) -> list[str]:
    """Takes back only plain files with expected endings, never paths outside the folder."""
    got = []
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            name = os.path.basename(m.name)
            if not m.isfile() or not name.endswith(KEEP) or name != m.name.lstrip("./"):
                continue
            (folder / name).write_bytes(tar.extractfile(m).read())
            got.append(name)
    return got


def on_pi(remote: str, data: bytes, timeout: float, quiet: bool = False):   # plan-fix v1.9
    """Runs the script on the Pi like subprocess.run(capture_output=True), but says what it is doing while it runs."""
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", PI, remote]
    log, err = PiLog(quiet), []
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out:
        given.write(data)
        given.seek(0)
        proc = subprocess.Popen(cmd, stdin=given, stdout=out, stderr=subprocess.PIPE)

        def read():
            for raw in proc.stderr:
                err.append(raw)
                try:
                    log.line(raw.decode("utf-8", "replace").rstrip())
                except Exception:   # a line that can't be shown never stops the build
                    pass
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            proc.wait(timeout)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        reader.join(15)
        out.seek(0)
        return subprocess.CompletedProcess(cmd, proc.returncode, out.read(), b"".join(err))


def _router_flags(spec: dict) -> str:   # plan-fix v1.6
    """Boards placed by module: the chips' pins already have their tracks and vias, so no fanout round, and no via in a pad."""
    lay = (spec.get("board") or {}).get("layout") or {}
    if lay.get("pico") or len(spec.get("parts") or []) < 80 and not (lay.get("hints") or {}).get("place") or os.environ.get("KICAD_AGENT_PLACER", "1") == "0":
        return ""
    return ("--router.fanout.enabled=false --router.autorouter.exit_stubs=true --router.autorouter.via_in_pad="
            + ("true" if int((spec.get("board") or {}).get("layers") or 2) >= 6 else "false"))


def measure_layout(spec: dict, hints) -> dict:   # plan-fix v1.6
    """Places the board on the Pi with this layout plan and returns the measurements (nothing is routed or saved)."""
    board = spec["board"]
    trial = {**spec, "board": {**board, "layout": {**(board.get("layout") or {}), "hints": hints or {}}}}
    remote = REMOTE.format(rflags="", rtime="00:01:00", image=IMAGE, w=float(board["width_mm"]), h=float(board["height_mm"]),
                           layers=int(board["layers"]), jar=FREEROUTING_JAR, java=JAVA_IMAGE, route="check", passes=1, rsec=60, fix=0, rounds=1, loop=0)
    say("place", f"trying a placement of {len(spec.get('parts') or [])} parts on the Pi")
    proc = on_pi(remote, pack(trial), 3600, quiet=True)
    if proc.returncode != 0:
        raise RuntimeError("placing on the Pi failed: " + " | ".join(
            [l for l in proc.stderr.decode("utf-8", "replace").strip().splitlines() if "memory leak" not in l][-4:]))
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        for m in tar.getmembers():
            if m.isfile() and os.path.basename(m.name) == "layout_check.json":
                return json.loads(tar.extractfile(m).read())
    raise RuntimeError("the Pi returned no measurements")


def plan_layout(spec: dict) -> str:   # plan-fix v1.6
    """The language model plans the layout and corrects it from the measurements. Never stops the board from being built."""
    try:
        from . import layout_step as LS
        if not LS.enabled(spec):
            return ""
        hints, best, report = LS.improve(spec, lambda h: measure_layout(spec, h))
        spec["board"].setdefault("layout", {})["hints"] = hints or {}
        return f"layout planned by the model, score per round (0 is best): {', '.join(report)}"
    except Exception as e:
        print(f"[layout] skipped: {str(e)[:300]}", file=sys.stderr, flush=True)
        return f"layout plan skipped ({str(e)[:120]}), built-in rules used"


def teardrops_on_pi(board: Path) -> tuple[bytes, dict]:   # plan-fix v1.10
    """Draws teardrops on a finished board file. Returns the new file and the counts; the file on this machine is not touched."""
    remote = f"""set -e
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
tar x -C "$d"
docker run --rm --cpu-shares 256 --oom-score-adj 800 --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$d:/work" \\
  --entrypoint python3 {IMAGE} /work/teardrops.py /work/board.kicad_pcb >"$d/log"
tail -n 1 "$d/log" >"$d/count.json"
tar c -C "$d" board.kicad_pcb count.json
"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, src in (("teardrops.py", BUILDER.with_name("teardrops.py")), ("board.kicad_pcb", board),
                          ("board.kicad_pro", board.with_suffix(".kicad_pro"))):
            if name != "board.kicad_pro" or src.exists():
                info = tarfile.TarInfo(name)
                info.size = src.stat().st_size
                tar.addfile(info, io.BytesIO(src.read_bytes()))
    proc = on_pi(remote, buf.getvalue(), 3600)
    if proc.returncode != 0:
        raise RuntimeError("teardrops on the Pi failed: " + " | ".join(
            [l for l in proc.stderr.decode("utf-8", "replace").strip().splitlines() if "memory leak" not in l][-4:]))
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        return tar.extractfile("board.kicad_pcb").read(), json.loads(tar.extractfile("count.json").read())


def plan_copper(spec: dict) -> dict:   # plan-fix v1.11
    """Currents, track widths and the 50 ohm width go into the layout. An estimate never stops the board; a wrong table in the brief does."""
    from . import board_rules, brief_plan, power_tree
    board = spec["board"]
    old = (board.get("layout") or {}).get("copper") or {}
    if os.environ.get("KICAD_AGENT_COPPER", "1") == "0":
        board.setdefault("layout", {}).pop("copper", None)
        return {}
    brief = board_rules.IDEA or ""
    power_tree.currents_given(brief), power_tree.stack_given(brief, int(board["layers"]))      # rows that can't be read stop the run
    try:
        c = power_tree.plan(spec, brief, brief_plan.rail_volts(brief), old)
    except Exception as e:
        if "of the brief" in str(e):
            raise
        say("copper", f"currents not worked out, standard widths used: {str(e)[:160]}")
        board.setdefault("layout", {}).pop("copper", None)
        return {}
    board.setdefault("layout", {})["copper"] = c
    top = sorted(c["amps"].items(), key=lambda q: -q[1])[:4]
    say("copper", "currents: " + (", ".join(f"{n} {a:.2g} A" for n, a in top) or "no supply path found") + (f"; 50 ohm = {c['rf']:g} mm on this layer stack" if c.get("rf") else ""))
    return c


def make_pcb(spec: dict, folder: Path) -> str:
    """Builds the board into folder. Returns a short summary for the model and the user."""
    board = spec.get("board")
    errors = board_errors(board)
    if errors:
        raise ValueError("; ".join(errors))
    folder.mkdir(parents=True, exist_ok=True)
    if os.environ.get("KICAD_AGENT_TEARDROPS", "1") == "0":   # plan-fix v1.10: on for every board, unless switched off
        board.setdefault("layout", {})["teardrops"] = False
    copper = plan_copper(spec)   # plan-fix v1.11
    _layout_note = plan_layout(spec)   # plan-fix v1.6
    # plan-fix v1: big boards get longer, and at the limit the router saves what it has routed so far
    rsec = ROUTE_SECONDS if len(spec.get("parts") or []) < 150 else max(ROUTE_SECONDS, 5400 if int(board['layers']) >= 6 else 2700)
    rsec = min(rsec, int(os.environ.get("KICAD_AGENT_ROUTE_LIMIT") or rsec))   # plan-fix v1.11: a hard limit per round, in seconds
    remote = REMOTE.format(rflags=_router_flags(spec), rtime=f"{rsec // 3600:02d}:{rsec // 60 % 60:02d}:{rsec % 60:02d}", image=IMAGE, w=float(board["width_mm"]), h=float(board["height_mm"]),
                           layers=int(board["layers"]), jar=FREEROUTING_JAR, java=JAVA_IMAGE,
                           route=1 if board.get("route") else 0, passes=ROUTE_PASSES, rsec=rsec, fix=FIX_SECONDS, rounds=ROUNDS, loop=LOOP_MINUTES)
    say("pcb", f"building the board on the Pi: {board['width_mm']:g} x {board['height_mm']:g} mm, {board['layers']} layers")
    proc = on_pi(remote, pack(spec), 9000 + rsec + FIX_SECONDS + (LOOP_MINUTES * 60 if ROUNDS > 1 else 0))
    if proc.returncode != 0:
        tail = [l for l in proc.stderr.decode("utf-8", "replace").strip().splitlines()
                if "detected a memory leak" not in l][-8:]   # agent-rules v4.2
        raise RuntimeError("PCB build on the Pi failed: " + " | ".join(tail))
    files = unpack(proc.stdout, folder)
    if f"{spec['name']}.kicad_pcb" not in files:
        raise RuntimeError(f"the Pi returned no board file (got: {', '.join(files) or 'nothing'})")
    if f"{spec['name']}-BOM.xlsx" not in files:   # plan-fix v1.12: never leave the BOM of an earlier build beside this board
        for x in ("xlsx", "csv"):
            (folder / f"{spec['name']}-BOM.{x}").unlink(missing_ok=True)
    rep = json.loads((folder / "pcb_report.json").read_text(encoding="utf-8"))
    parts = [f"{rep['board']}, {rep['footprints']} footprints placed, {rep['nets']} nets"]
    if rep.get("ready") is False:   # plan-fix v1.7: the verdict comes first
        parts.insert(0, "NOT READY TO ORDER: " + "; ".join(rep.get("not_ready") or []))
    elif rep.get("ready"):
        parts.insert(0, "All connections are routed and no blocking fault was found. Review the board before ordering")
    if rep.get("outside_board"):
        parts.append("did not fit, parked right of the board: " + ", ".join(rep["outside_board"]))
    if rep.get("problems"):
        parts.append("problems: " + "; ".join(rep["problems"]))
    r = rep.get("routing") or {}   # agent-rules v1
    if r.get("given_tracks") and not r.get("imported"):   # plan-fix v1.6.9
        parts.append(f"tracks drawn from the track table of the brief ({r['given_tracks'][0]} segments, {r['given_tracks'][1]} vias)")
    elif r.get("imported"):
        parts.append(f"routed by Freerouting ({r.get('tracks', 0)} track segments, {r.get('vias', 0)} vias), GND pour on B.Cu")
    elif r.get("error"):
        parts.append("not routed: " + str(r["error"])[:300])
    elif board.get("route"):
        _log = folder / "freerouting.log"
        parts.append("not routed: " + (_log.read_text(encoding="utf-8", errors="replace").strip().splitlines() or ["no log"])[-1][:300]
                     if _log.exists() else "not routed")
    m = r.get("made_room") or {}   # plan-fix v1.11
    if m.get("open_before"):
        parts.append(f"after routing {m['open_before']} connections were open, now {m['open_after']}"
                     + (f"; moved to make room: {'; '.join(m['moved'])}" if m.get("moved") else ""))
    elif r.get("made_room_error"):
        parts.append("the step that makes room for open connections failed: " + r["made_room_error"])
    if copper and r.get("widths_from_current"):   # plan-fix v1.11
        parts.append(power_text(copper))
    if (r.get("voltage_drop") or {}).get("text"):
        parts.append(r["voltage_drop"]["text"] + (": " + "; ".join(r["voltage_drop"]["warnings"][:6]) if r["voltage_drop"]["warnings"] else ""))
    if r.get("bom_missing"):   # plan-fix v1.12
        from .bom_gate import text as _bom_text
        parts.append(_bom_text(r["bom_missing"], spec["name"]))
    d = rep.get("drc") or {}
    if "error" in d:
        parts.append("DRC did not run: " + d["error"])
    else:
        parts.append(f"DRC: {d.get('unrouted_connections', 0)} connections to route"
                     + (", other: " + ", ".join(f"{k} {v}" for k, v in d.get("violations", {}).items())
                        if d.get("violations") else ", no other violations"))
    if r.get("pnp_files"):   # agent-rules v4.7/v4.8
        _c = r.get("pnp_counts") or {}
        parts.append(f"files for the assembler: {', '.join(r['pnp_files'])} ({_c.get('top', 0)} top, "
                     f"{_c.get('bottom', 0)} bottom parts; origin = board lower-left corner, mm)")
    try:   # agent-rules v3
        _r = rep.get("routing") or {}
        _extra = []
        if _r.get("test_points"):
            _extra.append(f"{len(_r['test_points'])} bottom test pads (by vias)")
        if (_r.get("teardrops") or {}).get("text"):   # plan-fix v1.10
            _extra.append(_r["teardrops"]["text"])
        if _r.get("stitching_vias"):
            _extra.append(f"{_r['stitching_vias']} ground stitching vias")
        if _r.get("ground_vias"):
            _extra.append(f"{_r['ground_vias']} ground vias at SMD pads")
        if _r.get("bottom_mm") is not None:
            _extra.append(f"{_r['bottom_mm']} mm of bottom-layer track")
        if _layout_note:   # plan-fix v1.6
            parts.append(_layout_note)
        if rep.get("layout_score") is not None:
            parts.append(f"layout check of the finished board: {rep['layout_score']} points"
                         + (" (" + ", ".join(f"{k} {v}" for k, v in rep["layout_findings"].items()) + ")" if rep.get("layout_findings") else ""))
        if _extra:
            parts.append("board: " + ", ".join(_extra))
        _warn = [n for n in rep.get("notes", []) if n.startswith("WARNING") or "want under 3 mm" in n
                 or "cut the ground plane" in n or n.startswith("USB pair")]
        if _warn:
            parts.append("check: " + "; ".join(_warn))
        _ask = [n for n in rep.get("notes", []) if n.startswith("silkscreen pin labels: off")]
        if _ask:
            parts.append("QUESTION for the user: add silkscreen pin labels (net names by each connector pin) and the "
                         "board name/version? Answer 'add silkscreen pin labels' to rebuild with them")
    except Exception:
        pass
    return ". ".join(parts)


def power_text(c: dict) -> str:   # plan-fix v1.11
    s = c.get("stack") or {}
    out = f"track widths from {len(c['amps'])} supply currents ({'the current table of the brief' if c.get('given') else 'estimated from the parts'})"
    if c.get("rf"):
        out += f", 50 ohm tracks {c['rf']:g} mm ({s.get('from')}: {s['h']:g} mm to the ground layer, constant {s['er']:g})"
    over = [f"{u} may have to give {v['asked']:.2g} A, it is rated {v['rated']:g} A" for u, v in (c.get("converters") or {}).items() if v.get("asked", 0) > v["rated"]]
    return out + ("; " + "; ".join(over) if over else "")


def saved_projects() -> list[str]:
    """Names of projects saved on this machine (each has ~/kicad-work/<name>/spec.json)."""
    from .core import LOCAL_STAGE
    return sorted(p.parent.name for p in LOCAL_STAGE.glob("*/spec.json"))


def pcb_for_saved(name: str, board: dict) -> str:
    """Builds the PCB for a saved project, then updates its NAS folder and Forgejo repo."""
    from .core import LOCAL_STAGE, NAME_RE, NAS_OUTPUTS, forgejo_publish, smb
    if not NAME_RE.fullmatch(name or ""):
        raise ValueError("project name must use only letters, digits, _ or -")
    errors = board_errors(board)
    if errors:
        raise ValueError("; ".join(errors))
    folder = LOCAL_STAGE / name
    spec_path = folder / "spec.json"
    if not spec_path.exists():
        raise ValueError(f"no saved project named {name}. Saved projects: {', '.join(saved_projects()) or 'none'}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    _bom_note = ""
    try:   # bom_pn v1: fill MFG PNs for saved designs too, and rewrite the schematic with them
        from . import board_rules as _BR0, bom_gate as _gate   # plan-fix v1.12: the part numbers of the brief win
        _gate.apply(spec, _BR0.IDEA)
        from .bom_pn_client import fill as _bom_fill
        from .parts_mcp import call_parts_tool as _cpt
        _bom_note = _bom_fill(spec, _cpt, lambda m: print(m, file=sys.stderr, flush=True))
        if _bom_note and " for 0 of " not in _bom_note and "failed" not in _bom_note:
            from .schematic import write_schematic as _ws
            _ws(spec, folder)
    except Exception as _e:
        _bom_note = f"MFG PN lookup skipped: {str(_e)[:160]}"
    _hints = ((spec.get("board") or {}).get("layout") or {}).get("hints")   # plan-fix v1.6: start from the last plan
    _copper = ((spec.get("board") or {}).get("layout") or {}).get("copper")   # plan-fix v1.11: the current table given earlier
    spec["board"] = {"width_mm": board["width_mm"], "height_mm": board["height_mm"], "layers": board["layers"]}
    try:   # agent-rules v1: layout hints and routing for saved designs too
        from . import board_rules as _BR
        _BR.add_layout(spec)
    except Exception:
        pass
    if _hints:
        spec["board"].setdefault("layout", {})["hints"] = _hints
    if _copper:
        spec["board"].setdefault("layout", {})["copper"] = _copper
    summary = make_pcb(spec, folder)
    spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    from .core import store   # plan-fix v1.6.6
    return f"{summary}. {_bom_note + '. ' if _bom_note else ''}{store(name, folder)}"
