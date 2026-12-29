# plan-fix v1.13: boards are placed and routed on LLM-Machine, not on the Pi

The language model proposes the changes to a layout. KiCad then has to place the whole board again and measure it, which is ordinary processor work. All of
that ran on the Pi, because that is where the KiCad container was set up. Now it runs on the first of these machines that can do it:

1. **LLM-Machine**
2. **the Windows PC**, when it is set up (see below)
3. **the Pi**

- **Everything moves:** the placement tries, the final build, the routing with Freerouting, teardrops and KiCad's rule check.
- **Several tries at once:** one for every 4 processor threads, at most 4. The changes are still judged in their order, so the result is the same as one
  after another, only sooner.
- **When a machine is passed over:** it can't be reached, has no Docker or no KiCad image, has less than 1.2 GB of free memory, or the connection is lost.
  The log says which and why. It is asked again after 10 minutes. A board that KiCad itself can't build is not tried elsewhere.
- **The chat comes first:** the containers get a low share of the processor and are the first to go when memory runs out.
- **Footprints** still come from the libraries on the Pi and the NAS. The agent copies the ones a board needs over SSH and keeps them for when the Pi is off.

Set up, on LLM-Machine: `bash ~/kicad-agent/setup_kicad_host.sh`

The Windows PC, optional:

1. On LLM-Machine: `bash ~/kicad-agent/setup_kicad_host.sh key` shows its public key.
2. On the PC, in PowerShell as Administrator, in `windows-worker/`: `powershell -ExecutionPolicy Bypass -File install.ps1 -Key "<that line>" -Client <address of LLM-Machine>`
3. On LLM-Machine: `bash ~/kicad-agent/setup_kicad_host.sh pc <address of the PC>`

Which machines can be used now: `bash ~/kicad-agent/setup_kicad_host.sh check`

Settings in `~/.config/kicad-agent/machines.env`: `KICAD_HOSTS=local,pc,pi` (the order; `pi` alone is the old way), `KICAD_PC` (login of the Windows PC),
`KICAD_TRIES` (placements at the same time).

Already part of this repo. Earlier changes: [plan-fix v1.12](plan-fix-v1.12.md).
