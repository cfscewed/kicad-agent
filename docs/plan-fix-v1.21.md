# plan-fix v1.21: round boards

Round boards. The brief gives the shape in a table, and the agent draws the circle and the notches, keeps tracks, vias and copper areas off the
edge, and puts the texts of a silkscreen table on the board.

    ## Board outline
    | Item | Value |
    |---|---|
    | Shape | circle |
    | Diameter | 40 mm |
    | Notch | right, 10 mm long, 1.0 mm deep, 0.5 mm radius |
    | Copper to edge | 0.7 mm |

- A notch can be at right, left, top or bottom. Several rows make several notches.
- X and Y in the placement table count from the upper left corner of the square around the circle.
- Every part needs a row in the placement table. The agent does not place parts on a round board by itself and says so when one is missing.
- A brief without this table is built as before.
- The words "finest standard tracks" in a brief make the agent start with the standard limits themselves (0.127 mm tracks, 0.46/0.254 mm vias).
  It costs nothing extra. Before, a board with a placement table went straight from the usual sizes to the extended rules, which do cost extra.
- `## Silkscreen table` (Text, X mm, Y mm, Rotation, Height mm, Side) is used on round boards only.

- Fixed: when a design had test pads of its own (TP1, TP2), the agent gave its extra test pads the same names, and from the second routing round on it
  mixed them up and moved the design's pads. Fiducials of a placement table also lost their places from the second round on.
- Fixed: an area without vias inside a footprint (the Tag-Connect pads have one) also kept the agent's own tracks out, so their ground pin stayed open.

`agent/install.sh` installs it.
