"""Batch test on cnat: run part_maker on parts that are NOT in your libraries (nothing is saved to a library).

Run on cnat:   sudo python3 /opt/clusterhub/part_maker_v1/tools/pm_batch_test.py [--limit 25] [--list FILE]
For each MPN in tools/batch_candidates.txt (in order): skip it if the planner would already find it in the parts
index; otherwise find/download its datasheet (index > DigiKey > Mouser > LCSC), extract the pins, build the symbol and
the IPC footprint, cross-check with LCSC, run every check and KiCad - with save=false. Stops after --limit parts
that had a datasheet. Datasheets it downloads ARE added to the datasheet index (that's where they belong anyway).
Output: /mnt/nas/clusterhub/part_maker_test/batch-<time>/  summary.md, summary.csv, reports/, debug/
"""
import argparse
import csv
import json
import os
import re
import shutil
import sys
import time
import traceback

sys.path.insert(0, os.environ.get("PM_APP_DIR", "/opt/clusterhub/app"))
from part_maker import clusterhub as ch  # noqa: E402

ch.load_env()
from part_maker import server_tool as st, extract, package  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.environ.get("PM_OUT_ROOT", "/mnt/nas/clusterhub/part_maker_test")


def in_library(mpn):
    """Planner rules (lookup_part) + the v1.6 same-part check, so the skip list matches what the planner does."""
    try:
        import core
        import parts
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "llm_machine"))
        from part_step import symbol_matches
    except Exception:  # noqa: BLE001
        return None
    up = mpn.upper()
    cands = [mpn, mpn[:-1] + "x"] + [mpn[:n] for n in range(len(mpn) - 1, max(4, len(mpn) - 5), -1)]
    for c in dict.fromkeys(cands):
        try:
            hits = parts.search(core.db, c, "symbol", limit=10).get("parts", [])
        except Exception:  # noqa: BLE001
            return None
        for h in hits:
            if h.get("kind", "symbol") != "symbol":
                continue
            n = str(h.get("name", "")).upper()
            if (n == up or n.endswith("_" + up) or f"_{up}_" in n or (len(up) >= 6 and up in n) or
                    n.startswith(c.upper()) or c.upper().startswith(n.rstrip("X"))) and symbol_matches(mpn, h["name"]):
                return f"{h.get('lib')}:{h.get('name')}"
    return None


def short(x, n=140):
    return re.sub(r"\s+", " ", str(x))[:n]


ap = argparse.ArgumentParser()
ap.add_argument("--limit", type=int, default=25)
ap.add_argument("--list", default=os.path.join(HERE, "batch_candidates.txt"))
ap.add_argument("--include-library", action="store_true", help="also test parts already in the index")
a = ap.parse_args()

cands = []
for line in open(a.list):
    line = line.split("#", 1)[0].strip()
    if line:
        mpn, _sp, note = line.partition(" ")
        cands.append((mpn.strip(), note.strip()))
out = os.path.join(OUT_ROOT, "batch-" + time.strftime("%Y%m%d-%H%M%S"))
for d in ("reports", "debug"):
    os.makedirs(os.path.join(out, d), exist_ok=True)
os.environ["PM_REPORT_DIR"] = os.path.join(out, "reports")
st.REPORT_DIR = os.environ["PM_REPORT_DIR"]
rows, tested, skipped = [], 0, []
t_all = time.time()
for mpn, note in cands:
    if tested >= a.limit:
        break
    lib = None if a.include_library else in_library(mpn)
    if lib:
        print(f"skip  {mpn:22} already in your libraries as {lib}", flush=True)
        skipped.append((mpn, lib))
        continue
    t0 = time.time()
    job = {"job": "batch" + re.sub(r"[^A-Za-z0-9]", "", mpn)[:20], "mpn": mpn, "datasheet": "", "footprint": "",
           "lib": "Powell_Auto", "save": False}
    try:
        st.run_job(job)
        r = job["result"]
    except Exception as e:  # noqa: BLE001
        r = {"status": "failed", "errors": [f"crash: {type(e).__name__}: {e}"], "trace": traceback.format_exc()}
    has_ds = bool(r.get("datasheet"))
    if has_ds:
        tested += 1
    s = r.get("summary") or {}
    fails = [c[0] for c in (r.get("footprint_checks") or []) if not c[1]]
    srcs = r.get("footprint_sources") or {}
    row = {"mpn": mpn, "expected": note, "result": r.get("status"), "confidence": r.get("confidence", ""),
           "seconds": round(time.time() - t0), "datasheet_from": short(r.get("datasheet_source", ""), 60),
           "pin_pages": ",".join(map(str, r.get("pages") or [])), "pins": len(r.get("pins") or []),
           "footprint": r.get("footprint") or "", "footprint_status": r.get("footprint_status") or "",
           "lcsc": ((r.get("lcsc") or {}).get("part") or {}).get("lcsc", ""),
           "lcsc_package": ((r.get("lcsc") or {}).get("part") or {}).get("package", ""),
           "ep_from": short(srcs.get("D2", ""), 40), "lcsc_check_fails": " ".join(fails),
           "errors": short("; ".join((s.get("errors") or []) + (r.get("errors") or [])), 300),
           "warnings": short("; ".join(s.get("warnings") or []), 300),
           "footprint_reason": short(r.get("footprint_reason") or "", 200)}
    rows.append(row)
    flag = {"review": "REVIEW", "failed": "FAILED"}.get(r.get("status"), r.get("status"))
    print(f"{flag:7} {mpn:22} {row['seconds']:4d}s pins {row['pins']:3} fp {row['footprint_status'] or '-':9} "
          f"{short(row['errors'] or row['warnings'] or row['footprint'], 110)}", flush=True)
    # debug material for anything that did not pass cleanly
    if r.get("status") != "review" or r.get("confidence") != "high" or row["errors"]:
        try:
            dbg = [f"# {mpn}  ({note})", json.dumps(r, indent=1, default=str)[:20000]]
            pdf = r.get("datasheet_path")
            if pdf and os.path.isfile(pdf):
                cand = extract.find_pin_pages(pdf)[:4]
                dbg.append(f"pin-page candidates: {cand}")
                pages = package.full_text(pdf)
                want = sorted({p for p, _s in cand[:2]} | set(r.get("pages") or []) |
                              set((r.get("package_pages") or [])[-3:]))
                for n in want:
                    if 0 < n <= len(pages):
                        dbg.append(f"===== page {n} =====\n{pages[n - 1][:6000]}")
            open(os.path.join(out, "debug", re.sub(r"[^A-Za-z0-9_.-]", "_", mpn) + ".txt"), "w").write("\n\n".join(dbg))
        except Exception as e:  # noqa: BLE001
            print(f"        (debug dump failed: {e})")

# summary
keys = list(rows[0].keys()) if rows else ["mpn"]
with open(os.path.join(out, "summary.csv"), "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=keys)
    w.writeheader()
    w.writerows(rows)
count = {}
for r in rows:
    k = f"{r['result']}/{r['confidence'] or '-'}"
    count[k] = count.get(k, 0) + 1
reasons = {}
for r in rows:
    for e in re.split(r";\s*", r["errors"]):
        k = e.split(":")[0].strip()
        if k:
            reasons[k] = reasons.get(k, 0) + 1
md = [f"# part_maker batch test  {time.strftime('%Y-%m-%d %H:%M')}", "",
      f"{tested} parts tested with a datasheet, {len(rows)} attempted, {len(skipped)} skipped (already in libraries), "
      f"{round((time.time() - t_all) / 60, 1)} min. save=false: nothing written to any library.", "",
      "Outcomes: " + ", ".join(f"{k} {v}" for k, v in sorted(count.items())), "",
      "Most common errors: " + ", ".join(f"{k} ({v})" for k, v in sorted(reasons.items(), key=lambda x: -x[1])[:10]), "",
      "| part | expected | result | conf | pins | footprint | fp | LCSC | LCSC check fails | errors |",
      "|---|---|---|---|---|---|---|---|---|---|"]
for r in rows:
    md.append(f"| {r['mpn']} | {r['expected']} | {r['result']} | {r['confidence']} | {r['pins']} | {r['footprint']} | "
              f"{r['footprint_status']} | {r['lcsc']} {r['lcsc_package']} | {r['lcsc_check_fails']} | "
              f"{(r['errors'] or r['footprint_reason'])[:160]} |")
if skipped:
    md += ["", "Skipped (already in your libraries): " + ", ".join(f"{m} ({l})" for m, l in skipped)]
open(os.path.join(out, "summary.md"), "w").write("\n".join(md) + "\n")
shutil.make_archive(os.path.expanduser(f"~{os.environ.get('SUDO_USER', '')}/pm_batch_results"), "zip", out)
if os.environ.get("SUDO_USER"):
    os.system(f"chown -R {os.environ['SUDO_USER']}: '{out}' ~{os.environ['SUDO_USER']}/pm_batch_results.zip 2>/dev/null")
print("\n" + "\n".join(md[:6]))
print(f"\noutput: {out}\nzip:    ~/pm_batch_results.zip")
