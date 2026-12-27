"""Starlink dish telemetry via the dish's local gRPC API (192.168.100.1:9200), using starlink-grpc-core.

- every 30 s : status  -> starlink_samples (state, latency, drop rate, throughput, obstruction, SNR ok)
- every 5 min: 300 s of the dish's own 1 Hz history -> starlink_hist (outage seconds, obstruction drops,
               data usage, dish power)
"""
import json
import os
import threading
import time

TARGET = os.environ.get("STARLINK_TARGET", "192.168.100.1:9200")
ENABLED = os.environ.get("STARLINK_ENABLED", "1") == "1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS starlink_samples(
  ts INTEGER PRIMARY KEY, state TEXT, latency_ms REAL, drop_rate REAL, down_mbps REAL, up_mbps REAL,
  obstructed_frac REAL, currently_obstructed INTEGER, snr_ok INTEGER, uptime_s INTEGER, alerts TEXT);
CREATE TABLE IF NOT EXISTS starlink_hist(
  ts INTEGER PRIMARY KEY, samples INTEGER, drop_s REAL, outage_s INTEGER, obstructed_drop_s REAL,
  unscheduled_s INTEGER, down_bytes REAL, up_bytes REAL, mean_latency_ms REAL, power_w REAL);
"""

_state = {"ok": False, "error": "not polled yet", "status": None, "obstruction": None, "alerts": {},
          "software": None, "last_ok": 0}
_lock = threading.Lock()
_ctx = None


def _context():
    global _ctx
    import starlink_grpc
    if _ctx is None:
        _ctx = starlink_grpc.ChannelContext(target=TARGET)
    return _ctx


def _reset_context():
    global _ctx
    try:
        if _ctx is not None:
            _ctx.close()
    except Exception:  # noqa: BLE001
        pass
    _ctx = None


def poll_status():
    """Returns a dict snapshot; raises on failure."""
    import starlink_grpc
    st, obs, alerts, sw = starlink_grpc.status_data(context=_context())
    return {"status": dict(st), "obstruction": dict(obs), "alerts": dict(alerts), "software": dict(sw or {})}


def poll_history(seconds=300):
    import starlink_grpc
    res = starlink_grpc.history_stats(seconds, context=_context())
    general, ping, _runlen, latency, _loaded, usage = res[:6]
    power = res[6] if len(res) > 6 else {}
    return general, ping, latency, usage, power


def snapshot():
    with _lock:
        return dict(_state)


def _row_from_status(s):
    st = s["status"]
    active_alerts = sorted(k.replace("alert_", "") for k, v in s["alerts"].items() if v)
    mb = lambda bps: round(bps / 1e6, 2) if bps is not None else None  # noqa: E731
    return (st.get("state"), st.get("pop_ping_latency_ms"), st.get("pop_ping_drop_rate"),
            mb(st.get("downlink_throughput_bps")), mb(st.get("uplink_throughput_bps")),
            st.get("fraction_obstructed"), 1 if st.get("currently_obstructed") else 0,
            1 if st.get("is_snr_above_noise_floor") else 0, st.get("uptime"), json.dumps(active_alerts))


def start(db, now):
    """Start polling threads. db is core.db (context manager), now is core.now."""
    if not ENABLED:
        return
    with db() as c:
        c.executescript(SCHEMA)

    def status_loop():
        while True:
            try:
                s = poll_status()
                with _lock:
                    _state.update(ok=True, error=None, last_ok=now(), **s)
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO starlink_samples VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                              (now(), *_row_from_status(s)))
            except Exception as e:  # noqa: BLE001
                with _lock:
                    _state.update(ok=False, error=f"{type(e).__name__}: {e}"[:300])
                _reset_context()
            time.sleep(30)

    def history_loop():
        time.sleep(int(os.environ.get("SL_HIST_DELAY","45")))
        while True:
            try:
                general, ping, latency, usage, power = poll_history(300)
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO starlink_hist VALUES(?,?,?,?,?,?,?,?,?,?)", (
                        now(), general.get("samples"), ping.get("total_ping_drop"), ping.get("count_full_ping_drop"),
                        ping.get("total_obstructed_ping_drop"), ping.get("count_unscheduled"),
                        usage.get("download_usage"), usage.get("upload_usage"),
                        latency.get("mean_all_ping_latency"), (power or {}).get("mean_power")))
            except Exception as e:  # noqa: BLE001
                print("starlink history error:", e, flush=True)
            time.sleep(300)

    for fn in (status_loop, history_loop):
        threading.Thread(target=fn, daemon=True).start()


def prune(db, cutoff):
    try:
        with db() as c:
            c.execute("DELETE FROM starlink_samples WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM starlink_hist WHERE ts < ?", (cutoff,))
    except Exception:  # noqa: BLE001
        pass


def history(db, now, hours):
    bucket = 60 if hours <= 6 else 300 if hours <= 48 else 1800
    since = now() - int(hours * 3600)
    with db() as c:
        samples = [dict(r) for r in c.execute(
            "SELECT (ts/?)*? b, AVG(latency_ms) latency_ms, MAX(drop_rate) drop_rate_max, AVG(drop_rate) drop_rate, "
            "AVG(down_mbps) down_mbps, AVG(up_mbps) up_mbps, MAX(obstructed_frac) obstructed_frac "
            "FROM starlink_samples WHERE ts > ? GROUP BY b ORDER BY b", (bucket, bucket, since))]
        hist = [dict(r) for r in c.execute("SELECT * FROM starlink_hist WHERE ts > ? ORDER BY ts", (since,))]
        states = [dict(r) for r in c.execute(
            "SELECT ts, state, drop_rate FROM starlink_samples WHERE ts > ? ORDER BY ts", (since,))]
    # outages: consecutive samples that are not CONNECTED or have 100 % ping drop
    outages, cur = [], None
    for r in states:
        bad = (r["state"] not in (None, "CONNECTED")) or (r["drop_rate"] or 0) >= 0.999
        if bad and cur is None:
            cur = {"start": r["ts"], "end": r["ts"], "state": r["state"]}
        elif bad:
            cur["end"] = r["ts"]
        elif cur is not None:
            outages.append(cur); cur = None
    if cur:
        outages.append(cur)
    totals = {
        "outage_s": sum(h["outage_s"] or 0 for h in hist),
        "obstructed_drop_s": round(sum(h["obstructed_drop_s"] or 0 for h in hist), 1),
        "drop_s": round(sum(h["drop_s"] or 0 for h in hist), 1),
        "down_gb": round(sum(h["down_bytes"] or 0 for h in hist) / 1e9, 2),
        "up_gb": round(sum(h["up_bytes"] or 0 for h in hist) / 1e9, 2),
        "covered_s": sum(h["samples"] or 0 for h in hist),
    }
    return {"bucket": bucket, "samples": samples, "hist": hist, "outages": outages[-50:], "totals": totals}
