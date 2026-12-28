#!/usr/bin/env bash
# Build every KiCad project in the repo: ERC, DRC, schematic PDF, BOM, Gerbers + drill, fab zip,
# pick-and-place, JLCPCB BOM + CPL (.xlsx), STEP, PCB PDF, renders. Writes ./outputs/<project>/ and SUMMARY.md.
# If /nas-outputs is mounted (runner volume), also copies to /nas-outputs/<owner>/<repo>/<YYYY-MM-DD_HHMM>_<sha>/.
#   FAIL_ON="erc drc"   which checks fail the job (default both; set FAIL_ON="" to never fail)
set -uo pipefail
FAIL_ON="${FAIL_ON-erc drc}"
OUT_ROOT="${OUT_ROOT:-outputs}"
mkdir -p "$OUT_ROOT"
SUMMARY="$OUT_ROOT/SUMMARY.md"
REPO="${GITHUB_REPOSITORY:-${FORGEJO_REPOSITORY:-local/repo}}"
SHA="${GITHUB_SHA:-$(git rev-parse HEAD 2>/dev/null || echo nogit)}"
echo "# KiCad build - $REPO @ ${SHA:0:8}" > "$SUMMARY"
echo "$(date '+%F %T') · $(kicad-cli version)" >> "$SUMMARY"
overall=0; notready=""

run() {  # run <label> <cmd...>  - logs, never aborts the script
  local label="$1"; shift
  if "$@" >>"$LOG" 2>&1; then echo "  - $label: ok" >> "$SUMMARY"; return 0
  else echo "  - $label: FAILED (see build.log)" >> "$SUMMARY"; return 1; fi
}

mapfile -t PROJECTS < <(find . -name '*.kicad_pro' -not -path './outputs/*' -not -path './.git/*' | sort)
[[ ${#PROJECTS[@]} -gt 0 ]] || { echo "No .kicad_pro files found" | tee -a "$SUMMARY"; exit 0; }

for pro in "${PROJECTS[@]}"; do
  dir=$(dirname "$pro"); name=$(basename "$pro" .kicad_pro)
  sch="$dir/$name.kicad_sch"; pcb="$dir/$name.kicad_pcb"
  out="$OUT_ROOT/$name"; mkdir -p "$out/gerbers"; LOG="$out/build.log"; : > "$LOG"
  echo -e "\n## $name\n" >> "$SUMMARY"
  echo "::group::$name"

  if [[ -f "$sch" ]]; then
    kicad-cli sch erc --format report --severity-error --exit-code-violations -o "$out/erc.rpt" "$sch" >>"$LOG" 2>&1
    rc=$?; errs=$(grep -oE '\*\* ERC messages: [0-9]+' "$out/erc.rpt" 2>/dev/null | grep -oE '[0-9]+$' || echo "?")
    if [[ $rc -eq 0 ]]; then echo "  - ERC: PASS" >> "$SUMMARY"
    else echo "  - ERC: **FAIL** ($errs errors) - erc.rpt" >> "$SUMMARY"; [[ " $FAIL_ON " == *" erc "* ]] && overall=1; fi
    run "Schematic PDF" kicad-cli sch export pdf -o "$out/schematic.pdf" "$sch"
    run "BOM (CSV)" kicad-cli sch export bom -o "$out/bom.csv" --group-by Value,Footprint \
        --fields 'Reference,Value,Footprint,${QUANTITY},${DNP},MPN,Manufacturer,Datasheet' \
        --labels 'Reference,Value,Footprint,Qty,DNP,MPN,Manufacturer,Datasheet' "$sch" \
      || run "BOM (CSV, default fields)" kicad-cli sch export bom -o "$out/bom.csv" "$sch"
    [[ -f "$out/bom.csv" ]] && run "BOM (Excel)" bom2xlsx "$out/bom.csv" "$out/BOM.xlsx" "$name" "$sch"
    run "Netlist" kicad-cli sch export netlist -o "$out/$name.net" "$sch"
    # kicad-ci-jlc v1/v3: JLCPCB BOM (Comment | Designator | Footprint | Manufacturer | MFG PN | JLCPCB Part #) from the MPN / Manufacturer / LCSC fields
    run "BOM (JLCPCB CSV)" kicad-cli sch export bom -o "$out/bom-jlc.csv" --group-by '' --ref-range-delimiter '' \
        --fields 'Reference,Value,Footprint,MPN,Manufacturer,LCSC,${DNP}' --labels 'Reference,Value,Footprint,MPN,Manufacturer,LCSC,DNP' "$sch" \
      && run "JLCPCB BOM (Excel)" jlcfab bom "$out/bom-jlc.csv" "$out/${name}-BOM-JLCPCB.xlsx"
  fi

  if [[ -f "$pcb" ]]; then
    kicad-cli pcb drc --format report --severity-error --schematic-parity --exit-code-violations -o "$out/drc.rpt" "$pcb" >>"$LOG" 2>&1
    rc=$?
    if [[ $rc -eq 0 ]]; then echo "  - DRC (+ schematic parity): PASS" >> "$SUMMARY"
    else echo "  - DRC (+ schematic parity): **FAIL** - drc.rpt" >> "$SUMMARY"; [[ " $FAIL_ON " == *" drc "* ]] && overall=1; fi
    # kicad-ci v4: a board with open connections, shorts or copper at the edge is never a PASS, whatever FAIL_ON says
    why=""
    for k in "unconnected_items:open connections" "shorting_items:short circuits" "tracks_crossing:crossing tracks" \
             "items_not_allowed:tracks or vias in a keep-out area" "copper_edge_clearance:copper too close to the board edge"; do
      n=$(grep -c "^\[${k%%:*}\]" "$out/drc.rpt" 2>/dev/null) || true
      [[ "${n:-0}" -gt 0 ]] && why+="${why:+, }$n ${k#*:}"
    done
    [[ -f "$out/drc.rpt" ]] || why="the rule check did not run"
    if [[ -n "$why" ]]; then echo "  - **NOT READY TO ORDER**: $why" >> "$SUMMARY"; notready+="${notready:+; }$name: $why"; fi
    run "Gerbers (board plot settings)" kicad-cli pcb export gerbers --board-plot-params -o "$out/gerbers/" "$pcb"
    run "Drill (Excellon + map)" kicad-cli pcb export drill --format excellon --generate-map --map-format pdf -o "$out/gerbers/" "$pcb"
    (cd "$out/gerbers" && zip -q -r "../${name}-fab.zip" .) && echo "  - Fab zip: ${name}-fab.zip" >> "$SUMMARY"
    mv "$out/${name}-fab.zip" "$out/fab.zip" 2>/dev/null
    run "Pick & place" kicad-cli pcb export pos --format csv --units mm --side both -o "$out/positions.csv" "$pcb"
    # kicad-ci-jlc v1: JLCPCB CPL (Designator | Mid X | Mid Y | Layer | Rotation), origin = board lower-left corner
    [[ -f "$out/positions.csv" ]] && run "JLCPCB CPL (Excel)" jlcfab cpl "$out/positions.csv" "$out/${name}-CPL-JLCPCB.xlsx" "$pcb"
    run "PCB PDF" kicad-cli pcb export pdf --layers F.Cu,B.Cu,F.Silkscreen,B.Silkscreen,Edge.Cuts --mode-single -o "$out/pcb.pdf" "$pcb" \
      || run "PCB PDF (legacy flags)" kicad-cli pcb export pdf --layers F.Cu,B.Cu,F.SilkS,B.SilkS,Edge.Cuts -o "$out/pcb.pdf" "$pcb"
    run "STEP" kicad-cli pcb export step --subst-models -f -o "$out/$name.step" "$pcb"
    # 3D renders need an OpenGL context - try under a virtual display; harmless if it fails
    # 3D renders need OpenGL - software (llvmpipe) under a virtual display; fall back to a flat 2D render
    for side in top bottom; do
      if ! run "3D render $side" xvfb-run -a -s "-screen 0 1920x1080x24" kicad-cli pcb render --side "$side" \
            --quality high --background opaque -w 1600 -h 1000 --zoom 0.9 -o "$out/render-$side.png" "$pcb"; then
        if [[ $side == top ]]; then L="F.Cu,F.Mask,F.Silkscreen,Edge.Cuts"; else L="B.Cu,B.Mask,B.Silkscreen,Edge.Cuts"; fi
        kicad-cli pcb export svg --layers "$L" --exclude-drawing-sheet --page-size-mode 2 \
            $([[ $side == bottom ]] && echo --mirror) -o "$out/render-$side.svg" "$pcb" >>"$LOG" 2>&1 \
          && rsvg-convert -w 1600 -b white "$out/render-$side.svg" -o "$out/render-$side.png" >>"$LOG" 2>&1 \
          && echo "  - 2D render $side: ok (3D unavailable)" >> "$SUMMARY"
      fi
    done
  fi
  echo "::endgroup::"
done

if [[ -n "$notready" ]]; then echo -e "\nRESULT: NOT READY ($notready)" >> "$SUMMARY"
elif ! grep -qF "**FAIL**" "$SUMMARY"; then echo -e "\nRESULT: PASS" >> "$SUMMARY"; else echo -e "\nRESULT: FAIL (see ERC and DRC above)" >> "$SUMMARY"; fi
cat "$SUMMARY"
if [[ -d /nas-outputs ]]; then
  dest="/nas-outputs/$REPO/$(date '+%Y-%m-%d_%H%M')_${SHA:0:8}"
  mkdir -p "$dest" && cp -r "$OUT_ROOT"/. "$dest"/ && echo "Copied outputs to NAS: $dest"
fi
exit $overall
