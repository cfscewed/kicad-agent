"""The altium-agent in the 8080 dashboard chat (altium v1).

"Make this an altium project" with the board's .md attached, "convert elrs-tx-900-jr to altium", or "/altium elrs-tx-900-jr":
the KiCad project is taken from Forgejo, converted and saved there again in the folder altium/, and the reply has the download.
The .md may also be in an earlier message of the chat. A board that isn't on Forgejo yet is built by the KiCad agent first, then converted;
"Build this board and make it an altium project" always builds. When the agent asks about a part, the Altium request waits with the
board (waiting/ in the converter's folder) and is done after the answer. The converter doesn't use the language model. Settings (environment of llm-dashboard.service): ALTIUM_CHAT=0 turns this off, ALTIUM_AGENT_HOME.

Try the wording without the dashboard:  python3 altium_chat.py "make this an altium project"
"""
import asyncio
import contextvars
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

ON = os.environ.get("ALTIUM_CHAT", "1") != "0"
HOME = Path(os.environ.get("ALTIUM_AGENT_HOME", Path.home() / "altium-agent"))
FILE_RE = re.compile(r"--- File: ([^\n]*?) ---\n(.*?)\n--- End of [^\n]* ---", re.S)
CMD = re.compile(r"^\s*/altium\b[ \t]*", re.I)
_body = contextvars.ContextVar("altium_body", default=None)
_ask = contextvars.ContextVar("altium_ask", default=None)
_base = contextvars.ContextVar("altium_base", default="")
_cid = contextvars.ContextVar("altium_cid", default="")
_seen = {"base": ""}
ASKED = re.compile(r"needs? an answer before I can design|Reply with the numbers you pick")
NOT_RUN = re.compile(r"^(?:A KiCad design is already running|The description and attachments are too long|The KiCad agent was not found|I didn't start the KiCad agent)")
SAVED = re.compile(r"Saved as ([A-Za-z0-9][\w.-]*\w): |Forgejo:?[*`\s]*\[?https?://[^\s/]+/[\w.-]+/([A-Za-z0-9][\w.-]*\w)")
UNFINISHED = re.compile(r"(?m)^(?:Stopped: module|NOT SAVED)")
KEEP_DAYS = 7

# ------------------------------------------------------------------ wording
LEAD = (r"(?:(?:please|pls|can|could|would|will|you|now|ok|okay|hey|hi|hello|and|then|go|ahead|just|let'?s|i|we|want|need|like|i'd|to|us|also|"
        r"agent|altium-agent|yes|yeah|sure|great|good|perfect|again|next|thanks|kindly|if|possible|when|done|finished|so|have|have it) )*")
THING = r"(?:projects?|packages?|files?|designs?|formats?|versions?|boards?|pcbs?|schematics?|documents?|docs|outputs?|zip|package files?|project files?)"
ALT = rf"(?:altium(?: designer)?|altuim|alitum|altum|atlium)(?P<thing>(?: {THING})*)"
ART = r"(?:an?|the|one|its|my|our)"
KIND = r"(?:(?:complete|full|whole|proper|new|finished|matching|real|native) )*"
TAIL = (r"(?= ?(?:$|(?:please|pls|now|again|too|also|as well|for|out of|of this|of it|of the|of that|from|with|using|instead|package|thanks?|when|once|if|"
        r"and|then|so|in|on|attached|based)\b))")
# "make this an altium project", "turn the jr board into altium", "convert elrs-tx-900-jr to an altium project"
TURN = re.compile(rf"^{LEAD}(?:make|turn|convert|change|port|translate|transform|migrate|export|save|redo|bring|put|regenerate|remake|rebuild|build|do|get|output)\b (?:[\w.'/+-]+ ){{0,12}}?"
                  rf"(?:into|to|as|in|for) (?:an? )?{KIND}{ALT}{TAIL}")
WHAT = (r"(?:me|us|up|out|this|that|it|these|the|a|an|my|our|one|board|boards|project|design|brief|md|file|kicad|attached|from|also|of|for|as|with|include|including|outputs?|too|"
        r"[a-z0-9]+(?:[-_.][a-z0-9]+)+)")
MAKE = re.compile(rf"^{LEAD}(?:make|create|generate|regenerate|produce|build|give|send|export|output|include|add|get|do|turn|need|want|have|start|run|like) (?:{WHAT} ){{0,8}}?{KIND}{ALT}{TAIL}")
NOUN = re.compile(rf"^(?:and |also |now |plus |with |in )?(?:{ART} )?{KIND}{ALT}(?: (?:of|for|from) (?:this|that|it|the|my|[\w.-]+-[\w.-]+)[\w .-]{{0,40}})?(?: please| too| as well| now)?$")
CONVERT = re.compile(rf"^{LEAD}(?:run |start |use )?(?:the )?altium[ -](?:agent|converter|conversion)\b")
NOT = re.compile(r"\b(?:don'?t|do not|without|no need|not (?:yet|now|an?|to|in|into)|never|stop|instead of)\b[^.;\n]{0,40}\baltium|"
                 r"\baltium\b[^.;\n]{0,20}\b(?:to|into) (?:a |an )?kicad\b", re.I)


def clauses(t):
    t = re.sub(r"[*_`#>\"]+(?=\s|$)|(?<=\s)[*_`#>\"]+|^[*_`#>\"]+", " ", t.lower().replace("\u2019", "'"))
    out = []
    for s in re.split(r"[!?;\n]+|\.(?:\s+|$)", t):
        s = re.sub(r"\s+", " ", s).strip(" ,.:-")
        if s:
            out.append(s)
            out += [c.strip() for c in re.split(r", (?:and |then )?| - | and then | then | and ", s)[1:] if c.strip()]
    return out


def asks(words):
    """True when the user's own words ask for an Altium project."""
    if CMD.match(words):
        return True
    low = words.lower().replace("\u2019", "'")
    if not re.search(r"alti?um|altuim|alitum|atlium", low) or len(words) > 1500 or NOT.search(low):
        return False
    for c in clauses(words):
        if TURN.match(c) or NOUN.match(c) or CONVERT.match(c):
            return True
        m = MAKE.match(c)
        if m and (m["thing"] or re.search(r"\b(?:this|it|that|board|project|design) (?:an? )?(?:altium|altuim|alitum|altum|atlium)", c)):
            return True
    return False


def without(words):
    """The request without its Altium part: "build this board and make it an altium project" -> "build this board".
    Empty when nothing is left that asks to build: "make this board into an altium project" is one request."""
    parts = re.split(r"(?i)((?:[.!?;\n,]+|\s-)\s*|\s+(?:and then|then|and|plus|with)\s+|\s+(?=(?:in|into|as|to|for) (?:an? )?(?:[a-z]+ )?altium))", words)
    keep = [parts[0]]
    for sep, p in zip(parts[1::2], parts[2::2]):
        if not re.search(r"(?i)altium|altuim|alitum|atlium", p):
            keep += [sep, p]
    rest = "".join(keep).strip()
    if re.search(r"(?i)altium|altuim|alitum|atlium", keep[0]):
        return ""
    one = re.fullmatch(r"\s+", parts[1]) if len(parts) > 1 else None             # "... in altium", not "... and ..."
    return rest if re.search(r"(?i)\b(?:build|design|route|lay ?out)\b", rest) or (not one and re.search(r"(?i)\b(?:make|create|generate)\b", rest)) else ""


# ------------------------------------------------------------------ what to convert
def _text(m):
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
    return c or ""


def attached(t):
    return [{"name": re.sub(r" \(trimmed to fit\)$", "", n), "text": x[:20000]} for n, x in FILE_RE.findall(t) if re.search(r"\.(?:md|markdown|txt)(?: \(trimmed to fit\))?$", n, re.I)]


def request(body):
    """What the converter needs: the words, the files of this message, and the boards named earlier in the chat, newest first."""
    mine = [_text(m) for m in (body or {}).get("messages") or [] if m.get("role") == "user"]
    if not mine:
        return None
    words = CMD.sub("", FILE_RE.sub("\n", mine[-1]).strip())
    ask = {"words": words[:1500], "files": attached(mine[-1]), "earlier": [], "named": []}
    try:
        sys.path.insert(0, str(HOME))
        from altium_agent import find
        for t in reversed(mine[:-1]):
            for f in attached(t):
                ask["earlier"].append(find.from_md(f["name"], f["text"]))
                ask["named"] += find.NAMED.findall(f["text"])[:1]
            named = [m[1] for m in find.NAMED.finditer(FILE_RE.sub("\n", t)[:20000])]
            if named:
                ask["earlier"].append([find.slug(n) for n in named])
                ask["named"] += named[:1]
        if not ask["files"] and find.NAMED.search(words):                      # the .md pasted into the message
            ask["files"] = [{"name": "", "text": words}]
    except ImportError as e:
        print(f"altium_chat: {e}", flush=True)
    return ask


def waiting():
    """The file that keeps this chat's Altium request while its board isn't finished."""
    return HOME / "waiting" / (re.sub(r"[^\w-]", "_", str(_cid.get() or "none")) + ".json")


def kept():
    try:
        f = waiting()
        return json.loads(f.read_text(encoding="utf-8")) if time.time() - f.stat().st_mtime < KEEP_DAYS * 86400 else None
    except (OSError, ValueError):
        return None


def keep(ask):
    try:
        waiting().parent.mkdir(parents=True, exist_ok=True)
        waiting().write_text(json.dumps(ask), encoding="utf-8")
    except OSError as e:
        print(f"altium_chat: request not kept ({e})", flush=True)


def to_build(body):
    """The newest message with a board's .md in it, as a request to build that board, or None."""
    dc = sys.modules.get("design_context")
    for m in reversed((body or {}).get("messages") or []):
        t = _text(m)
        if m.get("role") != "user" or not (attached(t) or re.search(r"(?i)design name:", t)):
            continue
        md = "\n\n".join(x[0] for x in re.finditer(FILE_RE, t)) or "\n".join(s for s in t.split("\n") if not asks(s))
        idea = md + "\n\nBuild this board."
        if not dc:
            return idea
        return dc.add_command(idea) if dc.looks_like_board(md) else None
    return None


def base():
    b = _base.get() or _seen["base"]
    if not b:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))                                     # sends nothing, only picks the network card
                b = f"http://{s.getsockname()[0]}:8080"
        except OSError:
            b = "http://127.0.0.1:8080"
    return b


async def convert(ask):
    """Runs the converter and yields its steps, then the reply, as chat events."""
    py = HOME / ".venv" / "bin" / "python"
    if not py.exists():
        yield {"type": "content", "text": f"The Altium converter was not found at {HOME}."}
        return
    yield {"type": "step", "text": "Altium converter started"}
    proc = await asyncio.create_subprocess_exec(str(py), "-u", "run_altium.py", "--stdin", cwd=str(HOME), stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=2 ** 22, start_new_session=True)
    out, other = asyncio.create_task(proc.stdout.read()), []
    try:
        proc.stdin.write(json.dumps(ask).encode())
        await proc.stdin.drain()
        proc.stdin.close()
        while raw := await proc.stderr.readline():
            line = raw.decode("utf-8", "replace").rstrip()
            m = re.match(r"\[altium\] (.+)", line)
            if m:
                yield {"type": "step", "text": m[1][:220]}
            elif line:
                other.append(line)
        await proc.wait()
        try:
            r = json.loads((await out).decode("utf-8", "replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            tail = "\n".join(other[-12:])
            yield {"type": "content", "text": f"The Altium converter stopped with an error (exit {proc.returncode}):\n```\n{tail}\n```"}
            return
        if r.get("error"):
            print("altium_chat: " + " | ".join(other[-12:]), flush=True)
        text = r["answer"]
        if r.get("ok"):
            z = Path(r["zip"])
            first, _, rest = text.partition("\n")
            text = f"{first}\n\n[Download {z.name}]({base()}/api/altium/file/{z.parent.name}/{z.name}) ({z.stat().st_size / 1e6:.1f} MB)\n{rest}"
        yield {"type": "content", "text": text, "ok": bool(r.get("ok")), "missing": r.get("missing") or ""}
    finally:
        if proc.returncode is None:                                             # Stop pressed
            try:
                os.killpg(proc.pid, 15)
            except ProcessLookupError:
                pass
            await proc.wait()
        out.cancel()


class Remember:
    """Keeps the address that the browser used, for the download link."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers") or []}
            b = h.get("origin") or (f"{h.get('x-forwarded-proto') or scope.get('scheme', 'http')}://{h['host']}" if h.get("host") else "")
            if re.fullmatch(r"https?://[\w.\[\]:-]+", b):
                _base.set(b)
                if scope.get("method") == "POST":
                    _seen["base"] = b
        await self.app(scope, receive, send)


def setup(g):
    if not ON:
        return
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    app = g["app"]

    def file(run: str, name: str):
        f = HOME / "out" / run / name
        if not re.fullmatch(r"run-[\w-]+", run) or not re.fullmatch(r"[\w.-]+-Altium\.zip", name) or not f.is_file():
            raise HTTPException(status_code=404, detail="This file isn't here any more. Ask for the Altium project again, or take it from Forgejo.")
        return FileResponse(f, media_type="application/zip", filename=name)

    app.add_api_route("/api/altium/file/{run}/{name}", file, methods=["GET"])
    app.add_middleware(Remember)
    run0, route0, design0, stream0 = g["run_job"], g["pick_route"], g["design_events"], g["stream_llama"]

    async def run_job(job, body, question):
        ask = None
        try:
            ask = request(body)
            raw = next((_text(m) for m in reversed(body.get("messages") or []) if m.get("role") == "user"), "")
            words = FILE_RE.sub("\n", raw).strip()
            if ask and asks(words):
                rest, dc = without(words), sys.modules.get("design_context")
                board = bool(dc and rest and not CMD.match(words) and dc.asks_to_build(rest, any(dc.looks_like_board(_text(m)) for m in body.get("messages") or [])))
                ask["after"] = board
                if board:                                                       # the KiCad agent gets the message without the Altium part
                    new = raw.replace(words, rest) if words in raw else raw
                    msgs = body["messages"]
                    i = max(k for k, m in enumerate(msgs) if m.get("role") == "user")
                    if isinstance(msgs[i].get("content"), str):
                        body["messages"] = msgs[:i] + [{**msgs[i], "content": new}] + msgs[i + 1:]
                        question = new
            else:
                ask = None
        except Exception as e:                                                  # never block a reply because of this
            print(f"altium_chat: check failed ({type(e).__name__}: {str(e)[:160]})", flush=True)
            ask = None
        tok, tok2 = _ask.set(ask), _cid.set(getattr(job, "cid", ""))
        try:
            await run0(job, body, question)
        finally:
            _ask.reset(tok)
            _cid.reset(tok2)

    async def pick_route(question):
        ask = _ask.get()
        if ask and not ask["after"]:
            return "altium"
        return await route0(question)

    async def stream_llama(job, body, *a, **kw):
        ask = _ask.get()
        if not ask or ask["after"]:
            return await stream0(job, body, *a, **kw)
        idea = None
        async for ev in convert(ask):
            missing, _ = ev.pop("missing", ""), ev.pop("ok", None)
            if missing and not rendering():
                idea = to_build(body)
                if idea:
                    ev = {"type": "step", "text": f"{missing} isn't on Forgejo yet: the KiCad agent builds it first. That takes much longer than converting."}
            job.push(ev)
            await job.save()
        if idea:
            ask["after"] = True
            async for ev in g["design_events"](idea):
                job.push(ev)
                await job.save()

    def rendering():
        """A video render has the graphics cards, so the KiCad agent can't run."""
        v = sys.modules.get("video")
        try:
            return bool(v and v.rendering())
        except Exception:
            return False

    async def design_events(idea):
        ask, t0, said = _ask.get(), time.time(), ""
        ask = ask if ask and ask["after"] else None
        old = None if ask else kept()                                           # asked for before a part question
        async for ev in design0(idea):
            if ev.get("type") == "content":
                said += ev.get("text") or ""
            yield ev
        if not (ask or old) or NOT_RUN.match(said):
            return
        if ASKED.search(said):
            if ask:
                keep(ask)
            yield {"type": "content", "text": "\n\nWhen the board is built, I make the Altium project from it too."}
            return
        why = ""
        if UNFINISHED.search(said):
            why = "There is no Altium project yet, because the board isn't finished. The reason is above. When you send the brief again in this chat, I convert the board as soon as it is finished."
        elif "Forgejo: NOT pushed" in said:
            why = "There is no Altium project yet, because the finished board could not be copied to Forgejo. Save it again with the command above, then write *make this an altium project* here."
        if why:
            if ask:
                keep(ask)
                yield {"type": "content", "text": "\n\n---\n\n" + why}
            return
        m = SAVED.search(said)
        name = (m[1] or m[2]) if m else ""
        if old and name:                                                        # asked for earlier: only when this is the same board
            try:
                from altium_agent import find
                wanted = [n for f in old.get("files") or [] for n in find.from_md(f.get("name", ""), f.get("text", ""))] + [n for c in old.get("earlier") or [] for n in c]
                if not any(find.family(n, [name]) for n in wanted):
                    return
            except ImportError:
                name = ""
        last = {}
        async for ev in convert({**(ask or old), "words": "", "since": t0, "saved": name}):
            if ev["type"] == "content":
                last = ev
            elif ask or not ev["text"].startswith("Altium converter started"):
                yield ev
        if last.get("ok"):
            waiting().unlink(missing_ok=True)
        elif ask:
            keep(ask)                                                           # the board may be finished later in this chat
        else:
            return                                                              # another board, or still not finished: the agent said so
        yield {"type": "content", "text": "\n\n---\n\n" + last.get("text", "")}

    g.update(run_job=run_job, pick_route=pick_route, design_events=design_events, stream_llama=stream_llama)


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(("converts " if asks(p) else "   -     ") + "| " + p + (f"   [first: {without(p)}]" if asks(p) and without(p) else ""))
