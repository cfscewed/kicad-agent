#!/usr/bin/env bash
# Makes machines ready to place and route boards (plan-fix v1.13). Runs on LLM-Machine and changes no agent code.
#   bash setup_kicad_host.sh             this machine: KiCad and Java containers, Freerouting, and a check of all machines
#   bash setup_kicad_host.sh key         shows the public key that the Windows PC's installer asks for
#   bash setup_kicad_host.sh pc ADDRESS  connects the Windows PC after its installer has run
#   bash setup_kicad_host.sh no-pc       forgets the Windows PC
#   bash setup_kicad_host.sh check       shows which machines can be used
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CFG="$HOME/.config/kicad-agent/machines.env"
IMG=linuxserver/kicad:9.0.6; JAVA=eclipse-temurin:25-jre
V=2.6.0; SHA1=b3623cb0b28620d9a34768c91dce046345739fee
PY="$HERE/.venv/bin/python3"; [ -x "$PY" ] || PY=python3
check() { [ -f "$HERE/kicad_agent/kicad_host.py" ] || return 0; echo "Machines for KiCad, in this order:"; (cd "$HERE" && "$PY" -m kicad_agent.kicad_host) || true; }
setpc() {   # writes or removes KICAD_PC, everything else in the file stays
  mkdir -p "$(dirname "$CFG")"; touch "$CFG"; chmod 600 "$CFG"
  local t; t="$(mktemp "$CFG.XXXX")"; grep -v '^KICAD_PC=' "$CFG" > "$t" || true
  if [ -n "$1" ]; then [ -z "$(tail -c 1 "$t")" ] || echo >> "$t"; echo "KICAD_PC=$1" >> "$t"; fi
  mv "$t" "$CFG"
}
KEY="$HOME/.ssh/id_ed25519"; [ -f "$KEY.pub" ] || { [ ! -f "$HOME/.ssh/id_rsa.pub" ] || KEY="$HOME/.ssh/id_rsa"; }

case "${1:-local}" in
local)
  command -v docker >/dev/null || { echo "Docker is not installed on this machine."; exit 1; }
  dk() { docker "$@"; }
  if ! docker info >/dev/null 2>&1; then
    if ! id -nG "$(id -un)" | tr ' ' '\n' | grep -qx docker; then
      echo "Adding $(id -un) to the docker group, so the agent can start the KiCad container (this gives the login full control of Docker)."
      sudo usermod -aG docker "$(id -un)"
    fi
    dk() { local c; c="$(printf '%q ' docker "$@")"; DK="$c" sg docker -c 'exec bash -c "$DK"'; }     # the group counts from the next sign-in; sg uses it now
    dk info >/dev/null 2>&1 || { echo "Docker does not answer. Is it running? Try: sudo systemctl start docker"; exit 1; }
  fi
  if ! dk image inspect $IMG >/dev/null 2>&1; then
    free=$(df --output=avail -BG "$HOME" | tail -n 1 | tr -dc 0-9)
    [ "$free" -ge 20 ] || { echo "Only $free GB of disk are free, 20 GB are needed."; exit 1; }
    echo "Getting the KiCad container, about 5 GB on disk ..."; dk pull -q $IMG
  fi
  dk image inspect $JAVA >/dev/null 2>&1 || dk pull -q $JAVA
  mkdir -p "$HOME/freerouting"
  if [ ! -f "$HOME/freerouting/freerouting-$V.jar" ]; then
    echo "Getting Freerouting $V ..."
    curl -fsSL --retry 4 --retry-delay 5 -o "$HOME/freerouting/fr.part" "https://repo1.maven.org/maven2/app/freerouting/freerouting/$V/freerouting-$V-executable.jar"
    echo "$SHA1  $HOME/freerouting/fr.part" | sha1sum -c --quiet -
    mv "$HOME/freerouting/fr.part" "$HOME/freerouting/freerouting-$V.jar"
  fi
  ln -sfn "freerouting-$V.jar" "$HOME/freerouting/freerouting.jar"
  dk run --rm --entrypoint python3 $IMG -c 'import pcbnew; print("KiCad", pcbnew.Version(), "is ready on this machine.")' 2>/dev/null | grep ready
  check ;;
key)
  [ -f "$KEY.pub" ] || ssh-keygen -q -t ed25519 -N "" -f "$KEY"
  cat "$KEY.pub" ;;
pc)
  [ -n "${2:-}" ] || { echo "Usage: bash $0 pc ADDRESS"; exit 1; }
  TO="kicad@${2%%:*}"; PORT=2222; [[ "$2" != *:* ]] || PORT="${2##*:}"
  echo "Connecting to $TO, port $PORT ..."
  ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new -p "$PORT" "$TO" \
    "docker image inspect $IMG $JAVA >/dev/null && test -f ~/freerouting/freerouting.jar && echo The Windows PC answers: KiCad, Java and Freerouting are there, \$(nproc) processor threads." \
    || { echo "The Windows PC is not ready. Its installer must have finished, and you must be signed in to Windows. Nothing changed."; exit 1; }
  setpc "$TO:$PORT"; check ;;
no-pc) setpc ""; echo "The Windows PC is no longer used."; check ;;
check) check ;;
*) sed -n 2,7p "$0"; exit 1 ;;
esac
