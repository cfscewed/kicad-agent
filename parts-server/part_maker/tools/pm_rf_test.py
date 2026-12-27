"""Real-datasheet test on cnat: SX1280 + LR2021 datasheets -> symbols, KiCad-validated, compared with Powell_RF.

Run on cnat:  sudo python3 /opt/clusterhub/part_maker_v1/tools/pm_rf_test.py
Options:      --sx1280 PDF  --lr2021 PDF   use these datasheet files instead of the index lookup
              --pages N[,N]                force the pin-table pages (applies to both; prefer per-part below)
              --sx1280-pages 7,8  --lr2021-pages 9,10
Nothing is saved to any library. Output: /mnt/nas/clusterhub/part_maker_test/<time>/
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.environ.get("PM_APP_DIR", "/opt/clusterhub/app"))
from part_maker import clusterhub as ch  # noqa: E402

ch.load_env()
from part_maker import pipeline, kicad_read, compare, symbol_gen, extract, package, fpbuild  # noqa: E402

REF = os.environ.get("PM_REF", "/mnt/nas/clusterhub/kicad-libs/Powell_RF.kicad_sym")
OUT_ROOT = os.environ.get("PM_OUT_ROOT", "/mnt/nas/clusterhub/part_maker_test")


def pages_arg(s):
    return [int(x) for x in s.split(",") if x.strip()] if s else None


ap = argparse.ArgumentParser()
ap.add_argument("--sx1280")
ap.add_argument("--lr2021")
ap.add_argument("--sx1280-pages")
ap.add_argument("--lr2021-pages")
ap.add_argument("--no-kicad", action="store_true", help="skip the kicad-cli validation")
a = ap.parse_args()

out = os.path.join(OUT_ROOT, time.strftime("%Y%m%d-%H%M%S"))
os.makedirs(out, exist_ok=True)
summary, all_ok = [], True
for name, pdf, pg in (("SX1280", a.sx1280, a.sx1280_pages), ("LR2021", a.lr2021, a.lr2021_pages)):
    print(f"\n######## {name}")
    try:
        pdf = pdf or ch.find_datasheet(name)
    except FileNotFoundError as e:
        print(f"  no datasheet: {e}")
        summary.append(f"{name}: NO DATASHEET in the index")
        all_ok = False
        continue
    props = kicad_read.symbol_props(REF, name)
    fpref = props.get("Footprint", "")
    fp = ch.find_footprint(fpref) if fpref else None
    print(f"  datasheet: {pdf}")
    print(f"  footprint: {fpref} -> {fp or 'NOT FOUND'}")
    res = pipeline.make_part(name, pdf, footprint=fp, footprint_ref=fpref, pages=pages_arg(pg),
                             datasheet_ref=os.path.basename(pdf), lib="Powell_AutoTest",
                             description=props.get("Description", ""))
    print(f"  pin-table page candidates (page, score): {res.get('page_candidates')}")
    print(f"  used pages {res['pages']}, mapping {res['mapping']} ({res['extraction_confidence']}), {len(res['pins'])} pins")
    for x in res["extract_problems"][:15]:
        print(f"    note: {x}")
    s = res["summary"]
    print(f"  checks: {'PASSED' if s['passed'] else 'FAILED'} (confidence {s['confidence']})")
    for e in s["errors"]:
        print(f"    ERROR {e}")
    for w in s["warnings"]:
        print(f"    warn  {w}")
    cmp = compare.compare(res["pins"], kicad_read.symbol_pins(REF, name))
    ctext = compare.format_compare(cmp, f"{name} vs Powell_RF:{name}")
    print("  " + ctext.replace("\n", "\n  "))
    kc = "skipped"
    if res["symbol"] and not a.no_kicad:
        r = ch.kicad_check(res["symbol"])
        kc = "KiCad OK" if r["ok"] else f"KiCad REJECTED: {r['errors']}"
        for w in r.get("warnings", []):
            print(f"    kicad warn: {w}")
        pv = ch.preview_path(r.get("preview_id"))
        if pv and os.path.isfile(pv):
            shutil.copy(pv, os.path.join(out, f"{name}_preview.png"))
        if r.get("normalized"):
            open(os.path.join(out, f"{name}_kicad_normalized.kicad_sym"), "w").write(r["normalized"])
    print(f"  kicad-cli: {kc}")
    # v1.3: the part's own IPC-7351B footprint (datasheet text + LCSC cross-check), compared with yours
    n_ep = [p for p in res["pins"] if any("exposed pad" in n for n in p.notes)]
    pages_txt = package.full_text(pdf)
    fb = fpbuild.build(name, pages_txt, len(res["pins"]) - len(n_ep), bool(n_ep), lib="Powell_AutoTest")
    lc = fb.get("lcsc") or {}
    print(f"  IPC footprint: {fb['status'].upper()} {fb.get('name') or ''}  {fb.get('reason') or ''}")
    if lc.get("part"):
        print(f"    LCSC: {lc['part']['lcsc']} {lc['part']['model']} ({lc['part']['package']}) land pattern: "
              f"{lc.get('summary')}")
    elif lc.get("error"):
        print(f"    LCSC: {lc['error']}")
    for k, v in fb["sources"].items():
        print(f"    {k:14} {v}")
    for cid, okk, det in fb["checks"]:
        print(f"    {'ok ' if okk else 'BAD'} {cid}: {det}")
    for n in fb.get("notes") or []:
        print(f"    note: {n}")
    fp_ok = fb["status"] == "confident"
    if fb.get("text"):
        open(os.path.join(out, f"{name}_{fb['name']}.kicad_mod"), "w").write(fb["text"])
        ours = kicad_read.footprint_pads(fb["text"])["pads"]
        theirs = kicad_read.footprint_pads(fp)["pads"] if fp else {}
        common = [k for k in ours if k in theirs]
        if common:
            dc = max(((ours[k]["x"] - theirs[k]["x"]) ** 2 + (ours[k]["y"] - theirs[k]["y"]) ** 2) ** 0.5 for k in common)
            ds = max(max(abs(ours[k]["w"] - theirs[k]["w"]), abs(ours[k]["h"] - theirs[k]["h"])) for k in common)
            print(f"    vs your {fpref}: {len(ours)}/{len(theirs)} pads, centres within {dc:.3f} mm, sizes within {ds:.3f} mm")
        if not a.no_kicad:
            kf = ch.kicad_check(fb["text"], "footprint")
            print(f"    kicad-cli footprint: {'OK' if kf['ok'] else 'REJECTED ' + str(kf.get('errors'))}")
            fp_ok &= bool(kf["ok"])
            pv = ch.preview_path(kf.get("preview_id"))
            if pv and os.path.isfile(pv):
                shutil.copy(pv, os.path.join(out, f"{name}_footprint_preview.png"))
    json.dump({k: v for k, v in fb.items() if k != "text"}, open(os.path.join(out, f"{name}_footprint.json"), "w"),
              indent=1, default=str)
    ok = s["passed"] and cmp["match"] and not kc.startswith("KiCad REJECTED")
    all_ok &= ok
    summary.append(f"{name}: checks {'pass' if s['passed'] else 'FAIL'}, Powell_RF {'match' if cmp['match'] else 'MISMATCH'}, "
                   f"{kc}, IPC footprint: {fb['status']}{' + KiCad OK' if fp_ok else ''} {fb.get('name') or ''}")
    if res["symbol"]:
        open(os.path.join(out, f"{name}.kicad_sym"), "w").write(symbol_gen.wrap_lib([res["symbol"]]))
    open(os.path.join(out, f"{name}_report.md"), "w").write(res["report"] + "\n```\n" + ctext + "\n```\n")
    json.dump(pipeline.to_json(res), open(os.path.join(out, f"{name}.json"), "w"), indent=1, default=str)
    if not res["pins"] or not ok:     # debug dump: raw tables on the candidate pages
        cand = sorted({p for p, _s in (res.get("page_candidates") or [])[:4]} | set(res["pages"] or []))
        tabs = extract.tables_on_pages(pdf, cand)
        json.dump(tabs, open(os.path.join(out, f"{name}_tables_debug.json"), "w"), indent=1)
        texts = extract.page_texts(pdf, cand)
        open(os.path.join(out, f"{name}_pages_debug.txt"), "w").write(
            "\n".join(f"===== page {k} =====\n{v}" for k, v in texts.items()))

print("\n======== SUMMARY")
for line in summary:
    print("  " + line)
print(f"  output: {out}")
print("  RESULT:", "ALL PASS" if all_ok else "SEE ABOVE")
os.system(f"chown -R --reference='{os.path.dirname(OUT_ROOT)}' {OUT_ROOT} 2>/dev/null") if os.geteuid() == 0 else None
sys.exit(0 if all_ok else 1)
