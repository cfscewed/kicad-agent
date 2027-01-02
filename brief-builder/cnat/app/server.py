"""Board brief builder: the web page and its small JSON interface. One job runs at a time, as the model takes one request
at a time. Settings come from the environment (see brief-builder.service)."""
import json
import os
import queue
import re
import secrets
import shutil
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import engine as E
import llm
import mdgen

PORT = int(os.environ.get("BB_PORT", "8790"))
STATIC = os.path.join(E.HERE, "static")
VERSION = "1.3"
WORK, STOPPED = queue.Queue(), set()
HIDE = ("sheets",)


def worker():
    while True:
        jid = WORK.get()
        try:
            j = E.load(jid)
        except (OSError, KeyError, ValueError):
            continue
        if j["state"] not in ("queued", "running"):
            continue
        STOPPED.discard(jid)
        run = None
        try:
            j["state"], j["error"] = "running", ""
            E.store(j)
            run = E.Run(jid, lambda: jid in STOPPED)
            run.all()
        except E.Stop:
            finish(run, jid, "stopped", "")
        except llm.LlmError as e:
            finish(run, jid, "error", str(e))
        except Exception as e:
            traceback.print_exc()
            finish(run, jid, "error", f"{type(e).__name__}: {e}"[:400])


def finish(run, jid, state, error):
    try:
        j = run.j if run else E.load(jid)
        j["state"], j["error"] = state, error
        E.store(j)
    except (OSError, KeyError, ValueError):
        pass                                             # deleted while it ran


def start(j, stage=None):
    if stage:
        j["stage"] = stage
    j["state"], j["error"], j["step"], j["detail"], j["steps"] = "queued", "", "Waiting for its turn", "", []
    E.store(j)
    WORK.put(j["id"])


def idle(jid):
    j = E.load(jid)
    if j["state"] in ("queued", "running"):
        raise ValueError("this board is being worked on; stop it first")
    return j


def jobs():
    out = []
    for d in os.listdir(E.JOBS) if os.path.isdir(E.JOBS) else []:
        try:
            j = E.load(d)
        except (OSError, KeyError, ValueError):
            continue
        out.append({k: j.get(k) for k in ("id", "title", "state", "step", "detail", "changed")}
                   | {"open": len(j.get("open") or []), "md": bool(j.get("md"))})
    return sorted(out, key=lambda x: -x["changed"])


def new_job(**k):
    j = {"id": secrets.token_hex(5), "title": "", "prompt": "", "files": [], "questions": [], "changes": [], "opts": {},
         "stage": "ask", "state": "queued", "step": "", "detail": "", "steps": [], "made": time.time(), **k}
    return j


def options(o):
    size = str(o.get("size") or "0603")
    holes = re.fullmatch(r"\s*(\d)\s*x\s*(M[\d.]{1,3})\s*", str(o.get("holes") or ""))
    return {"size": size if size in ("0402", "0603", "0805") else "0603", "auto": bool(o.get("auto")),
            "holes": f"{holes[1]} x {holes[2]}" if holes else ""}


def status():
    def reach(url, key="", body=None):
        try:
            req = urllib.request.Request(url, body, {"Content-Type": "application/json",
                                                     **({"Authorization": f"Bearer {key}"} if key else {})})
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status == 200
        except urllib.error.HTTPError as e:
            return None if e.code in (401, 403) else True
        except OSError:
            return False
    try:
        with open(os.path.join(E.HERE, "agent", "COPIED"), encoding="utf-8") as f:
            agent = f.read().strip()
    except OSError:
        agent = ""
    model = reach(f"{llm.URL}/tokenize", llm.KEY, b'{"content": "hi"}')        # needs the key, but no free slot
    return {"model": {True: "ok", None: "key refused", False: "no answer"}[model], "agent": agent, "version": VERSION,
            "parts": "no answer" if reach(os.environ.get("BB_PARTS_URL", "http://127.0.0.1:8765/")) is False else "ok"}


# ---------------------------------------------------------------- actions of the page (all POST)

def a_new(b):
    prompt = str(b.get("prompt") or "").strip()
    files = [{"name": str(f["name"])[:120], "text": str(f["text"])[:60000]} for f in (b.get("files") or [])[:6]]
    if len(prompt) < 10 and not files:
        raise ValueError("describe the board first")
    j = new_job(prompt=prompt[:60000], files=files, opts=options(b.get("opts") or {}), title=(prompt or files[0]["name"])[:60])
    start(j)
    return {"id": j["id"]}


def a_check(b):
    md = str(b.get("md") or "")
    if len(md) < 40:
        raise ValueError("the file is empty")
    m = re.search(r"(?m)^#\s+(.+)$", md)
    j = new_job(prompt="", md=md[:400000], title=(m[1] if m else str(b.get("name") or "Imported file"))[:80], imported=True)
    start(j, "check")
    return {"id": j["id"]}


def a_answers(b, jid):
    j = idle(jid)
    for q, a in zip(j["questions"], b.get("answers") or []):
        q["answer"] = str(a).strip()[:2000]
    start(j, "plan")


def a_parts(b, jid):
    j, todo = idle(jid), b.get("set") or {}
    for name, v in todo.items():
        if name in j.get("parts", {}):
            pn = E.check_mpn(v["mpn"]) if str(v.get("mpn") or "").strip() else ""
            url = sheet_url(v.get("datasheet"))
            if pn and pn != name and pn in todo and pn in j["parts"]:
                raise ValueError(f"{pn} is also the name of another part you are changing here; change one of them first")
            j["parts"][name].update({k: str(v.get(k) or "").strip() for k in ("symbol", "footprint")})
            for k in ("symbol", "footprint"):
                x = j["parts"][name][k]
                if x and not E.checker({"op": "exists", "items": [[k, x]]}).get(f"{k} {x}"):
                    raise ValueError(f"{x} is not in the libraries")
            if pn:
                if not j["parts"][name]["symbol"]:                       # typed in, but "Find" was not pressed
                    j["parts"][name].update(look_up(pn))
                E.use_mpn(j, name, pn, str(v.get("maker") or ""), url)
    j["parts_ok"] = True
    start(j, "wire")


def sheet_url(u):
    u = str(u or "").strip()
    if u and not re.fullmatch(r"https?://[^\s|<>\"]{4,500}", u):
        raise ValueError("the datasheet must be a link that starts with https://")
    return u


def look_up(pn):
    r = E.checker({"op": "find_part", "mpn": pn}, 180)
    if r.get("error"):
        raise ValueError(r["error"])
    return {"symbol": r["symbol"], "footprint": r["footprint"]}


def a_find(b):
    """v1.3: is this part number in the libraries?"""
    return look_up(E.check_mpn(b.get("mpn")))


def a_make(b):
    """v1.3: let the parts server make the symbol and footprint from the datasheet. The page asks for the result."""
    pn, url = E.check_mpn(b.get("mpn")), sheet_url(b.get("datasheet"))
    args = {"mpn": pn, "save": True}
    if url:
        r = E.checker({"op": "tool", "name": "fetch_datasheet", "args": {"url": url}}, 180)
        if r.get("error") or not (r.get("saved") or r.get("file")):
            raise ValueError(f"the datasheet could not be fetched: {r.get('error') or r.get('text') or 'no file came back'}"[:300])
        args["datasheet"] = r.get("saved") or r["file"]
    r = E.checker({"op": "tool", "name": "make_part", "args": args}, 180)
    if not r.get("job"):
        raise ValueError(f"the parts server did not start: {r.get('error') or r.get('text') or 'no answer'}"[:300])
    return {"job": r["job"]}


def a_made(b):
    st = E.checker({"op": "tool", "name": "make_part_status", "args": {"job": str(b.get("job") or "")[:40]}}, 60)
    if st.get("error"):
        raise ValueError(str(st["error"])[:300])
    if st.get("status") != "done":
        return {"state": "working"}
    r = st.get("result") or {}
    s = r.get("summary") or {}
    if r.get("status") == "saved":
        return {"state": "saved", "symbol": r.get("symbol") or "", "footprint": r.get("footprint") or ""}
    why = (s.get("errors") or []) + (r.get("errors") or []) + ([r["footprint_reason"]] if r.get("footprint_reason") else []) + \
        (s.get("warnings") or [])
    text = "; ".join(dict.fromkeys(str(x) for x in why)) or "no reason given"
    text = text.replace("pins_present: no pins extracted", "its pins could not be read from the datasheet")
    return {"state": "review" if r.get("status") == "review" else "failed", "why": text[:400], "url": r.get("review_url") or ""}


def a_change(b, jid):
    j, text = idle(jid), str(b.get("text") or "").strip()
    if not text:
        raise ValueError("write what should change")
    if not j.get("plan"):
        raise ValueError("this file was not made here, so edit its text instead")
    mod = str(b.get("module") or "")
    m = next((x for x in j["plan"]["modules"] if x["name"] == mod), None)
    if m and m["copy_of"]:
        mod = m["copy_of"]
    j["changes"].append({"module": mod if m else "", "text": text[:4000]})
    j["parts_ok"] = False
    start(j, "plan")


def a_edit(b, jid):
    j = idle(jid)
    j["md"] = mdgen.recount(str(b.get("md") or "")[:400000])
    start(j, "check")


def a_stop(_b, jid):
    j = E.load(jid)
    STOPPED.add(jid)
    if j["state"] == "queued":
        j["state"] = "stopped"
        E.store(j)


def a_resume(_b, jid):
    start(idle(jid))


def a_delete(_b, jid):
    idle(jid)
    shutil.rmtree(E.job_dir(jid))


def a_block(b, jid):
    """Save one wired module as a block for later boards."""
    j, mod = idle(jid), str(b.get("module") or "")
    title = mdgen.clean(b.get("title"))[:80]
    w = (j.get("wired") or {}).get(mod) or {}
    m = next((x for x in (j.get("plan") or {}).get("modules", []) if x["name"] == mod), None)
    if not (w.get("rows") and m and title):
        raise ValueError("give the block a title")
    if w["remarks"] or any(x["module"] == mod for x in j.get("open") or []):
        raise ValueError("this module still has open points")
    bid = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:40]
    if not bid or bid in E.blocks():
        raise ValueError("there is a block with this title already")
    rails = {r["net"]: r["max_v"] for r in j["plan"]["rails"]} | (w.get("rails") or {})
    have = {n for q in w["rows"] for n in q["pins"].values()}
    os.makedirs(E.BLOCKS[1], exist_ok=True)
    with open(os.path.join(E.BLOCKS[1], bid + ".json"), "w", encoding="utf-8") as f:
        json.dump({"title": title, "summary": mdgen.clean(b.get("summary") or m["contents"]), "nets": m["nets"], "optional": [],
                   "rails": {n: v for n, v in rails.items() if n in have}, "exact_sizes": True,
                   "notes": [f'your own block "{title}", saved from {j["title"]}.'], "rows": w["rows"]}, f, indent=1)
    return {"id": bid}


def a_block_delete(b):
    x = E.blocks().get(str(b.get("id")))
    if not x or not x["own"]:
        raise ValueError("only your own blocks can be deleted")
    os.remove(os.path.join(E.BLOCKS[1], x["id"] + ".json"))


def a_search(b):
    kind = "footprint" if b.get("kind") == "footprint" else "symbol"
    r = E.checker({"op": "tool", "name": "search_parts",
                   "args": {"query": str(b.get("query") or "")[:80], "kind": kind, "limit": 25}}, 60)
    return {"parts": [{"id": f"{h['lib']}:{h['name']}", "desc": str(h.get("description") or "")[:140],
                       "footprint": h.get("footprint") or ""} for h in r.get("parts") or [] if h.get("kind", kind) == kind]}


TOP = {"new": a_new, "check": a_check, "search": a_search, "part-find": a_find, "part-make": a_make, "part-made": a_made, "block-delete": a_block_delete}
ONE = {"answers": a_answers, "parts": a_parts, "change": a_change, "edit": a_edit, "stop": a_stop, "resume": a_resume,
       "delete": a_delete, "block": a_block}


class Web(BaseHTTPRequestHandler):
    server_version = "brief-builder"

    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json", name=None):
        data = body if isinstance(body, bytes) else (body if kind != "application/json" else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind != "application/json" else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = [urllib.parse.unquote(x) for x in urllib.parse.urlparse(self.path).path.strip("/").split("/")]
        try:
            if p == [""]:
                with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
                    return self.send(200, f.read(), "text/html")
            if p == ["api", "jobs"]:
                return self.send(200, jobs())
            if p == ["api", "status"]:
                return self.send(200, status())
            if p == ["api", "blocks"]:
                return self.send(200, [{k: b.get(k) for k in ("id", "title", "summary", "nets", "own")}
                                       | {"parts": len(b["rows"])} for b in E.blocks().values()])
            if p[:2] == ["api", "job"] and len(p) == 3:
                return self.send(200, {k: v for k, v in E.load(p[2]).items() if k not in HIDE})
            if p[:2] == ["api", "job"] and len(p) == 4 and p[3] == "md":
                j = E.load(p[2])
                name = (j.get("plan") or {}).get("name") or re.sub(r"[^a-z0-9]+", "-", j["title"].lower()).strip("-")[:50] or "board"
                return self.send(200, j["md"], "text/markdown", f"{name}-pcb-spec.md")
            if p[:2] == ["api", "job"] and len(p) == 4 and p[3] == "log":
                with open(os.path.join(E.job_dir(p[2]), "log.jsonl"), encoding="utf-8") as f:
                    return self.send(200, f.read(), "text/plain", f"log-{p[2]}.txt")
        except (OSError, KeyError, ValueError):
            pass
        self.send(404, {"error": "not found"})

    def do_POST(self):
        try:
            origin = self.headers.get("Origin")
            if self.headers.get_content_type() != "application/json" or \
                    (origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host")):
                return self.send(403, {"error": "refused"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self.send(413, {"error": "too large"})
            b = json.loads(self.rfile.read(n) or b"{}")
            p = self.path.strip("/").split("/")
            if p[0] == "api" and len(p) == 2 and p[1] in TOP:
                return self.send(200, TOP[p[1]](b) or {"ok": True})
            if p[:2] == ["api", "job"] and len(p) == 4 and p[3] in ONE:
                return self.send(200, ONE[p[3]](b, p[2]) or {"ok": True})
            self.send(404, {"error": "not found"})
        except (KeyError, FileNotFoundError):
            self.send(404, {"error": "this board is gone"})
        except ValueError as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            traceback.print_exc()
            self.send(500, {"error": f"{type(e).__name__}: {e}"[:300]})


def main():
    os.makedirs(E.JOBS, exist_ok=True)
    for x in jobs():                                    # work that a restart cut off goes on where it was
        if x["state"] in ("queued", "running"):
            WORK.put(x["id"])
    threading.Thread(target=worker, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Web).serve_forever()


if __name__ == "__main__":
    main()
