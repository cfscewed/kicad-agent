"""Register make_part / make_part_status in /opt/clusterhub/app/agent_server.py (idempotent).
The import is guarded: if part_maker can't load, the parts server still starts (without these two tools)
and logs why. Usage: python3 patch_cnat.py /opt/clusterhub/app/agent_server.py"""
import re
import sys

MARK = "# part_maker tools"
ANCHOR = "TOOLS = [_passthrough(f) for f in TOOLS]"
ADD = (f"{MARK} (v1.9, guarded)\n"
       "try:\n"
       "    from part_maker.server_tool import make_part, make_part_status, part_decisions, review_part  # noqa: E402\n"
       "    TOOLS += [make_part, make_part_status, part_decisions, review_part]\n"
       "    from part_maker.select import find_parts  # noqa: E402\n"
       "    TOOLS += [find_parts]\n"
       "except Exception as _pm_err:  # noqa: BLE001 - keep the parts server up without part_maker\n"
       "    import sys as _pm_sys\n"
       "    print(f\"part_maker tools not loaded: {type(_pm_err).__name__}: {_pm_err}\", file=_pm_sys.stderr)\n\n")

path = sys.argv[1]
src = open(path, encoding="utf-8").read()
if f"{MARK} (v1.9, guarded)" in src:
    print("agent_server.py: already has the guarded part_maker tools")
    sys.exit(0)
if MARK in src:                                   # older block (v1.2 / v1.3) -> replace it
    src = re.sub(r"# part_maker tools \(v1\.2\)\n.*?TOOLS \+= \[make_part, make_part_status\]\n\n?", "", src, flags=re.S)
    src = re.sub(r"# part_maker tools \(v1\.[3-8], guarded\)\n.*?file=_pm_sys\.stderr\)\n\n?", "", src, flags=re.S)
if src.count(ANCHOR) != 1:
    print(f"agent_server.py: anchor line not found once ({src.count(ANCHOR)}x) - not patched")
    sys.exit(2)
src = src.replace(ANCHOR, ADD + ANCHOR)
open(path, "w", encoding="utf-8").write(src)
print("agent_server.py: make_part + make_part_status registered (guarded import)")
