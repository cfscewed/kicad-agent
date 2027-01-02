"""A BOM is released complete or not at all (plan-fix v1.12). Plain Python.

The brief can name exact parts, and these always win over the DigiKey lookup:
  ## Part numbers   | Value | Footprint | Manufacturer | MFG PN |
Value and footprint are written as in the connection table (the footprint without its library). "not fitted" as MFG PN means that nothing is
bought or soldered there (wire holes): the part is left out of BOM and PNP.
"""
import re

from . import fabfiles
from .bom_pn_client import SKIP, _key

UNFITTED = re.compile(r"(DNP|DNF|not fitted)\b", re.I)


def table(text):
    from .brief_plan import _table
    return [[c.strip() for c in r] for r in _table(text or "", "value", "footprint", "manufacturer", "mfg pn")]


def _same(part, value, fp):
    return str(part.get("value") or "").strip().lower() == value.lower() and str(part.get("footprint") or "").split(":")[-1].lower() == fp.split(":")[-1].lower()


def apply(spec, text, log=lambda *_: None):
    """Writes the part numbers of the brief into the spec. Returns what did not fit, for the user."""
    notes = []
    for value, fp, maker, pn in table(text):
        hit = [p for p in spec.get("parts") or [] if _same(p, value, fp)]
        if not hit:
            notes.append(f"no part of the design has the value {value} with footprint {fp}")
            continue
        for p in hit:
            if UNFITTED.match(pn):
                p["dnp"] = True
                for k in ("mpn", "manufacturer", "digikey"):
                    p.pop(k, None)
            elif pn and maker:
                if (p.get("mpn"), p.get("manufacturer")) != (pn, maker):
                    p.pop("digikey", None)
                p["mpn"], p["manufacturer"] = pn, maker
            else:
                notes.append(f"the line {value} of the part numbers has no {'manufacturer' if pn else 'MFG PN'}")
                break
        log(f"[bom] {','.join(p['ref'] for p in hit)} {value}: {'not fitted' if UNFITTED.match(pn) else maker + ' ' + pn} (the brief)")
    return notes


def rows(spec):
    """The BOM lines of a design, like the board step makes them from the board."""
    out = []
    for p in spec.get("parts") or []:
        ref = str(p.get("ref") or "")
        if p.get("dnp") or UNFITTED.match(str(p.get("value") or "")) or SKIP.search(" ".join(_key(p))) or ref.startswith("#") \
                or str(p.get("symbol") or "").startswith("Mechanical:"):
            continue
        out.append((ref, str(p.get("value") or ""), str(p.get("footprint") or ""), p.get("manufacturer"), p.get("mpn"), p.get("lcsc")))
    return fabfiles.group_bom(out)


def missing(spec):
    return fabfiles.missing_pn(rows(spec))


def text(miss, name):
    return (f"BOM NOT RELEASED: {len(miss)} lines have no manufacturer or part number: " + "; ".join(miss)
            + f". Add them to the table \"Part numbers\" of the brief, then: python3 complete_bom.py {name} <brief.md>. The board is not built again")
