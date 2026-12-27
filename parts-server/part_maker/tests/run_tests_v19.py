"""v1.9 self-test: modules that name a function without a part number ('80V Sync Buck 5V 2A') get a real part.
DigiKey answers are mocks in the V4 KeywordSearch shape. Run: python3 -I tests/run_tests_v19.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "llm_machine"))
FAILS = []


def ok(cond, msg):
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


import part_step as ps  # noqa: E402
from part_maker import select as sel  # noqa: E402

T = tempfile.mkdtemp(prefix="pm19-")
ps.PENDING = os.path.join(T, "runs", "pending_question.json")
ps.ANSWERS = os.path.join(T, "runs", "part_answers.json")


def prod(mpn, vin, vomin, vomax, io, sync="Yes", pkg="8-SO PowerPad", otype="Adjustable", func="Step-Down",
         stock=5000, price=2.1, status="Active", nout="1", mfr="Texas Instruments"):
    pr = [("Function", func), ("Output Configuration", "Positive"), ("Topology", "Buck"), ("Output Type", otype),
          ("Number of Outputs", nout), ("Voltage - Input (Min)", "4.2V"), ("Voltage - Input (Max)", vin),
          ("Voltage - Output (Min/Fixed)", vomin), ("Voltage - Output (Max)", vomax), ("Current - Output", io),
          ("Synchronous Rectifier", sync), ("Supplier Device Package", pkg)]
    return {"ManufacturerProductNumber": mpn, "Manufacturer": {"Name": mfr},
            "Description": {"DetailedDescription": f"Buck Switching Regulator IC {mpn}"},
            "QuantityAvailable": stock, "UnitPrice": price, "DatasheetUrl": f"//www.ti.com/lit/{mpn}.pdf",
            "ProductStatus": {"Status": status},
            "Parameters": [{"ParameterText": a, "ValueText": b} for a, b in pr]}


CATALOG = [
    prod("LMR38020SDDAR", "80V", "1V", "75V", "2A"),
    prod("LMR38020SDDA", "80V", "1V", "75V", "2A"),                       # same part, other packaging
    prod("LM5164DDAR", "100V", "1.2V", "90V", "1A", sync="Yes"),          # 1 A: too little
    prod("LM5013DDAR", "100V", "1.2V", "90V", "3.5A", sync="No"),         # not synchronous
    prod("MAX17505ATP+T", "60V", "0.9V", "54V", "1.7A"),                  # 60 V: too low
    prod("LMR38020FDDAR-OLD", "80V", "1V", "75V", "2A", status="Obsolete"),
    prod("LMR36520BGA", "80V", "1V", "75V", "2A", pkg="12-DSBGA"),         # package can't be built
    prod("LM5166XDRCR", "65V", "1.2V", "50V", "0.5A"),
    prod("TPS62130RGTR", "17V", "0.9V", "6V", "3A", pkg="16-VQFN (3x3)"),
    prod("TPS629210DRLR", "17V", "0.6V", "5.5V", "1A", pkg="SOT-583"),
    prod("TPS62933DRLR", "30V", "0.8V", "22V", "3A", pkg="SOT-583"),
    prod("LMR51420YFDDCR", "36V", "0.6V", "28V", "2A", pkg="SOT-23-THN"),
    prod("TPS563201DDCR", "17V", "0.76V", "7V", "3A", pkg="SOT-23-6", price=0.4, stock=90000),
    prod("TPS62A01ADRLR", "5.5V", "0.6V", "4V", "1A", pkg="SOT-563"),     # 5.5 V in: too low for 20 V
    prod("TPS62160DGKR", "17V", "3.3V", "-", "1A", otype="Fixed", pkg="8-VSSOP"),
    prod("LMR33630ADDAR", "36V", "1V", "24V", "3A", pkg="8-SO PowerPad", stock=20000, price=1.4),
]


def fake_search(body):
    """Stand-in for DigiKey: first call returns the category's products and its parametric filter values;
    a call with ParameterFilterRequest returns only products matching those value ids."""
    calls.append(body)
    pf = ((body.get("FilterOptionsRequest") or {}).get("ParameterFilterRequest") or {}).get("ParameterFilters")
    prods = CATALOG
    if pf:
        ids = {f["ParameterId"]: {v["Id"] for v in f["FilterValues"]} for f in pf}
        def keep(p):
            pr = {x["ParameterText"]: x["ValueText"] for x in p["Parameters"]}
            names = {1: "Voltage - Input (Max)", 2: "Current - Output", 3: "Synchronous Rectifier", 4: "Function"}
            return all(pr[names[k]] in v for k, v in ids.items())
        prods = [p for p in CATALOG if keep(p)]
    vals = {}
    for p in CATALOG:
        for x in p["Parameters"]:
            vals.setdefault(x["ParameterText"], set()).add(x["ValueText"])
    filt = [{"ParameterId": i, "ParameterName": n, "FilterValues": [{"ValueId": v, "ValueName": v} for v in sorted(vals[n])]}
            for i, n in ((1, "Voltage - Input (Max)"), (2, "Current - Output"), (3, "Synchronous Rectifier"), (4, "Function"))]
    off = body.get("Offset", 0)
    return {"Products": prods[off:off + 50], "ProductsCount": len(prods),
            "FilterOptions": {"ParametricFilters": filt,
                              "TopCategories": [{"Category": {"Id": 739, "Name": "DC DC Switching Regulators"}},
                                                {"Category": {"Id": 714, "Name": "DC DC Switching Controllers"}}]}}


calls = []
print("== values")
ok(sel.num("3V3", "V") == 3.3 and sel.num("500mA", "A") == 0.5 and sel.num("80V", "V") == 80 and sel.num("-", "V") is None,
   "3V3, 500mA, 80V, '-' read right")

print("== spec checks are code, against DigiKey's parameters")
need = {"kind": "buck", "vin_max": 80.0, "vout": 5.0, "iout": 2.0, "sync": True}
cands, stats = sel.find(need, search=fake_search)
mp = [c["mpn"] for c in cands]
print(f"   passed: {mp}  {stats}")
ok(mp == ["LMR38020SDDAR"], "80V sync buck 5V 2A -> only LMR38020 passes (one entry for its two packagings)")
rej = dict(sel.DEBUG.get("rejected") or [])
ok(any("synchronous" in r for r in rej.get("LM5013DDAR", [])) or "LM5013DDAR" not in mp, "non-synchronous part refused")
ok("LMR36520BGA" not in mp and "LMR38020FDDAR-OLD" not in mp, "BGA package and obsolete part refused")
ok(any(b.get("FilterOptionsRequest", {}).get("ParameterFilterRequest") for b in calls),
   "second search filters by DigiKey parameter values (input voltage, current, sync)")
ok(all(str(b["FilterOptionsRequest"]["CategoryFilter"][0]["Id"]) == "739" for b in calls), "switching-regulator category")

need = {"kind": "buck", "vin_max": 20.0, "vout": 3.3, "iout": 1.0, "sync": False}
cands, _ = sel.find(need, search=fake_search)
mp = [c["mpn"] for c in cands]
print(f"   20V buck 3V3: {mp}")
ok(mp and "TPS62A01ADRLR" not in mp and "TPS62160DGKR" not in mp and "TPS563201DDCR" not in mp,
   "20V buck 3V3: 5.5 V and 17 V parts refused")
ok(mp[0] in ("LMR33630ADDAR", "TPS62933DRLR", "LMR51420YFDDCR"), f"a 30-36 V part ranks first ({mp[0]})")
need36 = {"kind": "buck", "vin_max": 20.0, "vout": 3.6, "iout": 1.0, "sync": False}
ok(all(c["vout_min"] <= 3.6 <= c["vout_max"] for c in sel.find(need36, search=fake_search)[0]), "3V6: output range covers 3.6 V")

print("== ranking like a designer would (cases from the live DigiKey run, 2026-12-05)")
def live(mpn, mfr, pkg, vin, vo, vmax, io, sync, price, stock, freq, otype="Adjustable"):
    x = prod(mpn, vin, vo, vmax, io, sync=sync, pkg=pkg, otype=otype, price=price, stock=stock, mfr=mfr)
    x["Parameters"].append({"ParameterText": "Frequency - Switching", "ValueText": freq})
    x["Description"]["DetailedDescription"] = f"Buck {mfr} {pkg} {vin} {io}"
    return x
LIVE = [live("LTC7103EUHE#TRPBF", "Analog Devices Inc.", "36-QFN (5x6)", "105V", "1V", "105V", "2.3A", "Yes", 15.27, 2366, "Up to 1MHz"),
        live("LTC7103IUHE#TRPBF", "Analog Devices Inc.", "36-QFN (5x6)", "105V", "1V", "105V", "2.3A", "Yes", 16.63, 6341, "Up to 1MHz"),
        live("LTC7103HUHE#TRPBF", "Analog Devices Inc.", "36-QFN (5x6)", "105V", "1V", "105V", "2.3A", "Yes", 17.40, 2932, "Up to 1MHz"),
        live("LMR38025FSQDRRRQ1", "Texas Instruments", "12-WSON (3x3)", "80V", "1V", "75V", "2.5A", "Yes", 4.72, 422, "200kHz ~ 2.2MHz")]
c80, st = sel.find({"kind": "buck", "vin_max": 80.0, "vout": 5.0, "iout": 2.0, "sync": True},
                   search=lambda b: {"Products": LIVE if not b.get("Offset") else [], "FilterOptions": {}})
ok([c["mpn"] for c in c80][0] == "LMR38025FSQDRRRQ1" and len(c80) == 2 and len(c80[1]["variants"]) == 2,
   f"80 V: $4.72 TI 12-pin first, LTC7103 grades merged into one: {[c['mpn'] for c in c80]}")
LIVE33 = [live("LM2575GDP-3.3", "TAEJIN", "8-SOP-PP", "40V", "3.3V", "-", "1A", "No", 0.67, 13825, "52kHz", "Fixed"),
          live("LM2596DP-3.3", "TAEJIN", "8-SOP-PP", "40V", "3.3V", "-", "3A", "No", 0.80, 13594, "150kHz", "Fixed"),
          live("TS30011-M033QFNR", "Semtech Corporation", "16-QFN (3x3)", "24V", "3.3V", "-", "1A", "Yes", 1.97, 77829, "1MHz", "Fixed"),
          live("BD9P235EFV-CE2", "Rohm Semiconductor", "20-HTSSOP-B", "40V", "3.3V", "-", "2A", "Yes", 3.45, 25514, "2.2MHz", "Fixed"),
          live("LT1765EFE-3.3#TRPBF", "Analog Devices Inc.", "16-TSSOP-EP", "25V", "3.3V", "-", "3A", "No", 16.39, 36781, "1.25MHz", "Fixed")]
c33, _ = sel.find({"kind": "buck", "vin_max": 20.0, "vout": 3.3, "iout": 1.0, "sync": False},
                  search=lambda b: {"Products": LIVE33 if not b.get("Offset") else [], "FilterOptions": {}})
m33 = [c["mpn"] for c in c33]
ok(m33[0] == "TS30011-M033QFNR" and m33.index("LM2575GDP-3.3") > m33.index("BD9P235EFV-CE2"),
   f"3V3: synchronous 1 MHz part first, 52 kHz clone last: {m33}")

ok([sel.pins(x) for x in ("36-QFN (5x6)", "SOT-583", "TSOT-23-6", "8-SOIC", "SOT-23-THN")] == [36, 0, 6, 8, 0],
   "pin counts from package names")
print("== reading the module")
m = {"name": "POWER", "prompt": "80V sync buck from VBAT_IN to 5V0, 2 A load. 20V buck from 5V0 to 3V3 and 20V buck "
     "from 5V0 to 3V6 1A. TPS7A47 LDO from 5V0 to 1V8.", "parts": ["TPS7A47"]}
needs = ps.module_needs(m)
ok([(n["kind"], n["vin_max"], n["vout"], n["iout"], n["sync"]) for _c, n in needs] ==
   [("buck", 80, 5, 2, True), ("buck", 20, 3.3, 1, False), ("buck", 20, 3.6, 1, False)],
   "three converters described by function; the LDO with a part number is left alone")
ok(ps.module_needs({"name": "80V-SYNC-BUCK-5V-2A", "prompt": "power stage", "parts": []})[0][1]["vout"] == 5,
   "the module name alone is enough")
ok(ps.module_needs({"name": "P", "prompt": "buck to 5V0", "parts": []}, vin_hint=48)[0][1]["vin_max"] == 57.6,
   "no rating in the text: input range from the prompt + 20 %")
ok(ps.module_needs({"name": "P", "prompt": "Sync buck from VBAT_IN (3S-12S) to 5V0", "parts": []})[0][1]["vin_max"] == 60.5,
   "3S-12S battery -> 50.4 V + 20 %")

print("== pick_parts: library first, else make the best candidates in turn")
library = {"LMR33630ADDAR"}
made = []


def tool(name, args):
    if name == "find_parts":
        n = {k: args[k] for k in ("kind", "vin_max", "vout", "iout", "sync")}
        c, st = sel.find(n, search=fake_search)
        return json.dumps({"need": sel.describe(n), "candidates": c, **st})
    if name == "part_decisions":
        return json.dumps({})
    if name == "make_part":
        made.append(args["mpn"])
        return json.dumps({"job": "J-" + args["mpn"]})
    if name == "make_part_status":
        mpn = args["job"][2:]
        if mpn == "TPS62933DRLR":                     # this one needs a review: the next candidate is tried
            return json.dumps({"status": "done", "result": {"mpn": mpn, "status": "review",
                                                             "summary": {"errors": [], "warnings": ["name_corrections: x"]}}})
        library.add(mpn)
        return json.dumps({"status": "done", "result": {"mpn": mpn, "status": "saved", "symbol": f"Powell_Auto:{mpn}"}})
    raise AssertionError(name)


def lookup(n):
    return ("exact", f"Powell_Auto:{n}", "") if n.upper() in library else ("missing", "", "")


log = []
p = {"modules": [dict(m, parts=list(m["parts"]))]}
r = ps.pick_parts(p, "board", os.path.join(T, "runs", "r1"), log.append, tool, lookup, lambda n: None,
                  sleep=lambda s: None)
parts = p["modules"][0]["parts"]
print("   " + "\n   ".join(x for x in log if x.startswith("[pick]")))
ok(parts[0] == "TPS7A47" and "LMR38020SDDAR" in parts, "80V sync buck -> LMR38020SDDAR made and added")
ok("LMR33630ADDAR" in parts and "LMR33630ADDAR" not in made, "20V buck 3V3 -> LMR33630 already in the library, not made again")
ok(parts.count("LMR33630ADDAR") == 1 and len(parts) == 3 and not r["stop"] and r["changed"],
   "both 20 V bucks use LMR33630 (listed once), no stop")
ok(p["modules"][0]["prompt"].count("Use LMR33630ADDAR") == 2, "the prompt still asks for two of them")
ok("Use LMR38020SDDAR as the synchronous buck" in p["modules"][0]["prompt"], "the module prompt names the part")
ok("# Picked parts" in r["md"] and "LMR38020SDDAR" in r["md"] and "Other parts that pass" in r["md"], "picked_parts.md report")

print("== the planner dropped your specs: they come from your own prompt")
idea = "Dual LR2021 board. 80V Sync Buck 5V 2A, 20V Buck 3V3, 20V Buck 3V6 1A. STM32C542RCT6."
pp = {"modules": [{"name": "POWER-5V", "prompt": "Buck converter from VBAT_IN to 5V0, load up to 1 A", "parts": []},
                  {"name": "RAILS", "prompt": "Buck from 5V0 to 3V3. Buck from 5V0 to 3V6.", "parts": []}]}
seen = []
tool2 = lambda n, a: (seen.append(a) if n == "find_parts" else None, tool(n, a))[1]  # noqa: E731
r7 = ps.pick_parts(pp, idea, os.path.join(T, "runs", "r7"), log.append, tool2, lookup, lambda n: None, sleep=lambda s: None)
ok([(a["vin_max"], a["vout"], a["iout"], a["sync"]) for a in seen] == [(80, 5, 2, True), (20, 3.3, 1, False), (20, 3.6, 1, False)],
   f"80 V / sync / 2 A taken from your prompt: {[(a['vin_max'], a['vout'], a['iout'], a['sync']) for a in seen]}")

print("== a rerun keeps the picks; 'skip X' takes the next candidate; nothing fits -> clear stop")
made.clear()
r2 = ps.pick_parts(p, "board", os.path.join(T, "runs", "r1"), log.append, tool, lookup, lambda n: None, sleep=lambda s: None)
ok(not r2["changed"] and not made, "cached plan: nothing picked or made again")
ps.remember("LMR38020SDDAR", "")                       # 'skip LMR38020SDDAR'
p3 = {"modules": [{"name": "P5", "prompt": "80V sync buck 5V 2A", "parts": []}]}
CATALOG.append(prod("LM5163QDDARQ1", "100V", "1.2V", "90V", "0.5A"))
CATALOG.append(prod("LMR38025DDAR", "80V", "1V", "75V", "2.5A"))
r3 = ps.pick_parts(p3, "x", os.path.join(T, "runs", "r3"), log.append, tool, lookup, lambda n: None, sleep=lambda s: None)
ok(p3["modules"][0]["parts"] == ["LMR38025DDAR"], f"skipped part replaced by the next one: {p3['modules'][0]['parts']}")
p4 = {"modules": [{"name": "P9", "prompt": "200V sync buck 5V 10A", "parts": []}]}
r4 = ps.pick_parts(p4, "x", os.path.join(T, "runs", "r4"), log.append, tool, lookup, lambda n: None, sleep=lambda s: None)
ok(r4["stop"].startswith("Stopped") and "200 V" in r4["stop"] and not p4["modules"][0]["parts"],
   "nothing passes -> stop and ask for the part number (nothing invented)")
r5 = ps.pick_parts({"modules": [{"name": "P", "prompt": "buck to 5V", "parts": []}]}, "x", T, log.append, tool, lookup,
                   lambda n: None, sleep=lambda s: None)
ok("give the input voltage" in r5["stop"], "input voltage unknown -> asks for it")
bad = lambda n, a: json.dumps({"error": "DigiKey not set up"}) if n == "find_parts" else tool(n, a)  # noqa: E731
r6 = ps.pick_parts({"modules": [{"name": "P", "prompt": "48V buck 12V 3A", "parts": []}]}, "x", T, log.append, bad,
                   lookup, lambda n: None, sleep=lambda s: None)
ok("DigiKey search failed" in r6["stop"], "DigiKey down -> says so and stops")

print("== planner patch (on the real planner.py from the context bundle, after the v1.8 hooks)")
ctx = os.environ.get("PM_CTX_PLANNER", "/home/claude/ctx/part_maker_context/llm-machine")
if os.path.isfile(os.path.join(ctx, "planner.py")):
    d = tempfile.mkdtemp(prefix="pm19pkg-")
    for f in ("planner.py", "agent.py"):
        shutil.copy(os.path.join(ctx, f), d)
    shutil.copy(os.path.join(ROOT, "llm_machine", "part_step.py"), d)
    out = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "patch_llm.py"), d], capture_output=True, text=True)
    src = open(os.path.join(d, "planner.py")).read()
    ok(out.returncode == 0 and "part_maker v1.9" in src and src.index("part_step.pick_parts") < src.index("lines, missing = check_parts(p)"),
       "pick step runs before the parts check")
    ok('"find_parts"' in open(os.path.join(d, "agent.py")).read(), "find_parts kept away from the module designer")
    import py_compile
    try:
        py_compile.compile(os.path.join(d, "planner.py"), doraise=True)
        ok(True, "patched planner.py compiles")
    except py_compile.PyCompileError as e:
        ok(False, f"patched planner.py compiles: {e}")
    out2 = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "patch_llm.py"), d], capture_output=True, text=True)
    ok("already patched" in out2.stdout, "patch is idempotent")
else:
    print("  (skipped: no planner.py here)")

print()
print(f"RESULT: {'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
