# plan-fix v1.15: one set of design rules for every board house

Every board is designed with one set of rules. Each value is the stricter one of MacroFab's and other board makers' usual limits, so a board can go to either. The standard rules are
the default. The extended ones are used when the standard rules leave errors that the extended ones resolve. Replaces v1.14.

| Smallest value | 1 oz standard | 1 oz extended | 2 oz |
|---|---|---|---|
| Track and gap, 4 or more layers | 0.127 mm | 0.09 mm | 0.152 mm |
| Track and gap, 2 layers | 0.127 mm | 0.10 mm | 0.16 mm |
| Copper ring of a via | 0.102 mm | 0.076 mm | 0.152 mm |
| Copper ring of a part's hole, 4 or more layers | 0.15 mm | 0.15 mm | 0.254 mm |
| Copper ring of a part's hole, 2 layers | 0.18 mm | 0.18 mm | 0.254 mm |
| Copper to the board edge (the agent keeps 0.5 mm) | 0.254 mm | 0.2 mm | 0.254 mm |

| For every board | Value |
|---|---|
| Hole | 0.254 mm, with extended drills 0.15 mm |
| Board thickness / hole | 10 at most, with extended drills 16 |
| Hole to copper of another net | 0.2 mm |
| Stencil opening, and gap between two | 0.152 mm |
| Silkscreen line | 0.15 mm |
| Cut-out or slot without copper | 1.0 mm |
| Plated slot | 0.35 mm, on 2 layers 0.5 mm |
| Hole without copper | 0.5 mm |
| Board thickness | 0.4 to 4.5 mm |

**Standard first, then extended**

1. The board is built with the standard rules, with all rounds of routing.
2. If connections, shorts or places under the limits are left, it is built once more with the extended manufacturing rules: tracks and gaps 0.1 mm,
   vias 0.46 / 0.254 mm. With 2 oz copper, which has no extended manufacturing, it uses extended drills: vias 0.51 / 0.2 mm.
3. The extended board is used only when none of those errors is left on it. Otherwise the standard board stays. The answer says what was tried, what it
   resolved and which option to order.

A board with less than 80 parts and no placement table is normally drawn with wider tracks. It first gets a try with the finest standard values, which
costs nothing extra. The second build takes about as long as the first.

A brief that asks for smaller sizes itself (exemptions or a track table) uses the extended options it needs from the start.

**Also new**

- Silkscreen lines of KiCad's footprints (0.12 mm) are drawn at 0.15 mm.
- Stencil openings that stand too close together are made a little smaller. What is left is reported.
- Stencil openings, silkscreen, slots, cut-outs and holes without copper are part of the final check. Anything the board house can't make puts the board
  on NOT READY TO ORDER, with the places.

**Words for the brief**

| Line | What it does |
|---|---|
| `2 oz copper` | the 2 oz rules |
| `Board thickness: 1.0 mm` | used for the drill ratio (1.6 mm without it) |
| `extended manufacturing` | the extended tracks, gaps and rings from the start |
| `extended drills` | holes under 0.254 mm from the start |
| `no extended rules` | never use them |

A "Board house:" line from v1.14 has no effect any more. `KICAD_AGENT_EXTENDED=0` switches the extra builds off.

Not covered: 0.7 mm silkscreen letters, used where there is little room, are smaller than the usual 1.0 mm for good legibility. The 50 ohm track width comes from
the usual layer stack unless the brief has a stack-up table.

Sources: MacroFab's DRC tables for 1 oz and 2 oz, and a second board maker's capabilities page (December 2026).

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.13](plan-fix-v1.13.md).
