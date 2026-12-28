# plan-fix v1.8 for the KiCad agent: schematics that read like a person drew them

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.7](plan-fix-v1.7.md).

Before, every pin only had a net name on it. Now (`agent/kicad_agent/schematic_draw.py`):
- Parts are wired to their chip. Capacitors and resistors to ground hang below the wire, pull-ups stand on it, series parts sit in it.
- Supplies are arrows pointing up, ground points down. Capacitors stand at the supply pin of their chip, larger groups in one row.
- Each module has a frame with its title. A net name flag is only used where a signal goes to another module.
- Matching networks and filters are drawn as one line from input to output.
- A chip whose library symbol is only a pin row (Conn_01xNN) is drawn as a box: supplies on top, ground below, the other pins left and right.
- Symbols with several units (op-amps) are drawn unit by unit.
- PWR_FLAG is placed on every net where KiCad's rule check needs one, so "power pin not driven" errors go away.

The finished drawing is read back as a netlist and compared with the design. If it differs, or a design cannot be drawn this way, the agent uses
the old plain drawing and says so in its log (`[schematic] drawn the plain way`). `KICAD_AGENT_PLAIN_SCHEMATIC=1` always asks for the plain one.

`python3 redraw_schematic.py <design>` draws the schematic of a saved design again; `--save` also copies it to the NAS and Forgejo.
The netlist and the PCB are not changed.
