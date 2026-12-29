# bom_pn v1.8 - MFG PN + manufacturer for every BOM line (cnat parts server)

New tool `bom_parts` on cnat's parts server (next to find_parts, same DigiKey keys in /etc/clusterhub.env).
The KiCad agent (agent-rules v5.0) sends each BOM line (value, footprint, symbol, voltage it must stand);
code picks an active, in-stock DigiKey part and checks it against DigiKey's own parameters:
- resistors: resistance, size (0603...), tolerance (1 % preferred, <= asked)
- ceramic caps: capacitance, size, rated voltage >= 2x the rail on their pins (min 10 V, 25 V if unknown), X5R/X7R/C0G
- PTC fuses: hold current within 10 %, size, max voltage
- 2.54 mm headers / sockets: positions, rows, male/female, vertical / right angle, through hole
- named parts (value or footprint is a part number: SS14, BAT54S, SMAJ5.0A, SM04B-SRSS-TB, Phoenix MC 1,5/x-G-3,5,
  GCT USB4125-xx-x): the maker's number must start with that number (or be that family) and the package must match
Nothing passes -> no number, with the reason; the agent lists those lines. Results are cached 14 days
(/opt/clusterhub/data/bom_pn_cache.json). Ranking: known maker, price, stock.

Install (cnat): bash install_cnat.sh   (backup, mock self-test, register, restart, check)
Live check:     sudo <server python> tools/bom_pn_live.py   (13 sample lines from water-sensor-node-v4)
Undo:           bash ~/rollback_bom_pn_v1.sh
Not tested here against the live DigiKey API (no keys in this sandbox): run the live check and send the output.

v1.1 (after the first live run, 10 of 13): Phoenix MC headers pass when DigiKey leaves Series empty and the
description says HDR; pin headers / sockets and caps search with DigiKey's own description words first
("CONN RCPT 20POS 0.1", "CAP CER 0.1UF 0603") and fall back to plain words.

v1.2: the 1x20 socket matched a Molex KK friction-lock right-angle header (7478 series). Header/socket checks now need
Connector Type Receptacle + Contact Type Female Socket (sockets) or Header + Male Pin (headers), the exact row count,
through hole, vertical vs right angle, and reject friction lock / latch / shrouded / polarised / KK / C-Grid / SMD
families. The live check prints the key DigiKey parameters of each connector pick. The cache is cleared on install.

v1.3: the 1x20 socket still matched Molex 0022173202 (Receptacle, Bottom Entry / Female, Cat Ear). Sockets now need
Contact Type "Female Socket" and no bottom-entry / cat-ear types. The live check lists why other socket and header
candidates were rejected, so the remaining checks can be tuned from real DigiKey data.

v1.4: the live check showed the 1x20 socket search returning 2-row, fine-pitch and wire-to-board parts. Header and
socket searches are now limited to DigiKey's "Headers, Male Pins" (314) and "Headers, Receptacles, Female Sockets"
(315) categories (falls back to an open search if the category returns nothing). New first keyword "CONN HDR nPOS 0.1 TIN PCB".

v1.5: DigiKey files Sullins PPTC socket strips as Connector Type "Header" with Contact Type "Female Socket"; these now
count as female sockets (v1.4 rejected them and picked the dearer Samtec SSA-120-S-T).

v1.6: Samtec preferred for headers and sockets (more reliable). Header/socket picks now take a Samtec part whenever
one passes every check; other makers only when none does. Change the order with BOM_PN_PREFER_HEADER="samtec,sullins".

v1.7: found on stm32-dual-lr2021. DigiKey writes 01005 parts as "01005 (0402 Metric)", so tiny 01005 parts passed as 0402: only
the inch size counts now. A voltage written in the value ("4.7uF 100V") is now the least rating accepted. A fuse or inductor
with a part number in its value ("0451003.MRL 3A 125V") gets exactly that part; a plain fuse is no longer matched with a
resettable PTC. 0 ohm links are found.

v1.8: 17 lines stayed empty on elrs-gemini-lr2021. New kinds: chip inductors by value (12nH, 4.7uH), ferrite beads (600R), 4-pin crystals (the load
capacitance must be in the value: "32MHz 10ppm CL 10pF"), 1.27 and 2.00 mm pin headers, U.FL-R-SMT-1, Omron B3U buttons, GCT USB4105, JST BM sockets.
C0G in a value, and every value up to 100 pF, now gets a C0G part only. Capacitors are also searched with their voltage in the words. A named chip that
DigiKey lists as active but has none of now gets its manufacturer and number, with stock 0. Run the live check after the install.
