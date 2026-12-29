#!/usr/bin/env python3
"""BOM and PNP (pick-and-place, formerly CPL) files for the board assembler. plan-fix v1.9 / kicad-ci v4.2: plain names.
  jlcfab pnp <positions.csv> <out-PNP.xlsx> [board.kicad_pcb]   KiCad position CSV -> PNP workbook ("cpl" works too)
  jlcfab bom <bom.csv> <out-BOM.xlsx>                           KiCad BOM CSV (Reference,Value,Footprint[,LCSC][,DNP]) -> BOM
BOM: Comment | Designator ("R5,R6") | Footprint (no library prefix) | Manufacturer | MFG PN | LCSC Part # | Qty
     (from the MPN / Manufacturer / LCSC fields of each symbol).
PNP:
With the board file, positions are moved so the origin is the board's lower-left corner (Edge.Cuts
outline), whatever origin KiCad exported them with (plain `kicad-cli pcb export pos` gives page X and -page Y).

Sheet1, columns Designator | Mid X | Mid Y | Layer | Rotation:
coordinates as text with "mm" (4 decimals), Layer Top/Bottom, Rotation a number.
Fiducials (FID*), mounting holes (MH*/H*), test pads and copper-only parts (solder jumpers) are left out of both.
Each .xlsx also gets a .csv twin with the same columns. Standard library only, so it runs in the KiCad image and the CI image alike."""
import csv
import os
import re
import sys
import zipfile
from xml.sax.saxutils import escape

SKIP = re.compile(r"^(FID|MH|H\d|TP\d*$)", re.I)
COPPER_ONLY = re.compile(r"SolderJumper|NetTie|MountingHole|Fiducial|TestPoint", re.I)


def skip_part(ref, val="", fp=""):
    """Not assembled: fiducials, mounting holes, test pads and copper-only parts (solder jumpers, net ties)."""
    return not ref or bool(SKIP.match(ref)) or bool(COPPER_ONLY.search(f"{val} {fp}"))


PNP_HEAD = ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
BOM_HEAD = ["Comment", "Designator", "Footprint", "Manufacturer", "MFG PN", "LCSC Part #", "Qty"]


def edge_box(pcb_path):
    """(min_x, min_y, max_x, max_y) in page mm of the board outline (top-level Edge.Cuts graphics)."""
    s = open(pcb_path, encoding="utf-8", errors="replace").read()
    xs, ys = [], []
    for m in re.finditer(r"\((gr_line|gr_arc|gr_rect|gr_circle|gr_poly|gr_curve)\b", s):
        depth, i = 0, m.start()
        while i < len(s):
            c = s[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            elif c == '"':
                i = s.index('"', i + 1)
            i += 1
        item = s[m.start():i + 1]
        if not re.search(r'\(layer\s+"?Edge\.Cuts"?\)', item):
            continue
        pts = {k: (float(x), float(y)) for k, x, y in
               re.findall(r"\((start|end|mid|center)\s+(-?[\d.]+)\s+(-?[\d.]+)\)", item)}
        if m.group(1) == "gr_circle" and "center" in pts and "end" in pts:
            (cx, cy), (ex, ey) = pts["center"], pts["end"]
            r = ((ex - cx) ** 2 + (ey - cy) ** 2) ** 0.5
            xs += [cx - r, cx + r]; ys += [cy - r, cy + r]
            continue
        for x, y in list(pts.values()) + [(float(a), float(b)) for a, b in
                                          re.findall(r"\(xy\s+(-?[\d.]+)\s+(-?[\d.]+)\)", item)]:
            xs.append(x); ys.append(y)
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def aux_origin(pcb_path):
    m = re.search(r"\(aux_axis_origin\s+(-?[\d.]+)\s+(-?[\d.]+)\)",
                  open(pcb_path, encoding="utf-8", errors="replace").read())
    return (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)


def rows_from_pos(path, pcb=None, drill_origin=False):
    """Reads a KiCad pos CSV (Ref,Val,Package,PosX,PosY,Rot,Side[,Type]). With pcb, re-bases to the
    board's lower-left corner (drill_origin: the CSV was exported with --use-drill-file-origin)."""
    dx = dy = 0.0
    if pcb:
        box = edge_box(pcb)
        if box:
            ox, oy = aux_origin(pcb) if drill_origin else (0.0, 0.0)
            # CSV x = page_x - ox, CSV y = -(page_y - oy)  ->  board x = page_x - min_x, board y = max_y - page_y
            dx, dy = ox - box[0], box[3] - oy
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            ref = (r.get("Ref") or "").strip()
            if skip_part(ref, r.get("Val") or "", r.get("Package") or ""):
                continue
            out.append((ref, round(float(r["PosX"]) + dx, 4), round(float(r["PosY"]) + dy, 4),
                        "Bottom" if (r.get("Side") or "").strip().lower().startswith("b") else "Top",
                        float(r["Rot"])))
    return out


def _num(v):
    v = round(v % 360, 2)
    return int(v) if v == int(v) else v


def write_xlsx(lines, dst, widths=(14, 14, 14, 10, 10)):
    """lines: list of rows (first = header); one sheet named Sheet1, numbers stay numbers."""
    def cell(ref, v):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f'<c r="{ref}"><v>{v}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>'
    cols = "ABCDEFGHIJ"
    xml_rows = "".join(
        f'<row r="{i}">' + "".join(cell(f"{cols[j]}{i}", v) for j, v in enumerate(line) if v is not None and v != "")
        + "</row>" for i, line in enumerate(lines, 1))
    colw = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, 1))
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             f'<cols>{colw}</cols><sheetData>{xml_rows}</sheetData></worksheet>')
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>',
        "xl/worksheets/sheet1.xml": sheet,
    }
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for n, t in files.items():
            z.writestr(n, t)
    if dst.endswith(".xlsx"):            # v2: the same table as CSV next to the workbook (UTF-8 with BOM, opens in Excel)
        with open(dst[:-5] + ".csv", "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerows([["" if v is None else v for v in line] for line in lines])
    return len(lines) - 1




def write_cpl_xlsx(rows, dst):
    """PNP file. rows: (designator, x_mm, y_mm, 'Top'|'Bottom', rotation_deg)."""
    return write_xlsx([PNP_HEAD] + [[d, f"{x:.4f}mm", f"{y:.4f}mm", side, _num(rot)] for d, x, y, side, rot in rows],
                      dst, (14, 14, 14, 10, 10))


def write_bom_xlsx(rows, dst):
    """BOM, one line per value + footprint + part number.
    rows: (comment, [designators], footprint, manufacturer, mfg_pn, lcsc)."""
    return write_xlsx([BOM_HEAD] + [[c, ",".join(sorted(ds, key=ref_key)), fp, mfg or "", mpn or "", lcsc or "", len(ds)]
                                    for c, ds, fp, mfg, mpn, lcsc in rows],
                      dst, (26, 12, 36, 22, 24, 16, 8))


def ref_key(r):
    m = re.match(r"([A-Za-z_]*)(\d*)", r)
    return (m.group(1), int(m.group(2) or 0), r)


def group_bom(parts):
    """parts: (ref, value, footprint, manufacturer, mfg_pn, lcsc). Groups equal value+footprint+manufacturer+PN+LCSC;
    leaves out holes, fiducials, test pads and copper-only parts."""
    groups = {}
    for ref, val, fp, mfg, mpn, lcsc in parts:
        if skip_part(ref, val, fp):
            continue
        fp = fp.split(":", 1)[-1]
        groups.setdefault((val, fp, mfg or "", mpn or "", lcsc or ""), []).append(ref)
    out = [(v, refs, fp, m, pn, l) for (v, fp, m, pn, l), refs in groups.items()]
    return sorted(out, key=lambda g: ref_key(sorted(g[1], key=ref_key)[0]))


def missing_pn(rows):
    """BOM lines (from group_bom) with no manufacturer or no MFG PN: "L401,L601 (12nH, L_0402_1005Metric)"."""
    return [f"{','.join(sorted(r[1], key=ref_key))} ({r[0]}, {r[2]})" for r in rows if not str(r[3] or "").strip() or not str(r[4] or "").strip()]


def release_bom(rows, dst):
    """Writes the BOM only when every line is complete (plan-fix v1.12). Otherwise removes the files of an earlier build and returns the lines
    that are not."""
    miss = missing_pn(rows)
    if not miss:
        write_bom_xlsx(rows, dst)
        return []
    for f in (dst, dst[:-5] + ".csv"):
        if os.path.exists(f):
            os.remove(f)
    return miss


MPN_KEYS = ("mpn", "mfg pn", "mfr pn", "mfr part", "mfr. part #", "manufacturer part number", "manufacturer_part_number",
            "part number", "partnumber", "mfn")
MFG_KEYS = ("manufacturer", "mfg", "mfr", "mfr.", "manufacturer name", "manufacturer_name")
LCSC_KEYS = ("lcsc", "lcsc part", "lcsc part #", "lcsc#", "jlcpcb part #", "jlc")


def rows_from_bom_csv(path):
    """Reads a KiCad BOM CSV with one line per part, e.g. from
    kicad-cli sch export bom --group-by '' --fields 'Reference,Value,Footprint,MPN,Manufacturer,LCSC,${DNP}'."""
    parts = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            low = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
            if low.get("dnp", "").lower() in ("dnp", "1", "yes", "true", "x"):
                continue
            pick = lambda keys: next((low[k] for k in keys if low.get(k) and low[k] not in ("~", "-")), "")
            for ref in re.split(r"[,\s]+", low.get("reference", "")):
                if ref:
                    parts.append((ref, low.get("value", ""), low.get("footprint", ""), pick(MFG_KEYS),
                                  pick(MPN_KEYS), pick(LCSC_KEYS)))
    return parts


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) >= 3 and a[0] in ("pnp", "cpl"):
        n = write_cpl_xlsx(rows_from_pos(a[1], a[3] if len(a) > 3 else None), a[2])
        print(f"jlcfab: PNP {n} parts -> {a[2]}")
    elif len(a) == 3 and a[0] == "bom":
        rows = group_bom(rows_from_bom_csv(a[1]))
        miss = release_bom(rows, a[2])
        if miss:
            print(f"jlcfab: BOM NOT WRITTEN, {len(miss)} of {len(rows)} lines have no manufacturer or MFG PN: {'; '.join(miss)}")
            sys.exit(3)
        print(f"jlcfab: BOM {len(rows)} lines -> {a[2]}")
    else:
        sys.exit(__doc__)
