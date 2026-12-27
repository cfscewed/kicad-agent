"""LLM-Machine -> cnat live check of make_part over MCP (save=false: nothing is written to a library).
Run on LLM-Machine:  cd ~/kicad-agent && .venv/bin/python ~/part_maker_v1.9.1/tools/pm_live_check.py SX1280 LR2021"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.expanduser("~/kicad-agent"))
from kicad_agent.parts_mcp import call_parts_tool  # noqa: E402

for mpn in sys.argv[1:] or ["SX1280"]:
    r = json.loads(call_parts_tool("make_part", {"mpn": mpn, "save": False}))
    if "job" not in r:
        print(f"{mpn}: could not start: {r}")
        continue
    t0 = time.time()
    while True:
        time.sleep(5)
        s = json.loads(call_parts_tool("make_part_status", {"job": r["job"]}))
        if s.get("status") == "done" or time.time() - t0 > 600:
            break
    res = s.get("result") or {}
    sm = res.get("summary") or {}
    fm = res.get("footprint_match") or {}
    print(f"\n{mpn}: {res.get('status')} in {time.time() - t0:.0f} s  (save=false, so 'review' is the best case)")
    print(f"  datasheet {res.get('datasheet')}  pages {res.get('pages')}  pins {len(res.get('pins') or [])}")
    print(f"  footprint {res.get('footprint') or '-'}  ({res.get('footprint_status') or fm.get('status')}"
          f"{': ' + str(res.get('footprint_reason')) if res.get('footprint_reason') else ''})")
    for k, v in (res.get("footprint_sources") or {}).items():
        print(f"    {k:14} {v}")
    for c in res.get("footprint_checks") or []:
        print(f"    {'ok ' if c[1] else 'BAD'} {c[0]}: {c[2]}")
    if res.get("review_url"):
        print(f"  REVIEW CARD {res['review_url']}")
    for e in sm.get("errors", []) + res.get("errors", []):
        print(f"  ERROR {e}")
    for w in sm.get("warnings", []):
        print(f"  warn  {w}")
    print(f"  kicad {res.get('kicad')}  preview {res.get('preview_url')}")
    print(f"  report {res.get('report_file')}")
