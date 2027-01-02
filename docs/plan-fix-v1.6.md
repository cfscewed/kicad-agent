# plan-fix v1.6 for the KiCad agent (LLM-Machine)

Goes on top of plan-fix v1.5. Install: `bash install.sh`. Undo: `bash ~/kicad-agent/rollback_plan_fix_v1.6.sh`.

For boards with 80 parts or more and no Pico sockets. Smaller boards are placed as before.

- New placer (`pcb_placer.py`): each IC with its own parts, then the groups on the board. Chips and connectors on top, decoupling and small
  support parts on the bottom. RF, crystal and converter parts stay beside their chip.
- The model plans the layout (`layout_step.py`): it reads `LAYOUT_GUIDE.md`, your own rules in `~/kicad-agent/my_layout_rules.md` and your
  request, writes a plan, gets the measured result back (`pcb_check.py`) and corrects the plan, up to 3 rounds. A plan that scores worse
  is taken back, so the built-in rules are the floor.
- Type `layout rule: ...` to the agent to keep a rule for every later board.
- `rebuild_pcb.py <design> ["comments"]` builds only the PCB of a saved design again. `--plan-only` shows the plan and its score.
- Short tracks, ground vias and vias in thermal pads are drawn before the router starts. High-current nets 0.5 mm, RF nets 0.35 mm
  (about 50 ohm on a usual 4-layer stack: check it against your board maker's stack).
- Copies of a module: test points named after a net get the copy's net name.

- From the second round of comments: groups are polished (parts turned, lined up, packed), converter inductors face their chip, current-sense
  resistors stand across their amplifier with sense lines of their own, header jumpers stand at the board edge, antenna connectors keep apart.
- After routing: jagged tracks are redrawn with fewer corners, a second search closes open connections, power nets get copper pours, RF tracks
  get ground vias along both sides, exposed, RF and power ground pads are solid. The supply with the most pins has a plane on layer 3.
- Fiducials: three on top and three on the bottom on EVERY board, small ones too, an L seen from each side.

Settings: KICAD_LAYOUT_ROUNDS=3, KICAD_AGENT_LAYOUT_LLM=0 (no model in the layout), KICAD_AGENT_PLACER=0 (the old placer).
agent-rules or plan-fix v1.5 and older installed later overwrite some of this: run this installer again afterwards.

v1.6.1: rebuild_pcb.py uses the agent's own Python and finds the model server's key itself.
v1.6.2: copied circuits (a second radio) get the same layout again, antenna connectors stay on one edge, the input fuse stands beside its
connector, a test point is never right under the pin it measures. The board check measures these too, so a plan that breaks them loses.
v1.6.3: small, full boards: blocks are packed by their real shape (the 334-part radio board on 70 x 70 mm). U.FL sockets stand beside
their circuit, not at the board edge. The model changes a few things per round and only the changes that help are kept (at most
KICAD_LAYOUT_TRIALS=10 test placements). The bottom fiducials are an L as well, and the check measures it.
Crystals and oscillators are placed first, right at the clock pins, on every board; the check costs points when one is over 3 mm away.
Corners: write "Place RADIO_A, FEM_A in the bottom right corner" or "Place J702 at the bottom left" in the .md or in the request. The placer
packs those circuits there and keeps the rest out; the model can ask for the same with "areas" but never undo your line.
The model now gets the placement notes of a long .md (before, the text was cut after 4000 characters, ahead of the notes).
v1.6.5: a part that your spec's parts table draws with a plain connector symbol (Conn_01x25) is used as written; the agent no longer asks
for its datasheet. Automatic test pads stay out from under parts and off their pads.
The LR2021 rule accepts a ferrite bead between VDCC1 and VDCC2 and between VPAX1 and VPAX2, as in Semtech's drawing.
v1.6.4: the last step looks for short circuits, crossing tracks and tracks closer than 0.1 mm with KiCad's own check, takes those tracks out and
draws them again. What it cannot solve stays an open connection, never a short. Crystal tracks are drawn before the router starts.
"Place BUCKS, POWER_IN on the bottom side" puts whole circuits on the bottom, chips too. Only you can ask for that, not the model.
6-layer boards: ground on layers 2 and 5, tracks on 1, 3, 4 and 6, the busiest supply as a plane on layer 3.
They use finer tracks (0.127 mm), 0.45/0.3 mm vias, vias in pads, and up to 90 minutes of routing. Order them with filled and capped vias
(in-pad vias) and check the price on the order page; boards with 2 or 4 layers are routed as before.
U.FL sockets stand in one evenly spaced row on one edge (in v1.6.3 beside their circuit). A connector you want in a corner is the outermost one.
Full boards: when a big part has no room left, small parts move over for it. The best floor plan is picked with the rules of the board check.
v1.6.6: parts in series with an oscillator (the last coupling capacitor) stand straight in front of the clock pin, and on boards with 6 layers
the pins beside the clock get their tracks first, so the clock track no longer boxes them in. When tracks cut the supply plane on layer 3 into
pieces, the last step joins the pieces again.
Saving: the agent looks for a free name before it builds the board, repeats only the copy to the NAS or Forgejo when that fails, and never
builds a finished board again because of it. If copying still fails, the design stays in ~/kicad-work/<name>. Copy it later with
`python3 rebuild_pcb.py <name> --save-only`.
Memory on the Pi: KiCad kept a whole footprint library in memory for every part (3 GB for 414 parts, enough to hang the Pi). Each footprint is
now loaded alone (0.2 GB). Board builds give way to the other programs on the Pi, are stopped first when memory runs out, and do not start
with less than 1.2 GB free.
v1.6.7: the router gets at most 1400 MB of memory on the Pi. It routes the 414-part board just as fast with that.
The agent waits longer for the Pi (2.5 hours plus the routing time), so a slow board is not lost. Tracks drawn in the last step stay
0.6 mm clear of fiducials.
On 6 layers the spacing is 0.124 mm instead of 0.127 mm, so a 0.45 mm via fits between two pins of a 0.5 mm pitch chip and its hole still
keeps the 0.2 mm to a track that the board house asks for.
v1.6.8, limited to 25 x 25 mm since v1.6.9: tiny boards. A 6-layer board of at most 25 x 25 mm is packed tighter: 0.4 mm between parts, 0.1 mm tracks, 0.4/0.2 mm vias,
0.5 mm fiducials in the corners, 1.5 mm corner radius, copper up to 0.3 mm from the edge. Small holes can cost extra, so check the price on
the order page. Other boards are built as before.
v1.6.9: fine tracks, small holes and tight spacing are a special exemption for 6-layer boards of at most 25 x 25 mm, never the standard rule.
Three tables in the .md are followed to the letter. All are optional, and a row that can't be read stops the run before anything is built:
- "## Placement table": | Ref | X mm | Y mm | Rotation | Side |. Works on every board size, for a few parts or for all of them, and for
  mounting holes (MH) and fiducials (FID). X and Y are the footprint's origin, from the upper left corner of the board seen from the top, Y
  down. Rotation is the value KiCad shows once the part is on that side. The placer puts the other parts round them; when every part is
  listed, the model is not asked for a layout plan.
- "## Exemptions": | Rule | Value |, only used on 6-layer boards of at most 25 x 25 mm. Rules: smallest track, smallest gap, via and hole, vias and
  tracks under parts, copper to board edge, corner radius, supply tracks, antenna tracks, signal tracks drawn first. Values below 0.1 mm (track,
  gap), 0.15 mm (hole) or 0.2 mm (edge) are refused.
- "## Track table": | Net | Layer | Width mm | Path |, path = "x,y x,y ...", or Layer "via" and "0.35/0.15". When these tracks leave nothing open,
  the router is skipped. Otherwise it draws the rest.

v1.6.10: the router narrows a track to get past a tight spot, sometimes below the smallest width that can be made. After routing,
such pieces get the smallest allowed width back, or are taken out and drawn again where there is no room. If one stays, the
report lists its net under problems.
