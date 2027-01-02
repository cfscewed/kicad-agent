# altium-agent

Turns a KiCad project made by the KiCad agent into an Altium Designer project: schematic pages, board, symbol and footprint libraries, design rules and 3D models.
It works from the finished KiCad files on Forgejo. Nothing is placed or routed again, and no language model is used.

## Use

In the dashboard chat, attach the board's `.md` and write `make this an altium project`. Also understood:

- `convert my-board to altium`, or `/altium my-board`
- `make this an altium project` later in a chat where the `.md` was sent before
- `Build this board and make it an altium project`: always builds first, then converts

A board that isn't on Forgejo yet is built by the KiCad agent first, if the `.md` has a `Design name:` line. When the agent asks about a part, answer it: the Altium project follows when the board is built.

The project is found by the line ``Design name: `my-board` `` in the `.md`. With several versions of a board (`my-board`, `my-board-2`) the one built last is taken, and the reply says so.
The reply has a download. The files are also saved in the folder `altium/` of the project on Forgejo, and as a zip in the project's folder on the NAS.

On the command line: `~/altium-agent/altium-agent my-board.md`, `... my-board`, `... --folder ~/kicad/my-board`, `... --list`.

## Install

On the machine with the dashboard: `bash install.sh`. It uses the KiCad agent's settings in `~/.config/kicad-agent` (`forgejo.env`, `machines.env`, `nas.cred`).
Undo: `bash ~/altium-agent/rollback_altium_v1.sh`. Needs Python 3.12 or newer. The KiCad agent itself isn't changed.

## What is checked

Before anything is saved, the finished Altium files are read back. Every net must join the same pins in the KiCad board, the Altium schematic and the Altium board, and no part, via or track may be missing. Otherwise the run stops and saves nothing.

## Limits

- It is written for schematics as the KiCad agent draws them: pages joined by global labels. Sheet pins, hierarchical labels and buses are refused with a message.
- KiCad boards of the agent don't say how thick the layers are. The usual JLCPCB stack-up is used then.
- 3D models stored in the board are used as they are (STEP only), the others come from KiCad's public library. A model that isn't there is left out and listed in `README.txt`.
- Spacing rules by voltage (`.kicad_dru`) become Altium rules. Other custom rules are listed.
- A BOM is added only when the KiCad project has a complete one.

## Settings

`ALTIUM_CHAT=0` (dashboard part off), `ALTIUM_AGENT_HOME`, `ALTIUM_3D=0` (don't download 3D models), `KICAD_3DMODELS` (your own copy of KiCad's models).

The file formats are written with [altium-monkey](https://pypi.org/project/altium-monkey/), which pip installs. Its licence is AGPL-3.0: keep that in mind if you pass on a changed copy or offer this as a service.
