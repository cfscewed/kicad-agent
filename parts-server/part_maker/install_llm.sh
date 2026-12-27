#!/usr/bin/env bash
# part_maker planner hook - run ON LLM-Machine:  bash ~/part_maker_v1.9.1/install_llm.sh
# Adds kicad_agent/part_step.py, patches agent.py + planner.py (backups first, rolled back if the import fails),
# restarts llm-dashboard.service. Add --no-restart to skip the restart (a running design would be stopped).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
KA="${PM_AGENT_DIR:-$HOME/kicad-agent}"
PKG="$KA/kicad_agent"
PY="$KA/.venv/bin/python"
STAMP="$(date +%Y%m%d-%H%M%S)"
BK="$KA/backups/part_maker-$STAMP"
[ -f "$PKG/planner.py" ] || { echo "ERROR: $PKG/planner.py not found - run this on LLM-Machine"; exit 1; }
[ -x "$PY" ] || PY=python3

mkdir -p "$BK"
cp -a "$PKG/agent.py" "$PKG/planner.py" "$BK/"
[ -f "$PKG/part_step.py" ] && cp -a "$PKG/part_step.py" "$BK/"
echo "== backup: $BK"

rollback() { echo "ROLLING BACK"; cp -a "$BK/agent.py" "$BK/planner.py" "$PKG/";
             if [ -f "$BK/part_step.py" ]; then cp -a "$BK/part_step.py" "$PKG/"; else rm -f "$PKG/part_step.py"; fi; exit 1; }

echo "== mock test of the planner step"
(cd "$HERE" && "$PY" -I -c "
import sys; sys.path.insert(0, 'llm_machine'); import part_step, json
calls=[]
def tool(n, a):
    calls.append(n)
    if n == 'part_decisions': return json.dumps({})
    return json.dumps({'job':'J1'}) if n=='make_part' else json.dumps({'status':'done','result':{'mpn':'X','status':'saved','symbol':'Powell_Auto:X'}})
still, made, md, swaps = part_step.make_missing([('X','m',[])], '/tmp/pm_llm_selftest', lambda m: None, tool,
                                         lambda n: ('exact','Powell_Auto:X',''), lambda n: None, sleep=lambda s: None)
assert still == [] and 'Generated parts' in md, (still, md)
print('   planner step: PASS')
") || { echo "mock test failed - nothing changed"; exit 1; }

cp "$HERE/llm_machine/part_step.py" "$PKG/part_step.py"
"$PY" "$HERE/tools/patch_llm.py" "$PKG" || rollback
(cd "$KA" && "$PY" -c "import kicad_agent.planner as p, kicad_agent.part_step as s; print('   import ok, step enabled:', s.enabled('x'))") || rollback

if [ "${1:-}" = "--no-restart" ]; then
  echo "Not restarted. Restart later:  sudo systemctl restart llm-dashboard  (or systemctl --user restart llm-dashboard)"
elif systemctl --user cat llm-dashboard.service >/dev/null 2>&1; then
  systemctl --user restart llm-dashboard.service; sleep 3; systemctl --user is-active llm-dashboard.service
else
  sudo systemctl restart llm-dashboard.service; sleep 3; systemctl is-active llm-dashboard.service
fi
echo
echo "Installed. Live check through the parts server (saves nothing):"
echo "  cd $KA && $PY $HERE/tools/pm_live_check.py SX1280 LR2021"
