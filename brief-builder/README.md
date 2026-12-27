# Board brief builder v1.1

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
