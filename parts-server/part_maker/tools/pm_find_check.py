"""Live check of the v1.9 part picker against DigiKey (saves nothing, makes nothing).
Run ON cnat:  cd /opt/clusterhub/app && sudo /opt/clusterhub/venv/bin/python ~/part_maker_v1.9.1/tools/pm_find_check.py
Optional: your own specs, e.g.  ... pm_find_check.py "48V sync buck 12V 3A"
Writes /tmp/pm_find_debug.json (search requests, counts and rejection reasons - no keys) for troubleshooting."""
import json
import os
import sys

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "llm_machine"))
from part_maker import select as sel  # noqa: E402
import part_step as ps  # noqa: E402

texts = sys.argv[1:] or ["80V Sync Buck 5V 2A", "20V Buck 3V3", "20V Buck 3V6 1A"]
debug = {}
bad = 0
for t in texts:
    n = ps.parse_need(t)
    print(f"\n== {t}")
    if not n or not n.get("vin_max") or not n.get("vout"):
        print("   can't read input and output voltage from that")
        bad += 1
        continue
    print(f"   needs: {ps._say_need(n)}")
    try:
        r = sel.find_parts(n["kind"], n["vin_max"], n["vout"], n["iout"], n["sync"], n=6)
    except Exception as e:  # noqa: BLE001
        print(f"   FAILED: {type(e).__name__}: {e}")
        debug[t] = {"error": str(e), **json.loads(json.dumps(sel.DEBUG, default=str))}
        bad += 1
        continue
    debug[t] = json.loads(json.dumps(sel.DEBUG, default=str))
    print(f"   DigiKey: {r['searched']} looked at, {r['passed']} pass every check ({r.get('parts', '?')} different parts), "
          f"parameter filters used: {r['param_filters']}")
    for c in r["candidates"]:
        v = f"  (+{len(c['variants'])} grades)" if c.get("variants") else ""
        print(f"   {c.get('score', 0):5.1f}  {c['mpn']:22} {c['mfr'][:20]:20} {c['package'][:20]:20} stock {c['stock']:>7}  "
              f"${c['price'] or 0:.2f}  {', '.join(c['why'])}{v}")
    if not r["candidates"]:
        bad += 1
        print("   no candidates - first rejection reasons:")
        for mpn, why in (sel.DEBUG.get("rejected") or [])[:8]:
            print(f"     {mpn}: {'; '.join(why)}")
json.dump(debug, open("/tmp/pm_find_debug.json", "w"), indent=1)
print("\nDetails: /tmp/pm_find_debug.json")
print("RESULT:", "OK" if not bad else f"{bad} search(es) found nothing - send me /tmp/pm_find_debug.json")
