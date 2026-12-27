"""Register bom_parts in /opt/clusterhub/app/agent_server.py (idempotent, guarded import).
Usage: python3 patch_server.py /opt/clusterhub/app/agent_server.py"""
import sys

MARK = "# bom_pn v1 tool (guarded)"
ANCHOR = "TOOLS = [_passthrough(f) for f in TOOLS]"
ADD = (f"{MARK}\n"
       "try:\n"
       "    from part_maker.bom_pn import bom_parts  # noqa: E402\n"
       "    TOOLS += [bom_parts]\n"
       "except Exception as _bp_err:  # noqa: BLE001 - keep the parts server up without it\n"
       "    import sys as _bp_sys\n"
       "    print(f\"bom_pn tool not loaded: {type(_bp_err).__name__}: {_bp_err}\", file=_bp_sys.stderr)\n\n")
path = sys.argv[1]
src = open(path, encoding="utf-8").read()
if MARK in src:
    print("agent_server.py: bom_parts already registered"); sys.exit(0)
if src.count(ANCHOR) != 1:
    print(f"agent_server.py: anchor line found {src.count(ANCHOR)}x - not patched"); sys.exit(2)
open(path, "w", encoding="utf-8").write(src.replace(ANCHOR, ADD + ANCHOR))
print("agent_server.py: bom_parts registered (guarded import)")
