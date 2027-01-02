"""Turns a request into a design brief for the KiCad agent, in steps that can be stopped and continued.

1 ask      the model lists what the request leaves open (with a default for each question)
2 plan     modules, the nets between them, the ICs and connectors; tested blocks are used where they fit
3 parts    every part is looked up on the parts server; the model only picks from what exists
4 wire     module by module: the model fills in a form with every pin of every part, so no name can be misspelled
5 review   a second look at each module as a net list, then a repair
6 check    the KiCad agent's own whole-board check, then a repair
The brief is written by code from the result.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

import llm
import mdgen

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("BB_DATA") or os.path.join(HERE, "data")
CHECKER = os.environ.get("BB_CHECKER") or os.path.join(HERE, "checker.py")
JOBS = os.path.join(DATA, "jobs")
BLOCKS = (os.path.join(HERE, "blocks"), os.path.join(DATA, "blocks"))
WIRE_ROUNDS, REVIEW_ROUNDS, CHECK_ROUNDS = 4, 2, 3
NAME = re.compile(r"[^A-Z0-9_]+")
NET = re.compile(r"[^A-Za-z0-9_+\-./]+")
GND = re.compile(r"^(GND\w*|\w*GND|VSS\w*|EPAD|EP|PAD)$", re.I)
REF = re.compile(r"(?:U|J|F|Q|D|K|L|R|C|X|Y|P|S|T|SW|JP|CN|TB|TP|FB|IC|BT|BAT|LED|ANT|RV|CON|XTAL)\d{1,3}", re.I)   # v1.2
UNI_TVS = re.compile(r"^(SMAJ|SMBJ|SMCJ|SMF|P4SMA|P6SMB)[\d.]+A$", re.I)


class Stop(Exception):
    """The user pressed Stop, or an answer is needed."""


def s(**k):
    return {"type": "object", "properties": k, "required": list(k), "additionalProperties": False}


STR, INT = {"type": "string"}, {"type": "integer"}


def arr(x, n=40):
    return {"type": "array", "items": x, "maxItems": n}


ASK = s(title=STR, summary=STR, questions=arr(s(question=STR, why=STR, default=STR), 7))

RULES = """You are a senior electronics engineer preparing the design brief of a PCB.
Rules for every circuit:
- Name every supply net by its voltage (3V3, 5V0) or its role (VIN, VBUS, VSYS). Ground is GND.
- A series part sits between two different nets. Between two series parts there is a net with its own new name.
- A shunt part, a decoupling capacitor and a load capacitor go from the net to GND.
- Every supply pin gets 100nF to GND; every supply rail of an IC gets one bulk capacitor (4.7uF or more).
- A pin name like ~{SHDN} or ~{RESET} is active low: tying it to GND turns the part OFF or holds it in reset.
- Regulators get their input and output capacitors, inductor, bootstrap capacitor and feedback divider as in the datasheet.
- A unidirectional TVS or Zener used as a clamp has its cathode (K) on the positive net and its anode (A) on GND.
- Open-drain and open-collector outputs, I2C lines and reset pins need a pull-up resistor.
- An LED needs its own series resistor.
- A capacitor on a net above 10 V has its voltage rating in its value, at least 1.25 times the net voltage (100nF 50V).
- Use exact values the request gives. Never change or leave out something the request asks for."""

PLAN_RULES = """
Split the board into modules of at most about 35 parts each: power input, each regulator group, MCU, each interface, each
radio or analog channel, connectors. Two identical channels: describe the first, and make the second a copy (copy_of plus
the net name changes in renames).
parts: only ICs, modules, connectors, transistors, diodes, crystals, oscillators, switches, fuses, jumpers and special parts,
each with its exact part number or KiCad symbol name (never its place on the board such as J1, F1 or U1), how many, and search words (package, function) for the library.
Do not list resistors, capacitors, inductors, ferrite beads, LEDs or test points there; put their job in contents.
contents: everything this module must do, with every value, pin choice and limit the request or the datasheet gives.
nets: the nets this module shares with other modules, each with exactly the same name in every module that uses it. A net
used in only one module is not listed. GND is not listed.
block: the id of a ready block only if it does the job of the whole module as described in the list; otherwise "".
With a block, renames maps the block's net names to this board's net names where they differ.
rails: the highest voltage each supply net can reach. For an MCU, prefer pins with the right hardware function.
assumptions: what you decided that the request did not say. confirm: what must be checked before ordering boards."""


def plan_schema(ids):
    return s(name=STR, title=STR, goal=STR, width_mm={"type": "number"}, height_mm={"type": "number"},
             layers={"type": "integer", "enum": [2, 4]},
             modules=arr(s(name=STR, contents=STR, block={"type": "string", "enum": [""] + ids}, copy_of=STR,
                           renames=arr({**s(old=STR, new=STR)}, 20),
                           parts=arr(s(name=STR, qty=INT, search=STR, role=STR), 25), nets=arr(STR, 80)), 20),
             rails=arr(s(net=STR, max_v={"type": "number"}), 30), mechanical=arr(STR, 12), placement=arr(STR, 12),
             assumptions=arr(STR, 20), confirm=arr(STR, 20))


KINDS = {"R": ("R", "Device:R"), "C": ("C", "Device:C"), "C_polarized": ("C", "Device:C_Polarized"), "L": ("L", "Device:L"),
         "FerriteBead": ("FB", "Device:FerriteBead"), "LED": ("D", "Device:LED"), "TestPoint": ("TP", "Connector:TestPoint")}
PASSIVE = s(kind={"type": "string", "enum": list(KINDS)}, value=STR, a=STR, b=STR, why=STR)

WIRE_RULES = """
Fill in the form for ONE module. parts has every pin of every part of the module: write the net name for each pin, or
"OPEN" only for a pin that really stays unconnected. Look at each pin name and think what the datasheet asks for.
small_parts are the resistors, capacitors, inductors, ferrite beads, LEDs and test points: a and b are the two nets. For an
LED a is the anode and b the cathode. For a polarized capacitor a is +. For a test point b is "". One entry per part;
a part that is wanted but not fitted has the value DNP. An inductor of 1uH or more has its current in its value (10uH 2A), a
resistor of more than 0.1 W its power (20m 1W). why: a few words on its job.
Net names: letters, digits, _ and + only. The shared nets must be used with exactly the given names. Any other net is
internal: give it a clear name of its own that starts with the module name or the ref. Never list the same capacitor again
and again: one per supply pin and one or two bulk capacitors per rail are enough. Every internal net needs at least
two connections."""

REVIEW_RULES = """
You check another engineer's wiring of one module. Work through it in this order: 1. follow every signal path the module
must have from its start to its end, part by part, and see that nothing is skipped, shorted or left hanging; 2. go through
every pin of every IC and compare it with what its datasheet asks for; 3. compare every value with the request.
Report only real mistakes that would stop the circuit from working, damage something or break the request. Each problem says
which refs, pins and nets are wrong, and the fix says exactly what to connect instead. If all is right, problems is empty."""
REVIEW = s(problems=arr(s(problem=STR, fix=STR), 12))


def tidy_net(n):
    n = NET.sub("_", str(n or "").strip()).strip("_")
    return "GND" if n.upper() in ("GND", "GROUND", "0V") else n


# ---------------------------------------------------------------- storage

LOCK = threading.RLock()


def job_dir(jid):
    if not re.fullmatch(r"[a-z0-9]{8,16}", jid or ""):
        raise KeyError(jid)
    return os.path.join(JOBS, jid)


def load(jid):
    with LOCK:
        with open(os.path.join(job_dir(jid), "job.json"), encoding="utf-8") as f:
            return json.load(f)


def store(j):
    with LOCK:
        j["changed"] = time.time()
        d = job_dir(j["id"])
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "job.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(j, f, indent=1)
        os.replace(tmp, os.path.join(d, "job.json"))


def blocks():
    out = {}
    for d in BLOCKS:
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith(".json"):
                try:
                    with open(os.path.join(d, f), encoding="utf-8") as h:
                        b = json.load(h)
                    out[f[:-5]] = {**b, "id": f[:-5], "own": d == BLOCKS[1]}
                except (OSError, ValueError):
                    pass
    return out


def open_points(j):
    """Everything that is not right yet: the board check, and what a module could not solve."""
    out = [dict(x) for x in j.get("problems") or []]
    out += [{"module": n, "text": x} for n, w in (j.get("wired") or {}).items() for x in w["remarks"]
            if not x.startswith(("found in", "left to"))]
    return out + (j.get("remarks") or [])


def checker(req, timeout=1500):
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "q.json"), os.path.join(d, "r.json")
        with open(a, "w", encoding="utf-8") as f:
            json.dump(req, f)
        env = {**os.environ, "BB_DATA": DATA, "HOME": os.environ.get("BB_HOME") or os.path.expanduser("~")}
        r = subprocess.run([sys.executable, CHECKER, a, b], capture_output=True, text=True, timeout=timeout, env=env)
        if not os.path.exists(b):
            raise RuntimeError("the checker stopped: " + (r.stderr.strip().splitlines() or ["no message"])[-1][:300])
        with open(b, encoding="utf-8") as f:
            return json.load(f)


def check_mpn(text):
    """A part number as typed by the user, or ValueError."""
    pn = str(text or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-_.+/#()]{2,59}", pn):
        raise ValueError(f"'{pn[:60]}' is not a part number: use letters, digits and - _ . + / # ( ), without spaces or commas")
    if REF.fullmatch(pn):
        raise ValueError(f"{pn} is a place on the board, not a part number")
    return pn


def use_mpn(j, old, pn, maker="", datasheet=""):
    """v1.3: the user gave the manufacturer's part number of a planned part: it takes the part's name everywhere."""
    got = j["parts"].pop(old)
    j["parts"][pn] = {**got, "mpn": pn, "maker": mdgen.clean(maker)[:60]}
    word = re.compile(rf"(?<![\w-]){re.escape(old)}(?![\w-])") if re.search(r"\d", old) and " " not in old else None
    for m in j["plan"]["modules"]:
        mine = [q for q in m["parts"] if q["name"] == old]
        for q in mine:
            q["name"] = pn
        if mine and not m["copy_of"]:
            if word and old != pn:
                m["contents"] = word.sub(lambda _: pn, m["contents"])
            what = f"{old} ({got['role']})" if got.get("role") and old != pn else old if old != pn else got.get("role") or "this part"
            if pn not in m["contents"]:
                m["contents"] = m["contents"].rstrip(" .") + f". The {mdgen.clean(got.get('role') or old)} is {pn}."
            ch = j.setdefault("changes", [])
            new = {"module": m["name"], "text": f"The part number of {mdgen.clean(what)} is {pn}"
                                                + (f", made by {mdgen.clean(maker)[:60]}" if maker else "") + "."
                                                + (f" Datasheet: {datasheet}" if datasheet else "")}
            if new not in ch:
                ch.append(new)


# ---------------------------------------------------------------- one run

class Run:
    def __init__(self, jid, stopped):
        self.j, self.stopped, self.sym = load(jid), stopped, {}

    # -- helpers
    def log(self, entry):
        with open(os.path.join(job_dir(self.j["id"]), "log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%H:%M:%S"), **entry}) + "\n")

    def step(self, text, detail=""):
        if self.stopped():
            raise Stop("stopped")
        self.j["step"], self.j["detail"] = text, detail
        if not self.j["steps"] or self.j["steps"][-1]["text"] != text:
            self.j["steps"].append({"text": text, "t": time.time()})
        self.log({"step": text, "detail": detail})
        store(self.j)

    def ask(self, user, schema, think=False, rules="", max_tokens=12000):
        r = llm.ask(RULES + rules, user, schema, self.log, think, max_tokens)
        if self.stopped():
            raise Stop("stopped")
        return r

    def request_text(self):
        j = self.j
        t = "THE REQUEST:\n" + j["prompt"].strip()
        for f in j.get("files") or []:
            t += f"\n\n--- File: {f['name']} ---\n{f['text']}"
        qa = [f"- {q['question']} {q.get('answer') or q['default']}" for q in j.get("questions") or []]
        if qa:
            t += "\n\nANSWERS TO THE OPEN QUESTIONS:\n" + "\n".join(qa)
        for c in j.get("changes") or []:
            t += f"\n\nLATER CHANGE ({c['module'] or 'whole board'}): {c['text']}"
        return t[:90000]

    def pins(self, names):
        want = [n for n in dict.fromkeys(names) if n not in self.sym]
        if want:
            self.sym.update(checker({"op": "symbols", "names": want}))
        return self.sym

    # -- 1 questions
    def questions(self):
        self.step("Reading the request")
        r = self.ask(self.request_text() + "\n\nGive a short title and a two-sentence summary. Then list the questions whose "
                     "answers would change the circuit or the board and that the request leaves open: supply source and "
                     "voltage range, load currents, exact parts, connectors, interfaces, board size, layers, holes. Only real "
                     "gaps, the most important first, at most 7. Give each the default you would choose.", ASK)
        self.j["title"] = r["title"].strip()[:80] or "New board"
        self.j["summary"] = r["summary"].strip()
        self.j["questions"] = [{**q, "answer": ""} for q in r["questions"] if q["question"].strip()]

    # -- 2 plan
    def replan_module(self, name):
        """A change to one module: only that module's plan is written again, the others stay as they are."""
        self.step("Planning the change", name)
        lib, p = blocks(), self.j["plan"]
        k = next(i for i, m in enumerate(p["modules"]) if m["name"] == name)
        one = plan_schema(list(lib))["properties"]["modules"]["items"]
        note = ""
        for _ in range(3):
            m = self.ask(self.request_text() + "\n\nTHE PLAN OF THE BOARD:\n" + json.dumps(p) + f"\n\nThe latest change is for "
                         f"module {name}. Write the plan of this one module again with the change in it. Keep its name, and keep "
                         "every part, value and net name the change does not touch." + note, one, rules=PLAN_RULES)
            new = json.loads(json.dumps(p))
            new["modules"][k] = {**m, "name": name}
            probs = self.clean_plan(new, lib)
            if not probs:
                break
            note = "\n\nYour last answer had these faults, fix them:\n- " + "\n- ".join(probs[:15])
        self.j["remarks"] = [{"module": name, "text": x} for x in probs]
        self.j["plan"] = new

    def plan(self):
        ch = self.j.get("changes") or []
        if self.j.get("plan") and ch and any(m["name"] == ch[-1]["module"] and not m["copy_of"] for m in self.j["plan"]["modules"]):
            return self.replan_module(ch[-1]["module"])
        self.step("Planning the modules")
        lib = blocks()
        cat = "\n".join(f"- {b['id']}: {b['title']}. {b['summary']} Shared nets: {', '.join(b['nets'])}." for b in lib.values())
        text = self.request_text() + "\n\nREADY BLOCKS (already wired and checked):\n" + (cat or "none")
        old = self.j.get("plan")
        if old and self.j.get("changes"):
            slim = {**old, "modules": [{k: v for k, v in m.items() if not k.startswith("_")} for m in old["modules"]]}
            text += "\n\nTHE PLAN SO FAR (keep what the later changes do not touch, word for word):\n" + json.dumps(slim)
        schema, note = plan_schema(list(lib)), ""
        for _ in range(3):
            p = self.ask(text + "\n\nMake the plan for this board." + note, schema, rules=PLAN_RULES, max_tokens=16000)
            probs = self.clean_plan(p, lib)
            if not probs:
                break
            note = "\n\nYour last plan had these faults, fix them:\n- " + "\n- ".join(probs[:15])
        self.j["remarks"] = [{"module": "", "text": x} for x in probs]
        self.j["plan"] = p

    @staticmethod
    def clean_plan(p, lib):
        probs, names = [], []
        p["name"] = re.sub(r"[^a-z0-9]+", "-", p["name"].lower()).strip("-")[:40] or "board"
        keep = []
        for m in p["modules"]:
            m["name"] = NAME.sub("_", m["name"].upper()).strip("_")[:24]
            m["contents"] = re.sub(r"\s*[|\n]\s*", "; ", m["contents"]).strip()
            m["nets"] = [n for n in dict.fromkeys(tidy_net(x) for x in m["nets"]) if n and n != "GND"]
            m["renames"] = [{k: NET.sub("", r[k]) for k in ("old", "new")} for r in m["renames"] if NET.sub("", r["old"])]
            m["copy_of"] = NAME.sub("_", m["copy_of"].upper()).strip("_")
            m["parts"] = [{**q, "qty": max(1, min(16, int(q["qty"])))} for q in m["parts"] if q["name"].strip()]
            for q in m["parts"]:                          # v1.2: "J1" is a place on the board, not a part
                if REF.fullmatch(q["name"].strip()):
                    ref, text = q["name"].strip(), f"{q.get('search') or ''} {q.get('role') or ''}"
                    pn = next((w for w in re.findall(r"[A-Z0-9][A-Za-z0-9\-./]{4,}", text)
                               if re.search(r"[A-Z]", w) and re.search(r"\d", w) and not REF.fullmatch(w)
                               and not re.match(r"(?:\d|SOT|SOIC|QFN|DFN|USB|[TLV]?QFP|[TM]?SSOP|SOD|SM[ABC]$)", w)), "")
                    q["name"] = pn or re.split(r"[,;]", q.get("search") or q.get("role") or "")[0].strip() or ref
                    if not pn:
                        probs.append(f"{m['name']}: a part is called {ref}, which is only its place on the board. Give its exact part "
                                     f"number or KiCad symbol name")
            if not m["name"] or m["name"] in names:
                probs.append(f"two modules are called {m['name']}")
                continue
            if m["copy_of"] and (m["copy_of"] not in names or any(x["name"] == m["copy_of"] and x["copy_of"] for x in keep)):
                probs.append(f"{m['name']} is a copy of {m['copy_of']}, which is not an earlier module of its own")
                m["copy_of"] = ""
            if m["copy_of"]:
                src = next(x for x in keep if x["name"] == m["copy_of"])
                m["block"], m["parts"] = "", src["parts"]
                m["nets"] = [mdgen.rename(n, m["renames"]) for n in src["nets"]]
                if m["nets"] and m["nets"] == src["nets"]:
                    probs.append(f"{m['name']} copies {src['name']} but renames no net, so both would be the same circuit in parallel")
            elif m["block"]:
                b = lib[m["block"]]
                ren = {r["old"]: r["new"] for r in m["renames"]}
                m["nets"] = [ren.get(n, n) for n in b["nets"]]
                m["parts"] = []
            names.append(m["name"])
            keep.append(m)
        p["modules"] = keep
        use = {}
        for m in keep:
            for n in m["nets"]:
                use.setdefault(n, []).append(m["name"])
        for m in keep:                                    # a block's extra outputs may stay unused
            if m["block"]:
                ren = {r["old"]: r["new"] for r in m["renames"]}
                spare = {ren.get(n, n) for n in lib[m["block"]].get("optional") or []}
                for n in [n for n in m["nets"] if n in spare and len(use[n]) == 1]:
                    m["nets"].remove(n)
                    del use[n]
        for n, w in use.items():
            if len(w) == 1:
                probs.append(f"net {n} is listed only by {w[0]}: use the same name in the module at its other end, or leave it "
                             f"out if it stays inside {w[0]}")
        p["rails"] = [{"net": tidy_net(r["net"]), "max_v": r["max_v"]} for r in p["rails"] if tidy_net(r["net"]) not in ("", "GND")]
        for k in ("mechanical", "placement", "assumptions", "confirm"):
            p[k] = [re.sub(r"\s+", " ", x).strip() for x in p[k] if x.strip()]
        if not keep:
            probs.append("the plan has no modules")
        p["width_mm"], p["height_mm"] = min(500, max(10, p["width_mm"])), min(500, max(10, p["height_mm"]))
        return probs

    # -- 3 parts
    def find(self, part):
        """{'symbol', 'footprint'} for a planned part, from the parts server only. Empty symbol: not in the libraries."""
        name, hits, seen = part["name"].strip(), [], set()
        words = [w for w in re.split(r"[,;/]| or ", part.get("search") or "") if w.strip()]
        base = re.sub(r"[^A-Za-z0-9].*$", "", name)
        for q in [name, name.partition(":")[2], name[:-1] + "x" if len(name) > 5 else "", base if len(base) > 4 else ""] + words[:4]:
            q = (q or "").strip()
            if not q or q.lower() in seen:
                continue
            seen.add(q.lower())
            r = checker({"op": "tool", "name": "search_parts", "args": {"query": q, "kind": "symbol", "limit": 12}})
            for h in r.get("parts") or []:
                if h.get("kind", "symbol") == "symbol" and h.get("lib") and h.get("name"):
                    hits.append({"id": f"{h['lib']}:{h['name']}", "desc": str(h.get("description") or "")[:120],
                                 "fp": h.get("footprint") or ""})
            exact = [h for h in hits if h["id"].lower() == name.lower() or h["id"].partition(":")[2].lower() == name.lower()]
            if exact:
                return self.footprint(part, exact[0])
        hits = list({h["id"]: h for h in hits}.values())[:40]
        if not hits:
            return {"symbol": "", "footprint": ""}
        r = self.ask(self.short(part) + "\nLibrary symbols found:\n" + "\n".join(f"{i}: {h['id']} - {h['desc']}" for i, h in enumerate(hits))
                     + "\n\npick: the number of the symbol that is this part (same part number family and pinout, or for a generic "
                     "connector, switch, fuse or crystal the right pin count). -1 when none of them is this part. A different IC "
                     "is never right.", s(pick={"type": "integer", "minimum": -1, "maximum": len(hits) - 1}), max_tokens=200)
        k = r["pick"]
        return self.footprint(part, hits[k]) if 0 <= k < len(hits) else {"symbol": "", "footprint": ""}

    @staticmethod
    def short(part):
        return f"Part wanted: {part['name']}. Job: {part.get('role') or '-'}. Search words: {part.get('search') or '-'}."

    def footprint(self, part, hit):
        fp = hit["fp"]
        if fp and checker({"op": "exists", "items": [["footprint", fp]]}).get(f"footprint {fp}"):
            return {"symbol": hit["id"], "footprint": fp}
        n = len((self.pins([hit["id"]])[hit["id"]] or {"pins": {}})["pins"])
        name = hit["id"].partition(":")[2]
        qs = [re.sub(r"[,;/]", " ", part.get("search") or ""), name]
        m = re.match(r"Conn_(\d\d)x(\d\d)", name)
        if m:
            qs = [f"PinHeader_{int(m[1])}x{m[2]}_P2.54mm_Vertical", f"{int(m[1])}x{m[2]}"] + qs
        qs += {"Fuse": ["Fuse_1206"], "SW_Push": ["SW_SPST"], "Crystal": ["Crystal_SMD_3215"], "Crystal_GND24": ["Crystal_SMD_3225"],
               "Polyfuse": ["Fuse_1206"]}.get(name, [])
        opts = []
        for q in qs + [w for w in re.split(r"[\s,;/]+", part.get("search") or "") if re.search(r"\d", w) and len(w) > 3]:
            if q.strip():
                r = checker({"op": "tool", "name": "search_parts", "args": {"query": q.strip(), "kind": "footprint", "limit": 15}})
                opts += [f"{h['lib']}:{h['name']}" for h in r.get("parts") or [] if h.get("kind", "footprint") == "footprint"]
        opts = list(dict.fromkeys(opts))[:45]
        if not opts:
            return {"symbol": hit["id"], "footprint": ""}
        r = self.ask(self.short(part) + f"\nIts symbol is {hit['id']} with {n} pins. Footprints found:\n"
                     + "\n".join(f"{i}: {o}" for i, o in enumerate(opts)) + "\n\npick: the number of the footprint that fits this exact "
                     "part, or -1 when none fits.", s(pick={"type": "integer", "minimum": -1, "maximum": len(opts) - 1}), max_tokens=200)
        return {"symbol": hit["id"], "footprint": opts[r["pick"]] if 0 <= r["pick"] < len(opts) else ""}

    def parts(self):
        p, got = self.j["plan"], self.j.setdefault("parts", {})
        todo = [q for m in p["modules"] if not m["copy_of"] and not m["block"] for q in m["parts"]]
        for i, q in enumerate(todo):
            if q["name"] in got:
                continue
            self.step("Looking up the parts", f"{q['name']} ({i + 1} of {len(todo)})")
            got[q["name"]] = {**self.find(q), "role": q["role"]}
            store(self.j)
        names = {q["name"] for q in todo}
        for k in [k for k in got if k not in names]:
            del got[k]
        self.pins([v["symbol"] for v in got.values() if v["symbol"]])

    # -- 4 wiring
    def units(self, m):
        """[(ref, planned part, symbol, footprint, {pin: [name, type]})] of a module."""
        base = 100 * (1 + [x["name"] for x in self.j["plan"]["modules"]].index(m["name"]))
        out, count = [], {}
        for q in m["parts"]:
            g = self.j["parts"][q["name"]]
            info = self.pins([g["symbol"]])[g["symbol"]]
            for _ in range(q["qty"]):
                pre = mdgen.ref_prefix(g["symbol"], q)
                count[pre] = count.get(pre, 0) + 1
                out.append((f"{pre}{base + count[pre]}", q, g["symbol"], g["footprint"], info["pins"]))
        return out, base

    @staticmethod
    def pin_key(sym, num, name):
        if UNI_TVS.match(sym.partition(":")[2]) and name.upper() in ("A1", "A2"):
            name = "cathode" if name.upper() == "A1" else "anode"
        return f"{num} {name}".strip()

    def datasheet(self, name):
        """Short datasheet passages for one part, or ''."""
        c = self.j.setdefault("sheets", {})
        if name not in c:
            c[name] = ""
            try:
                r = checker({"op": "tool", "name": "search_parts", "args": {"query": name, "limit": 5}}, 120)
                core = re.sub(r"[^a-z0-9]", "", name.lower())[:8]
                d = next((x for x in r.get("datasheets") or []
                          if core and core in re.sub(r"[^a-z0-9]", "", json.dumps(x).lower())), None)
                if d:
                    ref = d.get("path") or d.get("filename")
                    for q in ("pin functions", "typical application"):
                        t = checker({"op": "tool", "name": "find_in_datasheet", "args": {"datasheet": ref, "query": q}}, 120)
                        if not t.get("error"):
                            c[name] += f"\n[{q}] " + re.sub(r"\s+", " ", json.dumps(t, ensure_ascii=False))[:2500]
            except Exception as e:  # datasheets are a help, never a must
                self.log({"datasheet": name, "error": str(e)[:200]})
        return c[name]

    def module_text(self, m, units):
        others = [f"{x['name']}: {x['contents'][:160]} (shared nets: {', '.join(x['nets'])})"
                  for x in self.j["plan"]["modules"] if x["name"] != m["name"]]
        t = [self.request_text(), "", f"THE MODULE TO WIRE: {m['name']}", m["contents"],
             f"Shared nets of this module (all of them must be used): {', '.join(m['nets']) or 'none'}; and GND.",
             "Highest voltages: " + (", ".join(f"{r['net']} {r['max_v']:g} V" for r in self.j["plan"]["rails"]) or "not given"),
             "", "OTHER MODULES (do not wire their parts):"] + others + ["", "PARTS OF THIS MODULE:"]
        done = set()
        for ref, q, sym, _fp, pins in units:
            t.append(f"{ref}: {q['name']} ({sym}) - {q['role']}. Pins: "
                     + "; ".join(f"{self.pin_key(sym, k, v[0])} [{v[1]}]" for k, v in pins.items()))
            if sym not in done:
                done.add(sym)
                rules = self.sym[sym].get("rules")
                if rules:
                    t.append("  " + rules.strip()[:3000])
                ds = self.datasheet(q["name"]) if len(pins) > 3 else ""
                if ds:
                    t.append(f"  FROM THE DATASHEET of {q['name']}:{ds}")
        for sym in done:
            if "PIN FUNCTIONS" in (self.sym[sym].get("rules") or ""):
                try:
                    mod = {"name": m["name"], "prompt": m["contents"], "parts": [sym], "provides": m["nets"], "uses": []}
                    t.append(checker({"op": "pinplan", "module": mod, "symbol": sym}).get("text", ""))
                except Exception as e:
                    self.log({"pinplan": sym, "error": str(e)[:200]})
        return "\n".join(t)

    def wire_schema(self, units):
        return s(parts=s(**{ref: s(**{self.pin_key(sym, k, v[0]): STR for k, v in pins.items()})
                            for ref, _q, sym, _fp, pins in units}), small_parts=arr(PASSIVE, 90))

    def build_rows(self, units, base, r):
        rows, probs = [], []
        for ref, q, sym, fp, pins in units:
            got = {}
            for k, v in pins.items():
                n = tidy_net((r.get("parts", {}).get(ref) or {}).get(self.pin_key(sym, k, v[0])))
                if n and n.upper() not in ("OPEN", "NC", "NONE", "N/A", "NO_CONNECT", "DNC"):
                    got[k] = n
                elif v[1] in ("input", "power_in", "bidirectional") and not n:
                    probs.append(f"{ref} pin {k} ({v[0]}) has no entry: give its net or OPEN")
            if not got:
                probs.append(f"{ref} ({q['name']}) is not connected to anything")
            rows.append({"ref": ref, "value": mdgen.value(q["name"]), "symbol": sym, "footprint": fp, "pins": got, "why": q["role"],
                         "names": {k: self.pin_key(sym, "", v[0]) for k, v in pins.items()}})
        count = {}
        for u in units:
            pre = re.sub(r"\d", "", u[0])
            count[pre] = count.get(pre, 0) + 1
        small, same, dropped = r.get("small_parts") or [], {}, 0
        on = [n for q in rows for n in q["pins"].values() if n != "GND"]
        for x in small:
            pre, sym = KINDS[x["kind"]]
            a, b = tidy_net(x["a"]), tidy_net(x["b"])
            key = (x["kind"], x["value"].strip().lower(), *sorted((a, b)))
            same[key] = same.get(key, 0) + 1              # v1.2: the model can repeat one capacitor until the list is full
            if same[key] > max(4, 2 + sum(on.count(n) for n in {a, b} - {"GND"})):
                dropped += 1
                continue
            count[pre] = count.get(pre, 0) + 1
            ref, val = f"{pre}{base + count[pre]}", mdgen.value(x["value"]) or ("TP" if pre == "TP" else "")
            if pre == "TP":
                pins, val = {"1": a}, a
            elif x["kind"] == "LED":
                pins = {"1": b, "2": a}                   # KiCad: 1 = K, 2 = A
            else:
                pins = {"1": a, "2": b}
            if not a or (pre != "TP" and not b):
                probs.append(f"{x['kind']} {val} ({x['why']}) needs a net at both ends")
                continue
            if not val:
                probs.append(f"{x['kind']} between {a} and {b} has no value")
            rows.append({"ref": ref, "value": val or "?", "symbol": sym, "why": x["why"], "pins": pins,
                         "footprint": mdgen.footprint(x["kind"], val, a, b, self.rail(a, b), self.j["opts"].get("size", "0603"))})
        if dropped:
            self.log({"copies left out": dropped})
            if len(small) >= 90:
                probs.append(f"small_parts was full of copies of the same part ({dropped} left out), so others may be missing: list "
                             f"every small part this module needs, each only as often as it is really fitted")
        return rows, probs

    def rail(self, *nets):
        r = {x["net"]: x["max_v"] for x in self.j["plan"]["rails"]}
        return max([r.get(n, 0) for n in nets] + [0])

    def lint(self, m, rows):
        """Mistakes that need no library: hanging nets, unused shared nets, parts across one net."""
        probs, nets = [], {}
        for q in rows:
            for k, n in q["pins"].items():
                nets.setdefault(n, []).append(f"{q['ref']}.{k}")
        for n in m["nets"]:
            if n not in nets:
                probs.append(f"the shared net {n} is not used: connect it, with exactly this name")
        shared = {n for x in self.j["plan"]["modules"] for n in x["nets"]} | {"GND"}
        for n, w in nets.items():
            if len(w) == 1 and n not in m["nets"]:
                probs.append(f"net {n} has only one connection ({w[0]}): connect its other end" + (
                    f" (did you mean one of the shared nets {', '.join(m['nets'][:30])}?)" if m["nets"] else ""))
            if n in shared and n != "GND" and n not in m["nets"]:
                probs.append(f"net {n} belongs to other modules and is not planned here: use an internal name")
        for q in rows:
            if len(q["pins"]) == 2 and len(set(q["pins"].values())) == 1:
                probs.append(f"{q['ref']} ({q['value']}) has both ends on {next(iter(q['pins'].values()))}, so it does nothing")
        return probs

    def library_check(self, only=None):
        """The agent's own check on the brief as it stands. Returns {module: [problems]}, '' for the whole board."""
        r = checker({"op": "check", "idea": mdgen.brief(self.j, only)})
        out = {}
        for x in r["problems"]:
            out.setdefault(x["module"], []).append(x["text"])
        return out, r

    def key(self, m):
        parts = {q["name"]: self.j["parts"].get(q["name"]) for q in m["parts"]}
        chg = [c for c in self.j.get("changes") or [] if c["module"] == m["name"]]
        return hashlib.sha1(json.dumps([m["name"], m["contents"], m["nets"], m["block"], m["renames"], m["parts"], parts, chg,
                                        self.j["opts"].get("size")], sort_keys=True).encode()).hexdigest()

    def missing(self, m):
        return [q["name"] for q in m["parts"] if not (self.j["parts"].get(q["name"]) or {}).get("footprint")
                or not self.pins([self.j["parts"][q["name"]]["symbol"]])[self.j["parts"][q["name"]]["symbol"]]]

    def wire(self, m, k, total):
        wired = self.j.setdefault("wired", {})
        key = self.key(m)
        if (wired.get(m["name"]) or {}).get("key") == key:
            return
        head = f"Wiring {m['name']} ({k} of {total})"
        if m["block"]:
            self.step(head, "ready block")
            b = blocks()[m["block"]]
            rows, rails = mdgen.block_rows(b, m, [x["name"] for x in self.j["plan"]["modules"]].index(m["name"]),
                                          self.j["opts"].get("size", "0603"))
            wired[m["name"]] = {"key": key, "rows": rows, "rails": rails, "notes": b.get("notes") or [], "remarks": [],
                                "block": m["block"]}
            store(self.j)
            return
        miss = self.missing(m)
        if miss:
            wired[m["name"]] = {"key": key, "rows": [], "remarks": [f"left to the KiCad agent, because {', '.join(miss)} "
                                                                    f"has no symbol or footprint in the libraries"]}
            store(self.j)
            return
        self.step(head, "reading pins and datasheets")
        units, base = self.units(m)
        text, schema = self.module_text(m, units), self.wire_schema(units)
        old = wired.get(m["name"])
        if old and old["rows"]:
            text += "\n\nTHE WIRING BEFORE THE LATEST CHANGE (keep what still fits):\n" + mdgen.netlist(old["rows"])
        rows, probs = self.wire_loop(m, units, base, text, schema, head, "", WIRE_ROUNDS)
        remarks = []
        for n in range(REVIEW_ROUNDS):
            self.step(head, f"second look {n + 1}")
            r = self.ask(text + "\n\nTHE WIRING TO CHECK:\n" + mdgen.netlist(rows), REVIEW, think=True, rules=REVIEW_RULES,
                         max_tokens=16000)
            remarks = [f"{x['problem'].strip()} Fix: {x['fix'].strip()}" for x in r["problems"] if x["problem"].strip()]
            if not remarks:
                break
            new, bad = self.wire_loop(m, units, base, text, schema, head, "THE WIRING SO FAR:\n" + mdgen.netlist(rows)
                                      + "\n\nA reviewer found these mistakes. Correct each one that is right, keep the rest "
                                        "exactly as it is:\n- " + "\n- ".join(remarks), 2)
            if len(bad) > len(probs):                     # the repair made it worse: keep what we had
                break
            rows, probs = new, bad
        else:
            remarks = [f"found in the last review, corrected but not looked at again: {x}" for x in remarks]
        wired[m["name"]] = {"key": key, "rows": rows, "remarks": probs + remarks}
        store(self.j)

    def wire_loop(self, m, units, base, text, schema, head, extra, rounds):
        best = None
        for n in range(rounds):
            self.step(head, f"connections, try {n + 1}")
            r = self.ask(text + ("\n\n" + extra if extra else ""), schema, rules=WIRE_RULES)
            rows, probs = self.build_rows(units, base, r)
            probs += self.lint(m, rows)
            if not probs:
                self.step(head, "checking pins and values")
                was = self.j.setdefault("wired", {}).get(m["name"])
                self.j["wired"][m["name"]] = {"key": "", "rows": rows, "remarks": []}
                try:
                    found, _ = self.library_check(only=m["name"])
                    probs = found.get(m["name"], []) + found.get("", [])
                finally:
                    if was:
                        self.j["wired"][m["name"]] = was
                    else:
                        del self.j["wired"][m["name"]]
            if best is None or len(probs) < len(best[1]):
                best = (rows, probs)
            if not probs:
                break
            self.log({"module": m["name"], "problems": probs})
            extra = ("THE WIRING SO FAR:\n" + mdgen.netlist(best[0]) + "\n\nThese faults were found in it. Correct them and keep "
                     "the rest exactly as it is:\n- " + "\n- ".join(best[1][:25]))
        return best

    # -- 6 whole board
    def board(self):
        mods = {m["name"]: m for m in self.j["plan"]["modules"]}
        for n in range(CHECK_ROUNDS):
            self.step("Checking the whole board", f"round {n + 1}")
            found, r = self.library_check()
            self.j["problems"] = r["problems"]
            self.j["left"], self.j["count"] = r["left"], r["parts"]
            fix = {k: v for k, v in found.items() if k in mods and not mods[k]["block"] and self.j["wired"].get(k, {}).get("rows")}
            if not fix or n == CHECK_ROUNDS - 1:
                break
            for name, probs in fix.items():
                m = mods[name]
                units, base = self.units(m)
                w = self.j["wired"][name]
                w["rows"], bad = self.wire_loop(
                    m, units, base, self.module_text(m, units), self.wire_schema(units), f"Repairing {name}",
                    "THE WIRING SO FAR:\n" + mdgen.netlist(w["rows"]) + "\n\nThe check of the whole board found these faults. "
                    "Correct them and keep the rest exactly as it is:\n- " + "\n- ".join(probs[:25]), 2)
                w["remarks"] = bad + [x for x in w["remarks"] if x.startswith("found in")]
                store(self.j)

    def check_text(self):
        """Check an .md the user edited or brought along; its table becomes the wiring, so later changes keep the edits."""
        j = self.j
        self.step("Checking the file")
        r = checker({"op": "check", "idea": j["md"]})
        j["problems"], j["left"], j["count"], j["remarks"] = r["problems"], r["left"], r["parts"], []
        rows = mdgen.read_rows(j["md"])
        for name, w in (j.get("wired") or {}).items():
            if rows.get(name):
                old = {q["ref"]: q for q in w["rows"]}
                w["rows"] = [{**({k: v for k, v in old[q["ref"]].items() if k in ("names", "why")
                                  and old[q["ref"]]["symbol"] == q["symbol"]} if q["ref"] in old else {}), **q} for q in rows[name]]
                w["remarks"] = []
        j["open"] = open_points(j)
        j["stage"], j["state"], j["step"], j["detail"] = "done", "done", "Finished", ""
        store(j)

    def all(self):
        j = self.j
        if j["stage"] == "check":
            return self.check_text()
        if j["stage"] == "ask":
            self.questions()
            if j["questions"] and not j["opts"].get("auto"):
                j["stage"], j["state"] = "answers", "waiting"
                store(j)
                return
            j["stage"] = "plan"
        if j["stage"] == "plan":
            self.plan()
            j["stage"] = "parts"
            store(j)
        if j["stage"] == "parts":
            self.parts()
            store(j)
            miss = [k for k, v in j["parts"].items() if not v["symbol"] or not v["footprint"]]
            if miss and not j.get("parts_ok"):
                j["stage"], j["state"], j["missing"] = "parts", "waiting", miss
                store(j)
                return
            j["stage"] = "wire"
        if j["stage"] == "wire":
            mods = [m for m in j["plan"]["modules"] if not m["copy_of"]]
            j["wired"] = {k: v for k, v in (j.get("wired") or {}).items() if k in {m["name"] for m in mods}}
            for k, m in enumerate(mods, 1):
                self.wire(m, k, len(mods))
            self.board()
            j["stage"] = "done"
        j["md"] = mdgen.brief(j)
        j["open"] = open_points(j)
        j["state"], j["step"], j["detail"] = "done", "Finished", ""
        store(j)
