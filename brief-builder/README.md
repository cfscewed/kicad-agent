# Board brief builder v1.3

A web page on cnat that turns a description of a board into an .md file for the KiCad agent.

Install, on LLM-Machine (needs plan_fix_v1.5 in the KiCad agent):  bash install.sh
Run the same command again after every update of the KiCad agent: the page checks with a copy of the agent's own rules.

Page:     http://<cnat address>:8790 (the installer prints the port it used)
On cnat:  systemctl status brief-builder   |   journalctl -u brief-builder -n 50
Remove:   bash ~/brief-builder/remove.sh   (keeps your boards in ~/brief-builder-data-<date>)

The page has no password, like the dashboard: anyone on the LAN can use it.
"Ready" means that the pins, nets, parts and ratings pass the agent's checks. It does not prove the circuit is right.

v1.1: when the parts server does not answer (restarting or busy), the check waits and tries again. If it still fails, the page
shows the parts server's own error instead of calling every part missing.

v1.2 (2 Jan 2027): a plan can't call a part "J1" or "F1" any more (the KiCad agent then had no part number to work with), and the
same capacitor is no longer repeated until the list is full (that gave 90 capacitors on a board that needs 4).

v1.3 (2 Jan 2027): a part that is not in the libraries can be entered by its MFG part number, on the "not found" screen and with
"Change" in the Parts tab. Find looks in the libraries (fuses, battery holders and headers also by their standard footprint, this
needs plan-fix v1.16 on the agent); Make from datasheet lets the parts server make the symbol and footprint. The part number and the
manufacturer go into the table "Part numbers" of the .md, which the agent's BOM uses as it is. A number that is found nowhere stays
in the .md, and the KiCad agent looks for that part itself.
