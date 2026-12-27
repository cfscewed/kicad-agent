"""Hook part_maker into the KiCad agent on LLM-Machine (idempotent; upgrades v1.2-v1.4 installs; all-or-nothing).
Usage: python3 patch_llm.py ~/kicad-agent/kicad_agent    (part_step.py must already be copied there)"""
import os
import re
import sys

d = sys.argv[1]
files = {f: open(os.path.join(d, f), encoding="utf-8").read() for f in ("agent.py", "planner.py")}
new = dict(files)
SKIP_FULL = ('SKIP_TOOLS = {"fetch_datasheet", "make_part", "make_part_status", "part_decisions", "review_part", "find_parts"}'
             '   # part_maker: planner-only tools')
V12 = ("        if missing and make_parts:   # part_maker v1.2: make missing parts from their datasheets\n"
       "            still, made, md = part_step.make_missing(\n"
       "                missing, rdir, log, A.call_parts_tool, lookup_part,\n"
       "                lambda n: _LOOKUP.pop(n.strip().upper(), None), hints=part_step.footprint_hints(idea))\n")
V14 = ("        if missing and make_parts:   # part_maker v1.4: make missing parts from their datasheets\n"
       "            still, made, md, swaps = part_step.make_missing(\n"
       "                missing, rdir, log, A.call_parts_tool, lookup_part,\n"
       "                lambda n: _LOOKUP.pop(n.strip().upper(), None), hints=part_step.footprint_hints(idea))\n"
       "            if swaps:   # part_maker v1.4: swaps / left-out parts\n"
       "                part_step.apply_swaps(p, swaps, log)\n"
       "                _cache_save(rdir, \"plan\", p)\n")
BASE_EDITS = {
    "agent.py": [
        ('SKIP_TOOLS = {"fetch_datasheet"}', SKIP_FULL),
        ("MAX_ROUNDS = 35\n",
         "MAX_ROUNDS = 35\nEXTRA_OUTPUT_FILES: dict = {}   # part_maker v1.2: file name -> text, written into the project at save\n"),
        ('        write_schematic(spec, LOCAL_STAGE / spec["name"])\n',
         '        write_schematic(spec, LOCAL_STAGE / spec["name"])\n'
         '        for _fn, _txt in EXTRA_OUTPUT_FILES.items():   # part_maker v1.2: generated-parts report\n'
         '            (LOCAL_STAGE / spec["name"] / _fn).write_text(_txt, encoding="utf-8")\n'),
    ],
    "planner.py": [
        ("from . import agent as A\n", "from . import agent as A\nfrom . import part_step   # part_maker v1.2\n"),
        ('    idea = idea.replace(ALLOW_MISSING_FLAG, "").strip()\n',
         '    idea = idea.replace(ALLOW_MISSING_FLAG, "").strip()\n'
         '    make_parts = part_step.enabled(idea)   # part_maker v1.2\n'
         '    A.EXTRA_OUTPUT_FILES.clear()\n'
         '    idea = idea.replace(part_step.NO_MAKE_FLAG, "").strip()\n'),
        ('        if missing and not allow_missing:\n            return missing_parts_message(p, lines, missing)\n',
         V14 +
         '            if md:\n'
         '                A.EXTRA_OUTPUT_FILES["generated_parts.md"] = md\n'
         '            lines, missing = check_parts(p)\n'
         '            for l in lines:\n'
         '                log(f"[parts] {l}")\n'
         '            if still and not allow_missing:\n'
         '                return part_step.stop_message(made, still, missing_parts_message(p, lines, missing))\n'
         '        if missing and not allow_missing:\n            return missing_parts_message(p, lines, missing)\n'),
    ],
}
V16_EDITS = {
    "planner.py": [
        ("        _LOOKUP[key] = _lookup_part(name)\n",
         "        _LOOKUP[key] = part_step.validate_lookup(name, _lookup_part(name))   # part_maker v1.6: same part only\n"),
    ],
}
V15_EDITS = {
    "planner.py": [
        ("def design(idea, model):\n    t0 = time.time()\n",
         "def design(idea, model):\n    t0 = time.time()\n"
         "    _ans = part_step.answer_pending(idea, A.call_parts_tool, log, lookup_part,   # part_maker v1.5\n"
         "                                    lambda n: _LOOKUP.pop(n.strip().upper(), None))\n"
         "    if _ans is not None:   # this prompt answered a part question\n"
         "        if _ans.get(\"message\"):\n"
         "            return _ans[\"message\"]\n"
         "        idea = _ans[\"idea\"]\n"
         "    _idea_asked = idea.replace(FRESH_FLAG, \"\").strip()   # part_maker v1.5: resumed after an answer\n"),
        ("                part_step.apply_swaps(p, swaps, log)\n",
         "                part_step.apply_swaps(p, swaps, log)\n"
         "                idea = part_step.swap_text(idea, swaps)   # part_maker v1.5: one-module designs use the prompt\n"),
        ("                return part_step.stop_message(made, still, missing_parts_message(p, lines, missing))\n",
         "                return part_step.ask(made, still, missing_parts_message(p, lines, missing), _idea_asked, rdir)\n"),
    ],
}


V19_EDITS = {
    "planner.py": [
        ("    if p is not None:\n        lines, missing = check_parts(p)\n",
         "    if p is not None and make_parts:   # part_maker v1.9: pick real parts for functions without a part number\n"
         "        _pk = part_step.pick_parts(p, idea, rdir, log, A.call_parts_tool, lookup_part,\n"
         "                                   lambda n: _LOOKUP.pop(n.strip().upper(), None), vin_hint=vin_max(idea))\n"
         "        if _pk.get(\"changed\"):\n"
         "            _cache_save(rdir, \"plan\", p)\n"
         "            if len(p[\"modules\"]) <= 1:   # one-module designs are built from the prompt text\n"
         "                idea = idea + \"\\n\" + _pk[\"note\"]\n"
         "        if _pk.get(\"md\"):\n"
         "            A.EXTRA_OUTPUT_FILES[\"picked_parts.md\"] = _pk[\"md\"]\n"
         "        if _pk.get(\"stop\"):\n"
         "            return _pk[\"stop\"]\n"
         "    if p is not None:\n        lines, missing = check_parts(p)\n"),
    ],
}


def apply(edits):
    for f, eds in edits.items():
        for old, rep in eds:
            n = new[f].count(old)
            if n != 1:
                print(f"{f}: anchor found {n}x, expected once - nothing patched:\n  {old.strip()[:100]}")
                sys.exit(2)
            new[f] = new[f].replace(old, rep)


if "part_maker v1.2" not in new["planner.py"]:
    apply(BASE_EDITS)
    print("base hook added (part-making step, extra output files)")
elif V12 in new["planner.py"]:
    new["planner.py"] = new["planner.py"].replace(V12, V14)
    print("planner block upgraded to v1.4 (swaps)")
if "part_maker v1.5" not in new["planner.py"]:
    apply(V15_EDITS)
    print("v1.5: part questions - the next prompt answers them")
if "part_maker v1.6" not in new["planner.py"]:
    apply(V16_EDITS)
    print("v1.6: library matches must be the same part and package")
if "part_maker v1.9" not in new["planner.py"]:
    apply(V19_EDITS)
    print("v1.9: real parts picked for functions named without a part number")
new["agent.py"] = re.sub(r"SKIP_TOOLS = \{[^}]*\}[^\n]*", SKIP_FULL, new["agent.py"], count=1)
if new == files:
    print("already patched (v1.9)")
    sys.exit(0)
for f, t in new.items():
    open(os.path.join(d, f), "w", encoding="utf-8").write(t)
print("patched agent.py and planner.py")
