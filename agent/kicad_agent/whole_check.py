"""The looks at the whole circuit between the schematic and the board (plan-fix v1.11): the review (design_review.py) and the simulation of the
supplies (simulate.py). Writes review.md and simulation.md into the project. Never changes the design and never stops a board."""
import sys
from pathlib import Path

LAST = []                       # the lines of the last run, for the planner's answer


def run(spec, folder, brief=None):
    LAST.clear()
    try:
        from . import board_rules, brief_plan, design_review, simulate
        brief = board_rules.IDEA if brief is None else brief
        rails = brief_plan.rail_volts(brief or "")
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        for name, step in (("review.md", design_review.run), ("simulation.md", simulate.run)):
            text, line = step(spec, brief or "", rails)
            (folder / name).unlink(missing_ok=True)          # never leave the one of an older design
            if text:
                (folder / name).write_text(text, encoding="utf-8")
            if line:
                LAST.append(line)
    except Exception as e:
        print(f"[review] skipped: {str(e)[:200]}", file=sys.stderr, flush=True)
        LAST.append(f"the check of the whole circuit did not run: {str(e)[:120]}")
    return list(LAST)
