# plan-fix v1.18: more board rules, and ball grids (BGA)

Rules from IPC-2221C, IPC-7351 and the guidelines of board and chip makers, on top of the MacroFab and JLCPCB limits of v1.15. Needs v1.15.

**Kept while the board is made**

| Rule | What the agent does |
|---|---|
| Spacing by voltage | Above 30 V 0.3 mm, above 100 V 0.8 mm to all other copper on the outer layers. Written as KiCad rules too (`.kicad_dru`). Above 60 V it warns. Mains voltage is refused. |
| Vias for the current | A via that carries too much gets more vias beside it. |
| Ground via at a layer change | A clock, RF line or fast pair that changes layers gets a ground via within 5 mm. |
| Even heating | Small resistors and capacitors up to 0603 get spokes instead of full copper, so that they don't stand up. |
| Solder paste | One big opening under a heat pad becomes windows with 65% of the area. |
| Solder mask | At least 0.1 mm between pads, 0.13 mm for black and white, 0.2 mm with 2 oz copper. KiCad's check lists narrower places. |
| Plated holes | New vias keep 0.5 mm between the hole walls where there is room. |
| Fiducials | Two more beside every ball grid and every chip with pins closer than 0.5 mm. |
| Board edge | The router keeps the edge distance on the inner layers too (it only did on the outer ones). |

**Measured and reported, not enforced**: holes closer than 0.5 mm, fast signals without ground below, signals close beside a fast pair, parts closer than
0.25 mm (connectors and crystals 0.5, ball grids 1.0), large parts closer than 3.2 mm to the edge, the thickest stencil that works.

**Ball grids**

The agent draws the fan-out itself before the router starts: every inner ball gets a short track to a via between four balls, and the router goes on from there.
The clean-up leaves that area alone.

| Distance of the balls | Rules |
|---|---|
| 1.0 mm | standard |
| 0.8 mm | extended manufacturing (0.1 mm tracks), normal drills |
| 0.65 mm | extended manufacturing and extended drills (0.15 mm) |
| 0.5 mm and less | needs laser vias: the agent says so and does not draw them |

On such boards the extended rules are on from the start, and the answer says so, because they cost extra. "no extended rules" in the brief still wins; then
some inner balls may stay open. With 2 oz copper only 1.0 mm works. Tracks are as wide as with the standard rules again where there is room.

`KICAD_AGENT_EXTRA_RULES=0` switches off the steps and measurements on the finished board.

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.17](plan-fix-v1.17.md).
