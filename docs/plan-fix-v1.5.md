# plan-fix v1.5 for the KiCad agent (LLM-Machine)

Goes on top of agent-rules v5.0. Install: `bash install.sh`. Undo: `bash ~/kicad-agent/rollback_plan_fix_v1.sh`.

- A brief with a `| Module | Contents | Parts | Provides | Uses |` table is split by that table, with no planning call.
- `Copy of RADIO_A: SPI1_ = SPI2_, RFA_ = RFB_` copies a finished module with its nets renamed.
- A `| Pin | Port | Net |` table is put on the MCU as given. A `| Net | Max V |` table sets the rail voltages.
- Every module gets the full brief, and must contain its listed parts and nets before it is accepted.
- Other prompts: planning reply limit 16,000 tokens (was 6,000), two retries, up to 20 modules (was 12).
- A long prompt that cannot be planned now stops. It is no longer designed in one piece.
- PCB: faster placement, part outlines kept out of the router file (one crashed Freerouting), solid GND on layer 2 of
  4-layer boards, 45 min routing limit for boards of 150+ parts, and the partly routed board is kept at the limit.
- Fixed two false alarms: "LED reversed" with VBAT_SENSE dividers, and "dead filter" on gate RC networks.

agent-rules 5.0 or older installed later overwrites some of this: run this installer again afterwards.

v1.1: misspelled symbol and footprint names are corrected from the parts table in the brief. Installs fresh or over v1.

v1.2: symbols and footprints fetched from the parts server are remembered during a run (the whole-board check
asked for the same ones hundreds of times). Installs fresh or over v1 / v1.1.

v1.3: a brief can carry a `| Module | Ref | Value | Lib symbol | Lib footprint | Pins |` table ("1=VBUS, 2=GND"). Modules
with rows there are built from it, checked pin by pin, and never designed or changed by the model. New whole-board checks:
a resistor / capacitor / inductor with both ends on one net, a shutdown pin tied to GND, a two-part node that feeds
nothing; a TVS with its cathode on GND is now turned round on any net.

v1.4: the "needs a crystal or TCXO on its net" rule accepts one that reaches the pin through series R / C / L parts.
v1.5: parts listed in the Connections table are never removed. Before, an MCU net with only a pull resistor or capacitor on it
(NRST with its 100 nF, BOOT0 with its pull-down) was dropped with those parts when no button or header was on it.
