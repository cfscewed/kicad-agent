# part_maker v1.9.1 - core: pin table -> symbol, with checks

Datasheet PDF -> pdfplumber pin table -> symbol written by code -> checks -> report.
The LLM is not used by default; if a table's columns can't be identified, an optional mapper asks it for
column indices only, and the answer is re-checked against the cells.

## Files
- part_maker/extract.py    find pin pages, pull tables (ruled, then text-aligned), map columns, rows -> pins
- part_maker/pintable.py   Pin model, datasheet type codes -> KiCad types, roles, exposed-pad remap (pin 0/EP -> pad N+1)
- part_maker/symbol_gen.py KiCad 9 symbol: power top, ground bottom, inputs/analog left, outputs/bidir right,
                           same-name power/ground stacked (extras hidden passive), 2.54 mm grid, Status field
                           "auto-generated, unverified"
- part_maker/checks.py     pins present, no duplicate numbers, no repetition loop, every number and name in the
                           datasheet pin pages, power + ground present, package pin count, pins = pads, exposed pad,
                           names look like pins, contiguous numbering (warn), types known (warn), symbol round trip, grid
- part_maker/pipeline.py   make_part(): one call, returns pins/symbol/checks/report (no saving)
- part_maker/compare.py    pin-by-pin compare with a reference symbol
- part_maker/clusterhub.py cnat adapter: datasheet lookup, footprint lookup, kicad-cli check, save to Powell_*
- part_maker/cli.py        python3 -m part_maker.cli make --pdf ... --name ... --footprint ... [--compare ...]
- tools/pm_rf_test.py      real SX1280 + LR2021 datasheets vs Powell_RF, KiCad-validated, nothing saved
- tests/run_tests.py       mock self-test (synthetic Semtech-style PDFs built from Powell_RF pin data)

## Not in v1 (next steps, in order)
footprint-by-package matching (reuse enrich.build_std_index / best_match), planner hook between parts check and
module design, easyeda2kicad source, dashboard review card.

## v1.1 (after the first run on the real SX1280 / LR2021 datasheets)
- Text-line parser: "<pin> <NAME> <TYPE> <description>" read from the page text, with the type token required.
  Used when pdfplumber can't split the table into cells (SX1280: rows ruled but no column lines; LR2021: no
  rules at all, table over two pages). Table cells are still used when they give at least as many pins.
- Types: supply pins marked "I"/"O"/"-" in Semtech tables are recognised as power from the description;
  "-" means analog/passive; RF ports are passive.
- Datasheet typo cross-check: LR2021 rev 1.1 prints pin 8 as "DI010". It is corrected to DIO10 only because
  the pinout figure prints DIO10 and pins 7, 9-11 form the DIO bus. The part still passes, but its confidence
  is set to "low", so it goes to review.

## v1.2
- Footprint from the package (part_maker/package.py): reads family + pin count (QFN24, "24-pin QFN"), body
  ("4 x 4 mm"), pitch ("0.5 mm pitch", "e 0.50 BSC") and exposed pad (D2/E2 rows) from the whole datasheet, and
  picks the KiCad standard footprint. The pin table's own count decides which package names count. Exactly one
  body left -> used; several (e.g. EP size not found) -> the part goes to review with the candidates.
- Symbol labels (Reference/Value) placed above the top pins.
- cnat tools make_part (background job) + make_part_status, registered in agent_server.py. Saves only parts that
  pass every check with high confidence, to Powell_Auto; writes a report to /mnt/nas/clusterhub/part_maker_reports.
- Planner step (LLM-Machine, kicad_agent/part_step.py): MISSING parts are made between the parts check and module
  design; the run waits for the reindex and re-checks the library; anything not saved stops the run with the
  reasons, report path and footprint candidates. generated_parts.md goes into the output package.
  Prompt options: --no-make-parts, and "<MPN> footprint Lib:Name" to give a footprint.

## v1.3 - own IPC-7351B footprints
- part_maker/ipc7351.py: IPC-7351B lands for QFN / DFN / SON (density B default: toe 0.3, heel 0, side -0.04,
  courtyard 0.25; F 0.1, P 0.05), heel kept 0.2 mm from the EP, 0.15 mm between lands, EP land = EP nominal,
  paste 2x2 / 3x3 at ~65%, fab/silk/courtyard, KiCad naming (QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm).
- part_maker/fpbuild.py: dimensions from the datasheet table/text first; terminals (b, L) from JEDEC MO-220 for the
  pitch when the datasheet has no table; EP and pads per side from the LCSC/EasyEDA land pattern when the
  datasheet only has a drawing image. Every source is in the report.
- part_maker/lcsc.py: JLCPCB search (MPN -> LCSC number) + EasyEDA footprint (same endpoints as easyeda2kicad).
- Cross-check with LCSC: pad count, pitch, pads per side, EP (0.25 mm), outer span (0.35 mm), pad k position
  (numbering). All agree (or every dimension from a datasheet table) -> saved; any disagreement -> review.
- Saved to Powell_Auto.pretty before the symbol; an identical existing footprint is reused, a different one with
  the same name gets _<MPN> added. The KiCad standard footprint with the same body/pitch/EP gives the 3D model.
- Not yet: gull-wing (SOIC/TSSOP/QFP) - those still stop for review.
- Installer: finds the parts server's venv Python, installs pdfplumber there; the server import is guarded.

## v1.4 - review card, datasheet download, batch test
- Review page on cnat: http://<cnat address>:8770/ (part-maker-review.service). Each part that is not saved gets a
  card: datasheet links (pin page, package drawing pages), editable pin table, footprint with every dimension and
  its source (missing ones highlighted - enter min/nom/max from the drawing), LCSC checks, symbol and footprint
  previews, 2-3 similar parts from your libraries with Swap buttons. "Approve and save" rebuilds by code from your
  table/dimensions, runs every check and saves if no check fails. Swap is stored as a decision.
- Planner: reads the card decisions (tool part_decisions) - swapped parts are replaced in the cached plan,
  approved parts are found in the library. The stop message prints the card link. Rerun the same prompt to resume.
- Datasheets: index > DigiKey > Mouser (enrich.py keys) > LCSC's datasheet link; saved as <MPN>_datasheet.pdf.
- LCSC: JLCPCB placeholder listings (brand "JLCPCB Assembly", C99...) skipped; next candidate tried.
- Pitch: when the text has none and LCSC has no footprint, used only if exactly one KiCad standard pitch exists
  for that family / pins / body.
- tools/pm_batch_test.py + tools/batch_candidates.txt: 25 parts that are not in your libraries, save=false,
  summary.md / summary.csv / per-part reports / debug page text -> ~/pm_batch_results.zip.

## v1.5 - parts are asked about, the next prompt answers
- When a part can't be made, the run ends with a numbered question instead of a report, e.g.
    LR2021: footprint can't be built - exposed pad size not in the datasheet text ...
      1. Enter the exposed pad: reply  D2=3.7 E2=3.7  (mm, datasheet p.229, 231)
      2. Swap to Powell_RF:SX1262
      3. Leave LR2021 out and continue
- Your next prompt in the dashboard is the answer: a number, "approve", "skip", "D2=3.7 E2=3.7" (min/nom/max as
  3.6/3.7/3.8), "pin 8=DIO10" (or 3=NTC:passive), "footprint Lib:Name", "swap Lib:Symbol". The part is rebuilt on
  cnat; when it is saved the original prompt resumes from its cache. If it still needs something, you get the
  next question (e.g. "Approve as it is" for a datasheet-typo correction). Several stuck parts: one at a time.
- Only "approve" saves a part that passed with warnings. Swap / skip answers belong to that run only.
- A normal design prompt is never taken as an answer; an open question expires after 7 days.
- New cnat tool: review_part. The review page (port 8770) stays for the details link.

## v1.6 - fixes from the first batch run
- LCSC datasheet links return a page with window.top.location -> datasheet.lcsc.com/...pdf: now followed (also
  meta-refresh and embedded-PDF pages). DigiKey / Mouser report when their keys are not set.
- Every datasheet (from the index or downloaded) must name the part on its first 3 pages. Index lookups use the
  MPN's base and prefixes down to its core number (MCP2221A-I/ML -> MCP2221A-I ... MCP2221), never a bare suffix.
  (The batch used NC7SZ125M5X.pdf for MCP2221A-I/ML because 'MCP2221A-I/M' was looked up as 'M'.)
- Planner lookup_part: a library symbol is used only if it is the same part and package (KiCad 'x' wildcards
  allowed, suffix letters allowed, a following digit is not): LSM6DS3 no longer stands in for LSM6DSOXTR, LIS2DH
  for LIS2DH12TR, LTC3105xDD for LTC3108EDE, CH32V003FxPx (TSSOP) for CH32V003F4U6 (QFN). Those become MISSING
  and go to part-making. The batch test skips with the same rule.
- 10 more batch candidates.

## v1.7 - ST-style multi-package pin tables, gull-wing footprints (tested on STM32C542xx DS15135)
- Pin pages: a "Table N. ... pin/ball definition" caption counts most; pinout figures count less; long tables
  are followed over every page that repeats the header (STM32C542: pages 40-46, not the pinouts on 35-38).
- Header text printed sideways is read back ('46PFQL' -> LQFP64, 'epyt niP' -> Pin type).
- One pin-number column per package: the part's own package is used, from the ST ordering code
  (STM32C542RCT6: R = 64 pins, T = LQFP -> LQFP64) or LCSC's package field; if neither knows (or they disagree)
  the run asks "which package?" with the datasheet's packages as choices (reply e.g. "package LQFP64").
  '-' = pin not in this package. Pads bonded to one pin are merged as the pinout drawing names them
  (TSSOP20 pin 7 = PA1/PA2/PA3). 'PC14-OSC32_IN (OSC32_IN)' -> PC14-OSC32_IN.
- Gull-wing IPC-7351B (density B; pitch <= 0.625: toe 0.35 heel 0.35 side -0.02, else 0.35/0.35/0.03):
  LQFP/TQFP/QFP (D/E lead spans, D1/E1 body) and SOIC/TSSOP/MSOP/SSOP (E span, E1 width, D length). Dimensions
  from the package's own mechanical-data table (the page that names e.g. LQFP64); BSC lead spans get +-0.20
  (JEDEC). Missing b/L -> JEDEC typical for the pitch; missing span -> JEDEC (QFP body + 2 mm; SO by body width).
- MCU symbols: port groups (PA, PB, PC...) are spread over both sides instead of 50 pins on the right.

## v1.8 - one question for all stuck parts, answers that survive the dashboard chat, remembered answers
- When parts can't be made, the agent asks ONE question listing every stuck part with numbered choices
  (numbers run across all parts, e.g. "1, 6, 10").
- The dashboard's chat model rewrites what you type before the agent sees it, so answer with one line per part:
      XT30: use DFT-XT30U-F.G.Y          (use another part number - it is made and put in the design)
      TAG-CONNECT: skip                  (leave it out)
      SM04B-GHS-TB: swap Connector_JST:JST_GH_SM04B-GHS-TB
      SKY66122-11: approve
      XT30: datasheet https://...pdf     (download it, check it names the part, rebuild)
      XT30: retry                        (after you put XT30_datasheet.pdf in clusterhub/datasheets)
  Rewordings like "replace XT30 with ...", "change XT30 to ...", "XT30 -> ...", "don't use TAG-CONNECT" also work.
- use / swap / skip answers are remembered for every later design (~/kicad-agent/runs/part_answers.json),
  so the same parts are not asked about every run. "forget XT30" to be asked again.
  "use BQ76920PWR for BQ76920" in any design prompt sets one ahead of time.
- Short part numbers (XT30) can now be matched in a datasheet. A wrong PDF from a link is refused and never
  overwrites a good datasheet.

## v1.9 - real parts for functions named without a part number ("80V Sync Buck 5V 2A")
- The planner is told never to invent part numbers, so "80V Sync Buck 5V 2A" was left with no part and nothing
  was made. Now, before the parts check, code reads each converter the plan describes by function (buck, sync buck,
  boost, buck-boost, LDO; input rating, output voltage, current) - from the module, or from your own prompt when the
  planner dropped a value - and asks cnat's find_parts tool for real parts.
- find_parts searches DigiKey (active, in stock, switching-regulator or LDO category, filtered by DigiKey's own
  parameter values) and checks every spec by code: Vin max >= the rating, Vout range covers the output (or the
  fixed output matches), Iout >= the current, synchronous when asked, one positive output, a package the footprint
  builder can do (no BGA / WLCSP / flip-chip). The model never picks the part.
- A part already in your libraries wins; otherwise the best candidates are made in turn (up to 3) until one passes
  every check. If none passes alone, the normal part question asks about the first (approve / use another / ...).
- No current given -> 1 A assumed (said in the log and the report). No input voltage anywhere -> it stops and asks.
- picked_parts.md in the output: what was asked, what was picked and why, stock/price, the other parts that pass.
- Picks are remembered. 'skip LMR38020SDDAR' takes the next candidate; 'use LM5164DDAR for LMR38020SDDAR' forces one;
  a part number written in your prompt is always used as is.
- Live check on cnat: tools/pm_find_check.py (searches only).

## v1.9.1 - ranking from the first live DigiKey run
- Candidates are scored the way a designer picks: buildable package, synchronous, switching frequency >= 300 kHz
  (a 52 kHz LM2575 clone needs a huge inductor), an established maker, price, few pins, not a 100 V part for 20 V.
  The stock cutoff that pushed the $4.72 LMR38025 below the $15 LTC7103 is gone.
- Temperature grades / packaging of one part (LTC7103E/I/H) are shown once.
- Fixed: 'SOT-583' was read as 583 pins.
