"""part_maker self-test (mocks). Run: python3 -I tests/run_tests.py  (from the part_maker_v1 folder)

Positive: mock SX1280 / LR2021 pin-table PDFs -> symbols that match the hand-made Powell_RF pin-for-pin.
Negative: wrong footprint, invented pin, duplicate number, missing ground, bad LLM mapping -> must FAIL.
"""
import copy
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from part_maker import pipeline, kicad_read, checks as ck, extract, compare, symbol_gen  # noqa: E402
from part_maker.pintable import Pin, classify, split_numbers, type_from_code  # noqa: E402

FX = os.path.join(HERE, "fixtures")
REF = os.path.join(FX, "Powell_RF.kicad_sym")
FP24 = os.path.join(FX, "QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm.kicad_mod")
FP28 = os.path.join(FX, "QFN-28-1EP_4x4mm_P0.4mm_EP2.6x2.6mm.kicad_mod")
FP32 = os.path.join(FX, "QFN-32-1EP_5x5mm_P0.5mm_EP3.7x3.7mm.kicad_mod")
FAILS = []


def ok(cond, msg):
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def failed_ids(res):
    return {c["id"] for c in res["checks"] if not c["ok"] and c["severity"] == "error"}


def run_part(name, pdf, fp, fpref):
    res = pipeline.make_part(name, os.path.join(FX, pdf), footprint=fp, footprint_ref=fpref,
                             datasheet_ref=f"{pdf} (mock)", lib="Powell_AutoTest")
    return res


print("== unit: helpers")
ok(split_numbers("5, 13, 20")[0] == ["5", "13", "20"], "split '5, 13, 20'")
ok(split_numbers("13-15")[0] == ["13", "14", "15"], "expand range 13-15")
ok(split_numbers("0 (EP)")[0] == ["0"], "'0 (EP)' is the exposed pad")
ok(split_numbers("A1, B2")[0] == ["A1", "B2"], "BGA balls")
ok(split_numbers("see note")[0] == [], "prose is not a pin number")
ok(type_from_code("I/O") == "bidirectional" and type_from_code("P") == "power_in" and type_from_code("A") == "passive",
   "type codes I/O, P, A")
ok(ck.package_pin_count("QFN-24-1EP_4x4mm_P0.5mm") == 24 and ck.package_pin_count("SOT-23") == 3
   and ck.package_pin_count("TSSOP-20_4.4x6.5mm") == 20, "package pin counts")
ok(kicad_read.footprint_pads(FP24)["ep"] == "25", "QFN-24-1EP exposed pad is pad 25")

results = {}
for name, pdf, fp in (("SX1280", "MOCK_SX1280_datasheet.pdf", FP24), ("LR2021", "MOCK_LR2021_datasheet.pdf", FP32)):
    print(f"== {name}: mock datasheet -> symbol, compare with Powell_RF:{name}")
    fpref = "Package_DFN_QFN:" + os.path.basename(fp)[:-10]
    res = run_part(name, pdf, fp, fpref)
    results[name] = res
    ok(res["summary"]["passed"], f"{name} all checks pass ({res['summary']['errors'] or 'no errors'})")
    ok(res["summary"]["confidence"] == "high", f"{name} confidence high ({res['summary']['confidence']})")
    cmp = compare.compare(res["pins"], kicad_read.symbol_pins(REF, name))
    print(compare.format_compare(cmp, f"{name} vs Powell_RF"))
    ok(cmp["match"] and cmp["pins_ours"] == cmp["pins_ref"], f"{name} pin numbers+names identical to Powell_RF")
    back = kicad_read.symbol_pins(symbol_gen.wrap_lib([res["symbol"]]), name)
    top = {p["name"] for p in back if p["rot"] == 270}
    bot = {p["name"] for p in back if p["rot"] == 90}
    left = {p["name"] for p in back if p["rot"] == 0}
    right = {p["name"] for p in back if p["rot"] == 180}
    ok(bot == {"GND"} or bot <= {"GND", "GND_DCC"}, f"{name} ground at bottom: {sorted(bot)}")
    ok(all(p["type"] in ("power_in", "power_out") for p in back if p["rot"] == 270 and not p["hidden"])
       and {"VBAT", "VR_PA"} <= top, f"{name} power at top: {sorted(top)}")
    ok("NSS" in " ".join(left) and "MISO" in " ".join(right), f"{name} SPI inputs left, MISO right")
    ok(sum(1 for p in back if not p["hidden"] and p["name"] == "GND") == 1, f"{name} GND pins stacked (one visible)")

print("== typo fix needs evidence")
from part_maker.pintable import fix_lookalike_names  # noqa: E402
ps = [classify(Pin(str(i), f"DIO{i}", ds_type="I/O")) for i in (7, 8, 9)] + [classify(Pin("10", "DI010", ds_type="I/O"))]
ok(fix_lookalike_names(ps, "DIO7 DIO8 DIO9 DI010") == [] and ps[-1].name == "DI010",
   "no correction when the corrected name is printed nowhere in the datasheet")
ok(len(fix_lookalike_names(ps, "DIO7 DIO8 DIO9 DI010 ... DIO10")) == 1 and ps[-1].name == "DIO10",
   "corrected when the pinout figure prints DIO10")

print("== negative: wrong footprint (QFN-28 for SX1280)")
r = run_part("SX1280", "MOCK_SX1280_datasheet.pdf", FP28, "Package_DFN_QFN:QFN-28-1EP")
ok(not r["summary"]["passed"] and "pins_match_pads" in failed_ids(r), f"rejected: {r['summary']['errors'][:2]}")

print("== negative: no footprint")
r = run_part("SX1280", "MOCK_SX1280_datasheet.pdf", None, "")
ok(not r["summary"]["passed"] and "pins_match_pads" in failed_ids(r), "rejected without a footprint (pad count unchecked)")

base = results["SX1280"]
ds_text = "\n".join(extract.page_texts(os.path.join(FX, "MOCK_SX1280_datasheet.pdf"), base["pages"]).values())
fp24 = kicad_read.footprint_pads(FP24)

print("== negative: invented pin name (model-style 'BME280_INT' case)")
pins = copy.deepcopy(base["pins"])
pins[5].name = "INT_OUT"
c = ck.run_checks(pins, ds_text, fp24)
ok("names_in_datasheet" in {x["id"] for x in c if not x["ok"]}, "invented name caught")

print("== negative: invented pin number")
pins = copy.deepcopy(base["pins"]) + [classify(Pin("26", "DIO4", ds_type="I/O", ds_number="26"))]
c = ck.run_checks(pins, ds_text, fp24)
bad = {x["id"] for x in c if not x["ok"]}
ok({"numbers_in_datasheet", "pins_match_pads"} <= bad, f"pin 26 caught by {sorted(bad)}")

print("== negative: duplicate pin number with different names")
pins = copy.deepcopy(base["pins"])
pins[3].number = pins[4].number
c = ck.run_checks(pins, ds_text, fp24)
ok("no_duplicate_numbers" in {x["id"] for x in c if not x["ok"]}, "duplicate caught")

print("== negative: ground missing")
pins = [p for p in copy.deepcopy(base["pins"]) if p.role != "ground"]
c = ck.run_checks(pins, ds_text, fp24)
bad = {x["id"] for x in c if not x["ok"]}
ok({"ground_present", "exposed_pad"} <= bad, f"caught by {sorted(bad)}")

print("== negative: repetition loop (18,000-line SX1280 case)")
pins = [classify(Pin(str(i), "GND", ds_type="-", ds_number=str(i))) for i in range(1, 30)] + \
       [classify(Pin("30", "VDD", ds_type="P", ds_number="30"))]
c = ck.run_checks(pins, ds_text, None)
ok("no_repetition_loop" in {x["id"] for x in c if not x["ok"]}, "loop caught")

print("== LLM column mapper: only indices, and re-checked")
hdr = ["Description", "Name", "#", "Kind"]
body = [["Supply", "VDD", "1", "P"], ["Ground", "GND", "2", "-"], ["Reset", "NRST", "3", "I"], ["Data", "SDA", "4", "I/O"]]
good = extract.llm_mapping(hdr, body, lambda prompt: '{"number": 2, "name": 1, "type": 3, "description": 0}')
ok(good == {"number": 2, "name": 1, "type": 3, "description": 0}, "good LLM mapping accepted")
bad = extract.llm_mapping(hdr, body, lambda prompt: '{"number": 0, "name": 1, "type": 3, "description": 2}')
ok(bad is None, "LLM mapping that points 'number' at prose is rejected")
junk = extract.llm_mapping(hdr, body, lambda prompt: 'Here are the pins: 1 VDD, 2 GND ...')
ok(junk is None, "LLM answer with pins instead of a mapping is rejected")
m, conf, _ = extract.heuristic_mapping(hdr, body)
ok(m["number"] == 2 and m["name"] == 1, f"heuristic maps unusual headers by content ({conf})")

print("== output files")
out = tempfile.mkdtemp(prefix="pm-test-")
for name, res in results.items():
    if not res.get("symbol"):
        continue
    open(os.path.join(out, f"{name}.kicad_sym"), "w").write(symbol_gen.wrap_lib([res["symbol"]]))
    open(os.path.join(out, f"{name}_report.md"), "w").write(res["report"])
    json.dump(pipeline.to_json(res), open(os.path.join(out, f"{name}.json"), "w"), indent=1, default=str)
ok(all(os.path.getsize(os.path.join(out, f)) > 500 for f in os.listdir(out)), f"symbols, reports, json written to {out}")

print()
print(f"RESULT: {'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
