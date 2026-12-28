# plan-fix v1.7 for the KiCad agent

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.6](plan-fix-v1.6.md).

Placement:
- A capacitor goes to the chip it is listed after in the brief. Before, the capacitors of several converters all went to the first one.
- Surge and ESD parts (SMAJ, USBLC6, NUP2105 and so on) are placed right behind the connector they protect.
- The lines between a radio and its amplifier count as radio lines, so those parts stand side by side.
- The supply path is followed through fuses, beads, jumpers, diodes and load switches. Those nets are kept short and get 0.5 mm tracks (0.25 mm
  behind the small beads of one chip).
- Parts and connectors fixed by the placement table now pull the other parts towards them.
- Radio parts are arranged so that their lines do not cross. The rule was there before, but a bug switched it off.

Board check (this is what the model reads): each converter has its own input capacitor within 4 mm, protection within 10 mm of the connector, radio
blocks within 10 mm of each other, reversed connectors (the printed + and - against the nets), vias on the board edge, thin supply and radio tracks.

Routing: radio lines are drawn first, on the top layer without vias, and the router may not move them. Tracks that the router made narrow are widened again where there is room. No ground vias on the board edge. No-track areas inside
footprints are kept free. D+ and D- of USB are routed as a pair again. Small heat pads (regulators) get vias too. The fiducials form an L more often.
The last step could hang for ever on a track that had been taken out and put back. Fixed. Such tracks could also stay behind in a short circuit.

Result:
- The answer starts with NOT READY TO ORDER and the reasons when connections are open, or when the board has shorts, a reversed connector or similar.
- Parts with the value DNP get KiCad's "do not populate" mark and are left out of the JLCPCB parts list and placement file.
- A part number of an X7R capacitor is no longer accepted for a C0G capacitor.

