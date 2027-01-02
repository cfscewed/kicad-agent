"""altium-agent: "make this an altium project".

  altium-agent board.md                 the project that this .md describes
  altium-agent elrs-tx-900-jr           a project by its name on Forgejo
  altium-agent --folder ~/some/project  a KiCad project on this computer, nothing is uploaded
  altium-agent --list                   the projects on Forgejo

Options: --out DIR (where the zip goes), --no-save (not to Forgejo or the NAS)."""
import argparse
import datetime
import fcntl
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import traceback
import urllib.error
from pathlib import Path

from . import find, forge, models, package

HOME = Path(os.environ.get("ALTIUM_AGENT_HOME", Path.home() / "altium-agent"))
KEEP = 30


def say(text):
    print(f"[altium] {text}", file=sys.stderr, flush=True)


WAIT = 60                                       # seconds
NOT_YET = ("I found no board on Forgejo that was saved just now, so there is no Altium project yet. If the KiCad agent's answer above says that the board was saved, "
           "write *make this an altium project* here. If it says that the board isn't finished, send the brief again: I convert it then.")


def fresh(fj, name, since):
    at = fj.built(name)
    return bool(at) and datetime.datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() >= since - 2


class Stop(Exception):
    """Ends the run with a message for the user. missing: the board of the .md is not on Forgejo yet, so it can be built first."""

    def __init__(self, text, missing=""):
        super().__init__(text)
        self.missing = missing


def outdir():
    """A new folder for this run. Older runs of this program beyond the last 30 are removed."""
    base = HOME / "out"
    base.mkdir(parents=True, exist_ok=True)
    runs = sorted(d for d in base.iterdir() if d.is_dir() and d.name.startswith("run-"))
    for d in runs[:-KEEP]:
        shutil.rmtree(d, ignore_errors=True)
    return Path(tempfile.mkdtemp(prefix=time.strftime("run-%Y%m%d-%H%M%S-"), dir=base))


def local_projects():
    try:
        return sorted(d.name for d in forge.LOCAL.iterdir() if any(d.glob("*.kicad_sch")))
    except OSError:
        return []


def run(ask, out=None, save=True, log=say):
    """ask: {"words", "files": [{"name", "text"}], "earlier": [[names]], "folder"}. Returns the result of package.build and where it was saved."""
    if ask.get("folder"):
        folder = Path(ask["folder"]).expanduser()
        r = package.build(folder, out or outdir(), source=folder.name, log=log)
        return {**r, "warnings": []}
    warn, fj = [], None
    try:
        fj = forge.Forgejo()
        names = fj.repos()
    except (OSError, ValueError, RuntimeError) as e:
        why = str(e) if isinstance(e, RuntimeError) else f"{getattr(e, 'reason', None) or e}"
        if isinstance(e, urllib.error.HTTPError):
            why = f"it answered {e.code}" + (" (the token isn't accepted)" if e.code in (401, 403) else "")
        fj, names = None, local_projects()
        if not names:
            raise Stop(f"I can't reach Forgejo: {why}.") from None
        warn.append(f"Forgejo can't be reached ({why}), so I used the copy on this computer and saved nothing there.")
    look = lambda: find.choose(ask.get("words", ""), ask.get("files") or [], ask.get("earlier") or [], names, fj.built if fj else lambda n: "")
    saved = ask.get("saved") or ""                                  # the name under which the KiCad agent saved the board a moment ago
    if saved:
        name, others, where = saved, [], "the KiCad agent's answer"
    else:
        name, others, where = look()
        if ask.get("since") and fj:                                 # asked together with "build this board": only a board that was built just now
            end = time.time() + WAIT
            while not (name and fresh(fj, name, ask["since"])):     # Forgejo lists a new project some seconds after the push
                if time.time() > end:
                    raise Stop(NOT_YET)
                time.sleep(3)
                try:
                    names = fj.repos()
                except (OSError, ValueError):
                    pass
                name, others, where = look()
        elif ask.get("since") and not name:
            raise Stop(NOT_YET)
    if not name:
        looked = f"There is no project called **{where}** on Forgejo." if where else "I don't know which project you mean."
        raise Stop(looked + (" The closest: " + ", ".join(f"`{n}`" for n in others) + "." if others else " The newest: " + ", ".join(f"`{n}`" for n in names[:6]) + "." if names else "")
                   + "\n\nAttach the board's .md, or name the project, for example *convert " + (others or names or ["my-board"])[0] + " to altium*."
                   + (" If the board isn't built yet, start with *Build this board*." if where else ""),
                   missing=where if fj and where and where in {find.slug(n) for n in [*(ask.get("named") or []), *(n for f in ask.get("files") or [] for n in find.NAMED.findall(f.get("text", "")[:20000]))]} else "")
    log(f"project {name}, named in {where}")
    if others:
        warn.append(f"There are other versions of this board: {', '.join(f'`{n}`' for n in others[:6])}. I took the one built last, `{name}`. To get another one, name it.")
    with tempfile.TemporaryDirectory(prefix="altium-") as tmp:
        if fj:
            log("getting the KiCad files from Forgejo")
            clone = Path(tmp) / name
            try:
                rev = fj.clone(name, clone)
            except RuntimeError as e:
                raise Stop(f"I couldn't get `{name}` from Forgejo: {e}\n\nWrite *make this an altium project* in this chat to try again. The board itself is not built again.") from None
            source = f"{fj.url(name)} ({rev})"
        else:
            clone, source = forge.LOCAL / name, f"{name} on {os.uname().nodename}"
        try:
            r = package.build(clone, out or outdir(), name=name, source=source, log=log)
        except FileNotFoundError as e:
            raise Stop(f"I can't convert `{name}`: {e}.") from None
        r.update(project=name, warnings=warn)
        if fj and save:
            log("saving it to Forgejo")
            try:
                r["forgejo"] = fj.save(name, clone, r["folder"])
            except (RuntimeError, OSError, shutil.Error) as e:
                warn.append(f"It could not be saved to Forgejo: {e}")
        if save:
            try:
                r["nas"] = forge.to_nas(name, r["zip"])
            except (RuntimeError, OSError) as e:
                warn.append(f"It could not be copied to the NAS: {e}")
    return r


def answer(r):
    """The reply for the chat, in Markdown, without the download link."""
    c = r["count"]
    t = [f"**{r['name']} is an Altium project now.** All {r['nets']} nets and {r['pins']} pins match the KiCad project.", "",
         f"- Schematic: {r['pages']} {'page' if r['pages'] == 1 else 'pages'}, {r['parts']} parts, with their part numbers"]
    if c:
        t += [f"- Board: {c.get('tracks', 0)} tracks, {c.get('vias', 0)} vias, {c.get('poured areas', 0)} copper areas, {c.get('3D models', 0)} 3D models, and your design rules",
              f"- Libraries: every symbol and footprint ({c.get('footprints', 0)} footprints)"]
    if r.get("forgejo"):
        t.append(f"- Saved in the folder [altium on Forgejo]({r['forgejo']})" + (" and as a zip on the NAS" if r.get("nas") else ""))
    elif r.get("nas"):
        t.append("- Saved as a zip on the NAS")
    t += ["", f"Unzip it and open `{r['name']}.PrjPcb`. Run Tools > Design Rule Check once before you order from it."]
    for w in r.get("warnings") or []:
        t += ["", w]
    if r.get("notes"):
        t += ["", "Good to know:"] + [f"- {n}" for n in r["notes"][:8]] + ([f"- and {len(r['notes']) - 8} more in README.txt"] if len(r["notes"]) > 8 else [])
    return "\n".join(t)


def main(argv=None):
    p = argparse.ArgumentParser(prog="altium-agent", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", nargs="*")
    for a in ("--folder", "--out"):
        p.add_argument(a)
    for a in ("--list", "--no-save", "--stdin"):
        p.add_argument(a, action="store_true")
    a = p.parse_args(argv)
    if a.list:
        print("\n".join(forge.Forgejo().repos()))
        return 0
    if a.stdin:
        ask = json.load(sys.stdin)
    else:
        mds = [w for w in a.what if w.lower().endswith((".md", ".txt"))]
        ask = {"words": " ".join(w for w in a.what if w not in mds), "files": [{"name": Path(f).name, "text": Path(f).expanduser().read_text(encoding="utf-8", errors="replace")} for f in mds], "folder": a.folder}
        if not a.what and not a.folder:
            p.print_help()
            return 2
    HOME.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))                  # Stop pressed: the temporary files go too
    res = {}
    with open(HOME / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = run(ask, Path(a.out).expanduser() if a.out else None, save=not a.no_save)
            res = {"ok": True, "answer": answer(r), "zip": r["zip"], "result": r}
        except BlockingIOError:
            res = {"ok": False, "answer": "Another project is being converted right now. Send this again in a minute."}
        except Stop as e:
            res = {"ok": False, "answer": str(e), "missing": e.missing}
        except package.NotRight as e:
            res = {"ok": False, "answer": f"I stopped and saved nothing: {e}"}
        except Exception as e:
            traceback.print_exc()
            res = {"ok": False, "answer": f"The conversion stopped with an error and nothing was saved: {type(e).__name__}: {str(e)[:400]}", "error": True}
    if a.stdin:
        print(json.dumps(res))
        return 0
    print(res["answer"])
    if res["ok"]:
        print(f"\nZip: {res['zip']}")
    return 0 if res["ok"] else 1
