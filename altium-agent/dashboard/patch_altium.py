#!/usr/bin/env python3
"""altium v1: adds the Altium block to app.py, just before the loop guard (which stays last).
Safe to run twice. Usage: python3 patch_altium.py ~/llm-dashboard      (--remove takes the block out again)"""
import ast
import sys
from pathlib import Path

args = [a for a in sys.argv[1:] if not a.startswith("--")]
APP = Path(args[0] if args else Path.home() / "llm-dashboard").expanduser() / "app.py"
MARK, END = "# >>> altium v1 >>>", "# <<< altium v1 <<<"
LG = ("# >>> loop-guard v1 >>>", "# <<< loop-guard v1 <<<")
BLOCK = f"""{MARK}
# "Make this an altium project": the KiCad project comes from Forgejo, altium-agent converts it. See altium_chat.py.
import sys as _al_sys
_al_sys.path.insert(0, str(Path(__file__).resolve().parent))
import altium_chat
altium_chat.setup(globals())
{END}
"""


def cut(text, a, b):
    if a not in text:
        return text, ""
    pre, rest = text.split(a, 1)
    if b not in rest:
        sys.exit(f"app.py: '{a}' has no end line; nothing was changed")
    blk, post = rest.split(b, 1)
    return pre.rstrip("\n") + "\n\n" + post.lstrip("\n"), a + blk + b


app = APP.read_text(encoding="utf-8")
for need in ("async def run_job(", "async def pick_route(", "async def stream_llama(", "async def design_events(", "class Job"):
    if need not in app:
        sys.exit(f"app.py: can't find '{need}'; nothing was changed")
app, old = cut(app, MARK, END)
app, lg = cut(app, *LG)
app = app.rstrip("\n") + "\n" + ("" if "--remove" in sys.argv else "\n" + BLOCK) + (("\n" + lg + "\n") if lg else "")
ast.parse(app)
APP.write_text(app, encoding="utf-8")
print("app.py: Altium block " + ("removed" if "--remove" in sys.argv else "updated" if old else "added") + (", loop guard kept last" if lg else " (no loop guard installed)"))
