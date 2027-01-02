"""Build mock datasheet PDFs (Semtech-style pin tables) and mock QFN footprints for the self-test.
Pin data comes from the hand-made Powell_RF symbols; these are NOT the real datasheets.
Run once on the build machine (needs reportlab); the PDFs ship in the zip."""
import os
import sys

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.lib import colors

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from part_maker import kicad_read  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures")
REF = os.path.join(FX, "Powell_RF.kicad_sym")
ST = getSampleStyleSheet()
CELL = ST["BodyText"].clone("cell", fontSize=8, leading=9.5)

DESC = {
    "VBAT": "Battery supply input", "VBAT_IO": "I/O supply input", "VBAT_IN": "Supply input",
    "VDCC2": "DC-DC supply input", "VDCC1": "DC-DC regulator output", "VPAX1": "PA supply regulator output",
    "VPAX2": "PA supply input", "VR_PA": "Regulated PA supply output", "DCC_FB": "DC-DC feedback, regulator output",
    "DCC_SW": "DC-DC switcher output, connect inductor", "LXA": "DC-DC inductor connection A",
    "LXB": "DC-DC inductor connection B", "GND_DCC": "DC-DC ground", "XTA": "Crystal oscillator connection",
    "XTB": "Crystal oscillator connection", "VTCXO/VNTC": "TCXO / NTC supply output", "NTC": "NTC thermistor sense",
    "RFIO": "RF input/output", "GND": "Ground", "NRESET": "Reset signal, active low", "BUSY": "Busy indicator",
    "NSS": "SPI slave select", "SCK": "SPI clock", "MOSI": "SPI data input", "MISO": "SPI data output",
    "NSS_CTS": "SPI slave select / UART CTS", "SCK_RTSN": "SPI clock / UART RTS", "MOSI_RX": "SPI MOSI / UART RX",
    "MISO_TX": "SPI MISO / UART TX",
}
CODE = {"power_in": "P", "power_out": "P", "passive": "A", "input": "I", "output": "O", "bidirectional": "I/O"}


def desc(name):
    if name.startswith("DIO"):
        return "Digital I/O, multi-purpose"
    if name.startswith("RF"):
        return "RF " + ("output" if "RFO" in name else "input") + " (analog)"
    return DESC.get(name, "")


def rows_for(sym, ep_num, group_gnd):
    pins = sorted(kicad_read.symbol_pins(REF, sym), key=lambda p: int(p["number"]))
    rows, gnd = [], []
    for p in pins:
        if p["number"] == ep_num:
            continue
        if p["name"] == "GND" and group_gnd:
            gnd.append(p["number"])
            continue
        typ = "-" if p["name"] == "GND" else CODE[p["type"]]
        rows.append([p["number"], p["name"], typ, desc(p["name"])])
    if gnd:
        rows.append([", ".join(gnd), "GND", "-", "Ground"])
    rows.insert(0, ["0", "GND", "-", "Exposed ground pad, connect to ground plane"])
    return rows


def pdf(path, part, rows, split_at=None, repeat_header=False):
    doc = SimpleDocTemplate(path, pagesize=A4)
    hdr = ["Pin Number", "Pin Name", "Type (I = Input, O = Output, P = Power, A = Analog)", "Description"]
    wrap = lambda r: [Paragraph(str(c), CELL) for c in r]  # noqa: E731
    ts = TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP")])
    st = [Paragraph(f"{part} Long Range transceiver - MOCK datasheet for part_maker tests", ST["Title"]),
          Paragraph("1 General description. This document is a synthetic test fixture.", ST["BodyText"]), PageBreak(),
          Paragraph("1.3 Register map", ST["Heading2"]),
          Table([["Address", "Register", "Bits", "Reset"], ["0x0891", "RxGain", "7:0", "0x94"],
                 ["0x0895", "ManualGain", "0", "0x01"], ["0x0153", "LoRaSync", "15:0", "0x1424"]], style=ts),
          PageBreak(), Paragraph("2.2 Pin Description", ST["Heading2"]),
          Paragraph(f"Table 2-1: {part} Pin Description", ST["BodyText"]), Spacer(1, 6)]
    cw = [50, 70, 110, 250]
    if split_at:
        st.append(Table([wrap(hdr)] + [wrap(r) for r in rows[:split_at]], colWidths=cw, style=ts))
        st.append(PageBreak())
        st.append(Table(([wrap(hdr)] if repeat_header else []) + [wrap(r) for r in rows[split_at:]], colWidths=cw, style=ts))
    else:
        st.append(Table([wrap(hdr)] + [wrap(r) for r in rows], colWidths=cw, style=ts))
    st += [PageBreak(), Paragraph("3 Specifications", ST["Heading2"]),
           Paragraph("Absolute maximum ratings: VBAT -0.5 to 3.9 V.", ST["BodyText"])]
    doc.build(st)


def qfn(path, name, n, ep_size, body):
    """Mock QFN: pads 1..n around the edge, EP pad n+1 in the centre, four unnumbered paste pads."""
    per = n // 4
    pitch = 0.5
    lines = [f'(footprint "{name}"', '\t(version 20241229)', '\t(generator "pm_mock")', '\t(layer "F.Cu")',
             f'\t(descr "MOCK {name}")', '\t(attr smd)']
    k = 1
    edge = body / 2 - 0.1
    for side in range(4):
        for i in range(per):
            off = (i - (per - 1) / 2) * pitch
            x, y, w, h = {0: (-edge, off, 0.8, 0.25), 1: (off, edge, 0.25, 0.8), 2: (edge, -off, 0.8, 0.25),
                          3: (-off, -edge, 0.25, 0.8)}[side]
            lines.append(f'\t(pad "{k}" smd roundrect (at {x:.3f} {y:.3f}) (size {w} {h}) (layers "F.Cu" "F.Mask" "F.Paste"))')
            k += 1
    lines.append(f'\t(pad "{k}" smd rect (at 0 0) (size {ep_size} {ep_size}) (layers "F.Cu" "F.Mask"))')
    for dx in (-1, 1):
        for dy in (-1, 1):
            lines.append(f'\t(pad "" smd roundrect (at {dx * ep_size / 4:.3f} {dy * ep_size / 4:.3f}) (size 0.9 0.9) (layers "F.Paste"))')
    lines.append(f'\t(fp_line (start -2.6 -2.6) (end 2.6 -2.6) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))')
    lines.append(")")
    open(path, "w").write("\n".join(lines) + "\n")


def lcsc_fixture(mpn, model, pkg, n, pitch, center, land, ep, clockwise=False, ox=4000.0, oy=3000.0):
    """MOCK parts search + EasyEDA footprint answers (EasyEDA units: 10 mil). Not real LCSC data."""
    import json as _json
    d = os.path.join(FX, "lcsc")
    os.makedirs(d, exist_ok=True)
    u = lambda mm: round(mm / 0.254, 4)  # noqa: E731
    per = n // 4
    y0 = (per - 1) * pitch / 2
    pos = []
    for i in range(per):
        pos.append((-center, -y0 + i * pitch, 0))
    for i in range(per):
        pos.append((-y0 + i * pitch, center, 90))
    for i in range(per):
        pos.append((center, y0 - i * pitch, 0))
    for i in range(per):
        pos.append((y0 - i * pitch, -center, 90))
    if clockwise:
        pos = [(x, -y, r) for x, y, r in pos]
    shape = []
    for k, (x, y, r) in enumerate(pos, 1):
        shape.append(f"PAD~RECT~{ox + u(x)}~{oy + u(y)}~{u(land[0])}~{u(land[1])}~1~~{k}~0~~{r}~gge{k}~0~~Y~0~0~0.2~")
    if ep:
        shape.append(f"PAD~RECT~{ox}~{oy}~{u(ep)}~{u(ep)}~1~GND~{n + 1}~0~~0~gge{n + 1}~0~~Y~0~0~0.2~")
    code = f"C-MOCK-{mpn}"
    _json.dump({"data": {"componentPageInfo": {"list": [{"componentCode": code, "componentModelEn": model,
                "componentBrandEn": "SEMTECH (mock)", "componentSpecificationEn": pkg}]}}},
               open(os.path.join(d, f"part_{mpn}.json"), "w"))
    _json.dump({"success": True, "result": {"lcsc": {"number": code}, "packageDetail": {"title": pkg + " (mock)",
                "dataStr": {"head": {"x": ox, "y": oy, "c_para": {"package": pkg}}, "shape": shape}}}},
               open(os.path.join(d, f"ee_{code}.json"), "w"))


if __name__ == "__main__":
    os.makedirs(FX, exist_ok=True)
    pdf(os.path.join(FX, "MOCK_SX1280_datasheet.pdf"), "SX1280", rows_for("SX1280", "25", group_gnd=True))
    pdf(os.path.join(FX, "MOCK_LR2021_datasheet.pdf"), "LR2021", rows_for("LR2021", "33", group_gnd=False), split_at=20)
    qfn(os.path.join(FX, "QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm.kicad_mod"), "QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm", 24, 2.6, 4)
    qfn(os.path.join(FX, "QFN-32-1EP_5x5mm_P0.5mm_EP3.7x3.7mm.kicad_mod"), "QFN-32-1EP_5x5mm_P0.5mm_EP3.7x3.7mm", 32, 3.7, 5)
    qfn(os.path.join(FX, "QFN-28-1EP_4x4mm_P0.4mm_EP2.6x2.6mm.kicad_mod"), "QFN-28-1EP_4x4mm_P0.4mm_EP2.6x2.6mm", 28, 2.6, 4)
    lcsc_fixture("SX1280", "SX1280IMLTRT", "QFN-24-EP(4x4)", 24, 0.5, 1.95, (0.8, 0.28), 2.65)
    lcsc_fixture("LR2021", "LR2021IMLTRT", "QFN-32-EP(5x5)", 32, 0.5, 2.45, (0.8, 0.28), 3.7)
    lcsc_fixture("BADEP", "BADEP", "QFN-24-EP(4x4)", 24, 0.5, 1.95, (0.8, 0.28), 2.0)
    lcsc_fixture("BADNUM", "BADNUM", "QFN-24-EP(4x4)", 24, 0.5, 1.95, (0.8, 0.28), 2.6, clockwise=True)
    print("fixtures written to", FX)
