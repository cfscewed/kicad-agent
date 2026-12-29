# kicad-ci v4.3: the BOM is complete or it is not released

The build server makes its own BOM from the schematic. Until now it wrote and published it also when lines had no manufacturer or part number.

- A BOM with one empty manufacturer or MFG PN is no longer written. The summary says NOT READY TO ORDER, and build.log lists the lines.
- An older BOM in the project's docs folder is removed then, so nobody orders from it.
- Includes kicad-ci v4.2 .
