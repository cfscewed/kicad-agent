"""Forgejo and the NAS: finds the KiCad project, gets it, and saves the Altium project next to it.

The settings are the ones of the KiCad agent (~/.config/kicad-agent): nothing has to be entered twice. The token only goes to
git through the environment of the process, never into a file, an address or a message."""
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CFG = Path(os.environ.get("KICAD_AGENT_CONFIG", Path.home() / ".config" / "kicad-agent"))
KICAD_AGENT = Path(os.environ.get("KICAD_AGENT_DIR", Path.home() / "kicad-agent"))
LOCAL = Path(os.environ.get("KICAD_WORK", Path.home() / "kicad-work"))
NAS_OUTPUTS = "clusterhub/kicad-outputs"


def settings(name):
    out = {}
    try:
        for line in (CFG / name).read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        pass
    return out


class Forgejo:
    def __init__(self):
        cfg = settings("forgejo.env")
        missing = [k for k in ("FORGEJO_URL", "FORGEJO_USER", "FORGEJO_TOKEN") if not cfg.get(k)]
        if missing:
            raise RuntimeError(f"{CFG / 'forgejo.env'} has no {', '.join(missing)}")
        self.base, self.user, self.token = cfg["FORGEJO_URL"].rstrip("/"), cfg["FORGEJO_USER"], cfg["FORGEJO_TOKEN"]

    def get(self, path, /, **query):
        q = "?" + urllib.parse.urlencode(query) if query else ""
        r = urllib.request.Request(f"{self.base}/api/v1/{path}{q}", headers={"Authorization": f"token {self.token}"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=30) as f:
            return json.load(f)

    def repos(self):
        """Names of the user's repositories, the one changed last first."""
        found = []
        for page in range(1, 41):
            got = self.get("user/repos", limit=50, page=page)
            found += [r for r in got if (r.get("owner") or {}).get("login", "").lower() == self.user.lower() and not r.get("empty")]
            if not got:
                break
        return [r["name"] for r in sorted(found, key=lambda r: r.get("updated_at") or "", reverse=True)]

    def built(self, name):
        """When the board file of a project was changed last. Our own commits don't touch it."""
        for end in ("kicad_pcb", "kicad_sch"):
            try:
                c = self.get(f"repos/{self.user}/{urllib.parse.quote(name)}/commits", path=f"{name}.{end}", limit=1, stat="false", verification="false", files="false")
                if c:
                    return c[0]["commit"]["committer"]["date"]
            except (urllib.error.HTTPError, KeyError, IndexError):
                pass
        return ""

    def url(self, name):
        return f"{self.base}/{self.user}/{name}"

    def git(self, *args, cwd=None):
        helper = '!f() { echo "username=$ALTIUM_GIT_USER"; echo "password=$ALTIUM_GIT_TOKEN"; }; f'
        env = {**os.environ, "ALTIUM_GIT_USER": self.user, "ALTIUM_GIT_TOKEN": self.token, "GIT_TERMINAL_PROMPT": "0"}
        host = urllib.parse.urlsplit(self.base).hostname
        env["no_proxy"] = env["NO_PROXY"] = ",".join(x for x in (env.get("no_proxy") or env.get("NO_PROXY"), host) if x)
        p = subprocess.run(["git", "-c", "credential.helper=", "-c", f"credential.helper={helper}", "-c", "user.name=altium-agent", "-c", "user.email=altium-agent@localhost", *args],
                           cwd=cwd, env=env, capture_output=True, text=True, timeout=600)
        if p.returncode:
            raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip().replace(self.token, '***')[-400:]}")
        return p.stdout.strip()

    def clone(self, name, dest):
        for last in (False, False, True):
            try:
                self.git("clone", "-q", "--depth", "1", f"{self.url(name)}.git", str(dest))
                break
            except RuntimeError:
                if last:
                    raise
                shutil.rmtree(dest, ignore_errors=True)
                time.sleep(5)
        return self.git("rev-parse", "--short", "HEAD", cwd=dest)

    def save(self, name, clone, made):
        """Puts the files into altium/ of the repository. [skip ci]: the KiCad build need not run for it. Returns the page of the folder."""
        folder = Path(clone) / "altium"
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=clone)
        if folder.exists():
            shutil.rmtree(folder)
        shutil.copytree(made, folder)
        self.git("add", "-A", "altium", cwd=clone)
        if self.git("status", "--porcelain", "altium", cwd=clone):
            self.git("commit", "-q", "-m", "Altium project [skip ci]", cwd=clone)
            for last in (False, False, True):
                try:
                    self.git("push", "-q", "origin", f"HEAD:{branch}", cwd=clone)
                    break
                except RuntimeError:
                    if last:
                        raise
                    self.git("fetch", "-q", "--depth", "50", "origin", branch, cwd=clone)            # somebody else pushed in the meantime
                    self.git("rebase", "-q", "-X", "theirs", "FETCH_HEAD", cwd=clone)
        return f"{self.url(name)}/src/branch/{branch}/altium"


def nas_share():
    """From machines.env, or from the installed KiCad agent, where it may be written in the code."""
    s = os.environ.get("NAS_SHARE") or settings("machines.env").get("NAS_SHARE")
    if not s:
        try:
            m = re.search(r'^NAS_SHARE = (?:os\.environ\.get\("NAS_SHARE", )?"([^"]+)"', (KICAD_AGENT / "kicad_agent" / "core.py").read_text(encoding="utf-8"), re.M)
            s = m[1] if m else ""
        except OSError:
            s = ""
    return "" if s == "//nas.local/share" else s


def to_nas(name, zf):
    """Copies the zip into the project's folder on the NAS, next to the KiCad files. Returns the path, or "" without a NAS."""
    share, cred = nas_share(), CFG / "nas.cred"
    if not share or not cred.exists() or not shutil.which("smbclient"):
        return ""
    path = f"{NAS_OUTPUTS}/{name}"
    for cmd, must in ((f'cd "{NAS_OUTPUTS}"; mkdir "{name}"', False), (f'cd "{path}"; put "{zf}" "{Path(zf).name}"', True)):
        p = subprocess.run(["smbclient", share, "-A", str(cred), "-c", cmd], capture_output=True, text=True, timeout=300)
        out = p.stdout + p.stderr
        if must and (p.returncode or "NT_STATUS_" in out):
            raise RuntimeError(next((x.strip() for x in out.splitlines() if "NT_STATUS_" in x), out.strip()[-200:]))
    return f"{share}/{path}/{Path(zf).name}"
