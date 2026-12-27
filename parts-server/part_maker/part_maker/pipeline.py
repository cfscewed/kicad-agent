"""One call: datasheet PDF (+ footprint) -> pins, symbol text, checks, report. No saving here.

Used by the planner part-making step (through the ClusterHub adapter) and by the MPN portal.
"""
import re

from . import extract, kicad_read, symbol_gen, checks as ck, report, package as pkgmod, fpbuild
from .pintable import Pin, remap_exposed_pad, classify, fix_lookalike_names

EP_NOTE_RE = re.compile(r"(exposed|thermal|ground)\s*(die\s*)?(attach\s*)?pad[^.\n]{0,120}?\b(GND|ground)\b|"
                        r"\b(GND|ground)\b[^.\n]{0,80}?(exposed|thermal)\s*pad", re.I)


def make_part(name, pdf_path, footprint=None, footprint_ref="", package="", pages=None, ask_llm=None,
              lib="Powell_Auto", datasheet_ref="", description="", keywords="", mpn="", manufacturer="",
              auto_footprint=False, std_roots=None, fp_lib="", fp_exists=None, lcsc_lookup=None,
              pins_override=None, dims_override=None):
    """footprint: path/text of a .kicad_mod (or None). footprint_ref: 'Lib:Name' written into the symbol.
    auto_footprint: with no footprint given: "ipc" (or True) builds the part's own IPC-7351B footprint from the
    datasheet package (cross-checked with LCSC); "std" picks the KiCad standard footprint.
    fp_exists(ref) -> path of an existing footprint with that Lib:Name (reuse if identical, else rename).
    pins_override: [{number, name, type}] edited on the review card (replaces the extracted table).
    dims_override: package dimensions entered on the review card (see fpbuild.build)."""
    ex = extract.extract_pins(pdf_path, pages=pages, package=package or footprint_ref, ask_llm=ask_llm)
    pins = ex["pins"]
    problems = list(ex["problems"])
    if pins_override:
        pins = _pins_from_rows(pins_override, ex)
        problems.append(f"pin table edited on the review card ({len(pins)} pins)")
    ds_text = "\n".join(ex["page_text"].values())

    # identical rows twice (e.g. table repeated on a continuation page) -> keep one
    seen, uniq = set(), []
    for p in pins:
        k = (p.number, p.name.upper())
        if k in seen:
            problems.append(f"pin {p.number} {p.name} listed twice - kept once")
            continue
        seen.add(k)
        uniq.append(p)
    pins = uniq

    fixes = fix_lookalike_names(pins, ds_text)
    fp_match, fb = None, None
    if not footprint and auto_footprint in (True, "ipc") and pins:
        ep_rows = [p for p in pins if p.number in ("0", "EP", "EPAD", "PAD") or p.ds_number in ("0", "EP", "EPAD", "PAD")]
        has_ep = bool(ep_rows) or bool(EP_NOTE_RE.search(ds_text))
        n_pins = len({p.number for p in pins} - {p.number for p in ep_rows})
        kw = {"lookup": lcsc_lookup} if lcsc_lookup else {}
        fb = fpbuild.build(mpn or name, pkgmod.full_text(pdf_path), n_pins, has_ep, lib=fp_lib or lib,
                           std_roots=std_roots, overrides=dims_override, **kw)
        if fb.get("text"):
            fb["reused"] = False
            if fp_exists:
                old = fp_exists(fb["ref"])
                if old:
                    a = kicad_read.footprint_pads(fb["text"])["pads"]
                    b = kicad_read.footprint_pads(old)["pads"]
                    same = a.keys() == b.keys() and all(
                        max(abs(a[k][q] - b[k][q]) for q in ("x", "y", "w", "h")) < 0.006 for k in a)
                    if same:
                        fb["reused"] = True
                    else:
                        new_name = fb["name"] + "_" + re.sub(r"[^A-Za-z0-9]", "", mpn or name)
                        fb["text"] = fb["text"].replace(fb["name"], new_name)
                        problems.append(f"{fb['ref']} exists with other lands - this one is {new_name}")
                        fb["name"], fb["ref"] = new_name, fb["ref"].split(":")[0] + ":" + new_name
            footprint, footprint_ref = fb["text"], fb["ref"]
    if not footprint and auto_footprint == "std" and pins:
        ep_rows = [p for p in pins if p.number in ("0", "EP", "EPAD", "PAD")]
        has_ep = bool(ep_rows) or bool(EP_NOTE_RE.search(ds_text))
        n_pins = len({p.number for p in pins} - {p.number for p in ep_rows})
        fp_match = pkgmod.choose_footprint(pdf_path, n_pins, has_ep, roots=std_roots)
        if fp_match["status"] == "exact":
            footprint = fp_match["footprint"]["path"]
            footprint_ref = f"{fp_match['footprint']['lib']}:{fp_match['footprint']['name']}"
            problems.append(f"footprint {footprint_ref} chosen from the package ({fp_match['reason']})")
    fp = kicad_read.footprint_pads(footprint) if footprint else None
    ep = fp["ep"] if fp else None
    remap_exposed_pad(pins, ep)
    if ep and not any(p.number == ep for p in pins):
        m = EP_NOTE_RE.search(ds_text)
        if m:
            p = Pin(number=ep, name="GND", ds_type="", description="exposed pad", page=ex["pages"][0] if ex["pages"] else 0,
                    ds_number="EP")
            p.notes.append(f"exposed pad from datasheet note: '{m.group(0)[:90]}'")
            classify(p)
            p.type, p.role = "power_in", "ground"
            pins.append(p)
    if not pins:
        res = {"name": name, "pins": [], "symbol": "", "checks": [ck._c("pins_present", False, "no pins extracted")],
               "datasheet": datasheet_ref or pdf_path, "pages": ex["pages"], "footprint": footprint_ref, "lib": lib,
               "mapping": ex["mapping"], "extraction_confidence": ex["confidence"], "extract_problems": problems,
               "page_candidates": ex.get("candidates", [])}
        res["summary"] = ck.summarize(res["checks"], "low")
        res["report"] = report.part_report(res)
        return res

    sym, lay = symbol_gen.make_symbol(name, pins, footprint=footprint_ref, datasheet=datasheet_ref,
                                      description=description, keywords=keywords, mpn=mpn or name,
                                      manufacturer=manufacturer)
    back = kicad_read.symbol_pins(symbol_gen.wrap_lib([sym]), name)
    checks = ck.run_checks(pins, ds_text=ds_text, footprint=fp, package=package, symbol_pins=back)
    checks.append(ck._c("name_corrections", not fixes, "; ".join(fixes) if fixes else "none", severity="warn"))
    if pins_override:                                  # your edits win over the datasheet text check
        for c in checks:
            if c["id"] in ("numbers_in_datasheet", "names_in_datasheet") and not c["ok"]:
                c["severity"] = "warn"
                c["detail"] += " (pin table edited on the review card)"
    if fb is not None:
        f = fb.get("facts") or {}
        if fb.get("text"):
            srcs = "; ".join(f"{k}: {v}" for k, v in fb["sources"].items())
            checks.append(ck._c("footprint_ipc", fb["status"] == "confident",
                                f"{fb['ref']} built to IPC-7351B density {fb.get('density')} "
                                f"({'reused identical existing footprint' if fb.get('reused') else 'new'}); "
                                f"{fb['status']}. Sources - {srcs}", severity="warn"))
            for cid, okk, det in fb["checks"]:
                checks.append(ck._c(cid, okk, det, severity="warn"))
            for n in fb.get("notes") or []:
                checks.append(ck._c("ipc_adjustment", True, n, severity="warn"))
        else:
            checks.append(ck._c("footprint_ipc", False, f"IPC footprint not built: {fb.get('reason')}"))
    if fp_match is not None:
        f = fp_match["facts"]
        desc = (f"{f['family']}-{f['pins']}{' +EP' if f['ep'] else ''} body {f['body']} pitch {f['pitch']} "
                f"EP {f['ep_size']}: {fp_match['reason']}")
        checks.append(ck._c("footprint_from_package", fp_match["status"] == "exact",
                            desc + ("" if fp_match["status"] == "exact" else
                                    f" -> candidates: {fp_match['candidates'] or 'none'}")))
    res = {"name": name, "pins": pins, "symbol": sym, "layout": lay, "checks": checks,
           "datasheet": datasheet_ref or pdf_path, "pages": ex["pages"], "footprint": footprint_ref, "lib": lib,
           "mapping": ex["mapping"], "header": ex.get("header"), "extraction_confidence": ex["confidence"],
           "extract_problems": problems, "page_candidates": ex.get("candidates", []),
           "footprint_match": ({k: v for k, v in fp_match.items() if k != "footprint"} if fp_match else None),
           "footprint_build": ({k: v for k, v in fb.items() if k not in ("text", "info")} if fb else None),
           "footprint_text": fb["text"] if fb and fb.get("text") and not fb.get("reused") else ""}
    res["summary"] = ck.summarize(checks, ex["confidence"])
    res["report"] = report.part_report(res)
    return res


def to_json(res):
    """JSON-safe copy (for the dashboard card / portal API)."""
    out = {k: v for k, v in res.items() if k != "pins"}
    out["pins"] = [p.to_dict() for p in res.get("pins", [])]
    return out


def _pins_from_rows(rows, ex):
    from .pintable import KICAD_TYPES, GROUND_RE, NC_NAME_RE, EP_NUMBER_RE
    pages = {p.number: p.page for p in ex.get("pins", [])}
    out = []
    for r in rows:
        num, nm = str(r.get("number", "")).strip(), str(r.get("name", "")).strip()
        if not num or not nm:
            continue
        p = Pin(number=num, name=nm, ds_type=str(r.get("ds_type", "")), description=str(r.get("description", "")),
                page=pages.get(num, 0), ds_number=str(r.get("ds_number") or num))
        t = str(r.get("type", "")).strip()
        if t in KICAD_TYPES:
            p.type = t
            p.role = ("ground" if GROUND_RE.match(nm) or EP_NUMBER_RE.match(p.ds_number) else "power") \
                if t in ("power_in", "power_out") else \
                {"input": "input", "output": "output", "bidirectional": "bidir", "tri_state": "output",
                 "open_collector": "output", "open_emitter": "output", "passive": "passive",
                 "no_connect": "nc"}.get(t, "other")
            if NC_NAME_RE.match(nm) and t == "no_connect":
                p.role = "nc"
        else:
            classify(p)
        p.notes.append("from the review card")
        out.append(p)
    return out
