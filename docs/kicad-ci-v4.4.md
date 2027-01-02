# kicad-ci v4.4: the 3D files show the parts and are published

The build image has no 3D library, so the STEP file and the pictures showed a bare board, and the STEP file was never copied into the project.

- The models are put into a copy of the board before the STEP file and the pictures are made (`kicad-3d`, the same code as in the KiCad agent v1.19). Older boards work too, as long as gitlab.com can be reached.
- `docs/` and the README get the STEP file (as a zip above 40 MB) and a third picture, the board seen at an angle.
- SUMMARY.md says how many parts have a model and names the ones with a plain block.
- Includes kicad-ci v4.2 and v4.3 and installs them first when they are missing.

Install on cnat: `bash install.sh`. Undo: `bash ~/rollback_kicad_ci_v4.4.sh`.
