"""Runs the KiCad agent's own checks on a design brief. Called by engine.py as a separate process, so it always uses the
agent code that was copied from LLM-Machine last.  checker.py <request.json> <reply.json>

  {"op": "check", "idea": brief}     -> {"problems": [{"module", "text"}], "notes": [...], "parts": n, "left": [modules]}
  {"op": "symbols", "names": [...]}  -> {name: {"pins": {number: [name, type]}, "rules": text} or null}
  {"op": "exists", "items": [[kind, "Lib:Name"], ...]}  -> {"kind Lib:Name": bool}
  {"op": "pinplan", "module": {...}, "symbol": "Lib:Name"} -> {"text": pin assignment for the MCU, "pins": {net: number}}
  {"op": "find_part", "mpn": number} -> {"symbol", "footprint", "how"}: this part number in the libraries, "" when it is not there
  {"op": "tool", "name": tool, "args": {...}} -> the parts server's answer
"""
import contextlib
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.environ.get("BB_AGENT_DIR") or os.path.join(HERE, "agent"))
DATA = os.environ.get("BB_DATA") or os.path.join(HERE, "data")
CACHE = os.path.join(DATA, "source_cache")
CACHE_S = 24 * 3600

from kicad_agent import parts_mcp as M   # noqa: E402


TROUBLE = []           # what the parts server answered when it could not do its job


def _patient(real):
    """v1.1: try again when the parts server does not answer (it may be restarting or busy), and remember why it failed,
    so a part is never called missing only because the server was away."""
    def call(name, args):
        for wait in (2, 5, 10, None):
            try:
                out = real(name, args)
                try:
                    err = str((json.loads(out) or {}).get("error") or "")
                except (ValueError, AttributeError):
                    err = ""
                if not err or re.search(r"not found|no such|unknown|no (symbol|footprint|part|library)|does not exist", err, re.I):
                    return out
            except Exception as e:                     # noqa: BLE001  the reason is reported below
                out, err = None, f"{type(e).__name__}: {e}"
            if wait is None or len(TROUBLE) >= 3:       # after three lasting failures do not wait any more
                TROUBLE.append(err[:300])
                if out is None:
                    raise RuntimeError(err)
                return out
            time.sleep(wait)
    return call


def _cached(real):
    """Library sources change rarely: keep good answers on disk for a day."""
    def call(name, args):
        if name != "get_part_source":
            return real(name, args)
        f = os.path.join(CACHE, hashlib.sha1(json.dumps(args, sort_keys=True).encode()).hexdigest() + ".json")
        try:
            if time.time() - os.path.getmtime(f) < CACHE_S:
                with open(f, encoding="utf-8") as h:
                    return h.read()
        except OSError:
            pass
        out = real(name, args)
        try:
            good = bool(json.loads(out).get("source"))
        except (ValueError, AttributeError):
            good = False
        if good:
            os.makedirs(CACHE, exist_ok=True)
            tmp = f"{f}.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as h:
                h.write(out)
            os.replace(tmp, f)
        return out
    return call


if hasattr(M, "_call_parts_tool"):
    M._call_parts_tool = _cached(_patient(M._call_parts_tool))
else:
    M.call_parts_tool = _cached(_patient(M.call_parts_tool))

from kicad_agent import agent as A, board_rules as BR, brief_plan as BP, part_rules as PR, planner as P   # noqa: E402

P.log = lambda m: None


def find_part(mpn):
    """v1.3: the symbol and footprint of a part number the user typed in, looked up by code only."""
    out = {"symbol": "", "footprint": "", "how": ""}
    _status, sym, _note = P.lookup_part(mpn)
    if sym:
        hits = json.loads(M.call_parts_tool("search_parts", {"query": sym.partition(":")[2], "kind": "symbol", "limit": 20})).get("parts") or []
        fp = next((h.get("footprint") or "" for h in hits if f"{h.get('lib')}:{h.get('name')}" == sym), "")
        return {"symbol": sym, "footprint": fp if fp and BR._exists("footprint", fp) else "", "how": "library"}
    try:
        from kicad_agent import refs                     # plan-fix v1.16: fuses, holders, headers, USB-C sockets
    except ImportError:
        return out
    hit = refs.standard(mpn, M.call_parts_tool)
    if hit and BR._exists("symbol", hit[0]):
        out = {"symbol": hit[0], "footprint": hit[1], "how": "standard"}
    return out


def check(idea):
    out = _check(idea)
    if TROUBLE:
        n = len(TROUBLE)
        out["problems"] = [{"module": "", "text": f"the parts server on cnat (port 8765) failed on {n} lookups, so this check is not "
                            f"complete. It answered: {max(set(TROUBLE), key=TROUBLE.count)}"}] + \
            [x for x in out["problems"] if "is not in the libraries" not in x["text"]]
    return out


def _check(idea):
    BR.set_idea(idea)
    out = {"problems": [], "notes": [], "parts": 0, "left": []}

    def bad(text, module=""):
        out["problems"].append({"module": module, "text": str(text)})
    try:
        p = BP.plan(idea, P._clean_plan, P.log)
    except ValueError as e:
        bad(f"module plan: {e}")
        return out
    if not p:
        bad("the brief has no module plan table")
        return out
    try:
        given = BP.given_modules(idea)
        for x in BP.check_given(given, p, A.symbol_pins) if given else []:
            m = re.match(r"^([A-Z0-9_]+): ", x)
            ref = re.match(r"^([A-Z]+\d+): ", x)
            mod = next((n for n, ps in given.items() for q in ps if ref and q["ref"] == ref.group(1)), "")
            bad(x, mod or (m.group(1) if m and m.group(1) in given else ""))
    except ValueError as e:
        bad(f"connection table: {e}")
        return out
    if out["problems"]:
        return out
    specs, checked = {}, set()
    for m in p["modules"]:
        if m["name"] in given:
            specs[m["name"]] = {"name": p["name"], "description": m["name"], "parts": given[m["name"]]}
        elif m.get("copy_of") in specs:
            src = next(x for x in p["modules"] if x["name"] == m["copy_of"])
            specs[m["name"]] = BP.copy_module(m, specs[src["name"]], src, P.shared_nets(p), P.RAIL_RE.match)
        else:
            out["left"].append(m["name"])
    for s in specs.values():
        checked |= {q[f].partition(":")[2].lower() for q in s["parts"] for f in ("symbol", "footprint")}
    if not specs:
        return out
    ordered = {m["name"]: specs[m["name"]] for m in p["modules"] if m["name"] in specs}
    merged, notes = P.merge(p, ordered)
    if not out["left"]:
        notes += P.wire_dangling_to_mcu(merged, p)
        notes += P.drop_dangling_gpio(merged)
        notes += P.drop_pull_only_gpio(merged)
    bn, bp = BR.apply(merged, checked)
    A.CHECKED.clear()
    A.CHECKED.update(checked)
    planned = P.planned_problems(p, ordered) if not out["left"] else []
    probs = A.save_gate(merged) + planned + P.board_problems(merged, P.vin_max(idea)) + bp
    waiting = {n for m in p["modules"] if m["name"] in out["left"] for n in m["provides"] + m["uses"]}
    for x in dict.fromkeys(map(str, probs)):
        one = re.match(r"^net (\S+) has only one pin", x)
        if one and one.group(1) in waiting:
            continue                                   # its other end is in a module that is not designed yet
        mods = sorted(P._module_of_problem(x, merged, p) & set(ordered))
        src = {m["name"]: m.get("copy_of") or m["name"] for m in p["modules"]}
        mods = list(dict.fromkeys(src[n] for n in mods))
        for n in mods or [""]:
            bad(x, n)
    for n, w in half_fitted(merged).items():
        mod = next((k for k, x in ordered.items() if any(n in q["pins"].values() for q in x["parts"])), "")
        bad(f"net {n} ends at {w}: everything else on it is not fitted (DNP), so the path is broken here", mod)
    for x in notes:
        r = re.match(r"(removed net|left) .*?([A-Z]+\d+) pin", str(x))
        mod = next((k for k, y in ordered.items() if r and any(q["ref"] == r[2] for q in y["parts"])), "")
        if mod in given and r[1] == "left":
            bad(f"the agent will leave this open: {x}", mod)
        elif mod in given:
            bad(f"the agent will drop parts of the table ({x}). Install plan_fix_v1.5 on LLM-Machine, then run the brief "
                "builder's installer again", mod)
    out["notes"] = [str(n) for n in notes + bn]
    out["parts"] = len(merged["parts"])
    return out


def half_fitted(spec):
    """{net: ref} where one connector or passive part is left alone, because the other parts on the net are DNP."""
    nets = {}
    for q in spec["parts"]:
        for n in set((q.get("pins") or {}).values()):
            nets.setdefault(n, []).append((str(q["ref"]), "DNP" in str(q.get("value", "")).upper()))
    out = {}
    for n, w in nets.items():
        on = [r for r, dnp in w if not dnp]
        if len(w) > 1 and len(on) == 1 and re.match(r"(J|R|C|L|FB)\d", on[0]):
            out[n] = on[0]
    return out


def symbols(names):
    out = {}
    for n in names:
        pins = A.symbol_pins(n)
        out[n] = None if pins is None else {"pins": {k: list(v) for k, v in pins.items()}, "rules": PR.rule_notes(n)}
    return out


def pinplan(module, symbol):
    BR.set_idea("")
    P.module_symbols = lambda m: {symbol: symbol}
    text, got = P.pin_plan_text(module)
    return {"text": text, "pins": {n: str(v[0]) for n, v in got.items()}}


def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        r = json.load(f)
    with contextlib.redirect_stdout(sys.stderr):
        if r["op"] == "check":
            out = check(r["idea"])
        elif r["op"] == "symbols":
            out = symbols(r["names"])
        elif r["op"] == "exists":
            out = {f"{k} {n}": BR._exists(k, n) for k, n in r["items"]}
        elif r["op"] == "pinplan":
            out = pinplan(r["module"], r["symbol"])
        elif r["op"] == "find_part":
            out = find_part(r["mpn"])
            if TROUBLE and not out["symbol"]:
                out["error"] = f"the parts server on cnat (port 8765) does not answer: {TROUBLE[-1]}"
        elif r["op"] == "tool":
            t = M.call_parts_tool(r["name"], r["args"])
            try:
                out = json.loads(t)
            except ValueError:
                out = {"text": t}
        else:
            out = {"error": f"unknown op {r['op']}"}
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(out, f)


if __name__ == "__main__":
    main()
