"""One KiCad project folder -> one Altium project folder and its zip, with the connections checked before anything is released."""
import re
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import altium_monkey as am
from altium_monkey.altium_prjpcb import NetIdentifierScope
from altium_monkey.altium_prjpcb_builder import AltiumPrjPcbBuilder

from . import __version__, pcb_out, sch_out
from .sexpr import all_, load, one, val


class NotRight(RuntimeError):
    """The converted project doesn't match the KiCad one. Nothing may be released."""


def main_name(folder, wanted=""):
    """The name of the KiCad project in a folder: its board or schematic file without the ending."""
    for end in ("kicad_pcb", "kicad_sch"):
        found = [f.stem for f in sorted(Path(folder).glob(f"*.{end}")) if (Path(folder) / f"{f.stem}.kicad_sch").exists()]
        if wanted in found:
            return wanted
        boards = [n for n in found if end == "kicad_pcb" or not re.search(r"_p\d+$", n)]
        if len(boards) == 1:
            return boards[0]
        if boards:
            raise FileNotFoundError("there is more than one KiCad project in it: " + ", ".join(boards))
    raise FileNotFoundError("there is no KiCad project in it (no schematic)")


def project_file(out, name, pages, board):
    b = AltiumPrjPcbBuilder(name, net_identifier_scope=NetIdentifierScope.FLAT)
    for p in pages:
        b.add_schdoc(p, options=[("ClassGenCCAutoEnabled", "0"), ("ClassGenCCAutoRoomEnabled", "0"), ("ClassGenNCAutoScope", "None")])     # no rooms and classes per page
    if board:
        b.add_pcbdoc(f"{name}.PcbDoc")
    b.add_schlib(f"{name}.SchLib")
    if board:
        b.add_pcblib(f"{name}.PcbLib")
    f = out / f"{name}.PrjPcb"
    b.save(f)
    text = f.read_bytes().decode("utf-8-sig")
    text, done = re.subn(r"(?m)^(\[Design\]\r?\n)", r"\1AllowPortNetNames=1\r\n", text, count=1)     # nets between pages keep their names
    if not done:
        raise RuntimeError("the project file has no [Design] section")
    f.write_bytes(b"\xef\xbb\xbf" + text.encode())


def groups(pins):
    out = defaultdict(set)
    for pin, net in pins.items():
        if net:
            out[net].add(pin)
    return out


def kicad_pins(folder, name):
    """{(part, pad): net} of the KiCad board."""
    t = load((Path(folder) / f"{name}.kicad_pcb").read_text(encoding="utf-8"))
    nets = {str(n[1]): str(n[2]) for n in all_(t, "net") if len(n) > 2}
    out = {}
    for f in all_(t, "footprint"):
        ref = next((str(p[2]) for p in all_(f, "property") if p[1] == "Reference"), "")
        for p in all_(f, "pad"):
            n = one(p, "net")
            if p[1] != "" and n:
                out[(ref, str(p[1]))] = str(n[2]) if len(n) > 2 else nets.get(str(n[1]), str(n[1]))
    return out


def compare(a, b, what):
    """Lists the nets that don't join the same pins under the same name. A net of one pin is not a connection."""
    a, b = groups(a), groups(b)
    return [f"{what}: net {n}, pins {', '.join('.'.join(p) for p in sorted(a.get(n, set()) ^ b.get(n, set()))[:5])}"
            for n in sorted(set(a) | set(b)) if a.get(n, set()) != b.get(n, set()) and max(len(a.get(n, ())), len(b.get(n, ()))) > 1]


def _sch(out, name):
    net = am.AltiumDesign.from_prjpcb(Path(out) / f"{name}.PrjPcb").to_netlist()
    return {(t.designator, str(t.pin)): n.name for n in net.nets for t in n.terminals}


def _board(out, name):
    d = am.AltiumPcbDoc.from_file(Path(out) / f"{name}.PcbDoc")
    nets, refs = [n.name for n in d.nets], [c.designator for c in d.components]
    pins = {(refs[p.component_index], p.designator): nets[p.net_index] if p.net_index is not None and p.net_index < len(nets) else "" for p in d.pads if p.component_index is not None and p.designator}
    lib = am.AltiumPcbLib.from_file(Path(out) / f"{name}.PcbLib")
    return pins, {"parts": len(d.components), "pads": len(d.pads), "vias": len(d.vias), "tracks": len(d.tracks) + len(d.arcs), "footprints": len(lib.footprints)}


def _quiet(job, *args):
    lines = []
    return job(*args, log=lines.append), lines


def _schematic(folder, name, out):
    return _quiet(sch_out.convert, folder, name, out)


def _pcb(folder, name, out, sch):
    brd, lines = _quiet(pcb_out.convert, folder, name, out, sch)
    return dict(brd.count), dict(brd.left), lines


def build(folder, out, name="", source="", log=print):
    """Converts the project in `folder` into out/<name>/ and out/<name>-Altium.zip. Returns what was made."""
    folder, t0 = Path(folder), time.time()
    name = main_name(folder, name)
    dest = Path(out) / name
    dest.mkdir(parents=True, exist_ok=True)
    board = (folder / f"{name}.kicad_pcb").exists()
    with ProcessPoolExecutor(2, mp_context=get_context("spawn")) as pool:
        log(f"drawing the schematic of {name} for Altium")
        sch, lines = pool.submit(_schematic, folder, name, dest).result()
        count, left = {}, {}
        log(f"schematic: {len(sch['pages'])} {'page' if len(sch['pages']) == 1 else 'pages'}, {len(sch['parts'])} parts")
        project_file(dest, name, sch["pages"], board)
        netlist = pool.submit(_sch, dest, name)
        if board:
            log("converting the board: copper, pads, vias, areas, rules and 3D models")
            count, left, _ = pool.submit(_pcb, folder, name, dest, {"parts": sch["parts"]}).result()
            log("board: " + ", ".join(f"{v} {k}" for k, v in count.items()))
            read = pool.submit(_board, dest, name)
        log("checking every connection against KiCad")
        have = netlist.result()
        wrong, notes = [], [str(n) for n in sch["notes"]]
        if board:
            want = kicad_pins(folder, name)
            pins, size = read.result()
            wrong += compare(want, pins, "board")
            for k in ("parts", "vias", "tracks"):
                if size[k] < count.get(k, 0):
                    wrong.append(f"board: {count[k]} {k} written, {size[k]} read back")
            on_sch = {p[0] for p in have}
            wrong += compare({k: v for k, v in want.items() if k in have}, {k: v for k, v in have.items() if k in want}, "schematic")
            gone = sorted({p[0] for p in want} & set(sch["parts"]) - on_sch)
            if gone:
                wrong.append("parts of the board without pins in the schematic: " + ", ".join(gone[:10]))
            count["footprints"] = size["footprints"]
        else:
            notes.append("This project has no board file yet, so only the schematic was converted.")
    if wrong:
        raise NotRight("the Altium project does not match the KiCad project:\n" + "\n".join("- " + w for w in wrong[:20]) + (f"\n- and {len(wrong) - 20} more" if len(wrong) > 20 else ""))
    nets = len([n for n, p in groups(have).items() if len(p) > 1])
    log(f"all {nets} nets and {len(have)} pins are the same as in KiCad")
    for f in sorted([*folder.glob(f"{name}-BOM.xlsx"), *folder.glob(f"{name}-PNP.xlsx")]):
        (dest / f.name).write_bytes(f.read_bytes())
    notes += [f"{k}{f' ({v} times)' if v > 1 else ''}" for k, v in left.items()]
    (dest / "README.txt").write_text(readme(name, source, sch, count, nets, len(have), notes), encoding="utf-8")
    files = sorted(f for f in dest.iterdir() if f.is_file())
    zf = Path(out) / f"{name}-Altium.zip"
    with zipfile.ZipFile(zf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f"{name}/{f.name}")
    return {"name": name, "folder": str(dest), "zip": str(zf), "files": [f.name for f in files], "parts": len(sch["parts"]), "pages": len(sch["pages"]), "nets": nets, "pins": len(have),
            "count": count, "notes": notes, "seconds": round(time.time() - t0)}


def readme(name, source, sch, count, nets, pins, notes):
    t = [f"{name}: Altium Designer project", "", f"Made from the KiCad project{' ' + source if source else ''} by altium-agent {__version__} on {time.strftime('%Y-%m-%d %H:%M')}.", "",
         f"Open {name}.PrjPcb in Altium Designer. All files must stay in one folder.", "", "What is in it:",
         f"- {len(sch['pages'])} schematic page(s) (.SchDoc), {len(sch['parts'])} parts, each with its MFG part number and other fields as parameters"]
    if count:
        t += ["- the board (.PcbDoc): " + ", ".join(f"{v} {k}" for k, v in count.items() if k != "footprints"), f"- libraries with every symbol (.SchLib) and footprint (.PcbLib, {count['footprints']} footprints)",
              "- the board's widths, gaps, hole sizes, net classes and polygon connections as Altium design rules"]
    t += ["", f"Checked while converting: all {nets} nets ({pins} pins) are the same in the KiCad board, the Altium schematic{' and the Altium board' if count else ''}.",
          "Not checked: the files were not opened in Altium Designer itself. Run Tools > Design Rule Check once before you order from them."]
    if count:
        t += ["The copper areas are filled as they were in KiCad. Altium fills them anew only when you repour (Tools > Polygon Pours > Repour All)."]
    if notes:
        t += ["", "Good to know:"] + [f"- {n}" for n in notes]
    return "\r\n".join(t) + "\r\n"
