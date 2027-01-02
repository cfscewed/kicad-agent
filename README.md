# KiCad agent

Turns a board description into a KiCad 9 schematic and a placed and routed PCB, with a language model that runs on your own hardware (Qwen through
llama.cpp). A second agent turns a finished board into an Altium Designer project.

Version: agent-rules v5.0 + plan-fix v1.21, Altium converter v1.3, kicad-ci v4.5.

- [What you get](#what-you-get)
- [Use](#use)
- [Writing a brief](#writing-a-brief)
- [Board rules](#board-rules)
- [What is where](#what-is-where)
- [Install or update](#install-or-update)
- [Settings](#settings)
- [Limits](#limits)
- [Update notes](#update-notes)

## How it works

1. The description is split into modules, such as supply, MCU, USB and radio.
2. Every part is looked up in the KiCad libraries. A missing symbol or footprint is made from the datasheet and checked. When a part can't be settled,
   the agent stops and asks.
3. Each module is designed, then all are joined by their net names and checked against the schematic rules.
4. The supplies are simulated, the circuit is reviewed, and every BOM line gets its manufacturer and part number.
5. The model plans the layout. KiCad places and measures the board, and Freerouting routes it. When connections stay open, parts are moved and the board
   is routed again, up to three rounds.
6. KiCad's own rule check decides whether the board is ready to order. The project is saved to the NAS and to Forgejo.
7. The build server makes the Gerbers, pictures and the other files below.

The model proposes. Code and KiCad do the measuring, so a layout change that makes the board worse is taken back.

## What you get

| From | Files |
|---|---|
| The agent | KiCad project: schematic with real wires, PCB with 3D models inside, `.kicad_dru` rules when the board needs them |
| The agent | `<name>-BOM` and `<name>-PNP` as `.xlsx` and `.csv`, `review.md`, `simulation.md` |
| The build server | ERC and DRC reports, Gerbers and drill files, schematic PDF, STEP file, pictures of the board |
| The Altium converter | Altium project: schematic pages, board, libraries, rules and 3D models |

- **The BOM is complete or there is none.** When a line has no manufacturer or part number, no BOM file is written and the open lines are listed.
- **READY or NOT READY TO ORDER.** The answer says which, with the reasons, such as open connections or an incomplete BOM.

## Use

### In the dashboard

The chat page on port 8080 starts the agent. It is a separate repo, `llm-dashboard`.

| You write | What happens |
|---|---|
| `Build this board`, with the brief (`.md`) attached | Designs the board. Every step shows in the chat |
| `leave J1 out`, `J2 use B2B-PH-K-S`, `U1: datasheet https://...` | Answers the agent's question about a part |
| `cancel` | Drops the board that waits for an answer |
| `layout rule: pin headers stand at the board edge` | Keeps that rule for every later board |
| `make this an altium project`, with the brief attached | Converts the board. A board that isn't built yet is built first |

### On the command line

On LLM-Machine, in `~/kicad-agent`, with `LLAMA_API_KEY` set:

| Command | What it does |
|---|---|
| `.venv/bin/python3 run.py "a 5 V to 3.3 V board with one LED, 40 x 30 mm, 2 layers"` | Designs a board |
| `.venv/bin/python3 run.py "$(cat my-board.md)"` | Designs a board from a brief |
| `.venv/bin/python3 rebuild_pcb.py <design> "put J901 on the right edge"` | Builds the PCB again, with your comments |
| `.venv/bin/python3 rebuild_pcb.py <design> --plan-only` | Shows the layout plan and its score, saves nothing |
| `.venv/bin/python3 rebuild_pcb.py <design> --save-only` | Saves a finished design again. Also puts the 3D models into an older board |
| `.venv/bin/python3 redraw_schematic.py <design> --save` | Draws the schematic again. Parts, nets and PCB stay as they are |
| `.venv/bin/python3 review_design.py <design> [brief.md]` | Reviews the circuit of a saved design |
| `.venv/bin/python3 complete_bom.py <design> [brief.md]` | Fills in missing part numbers without routing again |
| `.venv/bin/python3 add_teardrops.py <design or file.kicad_pcb>` | Adds teardrops to a board that has none |
| `~/altium-agent/altium-agent <brief.md or design>` | Makes the Altium project |

## Writing a brief

One sentence is enough for a small board. For a larger one, write a Markdown file, or let the web page in [`brief-builder/`](brief-builder/README.md)
make it from a prompt. Code reads the tables, so they are followed exactly.

```markdown
# PCB design brief: 3.3 V supply with LED

Design name: `supply-3v3`.

Board 40 x 30 mm, 2 layers.

5 V comes in on a 2-pin header. An AMS1117-3.3 makes 3.3 V, with 10 uF at its input and output. A green LED shows that 3.3 V is on.

## Module plan
| Module | Contents | Parts | Provides | Uses |
|---|---|---|---|---|
| PWR | 5 V input and 3.3 V regulator | AMS1117-3.3 | 3V3 | GND |
| LED | power LED with its resistor | | | 3V3, GND |

## Parts to use
| Ref / use | Symbol | Footprint |
|---|---|---|
| AMS1117-3.3 | Regulator_Linear:AMS1117-3.3 | Package_TO_SOT_SMD:SOT-223-3_TabPin2 |

## Rail voltages
| Net | Max V |
|---|---|
| 5V0 | 5.5 |
| 3V3 | 3.4 |
```

Under Provides and Uses, name only the nets that connect modules. A net that only one module lists stops the run (GND may).
The board size and the number of layers belong in every brief. `Design name:` is also how the Altium converter finds the board. All tables are optional:

| Table | Columns | For |
|---|---|---|
| Module plan | Module, Contents, Parts, Provides, Uses | The split into modules. `Copy of RADIO_A: SPI1_ = SPI2_` repeats a finished one |
| Parts | a name, Symbol, Footprint | Exact KiCad library parts |
| Part numbers | Value, Footprint, Manufacturer, MFG PN | Exact parts for the BOM. `not fitted` leaves a part out |
| MCU pins | Pin, Port, Net | The pins of the MCU |
| Connections | Module, Ref, Value, Lib symbol, Lib footprint, Pins | Exact wiring of a module, as `1=VBUS, 2=GND` |
| Rail voltages | Net, Max V | Voltage ratings and spacing |
| `## Current table` | Net, Max A | Track widths and number of vias |
| `## Stack-up` | Item, Value | The layers of your board house, for widths and impedance |
| `## Differential pairs` | Positive, Negative, Ohm, Max mismatch mm | Pairs that must hold their impedance |
| `## Impedance table` | Net, Ohm | Single tracks with a set impedance |
| `## Placement table` | Ref, X mm, Y mm, Rotation, Side | Fixed places |
| `## Track table` | Net, Layer, Width mm, Path | Tracks you draw yourself |

Tables whose heading is shown with `##` need exactly that heading. The others are found by their columns.

These lines also work anywhere in a brief: `2 oz copper`, `Board thickness: 1.0 mm`, `extended manufacturing`, `extended drills`, `no extended rules`.

## Board rules

Every board follows one set of limits, the stricter value of MacroFab and of other board makers' usual limits:

| Smallest value | Standard | Extended | 2 oz copper |
|---|---|---|---|
| Track and gap, 4 or more layers | 0.127 mm | 0.09 mm | 0.152 mm |
| Track and gap, 2 layers | 0.127 mm | 0.10 mm | 0.16 mm |
| Hole | 0.254 mm | 0.15 mm | 0.254 mm |

Copper stays 0.5 mm from the board edge. The extended values are used only when the standard ones leave errors that the extended ones resolve
([v1.15](docs/plan-fix-v1.15.md)). On top of that:

- **Currents:** track widths and vias follow the current and the layer stack ([v1.11](docs/plan-fix-v1.11.md)).
- **Voltage:** more spacing above 30 V, a warning above 60 V, and mains voltage is refused ([v1.18](docs/plan-fix-v1.18.md)).
- **Fast signals:** pairs are drawn side by side with equal lengths, 90 ohm for USB, 85 for PCIe, 100 for Ethernet, HDMI, LVDS, MIPI and SATA
  ([v1.17](docs/plan-fix-v1.17.md)).
- **Ball grids:** fan-out down to 0.65 mm between the balls. Finer ones need laser vias, which the agent doesn't draw ([v1.18](docs/plan-fix-v1.18.md)).
- **Assembly:** fiducials, paste windows under heat pads, solder mask between pads, and teardrops ([v1.10](docs/plan-fix-v1.10.md)).

Your own layout rules go in `~/kicad-agent/my_layout_rules.md`. An update doesn't overwrite that file.

## What is where

| Folder | Runs on | What it does |
|---|---|---|
| `agent/` | LLM-Machine | The agent: planning, module design, board rules, layout, saving |
| [`altium-agent/`](altium-agent/README.md) | LLM-Machine | Turns a finished KiCad project into an Altium Designer project |
| [`brief-builder/`](brief-builder/README.md) | cnat | Web page that turns a prompt into a brief, port 8790 |
| `parts-server/app/` | cnat | Parts server (MCP and OpenAPI, port 8765): library search, datasheets, symbols, footprints |
| [`parts-server/part_maker/`](parts-server/part_maker/README.md) | cnat | Makes missing symbols and footprints from datasheets, with checks |
| [`parts-server/bom_pn/`](parts-server/bom_pn/README.md) | cnat | Manufacturer part numbers for every BOM line, from DigiKey |
| `ci/` | cnat | KiCad container for Forgejo Actions: ERC, DRC, Gerbers, pictures, STEP, BOM and PNP |
| `freerouting/` | cnat | Installs the autorouter |
| `windows-worker/` | Windows PC | Optional: places and routes boards when LLM-Machine can't |
| `docs/` | | Notes for each update, with all settings |

**LLM-Machine** is the Linux machine with the graphics cards and the model server. **cnat** is the Raspberry Pi 5 with Forgejo, its build runner and the
parts server. Boards are placed and routed in a KiCad container on LLM-Machine, else on the Windows PC, else on cnat ([v1.13](docs/plan-fix-v1.13.md)).

`parts-server/app/` is only the part of ClusterHub that the parts server needs, not all of ClusterHub.

## Install or update

`<user>@<LLM-Machine>` and `<user>@<cnat>` stand for your own logins and addresses. The `scp` commands run on your computer, in the folder that holds
this repo.

### The agent

On your computer:

```
scp -r kicad-agent/agent <user>@<LLM-Machine>:~/kicad-agent-new
```

On LLM-Machine:

```
bash ~/kicad-agent-new/install.sh
rm -r ~/kicad-agent-new
```

The installer stops when a design is running, checks that the new code loads, backs up the old code and keeps your settings.
Undo the last install with `bash ~/kicad-agent/rollback_repo_install.sh`.

### The first time

1. On LLM-Machine, install `smbclient`, `git`, `ngspice`, Docker and the KiCad libraries.
2. Copy the four files in `agent/config/` to `~/.config/kicad-agent/` without `.example`, fill them in, and `chmod 600` them.
3. Set up SSH without a password from LLM-Machine to cnat, for a user in cnat's `docker` group.
4. Run `bash ~/kicad-agent/setup_kicad_host.sh` once. It gets the KiCad container and Freerouting, so that boards are built on LLM-Machine.
5. Copy `freerouting`, `ci` and `parts-server` to cnat:

   ```
   scp -r kicad-agent/freerouting kicad-agent/ci kicad-agent/parts-server <user>@<cnat>:~/
   ```

   Then on cnat:

   ```
   bash ~/freerouting/install-freerouting.sh
   docker build -t kicad-ci:latest ~/ci
   bash ~/parts-server/part_maker/install_cnat.sh
   bash ~/parts-server/bom_pn/install_cnat.sh
   ```

   The last two need an existing ClusterHub in `/opt/clusterhub`.

After an update of `ci/`, copy that folder again and run the `docker build` line again.

### The Altium converter

On your computer:

```
scp -r kicad-agent/altium-agent <user>@<LLM-Machine>:~/altium-agent-new
```

On LLM-Machine:

```
bash ~/altium-agent-new/install.sh
rm -r ~/altium-agent-new
```

It needs Python 3.12 or newer and uses the agent's settings. Undo and limits are in its [README](altium-agent/README.md).

### The brief builder

It is installed from LLM-Machine and runs on cnat. Run it again after every update of the agent, because it uses a copy of the agent's checks.

On your computer:

```
scp -r kicad-agent/brief-builder <user>@<LLM-Machine>:~/brief-builder-new
```

On LLM-Machine:

```
bash ~/brief-builder-new/install.sh
rm -r ~/brief-builder-new
```

## Settings

No network addresses or keys are in this repo. On LLM-Machine they are in `~/.config/kicad-agent/`:

| File | Holds |
|---|---|
| `machines.env` | `KICAD_PI` (cnat), `NAS_SHARE`, `LLM_HOST`, and optionally `KICAD_PC`, `KICAD_HOSTS`, `KICAD_TRIES` |
| `forgejo.env` | Address, user and token of Forgejo |
| `parts.env` | Address and token of the parts server |
| `nas.cred` | Login of the NAS |

On cnat the keys are in `/etc/clusterhub.env`. Set `PM_REVIEW_URL` and `LAN_CIDR` there when the defaults don't fit, and always set `AGENT_TOOLS_TOKEN`:
without it the parts server accepts anyone who can reach it. `.gitignore` blocks `*.env` and `*.cred`.

Useful switches for the agent, set in its environment:

| Setting | Normal | Meaning |
|---|---|---|
| `LLAMA_URL` | `http://127.0.0.1:8090` | The model server |
| `KICAD_AGENT_ROUTE_ROUNDS` | 3 | Rounds of placing and routing |
| `KICAD_AGENT_LOOP_MINUTES` | 240 | No new round when it would end later than this |
| `KICAD_AGENT_EXTENDED` | 1 | 0 = no extra builds with the extended rules |
| `KICAD_AGENT_PAIRS` | 1 | 0 = differential pairs are left to the router |
| `KICAD_AGENT_3D` | 1 | 0 = no 3D models inside the board |

The others are in the notes of the update that added them.

## Limits

- The checks find missing connections, rule errors and many design mistakes. They don't prove that the circuit does what you want.
- Impedances are as good as the layer stack. Without a `## Stack-up` table, the usual one for that number of layers is assumed.
- On 2 layers a single 50 ohm track can't be reached. Use 4 layers for radio and fast signals.
- A part without a 3D model gets a plain grey block, and the answer names it.
- The Altium files are checked by reading them back, not by opening them in Altium Designer.

## Tests

The part maker has its own tests. They need `pdfplumber`:

```
cd parts-server/part_maker
python3 tests/run_tests.py
python3 tests/run_tests_v19.py
```

## Update notes

| Version | What it added |
|---|---|
| [v1.21](docs/plan-fix-v1.21.md) | Round boards with a notch, silkscreen texts from the brief, finest standard tracks |
| [v1.20](docs/plan-fix-v1.20.md) | Neutral names for the board house rules and the file writer |
| [v1.19](docs/plan-fix-v1.19.md) | 3D models inside the board file |
| [v1.18](docs/plan-fix-v1.18.md) | Voltage spacing, vias for the current, ground vias, paste windows, ball grids |
| [v1.17](docs/plan-fix-v1.17.md) | Differential pairs and impedance |
| [v1.16](docs/plan-fix-v1.16.md) | Answers about parts reach the agent |
| [v1.15](docs/plan-fix-v1.15.md) | One set of board house rules |
| [v1.13](docs/plan-fix-v1.13.md) | Boards are built on LLM-Machine, not on the Pi |
| [v1.12](docs/plan-fix-v1.12.md) | The BOM is complete or not released |
| [v1.11](docs/plan-fix-v1.11.md) | Routing rounds, track widths by current, circuit review, simulation |
| [v1.10](docs/plan-fix-v1.10.md) | Teardrops |
| [v1.9](docs/plan-fix-v1.9.md) | Every step shows on the dashboard |
| [v1.8](docs/plan-fix-v1.8.md) | Schematics with real wires |
| [v1.7](docs/plan-fix-v1.7.md) | Better placement and more board checks |
| [v1.6](docs/plan-fix-v1.6.md) | New placer, layout plan by the model, placement table |
| [v1.5](docs/plan-fix-v1.5.md) | Tables in the brief, module copies |
| [agent-rules v5.0](docs/agent-rules-v5.0.md) | The schematic and layout rules everything builds on |
| [kicad-ci v4.5](docs/kicad-ci-v4.5.md) | Neutral names in the build server and the parts server. Before: [v4.4](docs/kicad-ci-v4.4.md), [v4.3](docs/kicad-ci-v4.3.md), [v4.2](docs/kicad-ci-v4.2.md), [v4](docs/kicad-ci-v4.md), [v3](docs/kicad-ci-v3.md) |
