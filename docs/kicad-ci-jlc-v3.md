# kicad-ci-jlc v3 - JLCPCB BOM + CPL in the Pi 5 KiCad CI (cnat, ~/picluster/stacks/kicad-ci)

> Since plan-fix v1.9 and kicad-ci v4.2 these files are called `<name>-BOM` and `<name>-PNP`, see [kicad-ci-v4.2.md](kicad-ci-v4.2.md).

Every CI build (kicad-build) now also writes, per project, in the layout of JLC's samples
(Sample-BOM_JLCSMT.xlsx and JLCSMT_Sample_CPL1.xlsx):
- <name>-BOM-JLCPCB.xlsx: Comment | Designator ("R5,R6") | Footprint (no library prefix) | JLCPCB Part #（optional）.
  One line per value + footprint. The part number comes from an LCSC field on the symbol, if there is one.
- <name>-CPL-JLCPCB.xlsx: Designator | Mid X ("30.3975mm") | Mid Y | Layer (Top/Bottom) | Rotation.
  Origin = the board's lower-left corner (from the Edge.Cuts outline), so it works on any board.
v3: the BOM has Manufacturer and MFG PN columns (from the MPN / Manufacturer fields the KiCad agent now writes
  into every symbol, filled from DigiKey). v2: each workbook also comes as .csv (same columns, UTF-8); both go to docs/ and the README links.
Fiducials, mounting holes, test pads and solder jumpers are left out of both.
kicad-publish copies both to docs/ and links them in the README block, next to the BOM and schematic.
The files also land on the NAS with the rest of the outputs.

jlcfab.py is the same writer the KiCad agent (agent-rules v4.8) uses, so CI and agent files match.

Install (on cnat): bash install.sh
- backs up the stack folder to ~/backups/kicad-ci.bak-jlc-<time>, patches kicad-build.sh, kicad-publish.sh,
  Dockerfile (8 anchored edits, safe to re-run), adds jlcfab.py
- refreshes kicad-ci:latest by adding the new scripts on top of the current image (KiCad is not
  re-installed or upgraded); the old image stays as kicad-ci:pre-jlc
Undo: bash ~/rollback_kicad_ci_jlc_v1.sh

Tested here: the patched kicad-build on KiCad 9.0.6 (amd64) with water-sensor-node-v4: both workbooks
written, CPL identical to the agent's, kicad-publish copies and links them; install, re-install and rollback.
