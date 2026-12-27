"""Command line: python3 -m part_maker.cli make --pdf DS.pdf --name SX1280 --footprint FP.kicad_mod \
        --footprint-ref Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm [--pages 7,8] [--compare LIB.kicad_sym] \
        [--out DIR]
Writes <name>.kicad_sym, <name>_report.md, <name>.json. Exit 0 only if every check passes."""
import argparse
import json
import os
import sys

from . import pipeline, compare, kicad_read, symbol_gen


def main(argv=None):
    ap = argparse.ArgumentParser(prog="part_maker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make")
    mk.add_argument("--pdf", required=True)
    mk.add_argument("--name", required=True)
    mk.add_argument("--footprint")
    mk.add_argument("--footprint-ref", default="")
    mk.add_argument("--package", default="")
    mk.add_argument("--pages")
    mk.add_argument("--compare", help="reference .kicad_sym holding a symbol with the same name")
    mk.add_argument("--out", default=".")
    a = ap.parse_args(argv)
    pages = [int(x) for x in a.pages.split(",")] if a.pages else None
    res = pipeline.make_part(a.name, a.pdf, footprint=a.footprint, footprint_ref=a.footprint_ref, package=a.package,
                             pages=pages, datasheet_ref=os.path.basename(a.pdf))
    os.makedirs(a.out, exist_ok=True)
    if res["symbol"]:
        open(os.path.join(a.out, f"{a.name}.kicad_sym"), "w").write(symbol_gen.wrap_lib([res["symbol"]]))
    open(os.path.join(a.out, f"{a.name}_report.md"), "w").write(res["report"])
    json.dump(pipeline.to_json(res), open(os.path.join(a.out, f"{a.name}.json"), "w"), indent=1, default=str)
    print(res["report"])
    ok = res["summary"]["passed"]
    if a.compare:
        c = compare.compare(res["pins"], kicad_read.symbol_pins(a.compare, a.name))
        print(compare.format_compare(c, f"{a.name} vs {os.path.basename(a.compare)}"))
        ok &= c["match"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
