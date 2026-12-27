#!/usr/bin/env python3
"""bom2xlsx <bom.csv> <out.xlsx> [project] [schematic]  - KiCad BOM CSV -> formatted Excel workbook."""
import csv
import datetime as dt
import re
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

src, dst = sys.argv[1], sys.argv[2]
project = sys.argv[3] if len(sys.argv) > 3 else "board"
rev = title = ""
if len(sys.argv) > 4:
    try:
        sch = open(sys.argv[4], encoding="utf-8", errors="replace").read()
        rev = (re.search(r'\(rev "([^"]*)"\)', sch) or [None, ""])[1]
        title = (re.search(r'\(title "([^"]*)"\)', sch) or [None, ""])[1]
    except OSError:
        pass

rows = list(csv.reader(open(src, encoding="utf-8-sig")))
header, data = rows[0], [r for r in rows[1:] if any(c.strip() for c in r)]
hl = [h.lower() for h in header]

wb = Workbook()
ws = wb.active
ws.title = "BOM"
ws["A1"] = f"{title or project} - Bill of Materials"
ws["A1"].font = Font(size=14, bold=True)
ws["A2"] = f"Project: {project}    Rev: {rev or '-'}    Generated: {dt.datetime.now():%Y-%m-%d %H:%M}    Lines: {len(data)}"
ws["A2"].font = Font(italic=True, color="666666")

thin = Side(style="thin", color="BBBBBB")
head_fill = PatternFill("solid", fgColor="1F4E78")
start = 4
for c, h in enumerate(header, 1):
    cell = ws.cell(row=start, column=c, value=h)
    cell.font = Font(bold=True, color="FFFFFF")
    cell.fill = head_fill
    cell.alignment = Alignment(horizontal="center", vertical="center")
    cell.border = Border(bottom=thin)

qty_col = next((i for i, h in enumerate(hl) if h in ("qty", "quantity", "${quantity}")), None)
ds_col = next((i for i, h in enumerate(hl) if h == "datasheet"), None)
stripe = PatternFill("solid", fgColor="F2F6FA")
for r, row in enumerate(data, start + 1):
    for c, v in enumerate(row, 1):
        val = v
        if qty_col is not None and c - 1 == qty_col and v.strip().isdigit():
            val = int(v)
        cell = ws.cell(row=r, column=c, value=val)
        cell.border = Border(bottom=thin)
        cell.alignment = Alignment(vertical="top", wrap_text=(c - 1 == 0))
        if (r - start) % 2 == 0:
            cell.fill = stripe
        if ds_col is not None and c - 1 == ds_col and str(v).startswith("http"):
            cell.hyperlink = v
            cell.value = "datasheet"
            cell.font = Font(color="0563C1", underline="single")

if qty_col is not None:
    tr = start + len(data) + 1
    ws.cell(row=tr, column=1, value="Total parts").font = Font(bold=True)
    col = get_column_letter(qty_col + 1)
    ws.cell(row=tr, column=qty_col + 1, value=f"=SUM({col}{start + 1}:{col}{tr - 1})").font = Font(bold=True)

for c, h in enumerate(header, 1):
    longest = max([len(str(h))] + [len(str(r[c - 1])) for r in data if len(r) >= c])
    ws.column_dimensions[get_column_letter(c)].width = min(max(10, longest + 2), 60 if c == 1 else 45)
ws.freeze_panes = ws.cell(row=start + 1, column=1)
ws.auto_filter.ref = f"A{start}:{get_column_letter(len(header))}{start + len(data)}"
wb.save(dst)
print(f"wrote {dst} ({len(data)} lines)")
