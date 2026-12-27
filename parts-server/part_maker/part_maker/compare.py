"""Compare an extracted/generated pin list against a reference symbol (e.g. hand-checked Powell_RF)."""
import re


def _natkey(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(s))]


def _n(s):
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def compare(pins, ref_pins):
    """pins: [Pin]; ref_pins: kicad_read.symbol_pins(). Name match is exact after case/punctuation folding."""
    a = {p.number: p for p in pins}
    b = {}
    for r in ref_pins:
        b.setdefault(r["number"], r)
    rows, name_bad, type_diff = [], [], []
    for n in sorted(set(a) | set(b), key=_natkey):
        pa, pb = a.get(n), b.get(n)
        row = {"number": n, "ours": pa.name if pa else None, "ref": pb["name"] if pb else None,
               "our_type": pa.type if pa else None, "ref_type": pb["type"] if pb else None}
        row["name_ok"] = bool(pa and pb and _n(pa.name) == _n(pb["name"]))
        row["type_ok"] = bool(pa and pb and (pa.type == pb["type"] or pb["type"] == "passive" and pa.type in ("power_in",)
                                             and pa.role == "ground"))
        if not row["name_ok"]:
            name_bad.append(row)
        elif not row["type_ok"]:
            type_diff.append(row)
        rows.append(row)
    return {"match": not name_bad, "pins_ours": len(a), "pins_ref": len(b),
            "name_mismatches": name_bad, "type_differences": type_diff, "rows": rows}


def format_compare(c, title):
    out = [f"== {title}: {'MATCH' if c['match'] else 'MISMATCH'} "
           f"(ours {c['pins_ours']} pins, reference {c['pins_ref']} pins)"]
    for r in c["name_mismatches"]:
        out.append(f"   pin {r['number']:>4}: ours {r['ours']!s:14} reference {r['ref']!s}")
    if c["type_differences"]:
        out.append(f"   {len(c['type_differences'])} type differences (names agree) - review, not failures:")
        for r in c["type_differences"]:
            out.append(f"   pin {r['number']:>4} {r['ours']:14} ours {r['our_type']:14} reference {r['ref_type']}")
    return "\n".join(out)
