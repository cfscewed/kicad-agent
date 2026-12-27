"""Pi 5 controller hardware telemetry: CPU temp, fan, input (PoE) voltage, PMIC power, throttling,
plus every hwmon / power_supply sensor the kernel exposes (PoE HAT drivers show up here)."""
import glob
import os
import re
import shutil
import subprocess
import threading
import time

SYS = os.environ.get("HUB_SYSFS", "/sys")          # override for testing
THROTTLE_BITS = {
    0: "Under-voltage now", 1: "ARM freq capped now", 2: "Throttled now", 3: "Soft temp limit now",
    16: "Under-voltage occurred", 17: "Freq capped occurred", 18: "Throttled occurred", 19: "Soft temp limit occurred",
}

_cache = {"ts": 0.0, "data": None}
_lock = threading.Lock()


def _read(path, cast=str):
    try:
        with open(path) as f:
            return cast(f.read().strip())
    except Exception:  # noqa: BLE001
        return None


def _vcgencmd(*args):
    exe = shutil.which("vcgencmd") or "/usr/bin/vcgencmd"
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return ""


def _hwmon():
    """Every hwmon device: temps (C), fans (RPM), pwm (%), voltages (V), currents (A), power (W)."""
    out = []
    for d in sorted(glob.glob(f"{SYS}/class/hwmon/hwmon*")):
        name = _read(f"{d}/name") or os.path.basename(d)
        readings = []
        for f in sorted(glob.glob(f"{d}/*_input")) + sorted(glob.glob(f"{d}/pwm[0-9]")):
            base = os.path.basename(f)
            val = _read(f, float)
            if val is None:
                continue
            label = _read(f"{d}/{base.split('_')[0]}_label") or base.replace("_input", "")
            if base.startswith("temp"):
                readings.append({"label": label, "value": round(val / 1000, 1), "unit": "°C"})
            elif base.startswith("fan"):
                readings.append({"label": label, "value": int(val), "unit": "RPM"})
            elif base.startswith("pwm"):
                readings.append({"label": label, "value": round(val / 255 * 100), "unit": "%"})
            elif base.startswith("in"):
                readings.append({"label": label, "value": round(val / 1000, 3), "unit": "V"})
            elif base.startswith("curr"):
                readings.append({"label": label, "value": round(val / 1000, 3), "unit": "A"})
            elif base.startswith("power"):
                readings.append({"label": label, "value": round(val / 1e6, 2), "unit": "W"})
        if readings:
            out.append({"name": name, "readings": readings})
    return out


def _power_supplies():
    """power_supply class - e.g. the PoE+ HAT driver exposes rpi-poe here."""
    out = []
    for d in sorted(glob.glob(f"{SYS}/class/power_supply/*")):
        r = {"name": os.path.basename(d)}
        for key, div, unit in (("voltage_now", 1e6, "V"), ("current_now", 1e6, "A"), ("power_now", 1e6, "W"),
                               ("current_max", 1e6, "A"), ("online", 1, "")):
            v = _read(f"{d}/{key}", float)
            if v is not None:
                r[key] = {"value": round(v / div, 3), "unit": unit}
        if len(r) > 1:
            out.append(r)
    return out


_PMIC = re.compile(r"^\s*(\S+?)_([AV])\s+(?:current|volt)\(\d+\)=([\d.]+)[AV]", re.M)


def _pmic():
    """Pi 5 PMIC rails: input voltage (EXT5V) and estimated SoC/board power (sum of V*I per rail)."""
    raw = _vcgencmd("pmic_read_adc")
    amps, volts = {}, {}
    for rail, kind, val in _PMIC.findall(raw):
        (amps if kind == "A" else volts)[rail] = float(val)
    power = sum(amps[r] * volts[r] for r in amps if r in volts)
    return {
        "input_v": volts.get("EXT5V"),
        "power_w": round(power, 2) if amps else None,
        "rails": sorted(({"rail": r, "v": volts.get(r), "a": amps.get(r),
                          "w": round(amps[r] * volts[r], 3) if r in volts else None} for r in amps),
                        key=lambda x: -(x["w"] or 0)),
    }


def _fan(hwmon):
    rpm = pct = None
    for dev in hwmon:
        if "fan" in dev["name"].lower() or any(r["unit"] == "RPM" for r in dev["readings"]):
            for r in dev["readings"]:
                if r["unit"] == "RPM" and rpm is None:
                    rpm = r["value"]
                if r["unit"] == "%" and pct is None:
                    pct = r["value"]
    level = maxlvl = None
    for cd in glob.glob(f"{SYS}/class/thermal/cooling_device*"):
        if "fan" in (_read(f"{cd}/type") or ""):
            level, maxlvl = _read(f"{cd}/cur_state", int), _read(f"{cd}/max_state", int)
    return {"rpm": rpm, "pwm_pct": pct, "level": level, "max_level": maxlvl}


def _throttled():
    m = re.search(r"0x([0-9a-fA-F]+)", _vcgencmd("get_throttled"))
    if not m:
        return {"raw": None, "flags": [], "now": False, "ever": False}
    v = int(m.group(1), 16)
    flags = [txt for bit, txt in THROTTLE_BITS.items() if v & (1 << bit)]
    return {"raw": hex(v), "flags": flags, "now": bool(v & 0xF), "ever": bool(v & 0xF0000)}


def snapshot(max_age=5.0):
    """Current readings (cached a few seconds so page refreshes don't hammer vcgencmd)."""
    with _lock:
        if _cache["data"] and time.time() - _cache["ts"] < max_age:
            return _cache["data"]
        hwmon = _hwmon()
        temp = _read(f"{SYS}/class/thermal/thermal_zone0/temp", int)
        clk = re.search(r"=(\d+)", _vcgencmd("measure_clock", "arm"))
        data = {
            "cpu_temp_c": round(temp / 1000, 1) if temp is not None else None,
            "arm_mhz": round(int(clk.group(1)) / 1e6) if clk else None,
            "fan": _fan(hwmon),
            "pmic": _pmic(),
            "throttled": _throttled(),
            "hwmon": hwmon,
            "power_supply": _power_supplies(),
            "model": (_read("/proc/device-tree/model") or "").strip("\x00"),
        }
        _cache.update(ts=time.time(), data=data)
        return data


def sample_row(s):
    """Flatten a snapshot into one history row."""
    return {
        "temp_c": s["cpu_temp_c"], "fan_rpm": s["fan"]["rpm"], "fan_pct": s["fan"]["pwm_pct"],
        "input_v": s["pmic"]["input_v"], "power_w": s["pmic"]["power_w"], "arm_mhz": s["arm_mhz"],
        "throttled": int(s["throttled"]["raw"], 16) if s["throttled"]["raw"] else None,
    }
