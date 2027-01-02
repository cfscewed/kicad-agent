# plan-fix v1.17: differential pairs and tracks with a set impedance

The router the agent uses routes every net alone, so USB D+ and D- took different ways, with different widths and lengths. Now the agent draws the two
tracks of a pair itself, side by side, before the router starts, and it works out width and gap for the impedance from the layer stack.

**What happens in a design**

1. Pairs are found by their names: USB_DP / USB_DM, CAN_H / CAN_L, ETH_TX_P / ETH_TX_N, TX+ / TX- and so on, also behind series resistors.
2. Width and gap are calculated with a field solver: 90 ohm for USB, 85 for PCIe, 100 for Ethernet, HDMI, LVDS, MIPI and SATA. CAN and RS-485 only run side by side.
3. On small boards the ESD chip and the series resistors move into line with the pair. Parts of a placement table stay where the table puts them.
4. The pair is drawn and locked. Its lengths are made equal with small bends. The ground and supply pins of the ESD chip get their vias first.
5. The router does the rest. The clean-up leaves the pairs alone.
6. The finished board is measured: lengths, how much runs side by side, vias, missing ground below, impedance. The answer shows it.

The KiCad project gets a net class per impedance (PAIR_90R_...), so the widths stay right when you go on by hand. The pair tracks are locked there:
right click, Locking, Unlock to move them.

The model learned it too: the layout guide says how to place the parts of a pair, and the design rules say how to name the nets.

**Tables for the brief** (optional, they win over the names)

```
## Differential pairs
| Positive | Negative | Ohm | Max mismatch mm |
|---|---|---|---|
| ETH_TX_P | ETH_TX_N | 100 | 0.15 |
| MOTOR_P | MOTOR_N | none | |

## Impedance table
| Net | Ohm |
|---|---|
| CLK_OUT | 50 |
```

`none` = side by side, without an impedance. A net that is not in the design stops the run and is named. What a table asks for has to hold: when it does
not, the board is NOT READY TO ORDER, with the reason. Pairs found by name only give a warning when they are USB 2.0, CAN or RS-485.

**Limits**

- The impedance is as good as the layer stack. Without a `## Stack-up` table the agent uses JLCPCB's usual one: ask the board house for its own.
- Two layers: the ground is 1.5 mm away. A pair of 90 ohm comes out around 95, and a single 50 ohm track can't be reached (about 67). Use 4 layers.
- A pair is drawn on one layer, without vias. When two parts show their pins in the opposite order, or there is no way, the router draws that piece and
  the answer says what to turn.
- When the way through the ESD chip would be a long detour, because the chip stands the wrong way round, the pair runs past it and short branches go there.
- RF tracks keep their own widths, as before.

`KICAD_AGENT_PAIRS=0` switches the drawing off.

Already part of this repo: `agent/install.sh` installs it. Earlier changes: [plan-fix v1.15](plan-fix-v1.15.md), [plan-fix v1.16](plan-fix-v1.16.md).
