"""ClusterHub tools: make_part (starts a background job) and make_part_status (poll it).

A job: find the datasheet -> pin table -> symbol (code) -> footprint from the package -> checks ->
  passed + confidence high + save=true  -> saved to a Powell_* library (partlib.save: KiCad check, backup, git,
                                           reindex), status "saved"
  passed but confidence low / save=false -> not saved, KiCad preview made, status "review"
  any check failed                       -> not saved, status "failed" (errors say why)
Every job writes <mpn>-<time>.md/.json to the report folder (the generated-parts report).
Jobs run one at a time (kicad-cli is heavy on the Pi) and survive a server restart as JSON files.
"""
import json
import os
import queue
import re
import socket
import threading
import time
import uuid

from . import pipeline
from . import clusterhub as ch

REPORT_DIR = os.environ.get("PM_REPORT_DIR", "/mnt/nas/clusterhub/part_maker_reports")
REVIEW_URL = os.environ.get("PM_REVIEW_URL", f"http://{socket.gethostname()}.local:8770").rstrip("/")
DEFAULT_LIB = os.environ.get("PM_DEFAULT_LIB", "Powell_Auto")
_jobs, _q, _lock = {}, queue.Queue(), threading.Lock()
_worker = None


def _jobs_dir():
    pl = ch._partlib()
    d = os.environ.get("PM_JOBS_DIR") or os.path.join(pl.DATA, "part_maker_jobs")
    os.makedirs(d, exist_ok=True)
    return d


def _put(job):
    job.setdefault("pid", os.getpid())
    with _lock:
        _jobs[job["job"]] = job
        try:
            with open(os.path.join(_jobs_dir(), job["job"] + ".json"), "w") as f:
                json.dump(job, f, indent=1, default=str)
        except OSError:
            pass


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _safe_name(mpn):
    return re.sub(r"[^A-Za-z0-9_.+\-]", "_", mpn.strip())[:60]


def find_datasheet(mpn, hint=""):
    """Given path/name, else file names containing the MPN (or a shorter prefix: SX1280IMLTRT -> SX1280),
    else the datasheet index text search."""
    if hint:
        return ch.find_datasheet(hint)
    from .sources import mpn_keys, datasheet_matches
    # file-name lookup with the MPN's base and prefixes (never a bare suffix: 'MCP2221A-I/ML' must not become 'ML')
    for k in mpn_keys(mpn):
        try:
            p = ch.find_datasheet(k)
        except (FileNotFoundError, ValueError):
            continue
        if datasheet_matches(p, mpn):
            return p
    q = mpn.strip()
    try:
        import core
        import parts
        hits = parts.search(core.db, q, "datasheet", limit=5).get("datasheets", [])
        for h in hits:
            ref = h.get("path") or h.get("file") or h.get("name")
            if ref:
                try:
                    p = ch.find_datasheet(ref)
                except (FileNotFoundError, ValueError):
                    continue
                if datasheet_matches(p, mpn):
                    return p
    except Exception:  # noqa: BLE001 - index unavailable: fall through
        pass
    raise FileNotFoundError(f"no datasheet for {mpn} in the index - fetch_datasheet(url) first")


def _pins_table(res):
    return [[p.number, p.name, p.type, p.ds_type, p.page] for p in res.get("pins", [])]


def run_job(job):
    mpn, lib = job["mpn"], job["lib"] or DEFAULT_LIB
    job.update(status="running", started=time.time())
    _put(job)
    out = {"mpn": mpn, "lib": lib}
    try:
        from . import sources
        pdf, how = sources.get_datasheet(mpn, job.get("datasheet", ""))
        out["datasheet"] = os.path.basename(pdf)
        out["datasheet_path"] = pdf
        out["datasheet_source"] = how
        fp_path, fp_ref = None, job.get("footprint", "")
        if fp_ref:
            fp_path = ch.find_footprint(fp_ref)
            if not fp_path:
                raise FileNotFoundError(f"footprint {fp_ref} not found in the libraries")
        name = _safe_name(mpn)
        from . import package as pkgmod
        if job.get("package"):
            hint, out["package_hint"] = job["package"], f"{job['package']} (your answer)"
        else:
            hint, out["package_hint"] = pkgmod.package_hint(mpn)
        res = pipeline.make_part(name, pdf, footprint=fp_path, footprint_ref=fp_ref, package=hint,
                                 auto_footprint=False if fp_ref else "ipc", fp_lib=lib, fp_exists=ch.find_footprint,
                                 lib=lib, datasheet_ref=os.path.basename(pdf), mpn=mpn,
                                 pins_override=job.get("pins_override"), dims_override=job.get("dims_override"))
        s = res["summary"]
        out.update(symbol_name=name, footprint=res.get("footprint") or "", pages=res.get("pages"),
                   summary=s, footprint_match=res.get("footprint_match"), pins=_pins_table(res))
        fbd = res.get("footprint_build") or {}
        out["footprint_sources"] = fbd.get("sources")
        out["footprint_checks"] = fbd.get("checks")
        out["dims"] = fbd.get("dims")
        out["package_pages"] = fbd.get("package_pages")
        out["package_facts"] = fbd.get("facts")
        out["footprint_reason"] = fbd.get("reason")
        out["footprint_status"] = fbd.get("status")
        out["lcsc"] = fbd.get("lcsc")
        out["pins_full"] = [p.to_dict() for p in res.get("pins", [])]
        ch_ = [re.findall(r"'([^']+)'", m.group(1)) for x in res.get("extract_problems") or []
               for m in [re.search(r"one pin-number column per package (\[.*?\])", x)] if m]
        if ch_:
            out["package_choices"] = sorted({c for lst in ch_ for c in lst}, key=lambda c: (len(c), c))
        out["extract_problems"] = (res.get("extract_problems") or [])[:20]
        out["similar"] = similar_parts(mpn, fbd.get("facts") or {})
        if not res.get("footprint_text") and not fp_ref:
            out["std_candidates"] = _std_candidates(fbd.get("facts") or {}, (fbd.get("dims") or {}))
        out["confidence"] = s["confidence"]
        if s["passed"] and (s["confidence"] == "high" or job.get("approve")) and job.get("save"):
            sv = {"saved": True}
            if res.get("footprint_text"):                     # footprint first: the symbol points at it
                fv = ch.save_footprint(res["footprint_text"], lib, overwrite=bool(job.get("overwrite")))
                if not fv.get("saved"):
                    sv = {"saved": False, "errors": ["footprint: " + "; ".join(map(str, fv.get("errors", [])))]}
                else:
                    out["footprint_saved_as"] = fv.get("saved_as")
            if sv.get("saved"):
                sv = ch.save(res, lib, overwrite=bool(job.get("overwrite")))
            if sv.get("saved"):
                out.update(status="saved", symbol=f"{lib}:{name}", saved_as=sv.get("saved_as"), git=sv.get("git"))
                set_decision(mpn, {"action": "approved" if job.get("approve") else "auto", "symbol": f"{lib}:{name}",
                                   "footprint": out.get("footprint"), "job": job["job"]})
            else:
                out.update(status="failed", errors=["save refused: " + "; ".join(map(str, sv.get("errors", [])))[:600]])
        else:
            out["status"] = "review" if s["passed"] else "failed"
            out["reasons"] = s["errors"] + s["warnings"] + ([] if job.get("save") else ["save=false"])
        if out["status"] != "saved" and res.get("footprint_text"):
            try:
                kf = ch.kicad_check(res["footprint_text"], "footprint")
                out["footprint_kicad"] = "ok" if kf["ok"] else f"rejected: {kf.get('errors')}"
                if kf.get("preview_id"):
                    hub = os.environ.get("HUB_PUBLIC_URL", "http://localhost:8080").rstrip("/")
                    out["footprint_preview_url"] = f"{hub}/parts/preview/{kf['preview_id']}.png"
            except Exception as e:  # noqa: BLE001
                out["footprint_kicad"] = f"not checked: {e}"
        if out["status"] != "saved" and res.get("symbol"):
            try:
                kc = ch.kicad_check(res["symbol"])
                out["kicad"] = "ok" if kc["ok"] else f"rejected: {kc.get('errors')}"
                if kc.get("preview_id"):
                    hub = os.environ.get("HUB_PUBLIC_URL", "http://localhost:8080").rstrip("/")
                    out["preview_url"] = f"{hub}/parts/preview/{kc['preview_id']}.png"
            except Exception as e:  # noqa: BLE001
                out["kicad"] = f"not checked: {e}"
        out["report_file"] = _write_report(name, res, out)
        if out["status"] != "saved":
            out["review_url"] = f"{REVIEW_URL}/review/{job['job']}"
    except Exception as e:  # noqa: BLE001
        out.update(status="failed", errors=[f"{type(e).__name__}: {e}"[:600]])
    job.update(status="done", finished=time.time(), result=out)
    _put(job)


def _write_report(name, res, out):
    try:
        os.makedirs(REPORT_DIR, exist_ok=True)
        base = os.path.join(REPORT_DIR, f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")
        head = (f"# {out['mpn']}: {out['status'].upper()}\n\n- Symbol: {out.get('symbol') or '(not saved)'}\n"
                f"- Footprint: {out.get('footprint') or '(none chosen)'}\n- Datasheet: {out.get('datasheet')}\n"
                + (f"- KiCad: {out['kicad']}\n" if out.get("kicad") else "")
                + (f"- Preview: {out['preview_url']}\n" if out.get("preview_url") else "") + "\n")
        fm = out.get("footprint_match") or {}
        if fm:
            head += (f"Footprint from package: {fm.get('status')} - {fm.get('reason')}\n"
                     f"Candidates: {', '.join(fm.get('candidates') or []) or 'none'}\n\n")
        if res.get("footprint_text"):
            with open(base + ".kicad_mod", "w") as f:
                f.write(res["footprint_text"])
            head += f"Footprint file (not saved unless status is SAVED): {base}.kicad_mod\n\n"
        if res.get("symbol"):
            from . import symbol_gen
            with open(base + ".kicad_sym", "w") as f:
                f.write(symbol_gen.wrap_lib([res["symbol"]]))
        with open(base + ".md", "w") as f:
            f.write(head + res["report"])
        with open(base + ".json", "w") as f:
            json.dump({**pipeline.to_json(res), "job_result": out}, f, indent=1, default=str)
        if os.geteuid() == 0:
            os.system(f"chown --reference='{REPORT_DIR}' '{base}'.* 2>/dev/null")
        return base + ".md"
    except OSError as e:
        return f"(report not written: {e})"


def _loop():
    while True:
        job = _q.get()
        try:
            run_job(job)
        finally:
            _q.task_done()


def _ensure_worker():
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_loop, daemon=True, name="part_maker")
        _worker.start()


def similar_parts(mpn, facts):
    """2-3 indexed symbols that could replace the part: same package words, then same MPN prefix."""
    try:
        import core
        import parts
    except Exception:  # noqa: BLE001
        return []
    qs = [mpn] if mpn else []
    if facts.get("family") and facts.get("pins"):
        qs.append(f"{facts['family']}-{facts['pins']}")
    if len(mpn) >= 5:
        qs.append(mpn[:5])
    out, seen = [], set()
    for q in qs:
        try:
            hits = parts.search(core.db, q, "symbol", limit=8).get("parts", [])
        except Exception:  # noqa: BLE001
            continue
        for h in hits:
            ref = f"{h.get('lib')}:{h.get('name')}"
            if ref not in seen and h.get("lib") and not str(h.get("name", "")).upper().startswith(mpn.upper()):
                seen.add(ref)
                out.append({"ref": ref, "footprint": h.get("footprint", ""), "why": f"search '{q}'"})
    return out[:3]


def _std_candidates(facts, dims):
    """KiCad standard footprints that fit what is known (only offered when there are few of them)."""
    try:
        from . import package
        f = dict(facts)
        if dims.get("e"):
            f["pitch"] = dims["e"][1]
        m = package.match(f, package.std_index())
        return m.get("candidates", [])[:3] if len(m.get("candidates", [])) <= 3 else []
    except Exception:  # noqa: BLE001
        return []


# ------------------------------------------------------------------ decisions (review card -> planner)
def _dec_path():
    return os.path.join(_jobs_dir(), "decisions.json")


def get_decisions():
    try:
        return json.load(open(_dec_path()))
    except (OSError, ValueError):
        return {}


def set_decision(mpn, d):
    with _lock:
        all_ = get_decisions()
        all_[mpn.strip().upper()] = {**d, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        with open(_dec_path() + ".tmp", "w") as f:
            json.dump(all_, f, indent=1)
        os.replace(_dec_path() + ".tmp", _dec_path())


def submit(job):
    """Queue a job dict (used by the tools and by the review page)."""
    job.setdefault("job", uuid.uuid4().hex[:12])
    job.update(status="queued", queued=time.time())
    _put(job)
    _ensure_worker()
    _q.put(job)
    return job["job"]


# ------------------------------------------------------------------ tools (registered in agent_server.py)
def make_part(mpn: str, datasheet: str = "", footprint: str = "", lib: str = "Powell_Auto", save: bool = False,
              overwrite: bool = False) -> dict:
    """Make a KiCad symbol for a part number from its datasheet pin table. Code writes the symbol (the model
    never does); footprint = KiCad standard footprint chosen from the datasheet package unless given as Lib:Name.
    Checks: pins = pads, no duplicate numbers, every pin in the datasheet, power/ground, exposed pad.
    Starts a background job and returns {job}; poll make_part_status(job). save=true saves only parts that pass
    every check with high confidence, to a Powell_* library, marked 'auto-generated, unverified'."""
    if not re.match(r"^Powell_[A-Za-z0-9_.+\-]+$", lib or ""):
        raise ValueError("lib must be a Powell_* library")
    if not mpn or not mpn.strip():
        raise ValueError("give a part number")
    jid = submit({"mpn": mpn.strip(), "datasheet": datasheet, "footprint": footprint, "lib": lib, "save": bool(save),
                  "overwrite": bool(overwrite)})
    return {"job": jid, "status": "queued", "queue_length": _q.qsize()}


def make_part_status(job: str) -> dict:
    """Status of a make_part job: queued | running | done. When done, 'result' has status saved | review | failed,
    the symbol (Lib:Name) if saved, footprint, check summary, pin table, preview_url and report_file."""
    with _lock:
        j = _jobs.get(job)
    if j is None:
        p = os.path.join(_jobs_dir(), re.sub(r"[^a-f0-9]", "", job) + ".json")
        if not os.path.isfile(p):
            raise FileNotFoundError(f"no job {job}")
        j = json.load(open(p))
        if j.get("status") in ("queued", "running") and not _alive(j.get("pid")):   # its process is gone
            j.update(status="done", result={"mpn": j["mpn"], "status": "failed",
                                            "errors": ["server restarted while the job ran - start it again"]})
    return j


def part_decisions(mpns: str) -> dict:
    """Decisions made on the review card for these part numbers (comma separated): approved (saved as Lib:Name)
    or swap (use Lib:Name instead). Parts with no decision are left out."""
    d = get_decisions()
    return {m.strip(): d[m.strip().upper()] for m in (mpns or "").split(",") if m.strip().upper() in d}


DIM_RE = re.compile(r"\b(D2|E2|D|E|b|L|e)\s*=\s*(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?){0,2})")


def parse_dims(text):
    """'D2=3.7 E2=3.6/3.7/3.8' -> {'D2': 3.7, 'E2': [3.6, 3.7, 3.8]}"""
    out = {}
    for k, v in DIM_RE.findall(text or ""):
        vals = [float(x) for x in v.split("/")]
        if len(vals) == 1:
            out[k] = vals[0]
        elif len(vals) == 2:
            out[k] = [vals[0], round((vals[0] + vals[1]) / 2, 4), vals[1]]
        else:
            out[k] = vals[:3]
    return out


def review(jid, action, dims="", to="", footprint="", pins=""):
    """Apply an answer to a stopped part (from the planner question or the review page).
    action: approve | dims | footprint | pins | swap | skip. Returns {'job': new job} or {'decision': ...}.
    Only 'approve' saves a part whose checks passed with warnings; the others save only on high confidence
    (otherwise the part is asked about again, now with Approve as the first choice)."""
    j = make_part_status(jid)
    r = j.get("result") or {}
    mpn = j["mpn"]
    if action == "swap":
        if ":" not in to:
            raise ValueError("swap needs Lib:Symbol")
        set_decision(mpn, {"action": "swap", "to": to, "job": jid})
        return {"decision": "swap", "to": to}
    if action == "skip":
        set_decision(mpn, {"action": "skip", "job": jid})
        return {"decision": "skip"}
    new = {"mpn": mpn, "datasheet": r.get("datasheet_path") or j.get("datasheet", ""), "lib": j.get("lib") or DEFAULT_LIB,
           "save": True, "approve": action == "approve", "overwrite": True, "from_job": jid,
           "footprint": footprint or j.get("footprint", ""), "dims_override": j.get("dims_override"),
           "pins_override": j.get("pins_override"), "package": j.get("package")}
    if action == "datasheet":
        from . import sources
        url = (to or dims or "").strip()
        if not re.match(r"^https?://", url):
            raise ValueError("give the datasheet link, e.g. datasheet https://...")
        data, final = sources.fetch_pdf(url)
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as t:
            t.write(data)
        try:
            if not sources.datasheet_matches(t.name, mpn):
                raise ValueError(f"that PDF doesn't name {mpn} on its first pages")
        finally:
            os.remove(t.name)
        path = sources._save_pdf(re.sub(r"[^A-Za-z0-9_.+\-]", "_", mpn) + "_datasheet.pdf", data)
        new["datasheet"] = path
    elif action == "retry":
        new["datasheet"] = ""                            # look again (index, DigiKey, Mouser, LCSC)
    elif action == "package":
        new["package"] = re.sub(r"[^A-Za-z0-9]", "", to or dims or "")
        if not new["package"]:
            raise ValueError("give the package, e.g. LQFP64")
    elif action == "dims":
        d = parse_dims(dims) if isinstance(dims, str) else dict(dims or {})
        if not d:
            raise ValueError("no dimensions found - write them like D2=3.7 E2=3.7")
        new["dims_override"] = {**(new["dims_override"] or {}), **d}
    elif action == "footprint":
        if ":" not in (footprint or ""):
            raise ValueError("footprint needs Lib:Name")
    elif action == "pins":
        rows = [dict(p) for p in (j.get("pins_override") or r.get("pins_full") or [])]
        for num, name, typ in re.findall(r"\b(?:pin\s*)?([A-Z]?\d{1,3})\s*=\s*([A-Za-z0-9_/+\-.~{}]+)(?::(\w+))?", pins or "", re.I):
            row = next((x for x in rows if str(x.get("number")) == num), None)
            if row is None:
                raise ValueError(f"no pin {num} in the table")
            row["name"] = name
            if typ:
                row["type"] = typ
        new["pins_override"] = [{k: x.get(k) for k in ("number", "name", "type", "ds_type", "ds_number")} for x in rows]
    elif action not in ("approve", "package", "datasheet", "retry"):
        raise ValueError(f"unknown action {action}")
    return {"job": submit(new)}


def review_part(job: str, action: str, dims: str = "", to: str = "", footprint: str = "", pins: str = "") -> dict:
    """Answer for a part that stopped: approve (save as is if every check passes), package (to='LQFP64'),
    datasheet (to=URL), retry (look for the datasheet again),
    dims ('D2=3.7 E2=3.7'),
    footprint (Lib:Name), pins ('8=DIO10 3=NTC:passive'), swap (to=Lib:Symbol) or skip. Rebuilds start a new
    job (poll make_part_status); swap/skip are stored for the planner."""
    return review(job, action, dims, to, footprint, pins)
