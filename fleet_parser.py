"""Fleet-health parsers (feature A).

Three sources yield the same shape of event {ts, robot, wheel_mileage,
vibration}:

* `ASEK-*.jsonl`  — cleanest; one JSON object per line, keyed by robot_str.
* `A010.log*`     — server-side aggregation; Python-dict repr per line,
                    keyed by AGV_ID (e.g. MG502).
* `state-*.jsonl` — MQTT topic heartbeat only (no wheel/vibration payload);
                    still useful for per-topic online rate.
"""
import ast
import json
import re
from datetime import datetime


_TS_MS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[,.](\d{3,6})")


def _parse_ts(s):
    m = _TS_MS_RE.match(s)
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    frac = m.group(2)
    # normalize to microseconds
    us = int(frac.ljust(6, "0")[:6])
    return dt.replace(microsecond=us)


def _normalize_wheel(wm):
    """Return dict with fl/fr/rl/rr/center/today keys, or None if empty."""
    if not isinstance(wm, dict) or not wm:
        return None
    return {
        "fl": wm.get("wheel_fl_m"),
        "fr": wm.get("wheel_fr_m"),
        "rl": wm.get("wheel_rl_m"),
        "rr": wm.get("wheel_rr_m"),
        "center": wm.get("center_total_m"),
        "today": wm.get("today_m"),
    }


def _normalize_vibration(vs):
    """Return dict with x/y/z if any front_vibration entry found, else None."""
    if not isinstance(vs, list):
        return None
    for v in vs:
        if isinstance(v, dict) and v.get("name") == "front_vibration":
            return {"x": v.get("x"), "y": v.get("y"), "z": v.get("z")}
    return None


# ---------- ASEK-*.jsonl ----------

def parse_asek_line(line):
    line = line.strip()
    if not line:
        return None
    try:
        d = json.loads(line)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    ts = _parse_ts(d.get("timestamp", ""))
    if ts is None:
        return None
    return {
        "ts": ts,
        "robot": d.get("robot") or "?",
        "agv_id": None,
        "wheel": _normalize_wheel(d.get("wheel_mileage")),
        "vibration": _normalize_vibration(d.get("vibration")),
        "order_id": d.get("orderId"),
    }


# ---------- A010.log ----------

# 2026-09-24 16:28:35,001-[save_mqtt_message]-[line:216]-[DEBUG]-[StateWorker-0]:
#   [Cache Save] AGV_ID: MG502, wheel_mileage: {...}, vibration_values: [...]
_A010_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})-"
    r"\[[^\]]*\]-\[line:\d+\]-\[[^\]]*\]-\[[^\]]*\]:\s*"
    r"\[Cache Save\]\s+AGV_ID:\s+(?P<agv>[A-Za-z0-9_]+),\s+"
    r"wheel_mileage:\s+(?P<wheel>\{[^}]*\}|\[\]),\s+"
    r"vibration_values:\s+(?P<vib>\[[^\]]*\])"
)


def parse_a010_line(line):
    m = _A010_RE.search(line)
    if not m:
        return None
    ts = _parse_ts(m.group("ts"))
    if ts is None:
        return None
    try:
        wm = ast.literal_eval(m.group("wheel"))
    except Exception:
        wm = None
    try:
        vs = ast.literal_eval(m.group("vib"))
    except Exception:
        vs = None
    return {
        "ts": ts,
        "robot": None,
        "agv_id": m.group("agv"),
        "wheel": _normalize_wheel(wm) if isinstance(wm, dict) else None,
        "vibration": _normalize_vibration(vs),
        "order_id": None,
    }


# ---------- state-*.jsonl (heartbeat only) ----------

def parse_state_jsonl_line(line):
    line = line.strip()
    if not line:
        return None
    try:
        d = json.loads(line)
    except Exception:
        return None
    ts = _parse_ts(d.get("ts", ""))
    topic = d.get("topic", "")
    if ts is None or not topic:
        return None
    # topic like 'ASEK-AMRA04STR-L4M1-001/state'
    robot = topic.split("/", 1)[0] if "/" in topic else topic
    return {"ts": ts, "robot": robot, "topic": topic}
