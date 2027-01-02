#!/usr/bin/env bash
# Build every KiCad project in the repo: ERC, DRC, schematic PDF, BOM, Gerbers + drill, fab zip,
# PNP (pick-and-place, .xlsx + .csv), STEP, PCB PDF, renders. Writes ./outputs/<project>/ and SUMMARY.md.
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
  out="$OUT_ROOT/$name"; mkdir -p "$out/gerbers"; LOG="$out/build.log"; : > "$LOG"; TMP=$(mktemp -d)
  echo -e "\n## $name\n" >> "$SUMMARY"
  echo "::group::$name"

  if [[ -f "$sch" ]]; then
    kicad-cli sch erc --format report --severity-error --exit-code-violations -o "$out/erc.rpt" "$sch" >>"$LOG" 2>&1
    rc=$?; errs=$(grep -oE '\*\* ERC messages: [0-9]+' "$out/erc.rpt" 2>/dev/null | grep -oE '[0-9]+$' || echo "?")
    if [[ $rc -eq 0 ]]; then echo "  - ERC: PASS" >> "$SUMMARY"
    else echo "  - ERC: **FAIL** ($errs errors) - erc.rpt" >> "$SUMMARY"; [[ " $FAIL_ON " == *" erc "* ]] && overall=1; fi
    run "Schematic PDF" kicad-cli sch export pdf -o "$out/schematic.pdf" "$sch"
    run "Netlist" kicad-cli sch export netlist -o "$out/$name.net" "$sch"
    # kicad-ci v4.2: one BOM, <name>-BOM.xlsx + .csv (Comment | Designator | Footprint | Manufacturer | MFG PN | LCSC Part # | Qty)
    run "Parts list" kicad-cli sch export bom -o "$TMP/parts.csv" --group-by '' --ref-range-delimiter '' \
        --fields 'Reference,Value,Footprint,MPN,Manufacturer,LCSC,${DNP}' --labels 'Reference,Value,Footprint,MPN,Manufacturer,LCSC,DNP' "$sch" \
      && { run "BOM" fabfiles bom "$TMP/parts.csv" "$out/${name}-BOM.xlsx" || {   # kicad-ci v4.3: complete or not at all
             n=$(grep -oE 'BOM NOT WRITTEN, [0-9]+' "$LOG" | grep -oE '[0-9]+$' | tail -1)
             bomwhy="the BOM is not released${n:+, $n lines have no manufacturer or part number}"
             echo "  - **NOT READY TO ORDER**: $bomwhy (the lines are in build.log)" >> "$SUMMARY"; notready+="${notready:+; }$name: $bomwhy"; }; }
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
    # kicad-ci v4.2: one PNP (formerly CPL), <name>-PNP.xlsx + .csv (Designator | Mid X | Mid Y | Layer | Rotation), origin = board lower-left corner
    run "Positions" kicad-cli pcb export pos --format csv --units mm --side both -o "$TMP/positions.csv" "$pcb" \
      && run "PNP" fabfiles pnp "$TMP/positions.csv" "$out/${name}-PNP.xlsx" "$pcb"
    run "PCB PDF" kicad-cli pcb export pdf --layers F.Cu,B.Cu,F.Silkscreen,B.Silkscreen,Edge.Cuts --mode-single -o "$out/pcb.pdf" "$pcb" \
      || run "PCB PDF (legacy flags)" kicad-cli pcb export pdf --layers F.Cu,B.Cu,F.SilkS,B.SilkS,Edge.Cuts -o "$out/pcb.pdf" "$pcb"
    # kicad-ci v4.4: this image has no 3D library, so the models are put into a copy of the board first (kicad-3d = models3d.py of the KiCad agent)
    pcb3="$TMP/$name.kicad_pcb"
    if said=$(kicad-3d "$pcb" "$pcb3" 2>>"$LOG") && [[ -s "$pcb3" ]]; then echo "  - $said" >> "$SUMMARY"; cp "$pro" "$TMP/" 2>/dev/null
    else pcb3="$pcb"; echo "  - 3D models: FAILED, the 3D files may show a bare board (see build.log)" >> "$SUMMARY"; fi
    run "STEP" kicad-cli pcb export step --subst-models -f -o "$out/$name.step" "$pcb3"
    # 3D renders need an OpenGL context - try under a virtual display; harmless if it fails
    # 3D renders need OpenGL - software (llvmpipe) under a virtual display; fall back to a flat 2D render
    for side in top bottom; do
      if ! run "3D render $side" xvfb-run -a -s "-screen 0 1920x1080x24" kicad-cli pcb render --side "$side" \
            --quality high --background opaque -w 1600 -h 1000 --zoom 0.9 -o "$out/render-$side.png" "$pcb3"; then
        if [[ $side == top ]]; then L="F.Cu,F.Mask,F.Silkscreen,Edge.Cuts"; else L="B.Cu,B.Mask,B.Silkscreen,Edge.Cuts"; fi
        kicad-cli pcb export svg --layers "$L" --exclude-drawing-sheet --page-size-mode 2 \
            $([[ $side == bottom ]] && echo --mirror) -o "$out/render-$side.svg" "$pcb" >>"$LOG" 2>&1 \
          && rsvg-convert -w 1600 -b white "$out/render-$side.svg" -o "$out/render-$side.png" >>"$LOG" 2>&1 \
          && echo "  - 2D render $side: ok (3D unavailable)" >> "$SUMMARY"
      fi
    done
    run "3D view" xvfb-run -a -s "-screen 0 1920x1080x24" kicad-cli pcb render --rotate "'-45,0,45'" --perspective \
        --quality high --background opaque -w 1600 -h 1000 --zoom 0.7 -o "$out/render-3d.png" "$pcb3"   # kicad-ci v4.4
  fi
  rm -rf "$TMP"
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
