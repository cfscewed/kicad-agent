#!/usr/bin/env bash
# Removes the board brief builder from cnat. Your boards and own blocks are kept in ~/brief-builder-data-<date>.
set -euo pipefail
D="$HOME/brief-builder"
sudo systemctl disable --now brief-builder.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/brief-builder.service; sudo systemctl daemon-reload
rm -rf "$D/data/source_cache"
if [ -n "$(ls -A "$D/data" 2>/dev/null)" ]; then K="$HOME/brief-builder-data-$(date +%Y%m%d-%H%M%S)"; mv "$D/data" "$K"; echo "Boards kept in $K"; fi
rm -rf "$D"; echo "Board brief builder removed."
