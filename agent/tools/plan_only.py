"""Read the module plan of a brief and look up every part. Designs and saves nothing."""
import os
import sys

sys.path.insert(0, os.getcwd())
from kicad_agent import board_rules as BR, brief_plan as BP, part_rules as PR, planner as P

P.log = lambda m: None
idea = "Design this board in KiCad: 4 layers, 140 x 100 mm.\n\n" + open(sys.argv[1], encoding="utf-8").read()
BR.set_idea(idea)
p = BP.plan(idea, P._clean_plan, P.log)
if not p:
    sys.exit("NOT READY: no module plan in this brief")
bad = []
for m in p["modules"]:
    print(f"  {m['name']:10} " + (f"copy of {m['copy_of']}" if m.get("copy_of") else ", ".join(m["parts"])))
lines, missing = P.check_parts(p)
bad += [f"part not in the libraries: {n}" for n, _m, _f in missing]
bad += [l for l in lines if l.startswith("variant")]
for r in BR.parts_table(idea):
    if not BR._exists("symbol", r["symbol"]):
        bad.append(f"symbol not found: {r['symbol']}")
    bad += [f"footprint not found: {f}" for f in r["footprints"] if not BR._exists("footprint", f)]
for m in p["modules"]:
    sym = P._mcu_of(m)
    if sym:
        wrong = BP.apply_pin_map({"pins": {}}, idea, PR._pin_info(sym))[1]
        print(f"  MCU {sym}: {len(BP.pin_map(idea))} pins from the brief's pin map")
        bad += [f"MCU pin map does not match the symbol: {', '.join(wrong)}"] if wrong else []
print(f"  board {p['board']}")
given = {}
if not bad:
    try:
        given = BP.given_modules(idea)
    except ValueError as e:
        bad.append(str(e))
if given and not bad:                      # join all modules and run the whole-board check, without saving anything
    print(f"  {sum(map(len, given.values()))} parts with exact connections; checking the joined board (a minute or two)...", flush=True)
    got = {}

    def save(merged):
        got["spec"] = merged
        return merged["name"], "{}"

    def no_model(*a, **k):
        raise RuntimeError("a module has no connections in the brief")

    P._save, P.run_module, P.fetch_prompt_datasheets = save, no_model, lambda i: None
    P._cache_save, P._cache_load = lambda *a: None, lambda *a: None
    P.part_step.answer_pending = lambda *a, **k: None
    try:
        res = P.design(idea, None)
        if "spec" not in got:
            bad.append(res)
        elif "Problems still in" in res:
            bad += [x.lstrip("- ") for x in res.split("Problems still in")[1].splitlines()[1:]]
        else:
            print(f"  whole board: {len(got['spec']['parts'])} parts, 0 problems")
    except Exception as e:
        bad.append(f"{type(e).__name__}: {e}")
if bad:
    print("NOT READY:\n  - " + "\n  - ".join(dict.fromkeys(bad)))
    sys.exit(1)
print(f"READY: {len(p['modules'])} modules, every part, symbol and footprint found")
