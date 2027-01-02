# plan-fix v1.19: the 3D models are inside the board file

**What was wrong.** The boards only held links to 3D files, such as `${KICAD9_3DMODEL_DIR}/...`. A computer without KiCad's 3D library shows a bare board then. Some links also point to files that KiCad's library does not have.

**What changes.** Before a board is saved to the NAS and Forgejo, the agent fetches the 3D model of every part as STEP and stores it in the `.kicad_pcb` itself (KiCad 9 "embedded files"). The parts then show in KiCad on any computer, in the STEP file and in the pictures.

- Sources: KiCad's public library (kept in `~/.cache/kicad-agent/3dmodels`), then your own libraries on the Pi.
- A part without a model gets a plain grey block. Its size comes from the footprint's outline, its height is a guess. The agent's answer names these parts.
- When the library can't be reached, the link stays as it was and the answer says so. Save again later.
- Test points, fiducials, mounting holes and solder jumpers get nothing.
- Parts, tracks and nets are not touched. Files get 0.3 to 1.5 MB larger.

Boards that are already made: `python3 ~/kicad-agent/rebuild_pcb.py DESIGN --save-only` (nothing is placed or routed again).

`KICAD_AGENT_3D=0` switches it off. Undo: `bash ~/kicad-agent/rollback_plan_fix_v1.19.sh`
