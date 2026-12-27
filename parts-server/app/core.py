"""ClusterHub core: storage, network tools, speedtest runner, ClusterHAT control, job queue."""
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import hw

# --------------------------------------------------------------------------- config
DATA_DIR = os.environ.get("HUB_DATA", "/var/lib/clusterhub")
DB_PATH = os.path.join(DATA_DIR, "hub.db")
SPEEDTEST_INTERVAL = int(os.environ.get("SPEEDTEST_INTERVAL_MIN", "30")) * 60
PROBE_TARGETS = os.environ.get("PROBE_TARGETS", "1.1.1.1 8.8.8.8").split()
LAN_CIDR = os.environ.get("LAN_CIDR", "")   # your LAN, like 10.0.0.0/24
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))
CLUSTERCTRL = "/usr/sbin/clusterctrl"

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS speedtests(
  id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, ok INTEGER NOT NULL,
  download_mbps REAL, upload_mbps REAL, ping_ms REAL, jitter_ms REAL, loss REAL,
  server TEXT, isp TEXT, url TEXT, backend TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS ix_st_ts ON speedtests(ts);
CREATE TABLE IF NOT EXISTS probes(
  id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, node TEXT NOT NULL, target TEXT NOT NULL,
  rtt_ms REAL, loss REAL);
CREATE INDEX IF NOT EXISTS ix_pr_ts ON probes(ts);
CREATE TABLE IF NOT EXISTS nodes(
  name TEXT PRIMARY KEY, last_seen INTEGER, ip TEXT, metrics TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, created INTEGER, node TEXT, type TEXT, params TEXT,
  status TEXT, started INTEGER, finished INTEGER, ok INTEGER, output TEXT);
CREATE INDEX IF NOT EXISTS ix_jobs_node ON jobs(node, status);
CREATE TABLE IF NOT EXISTS hw_samples(
  ts INTEGER PRIMARY KEY, temp_c REAL, fan_rpm REAL, fan_pct REAL, input_v REAL, power_w REAL,
  arm_mhz REAL, throttled INTEGER);
"""


@contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    with db() as c:
        c.executescript(SCHEMA)
        import starlink
        c.executescript(starlink.SCHEMA)


def now():
    return int(time.time())


# --------------------------------------------------------------------------- validation
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
HOST_RE = re.compile(rf"^(?=.{{1,253}}$)(?:{_LABEL}\.)*{_LABEL}\.?$")
NODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
DNS_TYPES = {"A", "AAAA", "MX", "TXT", "NS", "CNAME", "SOA", "PTR", "SRV", "CAA"}


def valid_host(t):
    t = (t or "").strip()
    try:
        return str(ipaddress.ip_address(t))
    except ValueError:
        pass
    if HOST_RE.match(t):
        return t
    raise ValueError(f"Not a valid hostname or IP: {t!r}")


def valid_port(p):
    p = int(p)
    if not 1 <= p <= 65535:
        raise ValueError("Port must be 1-65535")
    return p


def valid_url(u):
    u = (u or "").strip()
    if not re.match(r"^https?://", u) or len(u) > 2000 or any(ch.isspace() for ch in u):
        raise ValueError("URL must start with http:// or https://")
    return u


# --------------------------------------------------------------------------- tools
def run(cmd, timeout):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return False, f"'{cmd[0]}' is not installed"
    except subprocess.TimeoutExpired:
        return False, f"Timed out after {timeout}s"


_RTT = re.compile(r"=\s*[\d.]+/([\d.]+)/")
_LOSS = re.compile(r"([\d.]+)% packet loss")


def parse_ping(out):
    m, l = _RTT.search(out), _LOSS.search(out)
    return (float(m.group(1)) if m else None), (float(l.group(1)) if l else 100.0)


def tool_ping(target, count=4):
    target = valid_host(target)
    count = max(1, min(int(count), 20))
    ok, out = run(["ping", "-c", str(count), "-W", "2", target], count * 3 + 5)
    rtt, loss = parse_ping(out)
    return {"ok": ok, "output": out, "rtt_ms": rtt, "loss": loss}


def tool_traceroute(target):
    target = valid_host(target)
    ok, out = run(["traceroute", "-n", "-w", "2", "-q", "1", "-m", "20", target], 90)
    return {"ok": ok, "output": out}


def tool_dns(target, record="A", server=""):
    record = (record or "A").upper()
    if record not in DNS_TYPES:
        raise ValueError(f"Record type must be one of {sorted(DNS_TYPES)}")
    target = valid_host(target)
    cmd = ["dig", "+noall", "+answer", "+stats"]
    if server:
        cmd.append("@" + valid_host(server))
    cmd += (["-x", target] if record == "PTR" else [target, record])
    ok, out = run(cmd, 20)
    return {"ok": ok, "output": out or "(no answer)"}


def tool_port(target, port):
    target, port = valid_host(target), valid_port(port)
    t0 = time.monotonic()
    try:
        with socket.create_connection((target, port), timeout=5):
            ms = (time.monotonic() - t0) * 1000
            return {"ok": True, "output": f"{target}:{port} is OPEN (connect {ms:.1f} ms)"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "output": f"{target}:{port} is CLOSED/FILTERED ({e})"}


def tool_http(url, insecure=False):
    url = valid_url(url)
    ctx = ssl.create_default_context()
    if insecure:  # e.g. UDM-Pro / self-signed LAN gear
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": "clusterhub/1.0"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
            body = r.read(65536)
            ms = (time.monotonic() - t0) * 1000
            hdrs = "\n".join(f"  {k}: {v}" for k, v in list(r.headers.items())[:15])
            return {"ok": True, "output": f"HTTP {r.status} in {ms:.0f} ms, {len(body)} bytes read\nFinal URL: {r.url}\n{hdrs}"}
    except urllib.error.HTTPError as e:
        return {"ok": False, "output": f"HTTP {e.code} {e.reason}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "output": f"Request failed: {e}"}


_NMAP_HOST = re.compile(r"^Host:\s+(\S+)\s+\(([^)]*)\)\s+Status:\s+Up", re.M)


def tool_lanscan(cidr=""):
    net = ipaddress.ip_network((cidr or LAN_CIDR or "127.0.0.1/32").strip(), strict=False)
    if not net.is_private or net.num_addresses > 1024:
        raise ValueError("Scan only private networks of /22 or smaller")
    ok, out = run(["nmap", "-sn", "-oG", "-", str(net)], 240)
    hosts = [{"ip": ip, "name": name} for ip, name in _NMAP_HOST.findall(out)]
    hosts.sort(key=lambda h: ipaddress.ip_address(h["ip"]))
    text = "\n".join(f"{h['ip']:<16} {h['name']}" for h in hosts) if ok else out
    return {"ok": ok, "output": f"{len(hosts)} hosts up in {net}\n\n{text}", "hosts": hosts}


TOOLS = {
    "ping": lambda a: tool_ping(a.get("target"), a.get("count", 4)),
    "traceroute": lambda a: tool_traceroute(a.get("target")),
    "dns": lambda a: tool_dns(a.get("target"), a.get("record", "A"), a.get("server", "")),
    "port": lambda a: tool_port(a.get("target"), a.get("port")),
    "http": lambda a: tool_http(a.get("url"), bool(a.get("insecure"))),
    "lanscan": lambda a: tool_lanscan(a.get("cidr", "")),
}
# Job types a Pi Zero agent may run (no lanscan - nmap is heavy on a Zero)
JOB_TYPES = {"ping", "traceroute", "dns", "port", "http"}


# --------------------------------------------------------------------------- speedtest
class Speedtest:
    def __init__(self):
        self.lock = threading.Lock()

    @staticmethod
    def backend():
        ookla = shutil.which("speedtest", path="/usr/bin:/usr/local/bin")
        if ookla and "Ookla" in run([ookla, "--version"], 10)[1]:
            return "ookla", ookla
        cli = shutil.which("speedtest-cli", path=os.path.dirname(sys.executable) + ":" + os.environ.get("PATH", ""))
        return ("speedtest-cli", cli) if cli else (None, None)

    @property
    def running(self):
        return self.lock.locked()

    def run(self):
        if not self.lock.acquire(blocking=False):
            return {"ok": False, "error": "A speedtest is already running"}
        try:
            return self._run()
        finally:
            self.lock.release()

    def _run(self):
        kind, exe = self.backend()
        row = {"ts": now(), "ok": 0, "backend": kind}
        if not kind:
            row["error"] = "No speedtest backend installed (Ookla 'speedtest' or 'speedtest-cli')"
        else:
            cmd = ([exe, "--accept-license", "--accept-gdpr", "-f", "json"] if kind == "ookla"
                   else [exe, "--json", "--secure"])
            ok, out = run(cmd, 240)
            try:
                line = next(l for l in out.splitlines() if l.strip().startswith("{"))
                d = json.loads(line)
                if kind == "ookla":
                    row.update(download_mbps=d["download"]["bandwidth"] * 8 / 1e6,
                               upload_mbps=d["upload"]["bandwidth"] * 8 / 1e6,
                               ping_ms=d["ping"]["latency"], jitter_ms=d["ping"].get("jitter"),
                               loss=d.get("packetLoss"),
                               server=f"{d['server'].get('name')} ({d['server'].get('location')})",
                               isp=d.get("isp"), url=(d.get("result") or {}).get("url"))
                else:
                    row.update(download_mbps=d["download"] / 1e6, upload_mbps=d["upload"] / 1e6,
                               ping_ms=d["ping"],
                               server=f"{d['server'].get('sponsor')} ({d['server'].get('name')})",
                               isp=(d.get("client") or {}).get("isp"), url=d.get("share"))
                row["ok"] = 1
            except Exception:  # noqa: BLE001
                row["error"] = out[-500:] or "speedtest produced no output"
        cols = ",".join(row)
        with db() as c:
            c.execute(f"INSERT INTO speedtests({cols}) VALUES({','.join('?' * len(row))})", list(row.values()))
        return row


SPEEDTEST = Speedtest()


# --------------------------------------------------------------------------- ClusterHAT
def cluster_status():
    if not os.path.exists(CLUSTERCTRL):
        return {"available": False, "power": {}, "raw": "clusterctrl not found (not a ClusterCTRL image?)"}
    ok, out = run(["sudo", "-n", CLUSTERCTRL, "status"], 20)
    power = {f"p{n}": v == "1" for n, v in re.findall(r"^p(\d+):(\d)\s*$", out, re.M)}
    return {"available": ok, "power": power, "raw": out}


def cluster_power(action, node):
    if action not in ("on", "off") or not re.match(r"^p[1-5]$", node):
        raise ValueError("bad action/node")
    ok, out = run(["sudo", "-n", CLUSTERCTRL, action, node], 30)
    return {"ok": ok, "output": out}


# --------------------------------------------------------------------------- nodes / probes / jobs
def record_checkin(node, ip, metrics, probes):
    ts = now()
    with db() as c:
        c.execute("INSERT INTO nodes(name,last_seen,ip,metrics) VALUES(?,?,?,?) "
                  "ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen, ip=excluded.ip, metrics=excluded.metrics",
                  (node, ts, ip, json.dumps(metrics)))
        rows = [(ts, node, str(p.get("target"))[:255], p.get("rtt_ms"), p.get("loss")) for p in probes[:50]]
        c.executemany("INSERT INTO probes(ts,node,target,rtt_ms,loss) VALUES(?,?,?,?,?)", rows)


def list_nodes():
    with db() as c:
        rows = c.execute("SELECT * FROM nodes ORDER BY name").fetchall()
    out = []
    for r in rows:
        age = now() - (r["last_seen"] or 0)
        out.append({"name": r["name"], "ip": r["ip"], "last_seen": r["last_seen"], "age_s": age,
                    "online": age < 180, "metrics": json.loads(r["metrics"] or "{}")})
    return out


def create_jobs(nodes, jtype, params):
    if jtype not in JOB_TYPES:
        raise ValueError(f"Job type must be one of {sorted(JOB_TYPES)}")
    # validate params here so bad input never reaches a node
    if jtype in ("ping", "traceroute", "dns", "port"):
        params["target"] = valid_host(params.get("target"))
    if jtype == "port":
        params["port"] = valid_port(params.get("port"))
    if jtype == "http":
        params["url"] = valid_url(params.get("url"))
    if jtype == "dns" and params.get("record", "A").upper() not in DNS_TYPES:
        raise ValueError("bad DNS record type")
    ids = []
    with db() as c:
        for n in nodes:
            cur = c.execute("INSERT INTO jobs(created,node,type,params,status) VALUES(?,?,?,?, 'queued')",
                            (now(), n, jtype, json.dumps(params)))
            ids.append(cur.lastrowid)
    return ids


def claim_jobs(node, limit=5):
    with db() as c:
        rows = c.execute("SELECT id,type,params FROM jobs WHERE node=? AND status='queued' ORDER BY id LIMIT ?",
                         (node, limit)).fetchall()
        for r in rows:
            c.execute("UPDATE jobs SET status='running', started=? WHERE id=?", (now(), r["id"]))
    return [{"id": r["id"], "type": r["type"], "params": json.loads(r["params"])} for r in rows]


def finish_job(node, job_id, ok, output):
    with db() as c:
        c.execute("UPDATE jobs SET status='done', finished=?, ok=?, output=? WHERE id=? AND node=?",
                  (now(), 1 if ok else 0, str(output)[:20000], int(job_id), node))


def list_jobs(limit=60):
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]


def run_local_job(job_id, jtype, params):
    """Jobs targeted at 'controller' run right here on the Pi 5."""
    with db() as c:
        c.execute("UPDATE jobs SET status='running', started=? WHERE id=?", (now(), job_id))
    try:
        res = TOOLS[jtype](params)
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "output": str(e)}
    finish_job("controller", job_id, res.get("ok"), res.get("output"))


def hw_history(hours=24):
    bucket = 60 if hours <= 6 else 300 if hours <= 48 else 1800
    with db() as c:
        rows = c.execute(
            "SELECT (ts/?)*? b, AVG(temp_c) temp_c, AVG(fan_rpm) fan_rpm, AVG(fan_pct) fan_pct, MIN(input_v) input_v_min, "
            "AVG(input_v) input_v, AVG(power_w) power_w, MAX(power_w) power_w_max, AVG(arm_mhz) arm_mhz, "
            "MAX(throttled & 15) throttled_now FROM hw_samples WHERE ts > ? GROUP BY b ORDER BY b",
            (bucket, bucket, now() - int(hours * 3600))).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------- background loops
def _probe_once():
    def one(t):
        try:
            r = tool_ping(t, 3)
            return {"target": t, "rtt_ms": r["rtt_ms"], "loss": r["loss"]}
        except ValueError:
            return None
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = [r for r in ex.map(one, PROBE_TARGETS) if r]
    record_checkin("controller", "local", local_metrics(), res)


def local_metrics():
    m = {}
    try:
        m["temp_c"] = int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000
    except Exception:  # noqa: BLE001
        pass
    try:
        m["load"] = os.getloadavg()[0]
        mi = dict(l.split(":", 1) for l in open("/proc/meminfo"))
        tot, avail = int(mi["MemTotal"].split()[0]), int(mi["MemAvailable"].split()[0])
        m["mem_pct"] = round(100 * (tot - avail) / tot, 1)
        m["uptime_s"] = int(float(open("/proc/uptime").read().split()[0]))
        du = shutil.disk_usage("/")
        m["disk_pct"] = round(100 * du.used / du.total, 1)
    except Exception:  # noqa: BLE001
        pass
    return m


def _prune():
    cutoff = now() - RETENTION_DAYS * 86400
    with db() as c:
        c.execute("DELETE FROM probes WHERE ts < ?", (cutoff,))
        c.execute("UPDATE jobs SET status='done', ok=0, output='timed out (node never reported back)', finished=? "
                  "WHERE status='running' AND started < ?", (now(), now() - 900))
        c.execute("DELETE FROM jobs WHERE created < ?", (cutoff,))
        c.execute("DELETE FROM hw_samples WHERE ts < ?", (cutoff,))
    import starlink
    starlink.prune(db, now() - 90 * 86400)  # keep 90 days of dish data


def start_background():
    def probes():
        while True:
            try:
                _probe_once()
            except Exception as e:  # noqa: BLE001
                print("probe error:", e, flush=True)
            time.sleep(60)

    def speed():
        time.sleep(90)  # let the box settle after boot
        while True:
            try:
                with db() as c:
                    last = c.execute("SELECT MAX(ts) FROM speedtests").fetchone()[0] or 0
                if SPEEDTEST_INTERVAL > 0 and now() - last >= SPEEDTEST_INTERVAL:
                    SPEEDTEST.run()
                _prune()
            except Exception as e:  # noqa: BLE001
                print("speedtest loop error:", e, flush=True)
            time.sleep(60)

    def hardware():
        while True:
            try:
                row = hw.sample_row(hw.snapshot(max_age=0))
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO hw_samples(ts,temp_c,fan_rpm,fan_pct,input_v,power_w,arm_mhz,throttled) "
                              "VALUES(?,?,?,?,?,?,?,?)", (now(), *row.values()))
            except Exception as e:  # noqa: BLE001
                print("hw sample error:", e, flush=True)
            time.sleep(30)

    for fn in (probes, speed, hardware):
        threading.Thread(target=fn, daemon=True).start()
