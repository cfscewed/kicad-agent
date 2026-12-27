"""Generated-parts report (markdown) for the output package and the review card."""


def part_report(res):
    s = res["summary"]
    lines = [f"## {res['name']}  -  {'PASSED' if s['passed'] else 'NEEDS REVIEW'} (confidence: {s['confidence']})", "",
             f"- Status: auto-generated, unverified",
             f"- Datasheet: {res.get('datasheet') or '-'}  (pin table on page(s) {', '.join(map(str, res.get('pages', []))) or '-'})",
             f"- Footprint: {res.get('footprint') or '-'}",
             f"- Library: {res.get('lib') or '-'}",
             f"- Column mapping: {res.get('mapping')}  ({res.get('extraction_confidence')})", ""]
    if s["errors"]:
        lines += ["**Errors**", ""] + [f"- {e}" for e in s["errors"]] + [""]
    if s["warnings"]:
        lines += ["**Warnings**", ""] + [f"- {w}" for w in s["warnings"]] + [""]
    lines += ["**Checks**", "", "| check | result | detail |", "|---|---|---|"]
    for c in res["checks"]:
        mark = "pass" if c["ok"] else ("FAIL" if c["severity"] == "error" else "warn")
        lines.append(f"| {c['id']} | {mark} | {str(c['detail']).replace('|', '/')} |")
    lines += ["", "**Pin table**", "", "| pin | name | type | side | ds type | page | notes |", "|---|---|---|---|---|---|---|"]
    side = {"power": "top", "ground": "bottom", "input": "left", "passive": "left", "nc": "left", "other": "left",
            "output": "right", "bidir": "right"}
    for p in res["pins"]:
        lines.append(f"| {p.number} | {p.name} | {p.type} | {side.get(p.role, '?')} | {p.ds_type} | {p.page} | "
                     f"{'; '.join(p.notes)} |")
    if res.get("extract_problems"):
        lines += ["", "**Extraction notes**", ""] + [f"- {x}" for x in res["extract_problems"]]
    return "\n".join(lines) + "\n"
