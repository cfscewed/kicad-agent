# kicad-ci v4.2 (cnat, after kicad-ci-jlc v3, kicad-ci v4 or v4.1)

Each board gets one BOM and one PNP (pick-and-place, formerly CPL), with plain names:

- `<name>-BOM.xlsx` and `.csv`: Comment | Designator | Footprint | Manufacturer | MFG PN | LCSC Part # | Qty
- `<name>-PNP.xlsx` and `.csv`: Designator | Mid X | Mid Y | Layer | Rotation, origin at the lower-left corner of the board

They replace BOM.xlsx, bom.csv, bom-jlc.csv, positions.csv, `<name>-BOM-JLCPCB.*` and `<name>-CPL-JLCPCB.*`. The next build of a repo also
removes the old copies from its docs/ folder and links the new ones in the README. Results of earlier builds on the NAS stay as they are.

Included from v4.1: the result is NOT READY, with the reasons, when a board has open connections, short circuits, crossing tracks, tracks in
a keep-out area or copper too close to the edge, and FAIL when ERC or DRC found any other error, also when `FAIL_ON` is empty.

The files in `ci/` already hold all of this. Rebuild the image after an update: `docker build -t kicad-ci:latest ci`.
