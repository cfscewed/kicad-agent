"""Checks a generated (or imported) part must pass before it is saved.

Each check: {"id", "ok", "severity": "error"|"warn", "detail"}. Any failed error -> not saved, pause for review.
"""
import re

from .pintable import GROUND_RE, EP_NUMBER_RE


def _c(cid, ok, detail, severity="error"):
    return {"id": cid, "ok": bool(ok), "severity": severity, "detail": detail}


def _natkey(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(s))]


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", s.upper().replace("~{", "").replace("}", ""))


def package_pin_count(code):
    """'QFN-24-1EP_4x4mm' -> 24, 'TSSOP-20' -> 20, 'SOT-23-6' -> 6, 'SOT-23' -> 3."""
    if not code:
        return None
    c = code.upper()
    if re.search(r"SOT-?23(?![-_]?\d)", c):
        return 3
    m = re.search(r"(?:QFN|DFN|SON|SOIC|SOP|SSOP|TSSOP|MSOP|QFP|LQFP|TQFP|VQFN|WQFN|UQFN|HVQFN|LGA|BGA|WLCSP|CSP|SOT-?23|SOT|SC-?70|DIP|PDIP|HTSSOP|VSON|WSON|USON|XQFN|TDFN|UDFN)\w*?[-_ ]?(\d{1,4})", c)
    return int(m.group(1)) if m else None


def run_checks(pins, ds_text="", footprint=None, package="", symbol_pins=None):
    """pins: final pin list (after EP remap). ds_text: text of the datasheet pin pages.
    footprint: kicad_read.footprint_pads() result or None. symbol_pins: pins read back from the generated
    symbol text (proves the writer kept every pin)."""
    res = []
    nums = [p.number for p in pins]
    res.append(_c("pins_present", len(pins) > 0, f"{len(pins)} pins extracted"))

    # duplicate numbers (different names = error; same name twice = extraction duplicate)
    by_num = {}
    for p in pins:
        by_num.setdefault(p.number, set()).add(p.name)
    conflicts = {n: sorted(v) for n, v in by_num.items() if len(v) > 1}
    repeats = sorted({n for n in nums if nums.count(n) > 1} - set(conflicts), key=_natkey)
    res.append(_c("no_duplicate_numbers", not conflicts and not repeats,
                  "ok" if not (conflicts or repeats) else
                  (f"numbers with different names: {conflicts}" if conflicts else "") +
                  (f" numbers listed twice: {repeats}" if repeats else "")))

    # repetition loop (same rule as partlib.save)
    names = [p.name for p in pins]
    top = max(set(names), key=names.count) if names else ""
    loop = len(pins) > 16 and names.count(top) > len(pins) / 2
    res.append(_c("no_repetition_loop", not loop, f"{names.count(top)} of {len(pins)} pins named {top}" if loop else "ok"))

    # every number and name appears in the datasheet pin pages
    if ds_text:
        toks = set(re.findall(r"[A-Za-z0-9_/\-\.]+", ds_text))
        flat = _norm(ds_text)
        missing_n = sorted({p.ds_number or p.number for p in pins
                            if (p.ds_number or p.number) not in toks and not EP_NUMBER_RE.match(p.ds_number or "")},
                           key=_natkey)
        res.append(_c("numbers_in_datasheet", not missing_n,
                      f"not found in datasheet text: {missing_n}" if missing_n else "every pin number found on the pin pages"))
        def _found(name):           # 'PC15-OSC32_OUT' may be split over lines; 'PA1/PA2' = bonded pads
            if _norm(name) in flat:
                return True
            parts = [x for x in re.split(r"[-/]", name) if _norm(x)]
            return len(parts) > 1 and all(_norm(x) in flat for x in parts)
        missing_names = sorted({p.name for p in pins if _norm(p.name) and not _found(p.name)
                                and not any("exposed pad named GND" in n for n in p.notes)})
        res.append(_c("names_in_datasheet", not missing_names,
                      f"not found in datasheet text: {missing_names}" if missing_names else "every pin name found on the pin pages"))
    else:
        res.append(_c("numbers_in_datasheet", False, "no datasheet text to check against"))

    # power / ground
    pw = [p for p in pins if p.role == "power"]
    gd = [p for p in pins if p.role == "ground"]
    res.append(_c("power_present", bool(pw), f"{len(pw)} power pins: {sorted({p.name for p in pw})}" if pw else "no power pins"))
    res.append(_c("ground_present", bool(gd), f"{len(gd)} ground pins" if gd else "no ground pins"))

    # names that look like prose (extraction picked up a description column)
    bad = [p.name for p in pins if len(p.name) > 24 or " " in p.name]
    res.append(_c("names_look_like_pins", not bad, f"suspicious names: {bad[:6]}" if bad else "ok"))

    # numbering
    numeric = sorted(int(n) for n in set(nums) if n.isdigit())
    if numeric and len(numeric) == len(set(nums)):
        gaps = sorted(set(range(1, numeric[-1] + 1)) - set(numeric))
        res.append(_c("numbering_contiguous", not gaps, f"missing numbers {gaps[:20]}" if gaps else f"1..{numeric[-1]}",
                      severity="warn"))

    # package code pin count
    ppc = package_pin_count(package or (footprint or {}).get("name", ""))
    if ppc:
        n_body = len({p.number for p in pins if not (footprint and p.number == footprint.get("ep"))
                      and not any("exposed pad" in x for x in p.notes)})
        res.append(_c("package_pin_count", n_body == ppc, f"package says {ppc} pins, table has {n_body} (+EP excluded)"))

    # footprint pads
    if footprint:
        pads = set(footprint["pads"])
        syms = set(nums)
        only_sym, only_fp = sorted(syms - pads, key=_natkey), sorted(pads - syms, key=_natkey)
        res.append(_c("pins_match_pads", not only_sym and not only_fp,
                      f"{len(syms)} pin numbers = {len(pads)} pad numbers" if not (only_sym or only_fp) else
                      f"symbol only: {only_sym}  footprint only: {only_fp}"))
        ep = footprint.get("ep")
        if ep:
            ep_pins = [p for p in pins if p.number == ep]
            ok = bool(ep_pins) and all(p.role == "ground" or p.type in ("power_in", "passive") for p in ep_pins)
            res.append(_c("exposed_pad", ok, f"EP pad {ep} -> pin {ep_pins[0].name} ({ep_pins[0].type})" if ep_pins else
                          f"footprint has exposed pad {ep} but the symbol has no pin {ep} - "
                          "datasheet lists it as pin 0/EP or in a note; needs a pin"))
        else:
            res.append(_c("exposed_pad", True, "footprint has no exposed pad", severity="warn"))
    else:
        res.append(_c("pins_match_pads", False, "no footprint chosen - pad count not checked"))

    # types
    unspec = [p.name for p in pins if p.type == "unspecified"]
    res.append(_c("types_known", not unspec, f"unspecified: {unspec[:10]}" if unspec else "ok", severity="warn"))

    # the written symbol holds exactly these pins
    if symbol_pins is not None:
        a = sorted(((p["number"], p["name"]) for p in symbol_pins), key=lambda x: _natkey(x[0]))
        b = sorted(((p.number, p.name) for p in pins), key=lambda x: _natkey(x[0]))
        res.append(_c("symbol_round_trip", a == b, "symbol file holds exactly the extracted pins" if a == b else
                      f"symbol differs from table: {sorted(set(a) ^ set(b))[:8]}"))
        off = [p["number"] for p in symbol_pins if abs(p["x"] / 1.27 - round(p["x"] / 1.27)) > 1e-6
               or abs(p["y"] / 1.27 - round(p["y"] / 1.27)) > 1e-6]
        res.append(_c("pins_on_grid", not off, "all pin ends on the 1.27 mm grid" if not off else f"off grid: {off}"))
    return res


REVIEW_IDS = {"name_corrections", "footprint_ipc"}     # passed, but a person should look before it is used


def summarize(checks, extraction_confidence="high"):
    errs = [c for c in checks if not c["ok"] and c["severity"] == "error"]
    warns = [c for c in checks if not c["ok"] and c["severity"] == "warn"]
    if errs:
        conf = "fail"
    elif extraction_confidence != "high" or len(warns) > 2 or any(c["id"] in REVIEW_IDS for c in warns):
        conf = "low"
    else:
        conf = "high"
    return {"passed": not errs, "confidence": conf, "errors": [f"{c['id']}: {c['detail']}" for c in errs],
            "warnings": [f"{c['id']}: {c['detail']}" for c in warns]}
