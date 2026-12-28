# agent-rules v5.0 (KiCad agent) - v1 rules + v2 routing/rounded corners + v3 layout clean-ups + v4 review fixes

> Since plan-fix v1.9 and kicad-ci v4.2 these files are called `<name>-BOM` and `<name>-PNP`, see [kicad-ci-v4.2.md](kicad-ci-v4.2.md).

What it adds to the agent on LLM-Machine (every design, not just the water sensor):

Schematic rules, applied after the modules are merged and again at save (fixes are listed in the run log
and the save result; anything it cannot fix is sent back to the module to redesign):
- Exact parts table in the request (Symbol / Footprint columns) is trusted and shown to every module,
  so the agent stops swapping named parts (MC -> SPT) or dropping parts its search can't find.
- Unidirectional TVS (SMAJ..A etc.) between a rail and GND: cathode on the rail.
- Dual series clamp (BAT54S, BAV99...) on a connector signal clamps to the highest rail on that connector.
- R + C-to-GND filter whose output goes nowhere: the MCU / Pico pin is moved onto the filtered net.
- Pico family on two 1x20 sockets: every GND pin (3, 8, 13, 18, 23, 28, 33, 38) on GND.
- "N x M3 mounting holes" adds MH1..MHN (no silkscreen text); "shield/drain terminal" adds a 2-pin terminal on GND.
- Terminal connectors use the family named in the parts table, same pin count.
- Parts with no pins (mounting holes) are now allowed in a spec.
- v4: footprint names with commas (PhoenixContact_MC_1,5_...) pass validation. This was the cause of
  "NOT SAVED - footprint must look like Library:Name" on the Dec 25 run.

PCB (built on cnat as before, now laid out and routed):
- Board outline with rounded corners (3 mm radius; layout "corner_radius" changes it, 0 = square).
- Holes in the corners with a 3.5 mm copper keep-out for screw heads. Pico with its USB end at the right
  board edge (cable can be plugged in), rows 17.78 mm apart, antenna keep-out at the inboard end.
- Field connectors along the bottom edge, other connectors (headers, JST) along the left edge, all facing out.
- Channel strips: each connector's own parts (TVS, fuse, clamp, divider, filter) in a strip straight behind
  it, in signal order. Decoupling caps next to the IC pin they serve. Every part tried at 0/90/180/270
  degrees; the rotation with the shortest connections wins.
- Freerouting 2.6.0 (Java container on cnat) routes it; power nets 0.5 mm, signals 0.25 mm. The bottom layer
  costs 4x, so it stays a ground plane with short jumpers; GND pour on both layers with stitching vias.
- A ground via beside every SMD ground pad (not under connectors). No vias on pads, under parts or near holes.
- Router clean-up: tracks end at pad centres, leave pads and vias with a straight stub then turn, only
  0/45/90 degree segments, no acute joins (acid traps), small dog-legs into vias straightened, slivers removed.
- USB D+/D- (if any): top layer only, no vias, length match reported.
- Bottom-side test pads touching a via on every power rail, GND and analog net; missing ones are flagged.
- Tented vias, 3 fiducials. Silkscreen pin labels (5V/SIG/GND + channel name) and board name/version when the
  request asks for them; otherwise the agent asks you ("add silkscreen pin labels" rebuilds with them).
- v4 (review comments on the v3 board):
  - Never a track under a part: the gap between every SMD part's pads is closed to tracks on both layers,
    and the top side between the Pico socket rows.
  - Tracks leave pads straight out: away from the part body for SMD parts, square to the row for headers,
    sockets and terminals (fan out, never run toward the next pin). Then one clean 45 or straight onto the route.
  - Two-pin parts are placed in line with the pin or pad they connect to (one straight run, no dog-leg).
  - Two pads that one straight or 45 track can join get that single track. Doubled stubs folded, no sharp bends.
  - Pour minimum width 0.5 mm, so no thin copper wedges (acid traps).
  - Reference text moved off pads, vias and other text (connector refs stay by their pin labels).
  - Tracks keep 0.5 mm off the board edge; clean-ups never enter keep-out areas.
- v4.1: KiCad 9 fix. Iterating board.Zones() gives bare SWIG pointers in KiCad 9 ("SwigPyObject has no
  attribute GetLayer" in the second ground pour). Zones are now read with GetArea(i).
- v4.2: KiCad 9 fix. board.Remove() gives the track back to Python, so a second handle on the same track
  could free it twice (crash in the bottom-track summary). Tracks are now removed once and never freed.
  PCB errors in the summary no longer carry the "memory leak" noise lines.
- v4.3: tested on real KiCad 9.0.6 (linuxserver/kicad image, amd64) as well as KiCad 7: the single-track
  clean-up no longer drops a chain that another branch joins part-way (it left one 3V3 gap on KiCad 9).
  Result on KiCad 9: 0 unrouted, DRC warnings only (1 thermal spoke, 4 silkscreen).
- v4.4 (from the first real KiCad 9 board): tracks stay out of fiducial mask openings (were clearance and
  mask-bridge errors at FID3), and ground/stitching vias keep clear of every other via (hole-to-hole).
- v4.5: the v4.4 via-spacing check also blocked bottom test pads from touching their own via (test pads
  dropped from 10 to 7); test pads are back to touching their via, the via-spacing rule only applies to vias.
- v4.6: silkscreen pin labels: a supply named like SENS5V_F1 is labelled 5V (was SIG), and the channel name
  comes from the connector value when it names one (WELL, HOUSE, RAIN, 'PRESSURE P1' -> PRESS1).
- v4.7: every PCB build writes pick-and-place files next to the board, for every design:
  <name>-pos.csv (KiCad columns Ref, Val, Package, PosX, PosY, Rot, Side, Type) and
  <name>-CPL-jlcpcb.csv (Designator, Mid X, Mid Y, Layer, Rotation; fiducials left out). Units mm,
  origin = the board's lower-left corner, Y up. The board's drill/place origin is set to the same corner,
  so `kicad-cli pcb export pos --use-drill-file-origin` (and the CI) gives identical numbers (checked on
  KiCad 9.0.6). Mounting holes and parts marked 'exclude from position files' / 'board only' are left out.
  The files come back from the Pi and go to the NAS folder and the Forgejo repo with the board.
- v4.8: the JLCPCB files now match JLC's own samples (Sample-BOM_JLCSMT.xlsx, JLCSMT_Sample_CPL1.xlsx):
  <name>-BOM-JLCPCB.xlsx: Comment | Designator ("R5,R6") | Footprint | JLCPCB Part #（optional）, one line per
  value + footprint; the part number comes from an "lcsc" entry on the part in the spec, if there is one.
  <name>-CPL-JLCPCB.xlsx: Designator | Mid X ("30.3975mm") | Mid Y | Layer (Top/Bottom) | Rotation.
  Fiducials, mounting holes, test pads and solder jumpers are left out of both. <name>-pos.csv stays (KiCad
  columns). The writer is jlcfab.py, the same file the Pi 5 CI uses; it is sent to the Pi with pcb_build.py.
  (The v4.7 -CPL-jlcpcb.csv is replaced by the .xlsx.) Rollback leaves jlcfab.py in place, unused.
- v4.9: the JLCPCB BOM and CPL also come as .csv (same columns, UTF-8) next to each .xlsx.
- v5.0: MFG PN + manufacturer on every BOM line, from DigiKey through cnat's new bom_parts tool (bom_pn_v1.zip on
  cnat first). Before the schematic is written the agent groups parts into BOM lines and asks cnat; code there picks an
  active in-stock part and checks it against DigiKey's parameters (value, size, tolerance, voltage, dielectric,
  package, part-number family). Lines nothing passes stay blank and are listed in the save result. The numbers go into
  hidden MPN / Manufacturer / DigiKey fields of each symbol, so the JLCPCB BOM (Comment | Designator | Footprint |
  Manufacturer | MFG PN | JLCPCB Part #) and the CI BOM carry them. A PCB-only rebuild of a saved design fills them too
  and rewrites its schematic. Part numbers already in the spec (mpn / manufacturer) are kept. Off: KICAD_AGENT_BOM_PN=0.
  schematic.py is patched now too; rollback restores it.
- DRC summary plus checks (missing test points, long bottom tracks, far decoupling caps) in the save result.

Tested here: rules on the saved Dec 25 design reproduce every fix from the review; a full mock run of the
planner (fake model handing in the buggy modules, local KiCad libraries, KiCad 7 pcbnew, Freerouting 2.6.0)
saved a fixed schematic and a fully routed board (0 unrouted, no clearance errors). v3: same mock run, 0 unrouted, no DRC errors (silkscreen and thermal warnings only). v4: same mock run, 0 unrouted, DRC: 4 thermal-spoke warnings only. Not tested: KiCad 9 on cnat.
