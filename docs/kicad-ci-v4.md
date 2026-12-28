# kicad-ci v4.1

Already in `ci/kicad-build.sh` and `ci/kicad-publish.sh`.

The build summary and the README line of a board now say NOT READY, with the reasons, when the board has open connections, short circuits,
crossing tracks, tracks in a keep-out area or copper too close to the edge. Before, it could say PASS when `FAIL_ON` was empty.
The files (Gerbers, BOM, renders) are still made. Whether the job itself fails still depends on `FAIL_ON`.

v4.1: the result is also FAIL, never PASS, when ERC or DRC found any other error and `FAIL_ON` is empty (v4 missed that).
