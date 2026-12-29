"""Where KiCad and the router run (plan-fix v1.13): LLM-Machine first, then the Windows PC, then the Pi.

Placing and routing are ordinary CPU work done by KiCad and Freerouting in containers. The same shell script runs on every machine;
only the way to reach it, the container image and the footprint libraries differ. A machine is passed over when it can't be reached,
has no Docker or no KiCad image, or is short of memory, and when the connection to it is lost. A board that KiCad itself can't build
is not tried again elsewhere: it would fail there too.

Settings, in the environment or in ~/.config/kicad-agent/machines.env:
  KICAD_HOSTS   the order, "local,pc,pi" when not set. "pi" alone is the way it was before v1.13
  KICAD_PC      login of the Windows PC's KiCad worker, user@address:port. Not set: there is no such machine
  KICAD_PI      login of the Pi
  KICAD_TRIES   placements tried at the same time on one machine; not set: one for every 4 processor threads, at most 4
"""
import hashlib
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .progress import PiLog, say

CANT = 75               # exit code of the script: this machine can't do it, ask the next one
RETRY = 600             # seconds until a machine that failed is asked again
CACHE = Path(os.environ.get("KICAD_LIB_CACHE") or Path.home() / ".cache/kicad-agent/libs")
MORE_LIBS = {"Fiducial": None, "TestPoint": None}       # the builder adds these itself; None = every footprint of the library


def setting(name, other=""):
    if name in os.environ:
        return os.environ[name]
    try:
        for line in (Path.home() / ".config/kicad-agent/machines.env").read_text(encoding="utf-8").splitlines():
            k, eq, v = line.partition("=")
            if eq and k.strip() == name:
                return v.strip().strip("\"'")
    except OSError:
        pass
    return other


class Host:
    def __init__(self, key, label, login, image, jar, heap):
        self.key, self.label, self.login, self.image, self.jar, self.heap = key, label, login, image, jar, heap
        self.lock, self.down, self.until, self.cores, self.sg, self.slots = threading.Lock(), "", 0.0, 0, False, None

    def cmd(self, script):
        """The command that runs a shell script there, and the environment it needs."""
        env = dict(os.environ)
        if self.key == "local":
            env["KICAD_PARENT"] = str(os.getpid())
            if self.sg:                                     # in the docker group since the last sign-in of this program
                env["KICAD_JOB_SCRIPT"] = script
                return ["sg", "docker", "-c", 'exec bash -c "$KICAD_JOB_SCRIPT"'], env
            return ["bash", "-c", script], env
        login, _, port = self.login.partition(":")
        return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={10 if self.key == 'pi' else 5}", "-o", "ServerAliveInterval=20",
                "-o", "ServerAliveCountMax=6", *(["-p", port] if port else []), login, script], env

    def fail(self, why):
        with self.lock:
            self._fail(why)

    def _fail(self, why):
        if not self.down or time.monotonic() >= self.until:
            say("place", f"{self.label} is passed over: {why}")
        self.down, self.until = why, time.monotonic() + RETRY

    def ready(self):
        """True when it can run KiCad now. The Pi is the last resort and is never asked first: it says itself what is wrong."""
        if self.key == "pi":
            return True
        with self.lock:
            if self.down and time.monotonic() < self.until:
                return False
            if self.cores and not self.down:
                return True
            why = self._probe()
            if why:
                self._fail(why)
                return False
            self.down = ""
            return True

    def _probe(self):
        test = (f"docker info >/dev/null 2>&1 || {{ echo nodocker; exit 0; }}\ndocker image inspect {shlex.quote(self.image)} >/dev/null 2>&1 || {{ echo noimage; exit 0; }}\n"
                "echo cores $(nproc)")
        out = ""
        for sg in ((False, True) if self.key == "local" else (False,)):
            self.sg = sg
            cmd, env = self.cmd(test)
            try:
                got = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40)
            except (OSError, subprocess.TimeoutExpired) as e:
                out = out or f"no answer ({type(e).__name__})"
                continue
            out = got.stdout.strip() or out or (got.stderr.strip().splitlines() or ["no answer"])[-1]
            m = re.search(r"^cores (\d+)", out, re.M)
            if m:
                self.cores = int(m[1])
                self.slots = threading.BoundedSemaphore(self.tries())
                return ""
            if out != "nodocker":
                break
        self.sg = False
        return {"nodocker": "Docker is not running there, or this user is not in the docker group", "noimage": f"the KiCad image {self.image} is not there"}.get(out, out[:160])

    def tries(self):
        if self.key == "pi":
            return 1
        try:
            return max(1, min(8, int(setting("KICAD_TRIES"))))
        except ValueError:
            return max(1, min(4, self.cores // 4))          # the placer itself uses up to 4 processor threads


_HOSTS = None
_HOSTS_LOCK = threading.Lock()


def hosts(pi, pi_image, pi_jar):
    global _HOSTS
    with _HOSTS_LOCK:
        if _HOSTS is None:
            image, jar = setting("KICAD_IMAGE_PC", "linuxserver/kicad:9.0.6"), setting("KICAD_JAR_PC", "$HOME/freerouting/freerouting.jar")
            every = {"local": Host("local", "LLM-Machine", "", image, jar, 3000), "pi": Host("pi", "the Pi", pi, pi_image, pi_jar, 1400)}
            if setting("KICAD_PC"):
                every["pc"] = Host("pc", "the Windows PC", setting("KICAD_PC"), image, jar, 4000)
            order = [k.strip() for k in setting("KICAD_HOSTS", "local,pc,pi").split(",")]
            _HOSTS = [every[k] for k in dict.fromkeys(order) if k in every] or [every["pi"]]
        return _HOSTS


def at_once(*pi):
    """How many placements can be tried at the same time on the machine that is used now."""
    h = next((h for h in hosts(*pi) if h.ready()), None)
    return h.tries() if h else 1


# -------------------------------------------------------- footprints: the Pi has the libraries, the other machines get the ones they need

FETCH = r'''
import io, json, os, sys, tarfile
want = json.loads(sys.argv[1])
tar = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
def find(root, name):
    for d, sub, _ in os.walk(root):
        if name in sub: return os.path.join(d, name)
        if d.count(os.sep) - root.count(os.sep) >= 3: sub[:] = []
for lib, names in want.items():
    for tag, root in (("nas", "/mnt/nas/clusterhub/kicad-libs"), ("opt", "/opt/kicad-libs/footprints")):
        d = find(root, lib + ".pretty") if os.path.isdir(root) else None
        if d:
            i = tarfile.TarInfo(tag + "/" + lib + ".pretty"); i.type = tarfile.DIRTYPE; i.mode = 0o755; tar.addfile(i)
            for n in sorted(os.listdir(d)) if names is None else [n + ".kicad_mod" for n in names]:
                f = os.path.join(d, n)
                if n.endswith(".kicad_mod") and os.path.isfile(f):
                    b = open(f, "rb").read(); i = tarfile.TarInfo(tag + "/" + lib + ".pretty/" + n); i.size = len(b); tar.addfile(i, io.BytesIO(b))
            break
tar.close()
'''
_LIBS = {}
_LIBS_LOCK = threading.Lock()


def footprints(spec, pi):
    """A tar with the footprints of this design from the libraries on the Pi and the NAS, in the order the builder looks for them:
    libs/nas, then libs/opt. Libraries found in neither are KiCad's own, which the image has. Kept on this machine for when the Pi is off."""
    want = dict(MORE_LIBS)
    for p in spec.get("parts") or []:
        lib, _, name = (p.get("footprint") or "").partition(":")
        if lib and name and want.get(lib, ()) is not None:
            want.setdefault(lib, []).append(name)
    want = {k: sorted(set(v)) if v is not None else None for k, v in sorted(want.items())}
    key = json.dumps(want)
    with _LIBS_LOCK:
        if key not in _LIBS:
            CACHE.mkdir(parents=True, exist_ok=True)
            kept = CACHE / (hashlib.sha256(key.encode()).hexdigest()[:24] + ".tar")
            try:
                got = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", pi, f"python3 -c {shlex.quote(FETCH)} {shlex.quote(key)}"],
                                     stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
                if got.returncode:
                    raise RuntimeError((got.stderr.decode("utf-8", "replace").strip().splitlines() or ["no answer"])[-1][:200])
                with tarfile.open(fileobj=io.BytesIO(got.stdout)) as t:      # complete?
                    t.getmembers()
                part = kept.with_suffix(f".{os.getpid()}")
                part.write_bytes(got.stdout)
                part.replace(kept)
                _LIBS[key] = got.stdout
                for old in sorted(CACHE.glob("*.tar"), key=lambda f: -f.stat().st_mtime)[40:]:
                    old.unlink(missing_ok=True)
            except Exception as e:
                if not kept.exists():
                    raise RuntimeError(f"the footprint libraries on the Pi can't be read: {str(e)[:200]}")
                say("place", "the Pi does not answer, using the footprints from the last build of this design")
                _LIBS[key] = kept.read_bytes()
        return _LIBS[key]


def with_libs(data, libs):
    """The job with the footprints added below libs/."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as out:
        for tag in ("libs", "libs/nas", "libs/opt"):
            i = tarfile.TarInfo(tag)
            i.type, i.mode = tarfile.DIRTYPE, 0o755
            out.addfile(i)
        for raw, front in ((data, ""), (libs, "libs/")):
            with tarfile.open(fileobj=io.BytesIO(raw)) as t:
                for m in t.getmembers():
                    f = t.extractfile(m) if m.isfile() else None
                    m.name = front + m.name
                    out.addfile(m, f)
    return buf.getvalue()


# -------------------------------------------------------- running a job

def _run(host, script, data, timeout, quiet):
    """Runs the script like subprocess.run(capture_output=True), but says what it is doing while it runs."""
    tag = uuid.uuid4().hex[:12]
    cmd, env = host.cmd(f"KICAD_TAG={tag}\n{script}")
    log, err = PiLog(quiet), []
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out:
        given.write(data)
        given.seek(0)
        proc = subprocess.Popen(cmd, env=env, stdin=given, stdout=out, stderr=subprocess.PIPE, start_new_session=host.key == "local")

        def read():
            for raw in proc.stderr:
                err.append(raw)
                try:
                    log.line(raw.decode("utf-8", "replace").rstrip())
                except Exception:   # a line that can't be shown never stops the build
                    pass
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            proc.wait(timeout)
        except BaseException:
            if host.key == "local":                         # the script ends itself and its containers, then its folder is removed
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    stop, e = host.cmd(f"docker ps -q --filter label=kicad-job={tag} | xargs -r docker kill")
                    subprocess.run(stop, env=e, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
                    proc.wait(15)
                except (OSError, subprocess.SubprocessError):
                    pass
            proc.kill()
            proc.wait()
            raise
        reader.join(15)
        out.seek(0)
        return subprocess.CompletedProcess(cmd, proc.returncode, out.read(), b"".join(err))


def run(script_for, data, timeout, pi, spec=None, quiet=False, note=None):
    """Runs a job on the first machine that can do it. script_for(host) is the shell script, pi = (login, image, jar) of the Pi.
    spec: the design, when the job needs its footprints. note(label) says where it runs. Returns (result, label of the machine)."""
    every, last = hosts(*pi), None
    for k, h in enumerate(every):
        final = k == len(every) - 1
        if not h.ready() and not (final and last is None):
            continue
        job = data
        if h.key != "pi" and spec is not None:
            try:
                job = with_libs(data, footprints(spec, pi[0]))
            except RuntimeError as e:
                h.fail(str(e))
                continue
        slot = h.slots
        if slot:
            slot.acquire()
        try:
            if note:
                note(h.label)
            got = _run(h, script_for(h), job, timeout, quiet)
        finally:
            if slot:
                slot.release()
        last = got, h.label
        if got.returncode not in (CANT, 255) or final:
            return last
        why = [l for l in got.stderr.decode("utf-8", "replace").strip().splitlines() if l.strip() and not re.match(r"placer |step: |router: |.*memory leak", l)]
        h.fail(("the connection was lost" if got.returncode == 255 else "it stopped") + (f" ({why[-1][:160]})" if why else ""))
    if last is None:
        raise RuntimeError("no machine can run KiCad now: " + "; ".join(f"{h.label}: {h.down or 'not ready'}" for h in every))
    return last


def main():
    """python3 -m kicad_agent.kicad_host: shows which machines can be used, in their order."""
    from . import pcb
    n = 0
    for h in hosts(*pcb.PI_HOST):
        if h.key == "pi":
            print(f"  {h.label} ({h.login}): last resort, not asked")
            continue
        ok = h.ready()
        n += ok
        print(f"  {h.label}{' (' + h.login + ')' if h.login else ''}: " + (f"ready, {h.cores} processor threads, {h.tries()} placement(s) at the same time" if ok else f"NOT ready, {h.down}"))
    if not setting("KICAD_PC"):
        print("  the Windows PC: not set up")
    return 0 if n else 1


if __name__ == "__main__":
    sys.exit(main())
