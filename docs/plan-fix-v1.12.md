# plan-fix v1.12: a BOM is released complete or not at all

The agent used to release a BOM that still had lines without a manufacturer and part number. That can't happen any more.

- **No incomplete BOM.** A BOM file is only written when every line has its manufacturer and its MFG PN. Otherwise there is no BOM file at all, older ones
  are removed (also from the NAS), the board counts as NOT READY TO ORDER, and the answer lists the open lines.
- **Said early.** The open lines are shown before the routing starts, not after it.
- **Part numbers in the brief.** A table with the columns Value, Footprint, Manufacturer and MFG PN names exact parts. It wins over the DigiKey lookup.
  "not fitted" as MFG PN leaves a part out of BOM and PNP (wire holes, for example).
- **Finish a BOM without routing again.** `python3 complete_bom.py <design> <brief.md>` fills the parts, updates the schematic, writes the BOM and saves the
  design. One part by hand: `python3 complete_bom.py <design> "12nH = Murata Electronics | LQG15HS12NJ02D"`.
- **Out of stock is said.** Parts that DigiKey has none of are named in the answer.

It works best with `bom_pn` v1.8 on the parts server, which now finds inductors, ferrite beads, crystals and U.FL connectors too.

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.11](plan-fix-v1.11.md).
