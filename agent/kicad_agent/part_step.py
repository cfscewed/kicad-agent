"""Part-making step (part_maker v1.9): between the parts check and module design.

For each MISSING part number the cnat server's make_part job reads the datasheet pin table, writes the symbol
with code, picks the standard footprint from the package and checks it. Parts that pass with high confidence
are saved to Powell_Auto ("auto-generated, unverified"); the run waits for the reindex, re-checks the part
in the library and goes on. Anything else stops the run with the reasons, the pin table and the report path.
Results are cached in the run folder, so a rerun of the same prompt resumes.

Off: add --no-make-parts to the prompt or set KICAD_AGENT_MAKE_PARTS=0.
"""
import json
import os
import re
import time

from . import refs   # plan-fix v1.16

NO_MAKE_FLAG = "--no-make-parts"
LIB = os.environ.get("KICAD_AGENT_PART_LIB", "Powell_Auto")
JOB_TIMEOUT_S = int(os.environ.get("KICAD_AGENT_PART_TIMEOUT", "600"))
INDEX_WAIT_S = int(os.environ.get("KICAD_AGENT_INDEX_WAIT", "180"))
POLL_S = 5
_last_job = {}


HINT_RE = re.compile(r"\b([A-Za-z0-9][A-Za-z0-9\-_.+]{2,})\s+footprint\s*[:=]?\s*([A-Za-z0-9_.+\-]+:[A-Za-z0-9_.+\-]+)")


def footprint_hints(idea):
    """'SX1280 footprint Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm' in the prompt -> {MPN: Lib:Name}."""
    return {m.group(1).upper(): m.group(2) for m in HINT_RE.finditer(idea or "")}


def enabled(idea):
    return NO_MAKE_FLAG not in idea and os.environ.get("KICAD_AGENT_MAKE_PARTS", "1") != "0"


def _load(rdir):
    try:
        return json.load(open(os.path.join(rdir, "parts-made.json")))
    except (OSError, ValueError):
        return {}


def _save(rdir, data):
    try:
        os.makedirs(rdir, exist_ok=True)
        json.dump(data, open(os.path.join(rdir, "parts-made.json"), "w"), indent=1)
    except OSError:
        pass


RETRY_WAITS = (5, 10, 20, 30, 30, 30, 30)        # ~2.5 min: a parts-server restart or a cnat hiccup


def _call(call_tool, name, args, sleep=time.sleep, log=None):
    """One tool call on cnat. Connection problems are retried (the server restarts in ~10 s); after that the
    error comes back as {'error': ..., 'unreachable': True} instead of killing the design run."""
    raw, err = None, None
    for i, wait in enumerate((0,) + RETRY_WAITS):
        if wait:
            if log and i == 1:
                log(f"[parts] can't reach the parts server on cnat ({err}); retrying for up to "
                    f"{sum(RETRY_WAITS) // 60 + 1} min")
            sleep(wait)
        try:
            raw = call_tool(name, args)
            break
        except Exception as e:  # noqa: BLE001 - parts_mcp raises RuntimeError / httpx / anyio errors
            err = f"{type(e).__name__}: {e}"[:300]
            if not re.search(r"connect|connection|timed? ?out|refused|reset|unreachable|502|503|504|eof|closed",
                             err, re.I):
                return {"error": err}
    else:
        return {"error": f"parts server on cnat unreachable: {err}", "unreachable": True}
    try:
        r = json.loads(raw)
    except ValueError:
        return {"error": str(raw)[:300]}
    return r if isinstance(r, dict) else {"error": str(r)[:300]}


def make_one(name, ds_files, call_tool, log, sleep=time.sleep, footprint="", _again=True):
    args = {"mpn": name, "save": True, "lib": LIB}
    if footprint:
        args["footprint"] = footprint
    if ds_files:
        args["datasheet"] = str(ds_files[0])
    start = _call(call_tool, "make_part", args, sleep=sleep, log=log)
    if start.get("error") or not start.get("job"):
        return {"mpn": name, "status": "failed", "errors": [start.get("error") or f"no job id: {start}"]}
    job, t0 = start["job"], time.time()
    _last_job[name.upper()] = job
    log(f"[parts] making {name}: job {job} on cnat")
    while time.time() - t0 < JOB_TIMEOUT_S:
        sleep(POLL_S)
        st = _call(call_tool, "make_part_status", {"job": job}, sleep=sleep, log=log)
        if st.get("error"):
            return {"mpn": name, "status": "failed", "errors": [st["error"]]}
        if st.get("status") == "done":
            res = st.get("result") or {"mpn": name, "status": "failed", "errors": ["job finished without a result"]}
            if _again and any("server restarted while the job ran" in e for e in res.get("errors") or []):
                log(f"[parts] {name}: the parts server restarted during the job - starting it again")
                return make_one(name, ds_files, call_tool, log, sleep, footprint, _again=False)
            res["job"] = job
            return res
    return {"mpn": name, "status": "failed", "errors": [f"job {job} still running after {JOB_TIMEOUT_S} s"]}


def decisions(call_tool, names):
    """Review-card decisions from cnat: {MPN: {'action': 'swap', 'to': 'Lib:Sym'} | {'action': 'approved', ...}}."""
    r = _call(call_tool, "part_decisions", {"mpns": ",".join(names)})
    return {} if r.get("error") else {k.upper(): v for k, v in r.items() if isinstance(v, dict)}


def apply_swaps(p, swaps, log):
    """Replace swapped part numbers in the plan (module part lists and prompts)."""
    for m in p.get("modules", []):
        new = []
        for n in m.get("parts", []):
            to = swaps.get(n.upper())
            if to == "":
                log(f"[parts] {n}: left out (your answer)")
                m["prompt"] = (m.get("prompt") or "") + f" Leave out {n}: it is not in the libraries."
                (m.get("need") or {}).pop(n, None)        # plan-fix v1.16
                continue
            if to:
                sym = to[1:] if to.startswith("=") else to.split(":", 1)[1]
                log(f"[parts] {n}: {'replaced by part number ' + sym if to.startswith('=') else 'swapped for ' + to} "
                    "(your answer)")
                m["prompt"] = (m.get("prompt") or "").replace(n, sym)
                if n in (m.get("need") or {}):            # plan-fix v1.16
                    m["need"][sym] = m["need"].pop(n)
                for ref in [r for r, x in (p.get("places") or {}).items() if x.upper() == n.upper()]:
                    p["places"][ref] = sym
                    refs.REF_OF[sym.upper()] = ref
                n = sym
            new.append(n)
        m["parts"] = new


def swap_text(idea, swaps):
    """Same swaps in the prompt text (a one-module design is built from the prompt, not the plan)."""
    for mpn, to in swaps.items():
        rx = re.compile(rf"(?<![A-Za-z0-9]){re.escape(mpn)}(?![A-Za-z0-9])", re.I)
        if to:
            idea = rx.sub(to[1:] if to.startswith("=") else to.split(":", 1)[1], idea)
        elif rx.search(idea):
            idea += f"\nLeave out {mpn}: it is not in the libraries."
    return idea


def make_missing(missing, rdir, log, call_tool, lookup, forget, sleep=time.sleep, hints=None):
    """missing: [(name, module, datasheet files)] from check_parts.
    lookup(name) -> (status, 'Lib:Sym', note); forget(name) clears its cached lookup.
    Returns (still_missing, results, report_md, swaps {MPN: 'Lib:Sym'})."""
    done = _load(rdir)
    results = []
    dec = decisions(call_tool, [n for n, _m, _f in missing])
    swaps = {k: v["to"] for k, v in dec.items() if v.get("action") == "swap" and v.get("to")}
    swaps.update({k: "" for k, v in dec.items() if v.get("action") == "skip"})      # skip = leave the part out
    names = {n.upper() for n, _m, _f in missing}
    remembered = {k: v["to"] for k, v in load_global().items() if k in names}
    for k, v in remembered.items():
        log(f"[parts] {k}: using your earlier answer ({_say(v)}) - reply 'forget {k}' to be asked again")
    swaps.update(remembered)                              # answers from earlier designs
    swaps.update(_load_answers(rdir))                     # answers given to this run's questions
    swaps = {k: v for k, v in swaps.items() if not refs.is_ref(k)}      # plan-fix v1.16: places are done by refs.resolve()
    if swaps:
        mods = {n.upper(): m for n, m, _f in missing}
        new_parts = [(v[1:], mods.get(k, ""), []) for k, v in swaps.items() if v.startswith("=") and k in mods]
        missing = [x for x in missing if x[0].upper() not in swaps]
        for np_ in new_parts:                             # 'use <other part number>': make that one now
            if lookup(np_[0])[0] in ("exact", "variant"):
                log(f"[parts] {np_[0]}: already in the library")
            elif np_[0].upper() not in {x[0].upper() for x in missing}:
                missing.append(np_)
    missing = refs.from_library(missing, log, call_tool, forget)        # plan-fix v1.16: fuses, headers, holders
    for name, mod, files in missing:
        if refs.is_ref(name):                             # plan-fix v1.16: no datasheet has the name J1
            from . import board_rules as _BR
            results.append({"mpn": name, "module": mod, "status": "failed", "errors": [refs.why_stuck(name, _BR.IDEA)]})
            log(f"[parts] {name}: {results[-1]['errors'][0]}")
            continue
        r = done.get(name.upper())
        if r and r.get("status") == "saved":
            log(f"[parts] {name}: made in an earlier run ({r.get('symbol')})")
        else:
            r = make_one(name, files, call_tool, log, sleep, footprint=(hints or {}).get(name.upper(), ""))
            r["module"] = mod
            done[name.upper()] = r
            _save(rdir, done)
        st = r.get("status")
        why = r.get("reasons") or r.get("errors") or ((r.get("summary") or {}).get("errors") or []) + \
            ((r.get("summary") or {}).get("warnings") or [])
        log(f"[parts] {name}: {st}" + (f" -> {r.get('symbol')} / {r.get('footprint')}" if st == "saved" else
                                       f" ({'; '.join(map(str, why))[:200]})"))
        results.append(r)
    # wait for the reindex, then the library must really answer for each saved part
    still = []
    for (name, mod, files), r in zip(missing, results):
        if r.get("status") != "saved":
            still.append((name, mod, files))
            continue
        t0, ok = time.time(), False
        while True:
            forget(name)
            status, sym, _n = lookup(name)
            if status == "exact":
                ok = True
                log(f"[parts] {name}: now in the library as {sym}")
                break
            if time.time() - t0 > INDEX_WAIT_S:
                break
            sleep(POLL_S)
        if not ok:
            r["status"] = "failed"
            r.setdefault("errors", []).append(f"saved but not found in the parts index after {INDEX_WAIT_S} s")
            still.append((name, mod, files))
    return still, results, report_md(results), swaps


def report_md(results):
    if not results:
        return ""
    out = ["# Generated parts", "",
           "Made by part_maker from the datasheet pin tables. Status: auto-generated, unverified - check each one "
           "against its datasheet before ordering boards.", ""]
    for r in results:
        out += [f"## {r.get('mpn')} - {str(r.get('status')).upper()}", "",
                f"- Symbol: {r.get('symbol') or '(not saved)'}",
                f"- Footprint: {r.get('footprint') or '(none chosen)'}",
                f"- Datasheet: {r.get('datasheet') or '-'} (pin table page {', '.join(map(str, r.get('pages') or [])) or '-'})",
                f"- Report on the NAS: {r.get('report_file') or '-'}"]
        if r.get("preview_url"):
            out.append(f"- Preview: {r['preview_url']}")
        s = r.get("summary") or {}
        for e in (s.get("errors") or []) + (r.get("errors") or []):
            out.append(f"- ERROR {e}")
        for w in s.get("warnings") or []:
            out.append(f"- warning {w}")
        if r.get("footprint_preview_url"):
            out.append(f"- Footprint preview: {r['footprint_preview_url']}")
        if r.get("footprint_sources"):
            out.append("- Footprint dimensions (IPC-7351B density B): " +
                       "; ".join(f"{k}: {v}" for k, v in r["footprint_sources"].items()))
        for c in r.get("footprint_checks") or []:
            out.append(f"- footprint check {'ok' if c[1] else 'FAILED'}: {c[0]} - {c[2]}")
        fm = r.get("footprint_match") or {}
        if fm and fm.get("status") != "exact":
            out.append(f"- Footprint candidates: {', '.join(fm.get('candidates') or []) or 'none'} ({fm.get('reason')})")
        if r.get("pins"):
            out += ["", "| pin | name | type | datasheet type | page |", "|---|---|---|---|---|"]
            out += ["| " + " | ".join(str(x) for x in (list(row) + ["", "", "", "", ""])[:5]) + " |" for row in r["pins"]]
        out.append("")
    return "\n".join(out)


def stop_message(results, still, base_message):
    """Shown when a part could not be made automatically."""
    bad = [r for r in results if r.get("mpn", "").upper() in {n.upper() for n, _m, _f in still}]
    out = [base_message, "", "Automatic part making (part_maker):"]
    for r in bad:
        why = (r.get("summary") or {}).get("errors") or r.get("errors") or r.get("reasons") or []
        out.append(f"  {r.get('mpn')}: {str(r.get('status')).upper()} - {'; '.join(map(str, why))[:300]}")
        if r.get("report_file"):
            out.append(f"    report: {r['report_file']}")
        if r.get("review_url"):
            out.append(f"    REVIEW CARD: {r['review_url']}")
        if r.get("preview_url"):
            out.append(f"    preview: {r['preview_url']}")
        if r.get("footprint_preview_url"):
            out.append(f"- Footprint preview: {r['footprint_preview_url']}")
        if r.get("footprint_sources"):
            out.append("- Footprint dimensions (IPC-7351B density B): " +
                       "; ".join(f"{k}: {v}" for k, v in r["footprint_sources"].items()))
        for c in r.get("footprint_checks") or []:
            out.append(f"- footprint check {'ok' if c[1] else 'FAILED'}: {c[0]} - {c[2]}")
        fm = r.get("footprint_match") or {}
        if fm.get("candidates") and fm.get("status") != "exact":
            out.append(f"    footprint candidates: {', '.join(fm['candidates'][:4])}")
    out += ["", "To continue: open the review card - fix the pin table or enter the missing package dimensions and "
                "Approve, or Swap to a part in your libraries - then run the same prompt again (it resumes from the "
                "cache). You can also give a footprint in the prompt, e.g. "
                "'SX1280 footprint Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm'."]
    return "\n".join(out)


# ------------------------------------------------------------------ v1.8: questions and answers
# One question lists every stuck part (numbered across parts). Answers work as a bare reply ("1, 4",
# "approve") or as "PART: answer" lines anywhere in a prompt - so they survive a chat front end that rewrites the
# reply. Swap / skip / use-another-part answers are remembered for later designs ("forget PART" clears one).
PENDING = os.path.join(os.path.expanduser("~"), "kicad-agent", "runs", "pending_question.json")
ANSWERS = os.path.join(os.path.expanduser("~"), "kicad-agent", "runs", "part_answers.json")
REPLY_HELP = ("Reply with the numbers you pick (e.g. 1, 4), or with lines like  PART: answer  - answers: "
              "use <other part number>, datasheet <URL>, retry, package LQFP64, D2=3.7 E2=3.7, pin 8=DIO10, "
              "footprint Lib:Name, swap Lib:Symbol, approve, skip.")
_DIM_KEYS = {"D": "body length", "E": "body width", "e": "pitch", "b": "terminal width", "L": "terminal length",
             "D2": "exposed pad", "E2": "exposed pad"}
_TOK = r"[A-Za-z0-9][A-Za-z0-9\-_.+/#]{1,40}"


def _say(v):
    return "leave it out" if v == "" else f"use part number {v[1:]}" if v.startswith("=") else f"swap to {v}"


def load_global():
    try:
        return json.load(open(ANSWERS))
    except (OSError, ValueError):
        return {}


def remember(mpn, value):
    if refs.is_ref(mpn):                                       # plan-fix v1.16: only for the board that asked
        return
    d = load_global()
    d[mpn.upper()] = {"to": value, "time": time.strftime("%Y-%m-%d %H:%M")}
    os.makedirs(os.path.dirname(ANSWERS), exist_ok=True)
    json.dump(d, open(ANSWERS, "w"), indent=1)


def forget_answer(mpn):
    d = load_global()
    if d.pop(mpn.upper(), None) is not None:
        json.dump(d, open(ANSWERS, "w"), indent=1)
        return True
    return False


def _no_datasheet(r):
    errs = (r.get("summary") or {}).get("errors") or r.get("errors") or []
    return not r.get("datasheet") or any("no datasheet" in str(e) or "not about" in str(e) for e in errs)


def _options(r):
    """Choices for one stuck part, most useful first."""
    s = r.get("summary") or {}
    errs = (s.get("errors") or []) + (r.get("errors") or [])
    mpn = r.get("mpn", "PART")
    opts = []
    if refs.is_ref(mpn):                                       # plan-fix v1.16: J1 is a place, not a part number
        return [{"action": "use", "label": f"Say which part it is: reply  {mpn}: use <part number>"},
                {"action": "skip", "label": f"Leave {mpn} out and continue"}]
    if r.get("status") == "review" and not errs:
        opts.append({"action": "approve", "label": "Approve as it is - save symbol + footprint and continue"})
    for c in r.get("package_choices") or []:
        opts.append({"action": "package", "to": c, "label": f"It's the {c} package"})
    dims = r.get("dims") or {}
    facts = r.get("package_facts") or {}
    if r.get("footprint_reason") and dims and (not r.get("footprint") or r.get("footprint_status") == "failed"):
        need = [k for k in ("D", "E", "e") if k not in dims]
        if facts.get("ep"):
            need += [k for k in ("D2", "E2") if k not in dims]
        if need:
            pp = (r.get("package_pages") or [])[-2:]
            where = f"datasheet p.{', '.join(map(str, pp))}" if pp else "from the package drawing"
            ex = " ".join(f"{k}={'3.7' if k in ('D2', 'E2') else '…'}" for k in need)
            opts.append({"action": "dims", "label": f"Enter the {' / '.join(sorted({_DIM_KEYS[k] for k in need}))}: "
                                                    f"reply  {mpn}: {ex}  (mm, {where})"})
    if any(k in e for e in errs for k in ("names_in_datasheet", "numbers_in_datasheet", "no_duplicate_numbers",
                                          "names_look_like_pins")):
        opts.append({"action": "pins", "label": f"Fix the pin table: reply e.g.  {mpn}: pin 8=DIO10"})
    for c in r.get("std_candidates") or []:
        opts.append({"action": "footprint", "footprint": c, "label": f"Use {c}"})
    for x in r.get("similar") or []:
        opts.append({"action": "swap", "to": x["ref"], "label": f"Swap to {x['ref']} (in your libraries)"})
    if r.get("status") != "review" or errs:
        opts.append({"action": "use", "label": f"Use a different part number: reply  {mpn}: use <part number>"})
    if _no_datasheet(r) or any("no pins extracted" in str(e) for e in errs):      # plan-fix v1.16
        opts.append({"action": "datasheet", "label": f"Give the datasheet link: reply  {mpn}: datasheet <URL>"})
        opts.append({"action": "retry", "label": f"I put the PDF in clusterhub/datasheets (name it {mpn}_datasheet.pdf) "
                                                 f"- reply  {mpn}: retry"})
    opts.append({"action": "skip", "label": f"Leave {mpn} out and continue"})
    return opts


def _headline(r):
    s = r.get("summary") or {}
    errs = (s.get("errors") or []) + (r.get("errors") or [])
    if refs.is_ref(r.get("mpn")):                              # plan-fix v1.16
        why = str(errs[0]) if errs else "no part number given"
    elif _no_datasheet(r):
        why = "no datasheet found" + (f" ({str(errs[0])[:180]})" if errs else "")
    elif r.get("footprint_reason"):
        why = f"footprint can't be built - {r['footprint_reason']}"
    elif errs and "no pins extracted" in str(errs[0]):         # plan-fix v1.16: say it in words
        why = "I couldn't read its pins from the datasheet I found"
    elif errs:
        why = str(errs[0])
    elif r.get("status") == "review":
        why = "made and checked, but needs your OK:\n" + "\n".join(f"      - {x}" for x in _plain_warnings(r))
    else:
        why = "could not be made"
    pins = r.get("pins") or []
    pin_line = (f"pin table OK ({len(pins)} pins, datasheet p.{', '.join(map(str, r.get('pages') or []))})"
                if pins and not any("datasheet" in str(e) for e in errs) else "")
    return why, pin_line


def _plain_warnings(r):
    out = []
    src = r.get("footprint_sources") or {}
    for w in (r.get("summary") or {}).get("warnings") or []:
        cid, _c, det = w.partition(": ")
        if cid == "name_corrections":
            out.append(det)
        elif cid == "footprint_ipc":
            by = {}
            for k in ("D", "E", "e", "b", "L", "D2", "E2"):
                v = src.get(k, "")
                if not v:
                    continue
                key = ("you" if "review card" in v else "datasheet" if "datasheet" in v else "JEDEC typical"
                       if "JEDEC" in v else "LCSC" if "LCSC" in v else "KiCad library" if "KiCad" in v else "?")
                by.setdefault(key, []).append(k)
            out.append(f"footprint {r.get('footprint')}: " + ", ".join(f"{'/'.join(v)} from {k}" for k, v in by.items()))
        elif cid == "lcsc_available":
            out.append("no LCSC footprint to cross-check it against")
        elif cid.startswith("lcsc_"):
            out.append(f"LCSC disagrees - {det}")
        else:
            out.append(w[:160])
    return out


def question_for(r, more=0, start=1):
    """Text + numbered options for one part (numbers start at `start`)."""
    why, pin_line = _headline(r)
    opts = _options(r)
    first, _nl, rest = why[:600].partition("\n")
    place = refs.REF_OF.get(str(r.get("mpn", "")).upper())      # plan-fix v1.16
    if place:
        for o in opts:
            o["label"] = o["label"].replace(f"reply  {r.get('mpn')}:", f"reply  {place}:")
    lines = [f"{place + ' = ' if place else ''}{r.get('mpn')}: {first}" + (f"  [{pin_line}]" if pin_line else "")] + ([rest] if rest else [])
    for i, o in enumerate(opts, start):
        o["n"] = i
        lines.append(f"  {i}. {o['label']}")
    if r.get("review_url"):
        lines.append(f"  (details: {r['review_url']})")
    if more:
        lines.append(f"({more} more part(s) will be asked about after this one.)")
    return "\n".join(lines), opts


def _write_pending(d):
    os.makedirs(os.path.dirname(PENDING), exist_ok=True)
    json.dump(d, open(PENDING, "w"), indent=1)


def ask(results, still, base_message, idea, rdir):
    """Stop the run with ONE question covering every stuck part."""
    stuck = {n.upper() for n, _m, _f in still}
    rs = [r for r in results if str(r.get("mpn", "")).upper() in stuck]
    if not rs:
        return base_message
    blocks, parts, n = [], [], 1
    for r in rs:
        if not r.get("job") and r.get("review_url"):
            r["job"] = r["review_url"].rstrip("/").rsplit("/", 1)[-1]
        text, opts = question_for(r, start=n)
        n += len(opts)
        blocks.append(text)
        parts.append({"mpn": r.get("mpn"), "job": r.get("job"), "options": opts, "text": text,   # plan-fix v1.16
                      "ref": refs.REF_OF.get(str(r.get("mpn", "")).upper(), "")})
    _write_pending({"idea": idea, "rdir": rdir, "parts": parts, "time": time.time()})
    head = (f"{len(rs)} part{'s' if len(rs) > 1 else ''} need{'' if len(rs) > 1 else 's'} an answer before I can "
            "design (pick one number per part):")
    return "\n".join([head, ""] + ["\n".join([b, ""]) for b in blocks] + [REPLY_HELP,
                      "Answers that swap, skip or replace a part are remembered for later designs "
                      "('forget PART' to be asked again)."])


def _load_answers(rdir):
    try:
        return json.load(open(os.path.join(rdir, "part-answers.json")))
    except (OSError, ValueError, TypeError):
        return {}


def _save_answers(rdir, d):
    if rdir:
        os.makedirs(rdir, exist_ok=True)
        json.dump(d, open(os.path.join(rdir, "part-answers.json"), "w"), indent=1)


def _load_pending():
    try:
        d = json.load(open(PENDING))
    except (OSError, ValueError):
        return None
    if time.time() - d.get("time", 0) > 7 * 86400:
        return None
    if "parts" not in d and d.get("mpn"):                       # v1.5 single-part file
        d["parts"] = [{"mpn": d["mpn"], "job": d.get("job"), "options": d.get("options") or []}]
    return d


def parse_answer(text, opts):
    """One answer for one part -> option dict, or None if the text isn't an answer."""
    t = (text or "").strip().strip(".")
    low = t.lower()
    by_n = {o["n"]: o for o in opts}
    m = re.fullmatch(r"(?:option\s*)?(\d{1,2})", low) or re.fullmatch(r"swap\s+(\d{1,2})", low)
    if m:
        return by_n.get(int(m.group(1)))
    if re.fullmatch(r"(approve|approved|yes|y|ok|okay|accept|looks good|use it)", low):
        return next((o for o in opts if o["action"] == "approve"), {"action": "approve"})
    if re.fullmatch(r"(skip|leave it out|leave out|no|drop it|leave out and continue)", low):
        return {"action": "skip"}
    if re.fullmatch(r"(retry|try again|done|uploaded|it'?s uploaded)", low):
        return {"action": "retry"}
    m = re.search(r"(?:datasheet|link|url)?\s*(https?://\S+)", t, re.I)
    if m:
        return {"action": "datasheet", "to": m.group(1)}
    m = re.fullmatch(r"(?:package\s+|it'?s\s+(?:the\s+)?)?([a-z]{2,8}[\s\-]?\d{1,3})(?:\s+package)?", low)
    if m and re.match(r"(lqfp|tqfp|qfp|ufqfpn|vfqfpn|qfn|dfn|son|tssop|ssop|soic|so|msop|wlcsp|ufbga|tfbga|bga|lga|sot)",
                      m.group(1)):
        return {"action": "package", "to": re.sub(r"[\s\-]", "", m.group(1)).upper()}
    m = re.search(r"\bswap\s+(?:to\s+)?([A-Za-z0-9_.+\-]+:[A-Za-z0-9_.+\-]+)", t)
    if m:
        return {"action": "swap", "to": m.group(1)}
    if re.search(r"\b(D2|E2|D|E|b|L|e)\s*=\s*\d", t):
        return {"action": "dims", "dims": t}
    if re.search(r"\bpin\s*[A-Z]?\d{1,3}\s*=", t, re.I):
        return {"action": "pins", "pins": t}
    m = re.search(r"(?:\bfootprint\s+)?\b([A-Za-z0-9_.+\-]+:[A-Za-z0-9_.+\-]+)\s*$", t)
    if m and len(t) < 160:
        return {"action": "footprint", "footprint": m.group(1)}
    m = re.fullmatch(rf"(?:use\s+|replace\s+with\s+|instead\s+use\s+)?({_TOK})", t, re.I)
    if m and re.search(r"[A-Za-z]", m.group(1)) and re.search(r"\d", m.group(1)):
        return {"action": "use", "to": m.group(1)}               # a bare part number = use this part instead
    return None


def directives(text, names):
    """'PART: answer' lines and 'use NEW for OLD' / 'skip OLD' / 'forget OLD' anywhere in a prompt.
    names: part numbers that answers may refer to (pending parts, or [] = any). -> [(mpn, answer text)]."""
    out = []
    up = {n.upper(): n for n in names}
    for m in re.finditer(rf"(?im)^[\s\-*]*({_TOK})\s*[:=]\s*(.+)$", text or ""):
        k, ans = m.group(1).upper(), m.group(2).strip()
        if re.fullmatch(r"(D2|E2|D|E|B|L|E|PIN\s*\d+)", k):
            continue
        if up:
            if k in up:
                out.append((up[k], ans))
        elif (re.search(r"\d", k) and re.search(r"[A-Z]", k) and len(k) >= 4
              and re.match(r"(use|swap|skip|forget)\b", ans, re.I)):   # no open question: explicit answers only
            out.append((m.group(1), ans))
    t = text or ""

    def part_like(x):                                     # a pending part, or something that looks like a part number
        x = x.strip(".,;")
        return x.upper() in up or (re.search(r"\d", x) and re.search(r"[A-Za-z]", x) and len(x) >= 4)

    def add(old, ans):
        old = old.strip(".,;")
        if part_like(old) and (not up or old.upper() in up) and not any(o.upper() == old.upper() for o, _ in out):
            out.append((up.get(old.upper(), old), ans))

    def use(new):
        new = new.strip(".,;")
        return f"swap {new}" if ":" in new else f"use {new}"
    LIB = rf"{_TOK}(?::{_TOK})?"
    for m in re.finditer(rf"\b(?:use|pick|choose)\s+(?:the\s+)?({LIB})\s+(?:for|instead\s+of|in\s+place\s+of)\s+(?:the\s+)?({_TOK})", t, re.I):
        if part_like(m.group(1)) or ":" in m.group(1):
            add(m.group(2), use(m.group(1)))
    for m in re.finditer(rf"\b(?:replace|swap|change|substitute|switch)\s+(?:out\s+)?(?:the\s+)?({_TOK})\s+(?:with|for|to|by|into)\s+(?:the\s+|a\s+)?({LIB})", t, re.I):
        if part_like(m.group(2)) or ":" in m.group(2):
            add(m.group(1), use(m.group(2)))
    for m in re.finditer(rf"(?<![\w\-])({_TOK})\s*(?:->|=>|→)\s*({LIB})", t):
        if part_like(m.group(2)) or ":" in m.group(2):
            add(m.group(1), use(m.group(2)))
    for m in re.finditer(rf"\b(?:skip|leave\s+out|remove|drop|omit|don'?t\s+use|do\s+not\s+use|exclude)\s+(?:the\s+)?({_TOK})", t, re.I):
        if up:                                            # only while a part question is open (never from a design text)
            add(m.group(1), "skip")
    for m in re.finditer(rf"\bforget\s+({_TOK})", text or "", re.I):
        out.append((m.group(1), "forget"))
    return out


def answer_pending(idea, call_tool, log, lookup, forget, sleep=time.sleep):
    """Apply answers in this prompt. Returns None (no answers: run the prompt as a design),
    {'idea': prompt to resume} or {'message': follow-up question}."""
    pend = _load_pending()
    parts = (pend or {}).get("parts") or []
    names = [p["mpn"] for p in parts]
    answers = []                                         # (part dict or None, mpn, option)
    short, forgot = len(idea.strip()) < 1500 and "|---" not in idea, []       # plan-fix v1.16: a reply, not a new brief
    places = {p["ref"].upper(): p["mpn"] for p in parts if p.get("ref")}
    if parts and not short:
        names = [n for n in names if not refs.is_ref(n)]
    if parts and short and re.fullmatch(r"\s*(?:cancel|stop|forget it|never ?mind|abort)[\s.!]*", idea, re.I):
        os.remove(PENDING)
        return {"message": "OK, I dropped that board and its part questions. Nothing was designed."}
    said = refs.read_answers(idea, names + list(places)) if parts and short else []
    said = [(places.get(k.upper(), k), v) for k, v in said]
    have = {k.upper() for k, _v in said}
    if parts and not short and not names:
        asked = []
    else:
        asked = [(places.get(k.upper(), k), v) for k, v in directives(idea, names + (list(places) if short else []) if parts else [])]
    for mpn, text in said + [x for x in asked if x[0].upper() not in have]:
        if text.lower() == "forget":
            forgot.append(mpn)
            log(f"[parts] {mpn}: earlier answer {'forgotten' if forget_answer(mpn) else 'not found'}")
            continue
        part = next((p for p in parts if p["mpn"].upper() == mpn.upper()), None)
        o = parse_answer(text, part["options"] if part else [])
        if o:
            answers.append((part, mpn, o))
    if parts and not answers and len(idea.strip()) < 200:     # bare reply: numbers or one answer
        nums = [int(x) for x in re.findall(r"\b\d{1,2}\b", idea)] if re.fullmatch(r"[\d\s,;and]+", idea.strip()) else []
        if nums:
            for n in nums:
                for p in parts:
                    o = next((o for o in p["options"] if o.get("n") == n), None)
                    if o:
                        answers.append((p, p["mpn"], o))
        else:
            o = parse_answer(refs.tidy(idea), parts[0]["options"]) if len(parts) == 1 else None      # plan-fix v1.16
            if o:
                answers.append((parts[0], parts[0]["mpn"], o))
    if not answers:
        if short and forgot:                             # plan-fix v1.16: a reply is never designed as if it were a board
            return {"message": f"Forgotten: {', '.join(forgot)}. I'll ask again when a board needs it."}
        if parts and len(idea.strip()) < 300 and not refs.NEW_BOARD.search(idea):
            return {"message": "I couldn't read a part answer in that, so nothing changed. Still open:\n\n"
                               + open_questions(pend, parts) + "\n\n" + REPLY_HELP
                               + "\nTo change the board itself, change the brief and send it again. To drop this board, reply  cancel."}
        return None
    if not parts:                                        # directives in a new design prompt: remember, then design
        for _p, mpn, o in answers:
            _remember_choice(mpn, o, log)
        return None
    msgs, still = [], []
    done = set()
    for part, mpn, o in answers:
        if part is None or mpn.upper() in done:
            if part is None:
                _remember_choice(mpn, o, log)
            continue
        done.add(mpn.upper())
        act = o["action"]
        log(f"[parts] answer for {mpn}: {act} {o.get('to') or o.get('footprint') or o.get('dims') or o.get('pins') or ''}")
        if act in ("swap", "skip", "use"):
            if act == "use" and not o.get("to"):
                msgs.append(f"{mpn}: which part number? reply  {mpn}: use <part number>")
                still.append(part)
                continue
            val = _remember_choice(mpn, o, log)
            ans = _load_answers(pend.get("rdir"))
            ans[mpn.upper()] = val
            _save_answers(pend.get("rdir"), ans)
            continue
        if refs.is_ref(mpn):                             # plan-fix v1.16: nothing to fetch or approve for a place
            msgs.append(f"{mpn}: I need its part number first. Reply  {mpn}: use <part number>")
            still.append(part)
            continue
        if act == "datasheet" and not o.get("to"):
            msgs.append(f"{mpn}: send the link, like this:  {part.get('ref') or mpn}: datasheet https://...")
            still.append(part)
            continue
        if not part.get("job"):                          # no earlier job on cnat (e.g. it never started): make one
            first = make_one(mpn, [], call_tool, log, sleep=sleep)
            if first.get("status") == "saved" or act == "retry":
                if first.get("status") == "saved":
                    log(f"[parts] {mpn}: saved as {first.get('symbol')} / {first.get('footprint')}")
                else:
                    still.append({"mpn": mpn, "result": first})
                continue
            part = dict(part, job=first.get("job"))
            if not part["job"]:
                msgs.append(f"{mpn}: cnat did not start a job - {'; '.join(first.get('errors') or [])}")
                still.append({"mpn": mpn, "result": first})
                continue
        args = {"job": part.get("job"), "action": "dims" if act == "dims" else act, "dims": o.get("dims", ""),
                "to": o.get("to", ""), "footprint": o.get("footprint", ""), "pins": o.get("pins", "")}
        r = _call(call_tool, "review_part", args)
        if r.get("error"):
            msgs.append(f"{mpn}: that answer didn't work - {r['error']}")
            still.append(part)
            continue
        t0, st = time.time(), {}
        while time.time() - t0 < JOB_TIMEOUT_S:
            sleep(POLL_S)
            st = _call(call_tool, "make_part_status", {"job": r["job"]})
            if st.get("status") == "done" or st.get("error"):
                break
        res = st.get("result") or {"mpn": mpn, "status": "failed", "errors": [st.get("error") or "job did not finish"]}
        if res.get("status") == "saved":
            t1 = time.time()
            while time.time() - t1 < INDEX_WAIT_S:
                forget(mpn)
                if lookup(mpn)[0] == "exact":
                    break
                sleep(POLL_S)
            log(f"[parts] {mpn}: saved as {res.get('symbol')} / {res.get('footprint')}")
            continue
        res["job"] = r["job"]
        still.append({"mpn": mpn, "result": res})
    rest = [p for p in parts if p["mpn"].upper() not in done]                 # plan-fix v1.16: ask for the rest at once
    if rest and not still and not msgs:
        got = ", ".join(f"{(_p or {}).get('ref') or m}: " + ({"skip": "left out", "use": "use " + str(o.get("to")), "swap": "use " + str(o.get("to"))}
                                    .get(o["action"], "done, it is in the libraries now")) for _p, m, o in answers)
        pend.update(parts=rest, time=time.time())
        body = open_questions(pend, rest)
        _write_pending(pend)
        return {"message": f"Noted - {got}.\n\n{len(rest)} part{'s' if len(rest) > 1 else ''} still need"
                           f"{'' if len(rest) > 1 else 's'} an answer before I can design:\n\n{body}\n\n{REPLY_HELP}"}
    if still or msgs:                                    # ask again: parts not saved yet + parts not answered
        blocks, newparts, n = [], [], 1
        for x in still:
            if "result" in x:
                text, opts = question_for(x["result"], start=n)
                newparts.append({"mpn": x["mpn"], "job": x["result"].get("job"), "options": opts})
            else:
                opts = x["options"]
                for o in opts:
                    o["n"] = n + opts.index(o)
                text = f"{x['mpn']}:\n" + "\n".join(f"  {o['n']}. {o['label']}" for o in opts)
                newparts.append(x)
            n += len(opts)
            blocks.append(text)
        for p in parts:
            if p["mpn"].upper() not in done:
                for i, o in enumerate(p["options"]):
                    o["n"] = n + i
                n += len(p["options"])
                blocks.append(f"{p['mpn']}:\n" + "\n".join(f"  {o['n']}. {o['label']}" for o in p["options"]))
                newparts.append(p)
        pend.update(parts=newparts, time=time.time())
        _write_pending(pend)
        return {"message": "\n".join(msgs + ([""] if msgs else []) + ["\n\n".join(blocks), "", REPLY_HELP])}
    os.remove(PENDING)                                   # parts not answered are asked about again by the run
    log("[parts] answers applied - resuming the run")
    return {"idea": pend["idea"]}


def open_questions(pend, parts):
    """The questions of these parts again, numbered from 1 (plan-fix v1.16)."""
    n, out = 1, []
    for p in parts:
        head = (p.get("text") or p["mpn"] + ":").splitlines()[0]
        tail = [x for x in (p.get("text") or "").splitlines() if x.strip().startswith("(details:")]
        lines = [head]
        for o in p["options"]:
            o["n"] = n
            lines.append(f"  {n}. {o['label']}")
            n += 1
        out.append("\n".join(lines + tail))
    if pend.get("parts") is not None:
        pend["parts"] = parts
        _write_pending(pend)
    return "\n\n".join(out)


def _remember_choice(mpn, o, log):
    act = o["action"]
    val = "" if act == "skip" else (o.get("to") if act == "swap" else "=" + (o.get("to") or "")) \
        if act in ("swap", "skip", "use") else None
    if val is not None:
        remember(mpn, val)
        log(f"[parts] {mpn}: will {_say(val)}" + ("" if refs.is_ref(mpn) else " (remembered)"))   # plan-fix v1.16
    return val


def question_for_pending(pend):
    return "\n".join(f"  {o['n']}. {o['label']}" for p in pend.get("parts") or [] for o in p["options"]) + \
        "\n\n" + REPLY_HELP


# ------------------------------------------------------------------ v1.6: library matches must be the same part
def symbol_matches(mpn, sym):
    """Is library symbol `sym` (name only) really part `mpn`?
    Exact / '_MPN' names, or the symbol name (KiCad 'x' = any one character) matching the start of the MPN with
    the rest being only suffix letters: STM32G031G8Ux ~ STM32G031G8U6, BQ24075RGT ~ BQ24075RGTR, DRV8837 ~
    DRV8837DSGR. Not: LIS2DH vs LIS2DH12TR (rest starts with a digit), LSM6DS3 vs LSM6DSOXTR, CH32V003FxPx vs
    CH32V003F4U6 (P vs U: other package), LTC3105xDD vs LTC3108EDE."""
    m, s = mpn.strip().upper(), sym.strip().upper()
    if not m or not s:
        return False
    if s == m or s.endswith("_" + m) or f"_{m}_" in s or (len(m) >= 6 and m in s):
        return True
    if len(s) > len(m):                                    # symbol more specific than the MPN: MPN must prefix it
        return s.startswith(m) and not s[len(m)].isdigit()
    for i, c in enumerate(s):
        if c != m[i] and not (c == "X" and sym.strip()[i] == "x"):
            return False
    rest = m[len(s):]
    return not rest or not rest[0].isdigit()


def validate_lookup(name, res):
    """Wraps the planner's lookup_part result: a library symbol that is another part becomes MISSING."""
    status, sym, note = res
    if status == "missing" or " " in name.strip() or ":" not in (sym or ""):
        return res
    if symbol_matches(name, sym.split(":", 1)[1]):
        return res
    from . import brief_plan                               # plan-fix v1.6.5: the brief's parts table decides, also when it
    if brief_plan.table_symbol(name) == sym:               # draws a chip without a library symbol as a plain Conn_01xNN
        return res
    return ("missing", "", f"library symbol {sym} is a different part or package")


# ------------------------------------------------------------------ v1.9: pick real parts for functions named without a part number
# The planner leaves out part numbers the user didn't give ("80V sync buck 5V 2A") and describes them by function.
# Here code reads the function and its specs from the module, asks cnat's find_parts (DigiKey catalogue, every spec
# checked against DigiKey's parameters by code) for real in-stock parts, prefers one already in the libraries, else
# makes the best candidates in turn until one passes every check. The model never picks or invents the part.
PICK_TRIES = int(os.environ.get("KICAD_AGENT_PICK_TRIES", "3"))
LIB_MARGIN = 6.0           # score points (about $3, or a non-sync part) a library part may lose by and still be reused
DEFAULT_IOUT = 1.0
_KIND_RE = re.compile(r"\b(buck[\s\-]*boost|buck|step[\s\-]*down|boost|step[\s\-]*up|ldo|linear\s+regulator)\b", re.I)
_V_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s?V(\d+)?(?![A-Za-z_])")
_A_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s?(m?)A(?![A-Za-z_])")
_CELLS_RE = re.compile(r"\b(\d{1,2})\s?S\s?(?:-|–|—|~|to)\s?(\d{1,2})\s?S\b|\b(\d{1,2})\s?S\b(?=\s*(?:li|lipo|battery|pack|bat))", re.I)
_PKG_WORDS = re.compile(r"^(SOIC|QFN|DFN|SOT|TSOT|TSSOP|MSOP|SSOP|SON|VSON|WSON|QFP|LQFP|TQFP|BGA|TO|DPAK|SOD|SMA|SMB|SMC|HSOIC)", re.I)
_MPN_RE = re.compile(r"\b[A-Z]{2,}[A-Z0-9\-]*\d[A-Z0-9\-#+/]*\b")


def _kind(word):
    w = re.sub(r"[\s\-]+", "", word.lower())
    return {"buckboost": "buckboost", "buck": "buck", "stepdown": "buck", "boost": "boost", "stepup": "boost",
            "ldo": "ldo", "linearregulator": "ldo"}[w]


def parse_need(text, vin_hint=None):
    """'80V Sync Buck 5V 2A' -> {kind: buck, sync: True, vin_max: 80, vout: 5, iout: 2}. vin_max is the input rating
    the part needs: a voltage the text names as the converter's (80V buck), or the battery / input range + 20 %."""
    m = _KIND_RE.search(text or "")
    if not m:
        return None
    kind = _kind(m.group(1))
    volts = [float(f"{a}.{b}") if b and "." not in a else float(a) for a, b in _V_RE.findall(text)]
    amps = [float(a) * (1e-3 if mm else 1) for a, mm in _A_RE.findall(text)]
    cells = None
    for c in _CELLS_RE.finditer(text):
        cells = max(int(x) for x in c.groups() if x)
    need = {"kind": kind, "sync": bool(re.search(r"\bsync", text, re.I)) and kind != "ldo",
            "iout": max(amps) if amps else DEFAULT_IOUT, "iout_given": bool(amps), "vin_max": None, "vout": None,
            "text": " ".join(text.split())[:120]}
    derived = [cells * 4.2 * 1.2] if cells else []
    if vin_hint:
        derived.append(float(vin_hint) * 1.2)
    if kind == "boost":
        if len(volts) >= 2:
            need["vin_max"], need["vout"] = min(volts), max(volts)
        elif volts:
            need["vout"] = volts[0]
            need["vin_max"] = max(derived) / 1.2 if derived else None
    else:
        if len(volts) >= 2:
            vin, rest = max(volts), sorted(volts)
            rest.remove(vin)
            need["vin_max"], need["vout"] = vin, rest[0]
        elif volts:
            need["vout"] = volts[0]
        if derived and (need["vin_max"] is None or max(derived) > need["vin_max"]):
            need["vin_max"] = round(max(derived), 1)
        if need["vin_max"] is not None and need["vout"] is not None and need["vout"] >= need["vin_max"]:
            need["vin_max"] = None                       # can't be a step-down from that
    return need


def need_key(n):
    return (f"PICK:{n['kind']}{'-sync' if n.get('sync') else ''}:{n['vin_max']:g}V:{n.get('vout') or 0:g}V:"
            f"{n['iout']:g}A")


def _covered(clause, parts):
    """The clause already names a part number (from the plan's parts or written in the text)."""
    up = clause.upper()
    if any(p and p.upper() in up for p in parts):
        return True
    for t in _MPN_RE.findall(up):
        if "_" in t or re.fullmatch(r"\d+V\d*", t) or _PKG_WORDS.match(t):
            continue
        return True
    return False


def module_needs(m, vin_hint=None):
    """[(clause, need)] for every converter the module describes by function only."""
    text = m.get("prompt") or ""
    clauses = []
    for c in re.split(r"[.;\n]+", text):
        hits = list(_KIND_RE.finditer(c))
        start = 0
        for i in range(1, len(hits)):                  # 'buck to 3V3 and buck to 3V6' -> two clauses
            cut = max(c.rfind(",", start, hits[i].start()), c.lower().rfind(" and ", start, hits[i].start()))
            if cut > start:
                clauses.append(c[start:cut])
                start = cut + 1
        clauses.append(c[start:])
    clauses = [re.sub(r"^(?:and|then|plus)\s+", "", c.strip(" ,"), flags=re.I) for c in clauses if _KIND_RE.search(c)]
    clauses = [re.sub(r"^[A-Za-z][\w /&-]{0,24}:\s*(?=.*" + _KIND_RE.pattern[2:-2] + ")", "", c, flags=re.I)
               for c in clauses]                            # 'Power: 80V Sync Buck 5V 2A' -> '80V Sync Buck 5V 2A'

    if not clauses:                                    # the module name says it: '80V-SYNC-BUCK-5V-2A'
        nm = (m.get("name") or "").replace("-", " ").replace("_", " ")
        nm = re.sub(r"(\d)\s+(\d)", r"\1.\2", nm)          # '3 3V' would be odd; keep '3V3'
        if _KIND_RE.search(nm):
            clauses = [nm]
    out = []
    for c in clauses:
        if _covered(c, m.get("parts") or []):
            continue
        n = parse_need(c, vin_hint)
        if n:
            out.append((c, n))
    return out


def _say_need(n):
    s = {"buck": "buck", "boost": "boost", "buckboost": "buck-boost", "ldo": "LDO"}[n["kind"]]
    if n.get("sync"):
        s = "synchronous " + s
    vin = f"{n['vin_max']:g} V" if n.get("vin_max") else "? V"
    vout = f"{n['vout']:g} V" if n.get("vout") else "? V"
    return f"{s}, input rated >= {vin}, {vout} out, >= {n['iout']:g} A" + ("" if n.get("iout_given") else " (no current given: 1 A assumed)")


def _fill_from_prompt(need, asked):
    """The planner rewrites module prompts and can drop what you wrote ('80V', 'sync', '2A'). Take those from the
    converter in your own prompt with the same kind and output voltage."""
    for a in asked:
        if a["kind"] != need["kind"] or not a.get("vout") or not need.get("vout") \
                or abs(a["vout"] - need["vout"]) > 0.011 * a["vout"]:
            continue
        if a.get("vin_max") and (need.get("vin_max") is None or a["vin_max"] > need["vin_max"]):
            need["vin_max"] = a["vin_max"]
        need["sync"] = need["sync"] or a["sync"]
        if a.get("iout_given") and (not need.get("iout_given") or a["iout"] > need["iout"]):
            need["iout"], need["iout_given"] = a["iout"], True
        return need
    return need


def _override(mpn):
    """Your earlier answer about a picked part: 'skip X' = pick another, 'use Y for X' = Y."""
    v = load_global().get(mpn.upper())
    if not v:
        return None
    to = v.get("to")
    return "" if to == "" else to[1:] if to.startswith("=") else to.split(":", 1)[1]


def pick_parts(p, idea, rdir, log, call_tool, lookup, forget, sleep=time.sleep, vin_hint=None):
    """Fill in parts the plan describes by function. Changes p in place.
    Returns {changed, md (report), note (text for a one-module design), stop (message when nothing fits)}."""
    rows, notes, problems, changed = [], [], [], False
    asked = [n for _c, n in module_needs({"name": "", "prompt": idea or "", "parts": []}, vin_hint)]
    for m in p.get("modules", []):
        picked = m.setdefault("picked", {})
        for clause, need in module_needs(m, vin_hint):
            _fill_from_prompt(need, asked)
            if need["vin_max"] is None or need["vout"] is None:
                problems.append(f"{m['name']}: '{clause}' - give the input voltage and output voltage "
                                f"(e.g. '48V sync buck 5V 2A'), or the part number")
                continue
            key = need_key(need)
            if key in picked:
                continue
            log(f"[pick] {m['name']}: '{clause}' needs a {_say_need(need)}")
            cands, how, excluded = [], "", set()
            rem = (load_global().get(key) or {}).get("to", "")
            if rem.startswith("="):
                cands.append({"mpn": rem[1:], "why": ["your earlier pick"], "remembered": True})
            r = _call(call_tool, "find_parts", {"kind": need["kind"], "vin_max": need["vin_max"], "vout": need["vout"],
                                                "iout": need["iout"], "sync": need["sync"], "n": 8}, sleep=sleep, log=log)
            if r.get("error"):
                log(f"[pick] DigiKey search failed: {r['error'][:200]}")
                if not cands:
                    problems.append(f"{m['name']}: no part number for the {_say_need(need)} and the DigiKey search "
                                    f"failed ({r['error'][:160]}) - name the part in the prompt")
                    continue
            else:
                how = f"DigiKey: {r.get('searched', '?')} searched, {r.get('passed', '?')} pass every spec check"
                log(f"[pick] {how}")
                cands += [c for c in r.get("candidates") or [] if c["mpn"].upper() not in {x["mpn"].upper() for x in cands}]
            # your answers about candidates: 'skip X' excludes it, 'use Y for X' puts Y in its place
            final = []
            for c in cands:
                o = _override(c["mpn"])
                if o == "":
                    excluded.add(c["mpn"])
                    continue
                if o:
                    c = {"mpn": o, "why": [f"your answer: use {o} for {c['mpn']}"], "remembered": True}
                if c["mpn"].upper() not in {x["mpn"].upper() for x in final}:
                    final.append(c)
            if not final:
                problems.append(f"{m['name']}: no in-stock part passes every check for the {_say_need(need)}"
                                + (f" ({how})" if how else "") + " - name the part in the prompt")
                continue
            inlib = [c for c in final if lookup(c["mpn"])[0] == "exact"]
            best = min((c["score"] for c in final if c.get("score") is not None), default=None)
            inlib = [c for c in inlib if c.get("remembered") or best is None or c.get("score") is None
                     or c["score"] <= best + LIB_MARGIN]   # reuse a library part only if it's nearly as good a fit
            order = (inlib[:1] if inlib else []) + [c for c in final if c not in inlib][:PICK_TRIES]
            chosen, tried = None, []
            for c in order:
                if c in inlib:
                    chosen = c
                    log(f"[pick] {c['mpn']}: already in your libraries")
                    break
                log(f"[pick] trying {c['mpn']} ({c.get('mfr', '')} {c.get('package', '')}): {', '.join(c.get('why') or [])}")
                still, res, _md, _sw = make_missing([(c["mpn"], m["name"], [])], rdir, log, call_tool, lookup, forget,
                                                    sleep)
                if not still:
                    chosen = c
                    break
                rr = res[0] if res else {}
                tried.append((c["mpn"], (rr.get("errors") or (rr.get("summary") or {}).get("errors")
                                         or (rr.get("summary") or {}).get("warnings") or [rr.get("status", "?")])[0]))
            if chosen is None:                         # none passed by itself: the normal question will ask about the first
                chosen = order[0]
                log(f"[pick] no candidate passed every check by itself; asking about {chosen['mpn']}")
            mpn = chosen["mpn"]
            if mpn.upper() not in {x.upper() for x in m.setdefault("parts", [])}:
                m["parts"].append(mpn)
            m["prompt"] = (m.get("prompt") or "").rstrip() + \
                f" Use {mpn} as the {_say_need(need).split(',')[0]} ({clause})."
            notes.append(f"Use {mpn} for the {clause}.")
            picked[key] = mpn
            remember(key, "=" + mpn)
            changed = True
            alts = [c["mpn"] for c in final if c["mpn"] != mpn][:4]
            rows.append((m["name"], clause, _say_need(need), mpn, chosen, alts, tried, how))
            log(f"[pick] {m['name']}: {mpn}" + (f" (alternatives: {', '.join(alts)})" if alts else ""))
    md = picks_md(rows) if rows else ""
    stop = ""
    if problems:
        stop = "\n".join(["Stopped: some parts are only described by function and no real part could be picked:", ""]
                         + [f"- {x}" for x in problems]
                         + ["", "Add the part number to the prompt (e.g. '80V sync buck 5V 2A using LMR38020'), "
                            "or give the missing voltages, and run it again."])
    return {"changed": changed, "md": md, "note": " ".join(notes), "stop": stop}


def picks_md(rows):
    out = ["# Picked parts (part_maker)", "",
           "These modules named a function without a part number. Candidates come from DigiKey (active, in stock); "
           "every spec below was checked by code against DigiKey's parameters. Check the choice before ordering.", ""]
    for mod, clause, need, mpn, c, alts, tried, how in rows:
        out += [f"## {mod}: {mpn}", f"- Asked for: {clause}", f"- Needs: {need}",
                f"- Picked: {mpn} {c.get('mfr', '')} {c.get('package', '')} - {', '.join(c.get('why') or [])}"]
        if c.get("stock") is not None and not c.get("remembered"):
            out.append(f"- DigiKey stock {c.get('stock')}, {('$%.2f' % c['price']) if c.get('price') else 'price n/a'}"
                       + (f", datasheet {c['datasheet']}" if c.get("datasheet") else ""))
        for t, why in tried:
            out.append(f"- Tried first: {t} - {why}")
        if alts:
            out.append(f"- Other parts that pass: {', '.join(alts)}")
        if how:
            out.append(f"- Search: {how}")
        out.append(f"- To change it: 'use <part number> for {mpn}' (remembered), or 'skip {mpn}' to take the next one.")
        out.append("")
    return "\n".join(out)
