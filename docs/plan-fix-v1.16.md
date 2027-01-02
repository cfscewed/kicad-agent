# plan-fix v1.16: part answers reach the KiCad agent

**What went wrong.** When the agent asks about a part, it stops and waits. The dashboard treated your reply ("leave j1 out", "J1: use ...") as a new
chat message, and the sorting model sent it to the chat model. That model answered as if it were the agent, and nothing was built.

**Dashboard**

- While the agent waits, replies about its parts go to the agent. Each chat keeps its own open question, so two boards don't mix.
- Questions ("why do you need J1?") still go to the chat model. It is told that the agent is a separate program and that it still waits.

**Agent**

- Understands normal words: `leave J1 out`, `skip J1, F1 and Q1`, `J2 use B2B-PH-K-S`, `J1 BK-18650-PC2`, `U1: datasheet https://...`, `1, 4`.
- After a part answer it asks at once for what is left, and starts when all parts have an answer. `cancel` drops the board.
- A reply it can't read changes nothing and shows the open question again. It is never designed as if it were a board.
- J1, F1 and U1 are places on the board, not part numbers. The agent reads from the brief which part is meant. If the brief doesn't say, it asks.
  It no longer searches for "J1" (that found the datasheet of MMBFJ111). Answers for J1 count for this board only.
- Fuses, battery holders, headers and USB-C sockets that are in the KiCad libraries under their part number are used from there.

In this repo the agent part is in `agent/`; the dashboard part belongs to the `llm-dashboard` repo (`design_context.py`).
