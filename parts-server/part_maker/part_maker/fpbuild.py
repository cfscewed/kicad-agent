"""Build the part's own IPC-7351B footprint and cross-check it.

Dimensions, best source first (each one is recorded in the report):
  body D/E      datasheet dimension table  > datasheet text "4x4mm" (JEDEC +-0.10 tolerance)
  pitch e       datasheet table / text     > LCSC land pattern
  b, L          datasheet table            > JEDEC MO-220 typical for the pitch
  EP D2/E2      datasheet table / text     > LCSC land pattern (EP land size, +-0.10)
  pads per side LCSC land pattern          > square QFN n/4, DFN n/2
Cross-check against the LCSC/EasyEDA land pattern of the same part number: pad count, pitch, pads per side,
exposed pad within 0.25 mm, outer land span within 0.35 mm, and pad k in the same place (numbering).
'confident' = every check agrees (or every dimension came from a datasheet table); otherwise 'review'.
The KiCad standard footprint with the same body/pitch/EP is compared for information and gives the 3D model.
"""
import re

from . import ipc7351, lcsc as lcsc_mod, package

JEDEC_TERM = {0.35: ((0.13, 0.18, 0.23), (0.25, 0.35, 0.45)), 0.4: ((0.15, 0.20, 0.25), (0.30, 0.40, 0.50)),
              0.5: ((0.18, 0.25, 0.30), (0.30, 0.40, 0.50)), 0.65: ((0.25, 0.30, 0.35), (0.30, 0.40, 0.50)),
              0.8: ((0.25, 0.30, 0.35), (0.30, 0.40, 0.50))}
BODY_TOL, EP_TOL = 0.10, 0.10
NO_LEAD = {"QFN", "DFN", "SON"}
GULL_QFP = {"LQFP", "TQFP", "QFP"}
GULL_SO = {"SOIC", "SOP", "TSSOP", "MSOP", "VSSOP", "SSOP"}
# JEDEC typical terminals for gull-wing pitches (MS-026 QFP, MS-012 SOIC, MO-153 TSSOP, MO-187 MSOP)
JEDEC_GULL = {0.4: ((0.13, 0.18, 0.23), (0.45, 0.6, 0.75)), 0.5: ((0.17, 0.22, 0.27), (0.45, 0.6, 0.75)),
              0.65: ((0.19, 0.245, 0.30), (0.45, 0.6, 0.75)), 0.8: ((0.30, 0.37, 0.45), (0.45, 0.6, 0.75)),
              1.27: ((0.31, 0.41, 0.51), (0.40, 0.835, 1.27))}
SO_SPAN = {3.9: 6.0, 4.4: 6.4, 3.0: 4.9, 5.3: 7.8, 7.5: 10.3}   # body width -> lead span (JEDEC)
DIM_ROW = re.compile(r"(?<![A-Za-z0-9])(D2|E2|D1|E1|D|E|b|L|e)(?:\(\d+\.?\))*\s+(\d{1,2}\.\d{1,3})"
                     r"(?:\s+(\d{1,2}\.\d{1,3}))?(?:\s+(\d{1,2}\.\d{1,3}))?(\s*BSC)?")


def dims_from_text(pages, want=""):
    """Package dimension table rows (min nom max) from pages that have at least 4 of D, E, b, L, e, D2, E2.
    want='LQFP64': datasheets with one table per package - use the page that names this package."""
    if want:
        rx = re.compile(re.sub(r"(\d+)$", r"[\\s\\-]?\1(?!\\d)", re.escape(want)), re.I)
        named = [t for t in pages if rx.search(t) and re.search(r"mechanical|dimension|outline|package", t, re.I)]
        if named:
            pages = named
    best = {}
    for t in pages:
        rows = {}
        for m in DIM_ROW.finditer(t):
            vals = [float(v) for v in m.groups()[1:4] if v]
            tri = (vals[0], vals[1], vals[2]) if len(vals) == 3 else (vals[0], vals[0], vals[0]) if len(vals) == 1 \
                else (vals[0], (vals[0] + vals[1]) / 2, vals[1])
            rows.setdefault(m.group(1), tri)
        if len(rows) >= 4 and len(rows) > len(best):
            best = rows
    return best


def _tol(v, t):
    return (round(v - t, 4), v, round(v + t, 4))


def lcsc_lookup(mpn, n_pins_total):
    """LCSC land pattern for the MPN (tries shorter prefixes like the datasheet lookup). {} if none."""
    q = mpn.strip()
    errors = []
    for n in range(len(q), max(3, len(q) - 6), -1):
        try:
            cands = lcsc_mod.jlc_search(q[:n])
        except Exception as e:  # noqa: BLE001 - network: report, don't guess
            errors.append(f"JLCPCB search failed: {type(e).__name__}: {e}")
            break
        cands = [c for c in cands if c["lcsc"]]
        if not cands:
            continue
        pinned = [c for c in cands if re.search(rf"(?<!\d){n_pins_total}(?!\d)", c["package"] or "")] or cands
        for c in pinned[:4]:                       # first candidate with a usable EasyEDA footprint
            try:
                ee = lcsc_mod.easyeda_pads(c["lcsc"])
            except Exception as e:  # noqa: BLE001
                errors.append(f"EasyEDA footprint for {c['lcsc']} failed: {type(e).__name__}: {e}")
                continue
            if ee.get("error"):
                errors.append(ee["error"])
                continue
            return {"part": c, "package": ee["package"], "pads": ee["pads"],
                    "summary": lcsc_mod.land_summary(ee["pads"]), "skipped": errors}
        return {"error": "; ".join(errors), "part": pinned[0]}
    return {"error": "; ".join(errors) or f"{mpn} not found at LCSC/JLCPCB (placeholder listings ignored)"}


def build(mpn, pages, n_pins, has_ep, lib="Powell_Auto", density="B", lookup=lcsc_lookup, std_roots=None,
          overrides=None):
    """pages: datasheet page texts. n_pins: terminals without the EP. Returns dict:
    status 'confident' | 'review' | 'failed', name, text, info, dims, sources, checks [(id, ok, detail)], lcsc, std."""
    facts = package.package_facts(pages, n_pins, has_ep)
    out = {"status": "failed", "facts": facts, "sources": {}, "checks": [], "name": "", "text": ""}
    fam = facts.get("family")
    if fam in GULL_QFP | GULL_SO:
        return build_gull(mpn, pages, n_pins, facts, out, lib, density, lookup, std_roots, overrides)
    if fam not in NO_LEAD:
        out["reason"] = (f"package family {fam or 'not found'}: IPC generator covers QFN/DFN/SON and "
                         f"QFP/SOIC/TSSOP/MSOP so far (datasheet mentions {facts['seen'][:5]})")
        return out
    out["package_pages"] = package.package_pages(pages)
    pkg_pages = [pages[i - 1] for i in out["package_pages"] if 0 < i <= len(pages)]
    table = dims_from_text(pkg_pages, f"{fam}{n_pins}")
    lc = lookup(mpn, n_pins + (1 if has_ep else 0))
    out["lcsc"] = {k: v for k, v in lc.items() if k != "pads"}
    ls = lc.get("summary") or {}
    src, dims = out["sources"], {}
    out["dims"] = dims                                  # partial dims are shown on the review card

    tol_for = {"D": BODY_TOL, "E": BODY_TOL, "D2": EP_TOL, "E2": EP_TOL, "b": 0.05, "L": 0.05, "e": 0.0}
    ov = {k: (tuple(v) if isinstance(v, (list, tuple)) else _tol(float(v), tol_for.get(k, 0.0)))
          for k, v in (overrides or {}).items() if v not in (None, "")}

    def pick(key, table_key, text_val, lcsc_val, tol, label):
        if key in ov:
            dims[key] = ov[key]
            src[key] = "entered on the review card"
        elif table_key in table:
            dims[key] = table[table_key]
            src[key] = "datasheet dimension table"
        elif text_val is not None:
            dims[key] = _tol(text_val, tol)
            src[key] = f"datasheet text ({label}), +-{tol} tolerance"
        elif lcsc_val is not None:
            dims[key] = _tol(lcsc_val, tol)
            src[key] = f"LCSC {lc['part']['lcsc']} land pattern, +-{tol}"

    body = facts.get("body")
    pick("E", "E", body[0] if body else None, None, BODY_TOL, "body")
    pick("D", "D", body[1] if body else None, None, BODY_TOL, "body")
    pick("e", "e", facts.get("pitch"), ls.get("pitch"), 0.0, "pitch")
    if "e" not in dims and "E" in dims and fam in package.KICAD_FAMS:
        # only one pitch exists among the KiCad standard footprints of this family/pins/body -> that pitch
        try:
            idx = package.std_index(std_roots)
            fams = package.KICAD_FAMS.get(fam, {fam})
            pts = {r["pitch"] for r in idx if r["fam"] in fams and r["pins"] == n_pins and r["ep"] == bool(has_ep)
                   and abs(r["w"] - dims["E"][1]) < 0.06 and abs(r["l"] - dims["D"][1]) < 0.06 and r["pitch"]}
        except Exception:  # noqa: BLE001
            pts = set()
        if len(pts) == 1:
            p0 = pts.pop()
            dims["e"] = (p0, p0, p0)
            src["e"] = f"only pitch of the KiCad standard {fam}-{n_pins} {dims['E'][1]:g}x{dims['D'][1]:g} mm footprints"
    if "e" not in dims or "E" not in dims or "D" not in dims:
        out["reason"] = f"missing body or pitch (have {sorted(dims)}; LCSC: {lc.get('error') or 'no pitch'})"
        return out
    pitch = round(dims["e"][1], 3)
    jb, jl = JEDEC_TERM.get(pitch, (None, None))
    for key in ("b", "L"):
        if key in ov:
            dims[key] = ov[key]
            src[key] = "entered on the review card"
        elif key in table:
            dims[key] = table[key]
            src[key] = "datasheet dimension table"
        elif jb:
            dims[key] = jb if key == "b" else jl
            src[key] = f"JEDEC MO-220 typical for {pitch:g} mm pitch"
    if "b" not in dims:
        out["reason"] = f"no terminal dimensions for {pitch} mm pitch"
        return out
    if has_ep:
        ep_txt = facts.get("ep_size")
        pick("E2", "E2", ep_txt[0] if ep_txt else None, (ls.get("ep") or (None, None))[0], EP_TOL, "exposed pad")
        pick("D2", "D2", ep_txt[1] if ep_txt else None, (ls.get("ep") or (None, None))[1], EP_TOL, "exposed pad")
        if "D2" not in dims:
            out["reason"] = f"exposed pad size not in the datasheet text and no LCSC land pattern ({lc.get('error')})"
            return out
    # pads per side
    ps = ls.get("per_side") or {}
    if ls and ls.get("terminals") == n_pins and ps.get("L") == ps.get("R") and ps.get("T") == ps.get("B"):
        dims["n_lr"], dims["n_tb"] = ps["L"], ps["T"]
        src["pads per side"] = f"LCSC land pattern ({ps['L']} per left/right side, {ps['T']} per top/bottom)"
    elif fam == "QFN" and n_pins % 4 == 0:
        dims["n_lr"] = dims["n_tb"] = n_pins // 4
        src["pads per side"] = f"square QFN: {n_pins // 4} per side"
    elif fam in ("DFN", "SON") and n_pins % 2 == 0:
        dims["n_lr"], dims["n_tb"] = n_pins // 2, 0
        src["pads per side"] = f"two-row package: {n_pins // 2} per side"
    else:
        out["reason"] = "pads per side unknown (non-square package and no LCSC land pattern)"
        return out
    if dims["n_lr"] * 2 + dims["n_tb"] * 2 != n_pins:
        out["reason"] = f"pads per side {dims['n_lr']}/{dims['n_tb']} don't add up to {n_pins}"
        return out

    name = ipc7351.kicad_name(fam, n_pins, dims)
    std = _std_compare(fam, n_pins, dims, std_roots)
    text, info = ipc7351.footprint(name, dims, density, descr=f"{mpn} {fam}-{n_pins}", model=std.get("model", ""))
    out.update(name=name, ref=f"{lib}:{name}", text=text, info=info, dims=dims, std=std, density=density)
    ck = out["checks"]
    all_table = all(src.get(k) in ("datasheet dimension table", "entered on the review card") for k in ("D", "E", "b", "L") + (("D2", "E2") if has_ep else ()))
    if lc.get("summary"):
        part = lc["part"]
        ck.append(("lcsc_pad_count", ls["terminals"] == n_pins and bool(ls["ep"]) == has_ep,
                   f"LCSC {part['lcsc']} ({part['model']}, {part['package']}): {ls['terminals']} terminals"
                   f"{' + EP' if ls['ep'] else ''}; datasheet pin table {n_pins}{' + EP' if has_ep else ''}"))
        ck.append(("lcsc_pitch", ls["pitch"] is not None and abs(ls["pitch"] - pitch) < 0.011,
                   f"pitch ours {pitch:g} / LCSC {ls['pitch']}"))
        ck.append(("lcsc_per_side", ps.get("L") == dims["n_lr"] and ps.get("T", 0) == dims["n_tb"],
                   f"per side ours {dims['n_lr']}/{dims['n_tb']} / LCSC {ps}"))
        if has_ep:
            d = max(abs(ls["ep"][0] - dims["E2"][1]), abs(ls["ep"][1] - dims["D2"][1])) if ls["ep"] else 9
            ck.append(("lcsc_exposed_pad", d <= 0.25, f"EP ours {dims['E2'][1]:g}x{dims['D2'][1]:g} / LCSC {ls['ep']} mm"
                       + (" (EP size taken from LCSC)" if "LCSC" in src.get("D2", "") else "")))
        z = info["lands_lr"]["Z"]
        ck.append(("lcsc_land_span", ls.get("span_x") is not None and abs(ls["span_x"] - z) <= 0.35,
                   f"outer land span ours {z:g} / LCSC {ls.get('span_x')} mm"))
        worst, rot = lcsc_mod.match_pads(info["pads"], lc["pads"])
        ck.append(("lcsc_numbering", worst <= 0.35,
                   f"pad k at the same place: worst {worst} mm" + (f" (LCSC drawn rotated {rot} deg)" if rot else "")))
    else:
        ck.append(("lcsc_available", False, f"no LCSC land pattern to cross-check: {lc.get('error')}"))
    out["status"] = "confident" if (all_table or (lc.get("summary") and all(c[1] for c in ck))) else "review"
    if info["notes"]:
        out["notes"] = info["notes"]
    return out


def _std_compare(fam, n, dims, roots):
    """KiCad standard footprint with the same body, pitch and EP (closest): name, 3D model, land differences."""
    try:
        idx = package.std_index(roots)
    except Exception:  # noqa: BLE001
        return {}
    facts = {"family": fam, "pins": n, "ep": bool(dims.get("D2")), "body": (dims["E"][1], dims["D"][1]),
             "pitch": dims["e"][1], "ep_size": (dims["E2"][1], dims["D2"][1]) if dims.get("D2") else None}
    m = package.match(facts, idx)
    rec = m.get("footprint")
    if not rec:
        return {"match": m["status"], "candidates": m["candidates"][:4]}
    return {"match": "same body/pitch/EP", "name": f"{rec['lib']}:{rec['name']}", "path": rec["path"],
            "model": f"${{KICAD9_3DMODEL_DIR}}/{rec['lib']}.3dshapes/{rec['name']}.step"}


def build_gull(mpn, pages, n_pins, facts, out, lib, density, lookup, std_roots, overrides):
    """Gull-wing: QFP (4 sides: D/E lead spans, D1/E1 body) and SO family (2 sides: E span, E1 width, D length)."""
    fam = facts["family"]
    quad = fam in GULL_QFP
    out["package_pages"] = package.package_pages(pages)
    pkg_pages = [pages[i - 1] for i in out["package_pages"] if 0 < i <= len(pages)]
    table = dims_from_text(pkg_pages, f"{fam}{n_pins}")
    lc = lookup(mpn, n_pins)
    out["lcsc"] = {k: v for k, v in lc.items() if k != "pads"}
    ls = lc.get("summary") or {}
    src, dims = out["sources"], {}
    out["dims"] = dims
    ov = {k: (tuple(v) if isinstance(v, (list, tuple)) else _tol(float(v), 0.0)) for k, v in (overrides or {}).items()
          if v not in (None, "")}

    def take(key, fallback=None, label="", tol=0.0):
        if key in ov:
            dims[key], src[key] = ov[key], "entered on the review card"
        elif key in table:
            v = table[key]
            if v[0] == v[2] and key in ("D", "E"):            # BSC lead span: JEDEC +-0.20
                v = _tol(v[1], 0.20)
                src[key] = "datasheet dimension table (BSC, +-0.20 per JEDEC)"
            else:
                src[key] = "datasheet dimension table"
            dims[key] = v
        elif fallback is not None:
            dims[key], src[key] = _tol(fallback, tol), label

    body = facts.get("body")
    if quad:
        take("E1", body[0] if body else None, "datasheet text (body)")
        take("D1", body[1] if body else None, "datasheet text (body)")
    else:
        take("E1", min(body) if body else None, "datasheet text (body width)")
        take("D", max(body) if body else None, "datasheet text (body length)", 0.1)
    take("e", facts.get("pitch") or ls.get("pitch"), "datasheet text / LCSC (pitch)")
    if "e" not in dims or "E1" not in dims or (quad and "D1" not in dims) or (not quad and "D" not in dims):
        out["reason"] = f"missing body or pitch for {fam}-{n_pins} (have {sorted(dims)})"
        return out
    pitch = round(dims["e"][1], 3)
    if quad:
        take("E", dims["E1"][1] + 2.0, "JEDEC MS-026: body + 2 x 1.0 mm leads, +-0.20", 0.20)
        take("D", dims["D1"][1] + 2.0, "JEDEC MS-026: body + 2 x 1.0 mm leads, +-0.20", 0.20)
    else:
        span = SO_SPAN.get(round(dims["E1"][1], 1))
        take("E", span, "JEDEC span for this body width, +-0.20", 0.20)
    jb, jl = JEDEC_GULL.get(pitch, (None, None))
    for key, jv in (("b", jb), ("L", jl)):
        if key in ov or key in table:
            take(key)
        elif jv:
            dims[key], src[key] = jv, f"JEDEC typical for {pitch:g} mm pitch"
    missing = [k for k in ("E", "b", "L") + (("D",) if quad else ()) if k not in dims]
    if missing:
        out["reason"] = f"missing {', '.join(missing)} for {fam}-{n_pins}"
        return out
    if quad and not (1.2 <= dims["E"][1] - dims["E1"][1] <= 2.8 and 1.2 <= dims["D"][1] - dims["D1"][1] <= 2.8):
        out["reason"] = (f"lead span {dims['E'][1]:g} vs body {dims['E1'][1]:g} mm don't fit a QFP "
                         f"({src.get('E')}; {src.get('E1')})")
        return out
    if quad and n_pins % 4 == 0:
        dims["n_lr"] = dims["n_tb"] = n_pins // 4
        src["pads per side"] = f"square QFP: {n_pins // 4} per side"
    elif not quad and n_pins % 2 == 0:
        dims["n_lr"], dims["n_tb"] = n_pins // 2, 0
        src["pads per side"] = f"two rows of {n_pins // 2}"
    else:
        out["reason"] = f"{n_pins} pins don't split evenly over the sides of a {fam}"
        return out
    nfam = "SOIC" if fam in ("SOIC", "SOP") else fam
    name = ipc7351.kicad_name_gull(nfam, n_pins, dims)
    bodyx, bodyy = dims["E1"][1], (dims["D1"] if quad else dims["D"])[1]
    std = _std_compare(fam, n_pins, {"E": (0, bodyx, 0), "D": (0, bodyy, 0), "e": dims["e"]}, std_roots)
    text, info = ipc7351.footprint(name, dims, density, descr=f"{mpn} {fam}-{n_pins}", model=std.get("model", ""),
                                   kind="gull")
    out.update(name=name, ref=f"{lib}:{name}", text=text, info=info, dims=dims, std=std, density=density)
    ck = out["checks"]
    all_table = all(src.get(k, "").startswith(("datasheet dimension table", "entered"))
                    for k in ("E", "b", "L") + (("D",) if quad else ()))
    if ls:
        part = lc["part"]
        ck.append(("lcsc_pad_count", ls["terminals"] == n_pins and not ls["ep"],
                   f"LCSC {part['lcsc']} ({part['model']}, {part['package']}): {ls['terminals']} pads; table {n_pins}"))
        ck.append(("lcsc_pitch", ls["pitch"] is not None and abs(ls["pitch"] - pitch) < 0.011,
                   f"pitch ours {pitch:g} / LCSC {ls['pitch']}"))
        z = info["lands_lr"]["Z"]
        ck.append(("lcsc_land_span", ls.get("span_x") is not None and abs(ls["span_x"] - z) <= 0.6,
                   f"outer land span ours {z:g} / LCSC {ls.get('span_x')} mm"))
        worst, rot = lcsc_mod.match_pads(info["pads"], lc["pads"])
        ck.append(("lcsc_numbering", worst <= 0.5,
                   f"pad k at the same place: worst {worst} mm" + (f" (LCSC drawn rotated {rot} deg)" if rot else "")))
    else:
        ck.append(("lcsc_available", False, f"no LCSC land pattern to cross-check: {lc.get('error')}"))
    out["status"] = "confident" if (all_table or (ls and all(c[1] for c in ck))) else "review"
    if info["notes"]:
        out["notes"] = info["notes"]
    return out
