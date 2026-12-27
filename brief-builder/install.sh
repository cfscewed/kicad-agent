#!/usr/bin/env bash
# Board brief builder v1.1. Run this ON LLM-Machine. It copies the KiCad agent's checks and the program to cnat and
# installs it there. Nothing on LLM-Machine is changed. Run it again after every update of the KiCad agent.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; AG="${AGENT_DIR:-$HOME/kicad-agent}"; M="$HOME/.config/kicad-agent/machines.env"
[ -f "$M" ] && . "$M"
CNAT="${CNAT:-${KICAD_PI:-}}"
[ -n "$CNAT" ] && [ -n "${LLM_HOST:-}" ] || { echo "Set KICAD_PI and LLM_HOST in $M first. Nothing changed."; exit 1; }
LLM_HOST="$LLM_HOST"; LLM_PORT="${LLM_PORT:-8090}"; ENVF="$HOME/.config/kicad-agent/parts.env"
[ -f "$AG/kicad_agent/planner.py" ] || { echo "No KiCad agent at $AG. Run this on LLM-Machine."; exit 1; }
grep -q 'def is_given' "$AG/kicad_agent/brief_plan.py" 2>/dev/null || { echo "The KiCad agent needs plan_fix_v1.5 first. Nothing changed."; exit 1; }
[ -f "$ENVF" ] || { echo "Missing $ENVF (address of the parts server). Nothing changed."; exit 1; }
echo "1/4 Connecting to cnat"
ssh -o BatchMode=yes -o ConnectTimeout=8 "$CNAT" true || { echo "ssh to $CNAT without a password does not work. Nothing changed."; exit 1; }
TMP="$(mktemp -d)"; chmod 700 "$TMP"; trap 'rm -rf "$TMP"' EXIT
echo "2/4 Collecting the agent's checks and the model server's settings"
mkdir -p "$TMP/bb"; cp -r "$HERE/cnat/." "$TMP/bb/"; mkdir -p "$TMP/bb/app/agent"
cp -r "$AG/kicad_agent" "$TMP/bb/app/agent/"; rm -rf "$TMP/bb/app/agent/kicad_agent/__pycache__"
date '+%Y-%m-%d %H:%M' > "$TMP/bb/app/agent/COPIED"
umask 077; cp "$ENVF" "$TMP/bb/parts.env"
python3 "$HERE/find_key.py" "$LLM_HOST" "$LLM_PORT" "$TMP/bb/llm.env" || exit 1
echo "3/4 Copying to cnat"
IN=".brief-builder-incoming"
tar -C "$TMP" -czf - bb | ssh -o BatchMode=yes "$CNAT" "rm -rf ~/$IN && mkdir -m 700 ~/$IN && tar -C ~/$IN -xzf -"
echo "4/4 Installing on cnat (it may ask for your cnat password)"
ssh -t "$CNAT" "bash ~/$IN/bb/install_cnat.sh; r=\$?; rm -rf ~/$IN; exit \$r"
