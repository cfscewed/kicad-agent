# plan-fix v1.9 for the KiCad agent: see what it is doing

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.8](plan-fix-v1.8.md).

The dashboard showed only the model's own tool calls. A board that is built from the connections in its brief makes none,
so the page stayed at "KiCad agent started" until the end. Now every decision is shown as it is made:

- `plan`, `parts`, `module`, `merge`: the modules, where each part comes from, what was corrected and why
- `bom`: the part number picked for every line
- `layout`: the reason for each change Qwen asks for, the score, and whether it was kept or taken back
- `place`, `pcb`: placement and the steps after routing, up to the READY / NOT READY verdict
- `route`: one line for each pass of the router, with the connections still open

The design itself is not changed: no placement, routing or rule was touched.

How it works: `run.py` calls `kicad_agent/progress.py`, which turns every log line that looks like `[name] text` into the form the
dashboard shows (`[round] name -> text`). `pcb.py` reads the log of the build on the Pi while it runs. In a terminal the log stays as it was.

The assembly files are now called `<name>-BOM` and `<name>-PNP` (each .xlsx and .csv), without a board maker or CPL in the name.
`<name>-pos.csv`, a second copy of the PNP in KiCad's columns, is no longer made. In the BOM the part number column is
now called "LCSC Part #", and there is a Qty column. When a saved design is built again, its files under the old names are removed.

