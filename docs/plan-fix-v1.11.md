# plan-fix v1.11.1 for the KiCad agent: routing loop, track widths by current, circuit review, simulation

Four things a finished design now gets by itself. Rules are never relaxed to get there: no vias under parts, the same spacing, the same
smallest track. What stays open or doubtful is reported, never hidden.

## 1. Routing now changes the placement

Until now the board was placed once and routed once. Now, after routing:

- Connections that are still open are tried again on the finished board.
- When a small part is in the way (resistor, capacitor, bead), the agent tries spots close by (up to 1.5 mm), reconnects the part and
  keeps the move only when KiCad's own rule check finds fewer open connections and no new fault.
- When connections are still open after that, the board is placed and routed again, with those parts further away and the blocked
  connections drawn first. At most 3 rounds. The best board is kept.

Never moved: chips, connectors, crystals, inductors, diodes, transistors, test points, sense resistors, everything on an RF, clock, switching
or USB line, and every part of your placement table. For a part of the table that would have helped, the report names the spot to write into
the brief. To let the table's parts move a little, write in the brief (0.5 is an example, 3 mm at most):

    Parts in the placement table may move up to 0.5 mm.

The build on the Pi takes longer when connections stay open: up to 15 minutes more per round for moving parts, and up to 45 minutes of
routing in rounds 2 and 3. No new round starts when it would end more than 4 hours after the first one began.

## 2. Track widths from the currents and the layer stack

- The agent follows each supply from the connector through fuses, beads, transistors and converters to the chips and adds up the currents.
  Tracks are made for 1.25 times that, 10 C warmer at most (IPC-2221), 0.3 mm at least on main supplies. More than 1 mm becomes a copper area.
- RF tracks are 50 ohm for the real layer stack. **This changes 6-layer boards: 0.17 mm instead of 0.35 mm.** 0.35 mm is right on 4 layers
  (0.2 mm to the ground layer), but on the usual 6 layers the ground is only 0.1 mm away, and 0.35 mm is about 33 ohm there.
  The formula is good to about 5 %. When you order with impedance control, take the width from the board house's own calculator and give the stack below.
- On the finished board the currents run through the real copper (tracks, vias, areas). Lost voltage and thin spots are listed.

Currents come from a list of typical values, so give your own when you know them. Both tables are optional:

    ## Current table
    | Net | Max A |
    |---|---|
    | VSYS | 1.2 |
    | 3V3 | 400 mA |

    ## Stack-up
    | Item | Value |
    |---|---|
    | Dielectric from top layer to ground layer | 0.0994 mm |
    | Dielectric constant | 4.1 |
    | Outer copper | 35 um |

## 3. Review of the whole circuit

Before the board is made, code checks the merged netlist: gates nobody holds, open enable pins, supply pins without capacitor, I2C without
pull-ups, USB-C without its resistors, LEDs without resistor, outputs working against each other, pull-ups to a too high voltage. Then the
model reads the complete netlist and names what it finds. Code throws out every finding that names a part, pin or net that is not there, and
the model has to confirm the rest a second time from the bare facts. Since v1.11.1 a finding must
also say what goes wrong on the board, quote resistor values correctly, and not just describe a normal circuit. The result is `review.md` in the project. Nothing is changed or stopped.

## 4. Simulation of the supplies

With ngspice: plugging in each supply, power-up of every converter, and all loads going to full current at once. By formula: output voltage
from the feedback resistors, ripple, converter and fuse load, capacitor ratings. The result is `simulation.md`. The converters are simple
models, so these are estimates that find mistakes, not measurements. Radio and signal lines are not simulated.

## Install

Already part of this repo: `agent/install.sh` installs it. Install ngspice on the same machine (`sudo apt install ngspice`), otherwise only the
formulas of the simulation run. Earlier changes: [plan-fix v1.10](plan-fix-v1.10.md).

## Boards you already have

    cd ~/kicad-agent
    python3 review_design.py <design> [brief.md]     # review, simulation and the widths its currents need; builds nothing
    python3 rebuild_pcb.py <design>                  # builds the board again with everything above

## Settings (environment of the agent)

| Setting | Normal | Meaning |
|---|---|---|
| KICAD_AGENT_ROUTE_ROUNDS | 3 | rounds of placing and routing; 1 = as before |
| KICAD_AGENT_FIX_SECONDS | 900 | time per round for moving small parts; 0 = off |
| KICAD_AGENT_LOOP_MINUTES | 240 | no new round when it would end later |
| KICAD_AGENT_COPPER | 1 | 0 = the old fixed widths |
| KICAD_AGENT_REVIEW | 1 | 0 = no review |
| KICAD_AGENT_SIMULATE | 1 | 0 = no simulation |

## Old faults fixed on the way

- When a pushed track was put back, the ones drawn again as new objects were missed. Tracks could end up crossing.
- After the board was loaded again, the list of removed tracks was out of date, so a track that caused a short could stay.
- Open connections were searched from pieces of track that had moved in the meantime.
