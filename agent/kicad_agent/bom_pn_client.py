"""MFG PN + manufacturer for every BOM line of a design, from DigiKey through cnat's bom_parts tool (bom_pn v1).

Called by the agent before the schematic is written (save_project) and before a PCB-only rebuild. Parts are
grouped like BOM lines (value + footprint + symbol). Every pick is made and checked by code on cnat against
DigiKey's parameters; lines nothing passes stay blank and are listed. A part number already in the spec is kept.
Switch off with KICAD_AGENT_BOM_PN=0.
"""
import json
import os
import re

POWER_V = [(re.compile(r"^\+?(\d+)V(\d+)?(?:_|$)", re.I), None),        # 3V3, 5V0, 12V, +5V, 5V0_P1
           (re.compile(r"^\+?(\d+(?:\.\d+)?)V(?:_|$)", re.I), None),
           (re.compile(r"^(VBUS|USB_5V|V5V)", re.I), 5.0), (re.compile(r"^VSYS", re.I), 5.5)]
BATCH = int(os.environ.get("KICAD_AGENT_BOM_BATCH", "3"))
SKIP = re.compile(r"SolderJumper|NetTie|MountingHole|Fiducial|TestPoint", re.I)


def net_volts(net):
    for rx, fixed in POWER_V:
        m = rx.match(net or "")
        if m:
            if fixed is not None:
                return fixed
            a, b = m.group(1), (m.group(2) if m.lastindex and m.lastindex > 1 else None)
            return float(f"{a}.{b}") if b and "." not in a else float(a)
    return None


def part_volts(part):
    vs = [v for v in (net_volts(n) for n in (part.get("pins") or {}).values()) if v]
    return max(vs) if vs else None


def vmin_for(part):
    """Rated voltage the part must have: ceramic caps 2x the highest rail on their pins (at least 10 V; 25 V when
    no rail is known); fuses 1.2x the rail (at least 6 V)."""
    sym = (part.get("symbol") or "").split(":", 1)[-1]
    v = part_volts(part)
    if re.match(r"^C(_|$)", sym):
        if not v and re.search(r"(?<![\w.])\d+(?:\.\d+)?\s*V(?:DC)?\b", str(part.get("value") or ""), re.I):
            return 0.0                             # plan-fix v1.12: rail not known, but the value states the rating: that one counts
        return max(10.0, round(2 * v, 1)) if v else 25.0
    if re.match(r"^(Polyfuse|Fuse)", sym):
        return max(6.0, round(1.2 * v, 1)) if v else 6.0
    return 0.0


def _key(p):
    return (p.get("value") or "", p.get("footprint") or "", p.get("symbol") or "")


def fill(spec, call_tool, log=lambda *_: None):
    """Sets part['mpn'], part['manufacturer'] (and 'digikey') in place. Returns a one-line summary for the user."""
    if os.environ.get("KICAD_AGENT_BOM_PN", "1") == "0":
        return ""
    groups = {}
    for p in spec.get("parts") or []:
        if SKIP.search(" ".join(_key(p))) or str(p.get("symbol", "")).startswith("Mechanical:") \
                or str(p.get("ref", "")).startswith(("#", "FID", "MH", "TP")):
            continue
        if p.get("mpn") and p.get("manufacturer") or p.get("dnp") or re.match(r"(DNP|DNF|not fitted)\b", str(p.get("value", "")), re.I):
            continue
        groups.setdefault(_key(p), []).append(p)
    if not groups:
        return ""
    lines = []
    for i, (k, parts) in enumerate(groups.items()):
        p0 = parts[0]
        lines.append({"key": str(i), "value": k[0], "footprint": k[1], "symbol": k[2],
                      "vmin": max(vmin_for(p) for p in parts), "description": p0.get("description") or "",
                      "mpn": next((p.get("mpn") for p in parts if p.get("mpn")), "")})
    by_key = {}
    for i in range(0, len(lines), BATCH):          # small batches: each call stays well inside the 60 s timeout
        log(f"[bom] looking up part numbers {i + 1} to {min(i + BATCH, len(lines))} of {len(lines)}")   # plan-fix v1.9
        try:
            raw = call_tool("bom_parts", {"lines": json.dumps(lines[i:i + BATCH])})
            res = json.loads(raw) if isinstance(raw, str) else raw
        except Exception as e:  # noqa: BLE001 - never stop a save over the BOM
            res = {"error": str(e)}
        if not isinstance(res, dict) or res.get("error"):
            msg = (res or {}).get("error", "no answer") if isinstance(res, dict) else str(res)[:120]
            log(f"[bom] DigiKey lookup failed: {msg}")
            if not by_key:
                return f"MFG PN lookup failed ({str(msg)[:160]}); BOM part numbers left blank"
            break
        by_key.update({r.get("key"): r for r in res.get("lines") or []})
    blank, none = [], []
    for i, (k, parts) in enumerate(groups.items()):
        r = by_key.get(str(i)) or {}
        refs = ",".join(p.get("ref", "?") for p in parts)
        if re.search(r"C0G|NP0", k[0], re.I) and re.search(r"X[5-8][RST]|Y5V|Z5U", str(r.get("mpn") or ""), re.I):      # plan-fix v1.7: an X7R part is no C0G part
            r = {"why": [f"{r['mpn']} is not C0G"]}
        if r.get("mpn"):
            for p in parts:
                p["mpn"], p["manufacturer"] = r["mpn"], r.get("mfr", "")
                if r.get("digikey"):
                    p["digikey"] = r["digikey"]
            if r.get("stock") == 0:
                none.append(f"{refs} {r['mpn']}")
            log(f"[bom] {refs} {k[0]}: {r.get('mfr', '')} {r['mpn']} ({'; '.join(r.get('why') or [])[:120]})")
        else:
            blank.append(f"{refs} ({(r.get('why') or ['no answer'])[0][:70]})")
            log(f"[bom] {refs} {k[0]}: no part number - {'; '.join(r.get('why') or [])[:200]}")
    found = len(groups) - len(blank)
    msg = f"MFG PN from DigiKey for {found} of {len(groups)} BOM lines"
    if blank:
        msg += "; still blank: " + "; ".join(blank[:12]) + (" ..." if len(blank) > 12 else "")
    if none:   # plan-fix v1.12
        msg += "; not in stock at DigiKey now, order early or elsewhere: " + ", ".join(none)
    return msg
