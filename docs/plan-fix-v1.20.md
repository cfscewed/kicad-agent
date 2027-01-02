# plan-fix v1.20: neutral names

The name of one board maker is gone from the code, the messages, the layout guide and the notes. Nothing else changes: limits, layer stack, BOM and
PNP files are the same as in v1.19.

- The limits are called "board house rules". They are still the stricter value of MacroFab's and other board makers' usual limits.
- Without a `## Stack-up` table the agent uses "the usual stack-up", with the same values as before.
- The module that writes the BOM and PNP files is now `fabfiles.py`, here and in the build server.
- BOM and CPL files from before v1.9 are still removed when a design is built again, whatever maker they name.
- The Altium converter says "the usual stack-up for 4 layers".

`agent/install.sh` installs it, and removes modules that were renamed.
