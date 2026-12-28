# plan-fix v1.10 for the KiCad agent: teardrops on vias and through-hole pads

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.9](plan-fix-v1.9.md).

Every via and every plated through-hole pad now gets a teardrop where a track enters it, on every copper layer. The agent draws
them at the end of a build, after routing, pours and the search for shorts, so no track moves afterwards.

- Size: KiCad's own defaults. As wide as the via or pad (at most 2 mm), and half its size long (at most 1 mm).
- Where there is no room for the full size, a smaller one is drawn (75, 50 or 35 %). Where that does not fit either, none is drawn.
- Tracks wider than 90 % of the via or pad get none: there is nothing to widen.
- KiCad's rule check runs before and after. A teardrop that causes a new fault or cuts a pour is taken out again. If faults
  remain, the board is saved without teardrops and the report says why.
- They are real KiCad teardrops. Move a track by hand in KiCad and its teardrop is drawn again. A via you add by hand has none yet:
  Edit > Edit Teardrops, or run the command below again.
- SMD pads are left as they are.

The number of teardrops is shown on the dashboard, in the summary and in pcb_report.json.

## Boards you already have

No new routing, parts and tracks stay as they are:

    cd ~/kicad-agent
    python3 add_teardrops.py                      # lists the saved designs
    python3 add_teardrops.py <design> --save      # and copies the design to the NAS and Forgejo
    python3 add_teardrops.py <file.kicad_pcb>     # a board file, for example one finished by hand in KiCad

`<design> --save` uses the copy in ~/kicad-work and writes it over the one on the NAS and Forgejo. If you changed the board by hand
in KiCad, use the board file instead. The old board is kept in `pcb_before_teardrops/`, or next to the board file.

Switch them off: start the agent with KICAD_AGENT_TEARDROPS=0.
