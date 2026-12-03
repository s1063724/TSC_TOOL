"""MQTT connectivity parsers (feature C).

Four sources:

* `flood.log*`    — `[Flood Detected]` + `[Flood Recovery]` (paired).
* `disconnect.log*` — `[State Watchdog] ... resumed receiving data`.
* `vibration.log*`  — `AGV <ID>沒有找到震動值數據` warnings (per-AGV
                      missing-vibration signal; not a connection drop
                      but a firmware/config gap worth surfacing).
* `state-*.jsonl` — per-topic MQTT heartbeat; feeds message rate.
"""
import json
import re
from datetime import datetime


_TS_MS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[,.](\d{3,6})")


def _parse_ts(s):
    m = _TS_MS_RE.match(s)
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    us = int(m.group(2).ljust(6, "0")[:6])
    return dt.replace(microsecond=us)


_FLOOD_DETECT_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})-.*"
    r"\[Flood Detected\]\s+topic:\s+(?P<topic>[^,]+),\s+"
    r"(?P<n_msgs>\d+)\s+msgs\s+in\s+(?P<secs>[\d.]+)s,\s+unsubscribing for\s+(?P<cool>\d+)s"
)
_FLOOD_RECOVER_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})-.*"
    r"\[Flood Recovery\]\s+Resubscribed to topic:\s+(?P<topic>\S+)\s+\(attempt (?P<attempt>\d+)\)"
)
_WATCHDOG_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})-.*"
    r"\[State Watchdog\]\s+topic=(?P<topic>\S+)\s+(?P<action>resumed receiving data|stopped receiving)"
)
_MISSING_VIB_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})-.*"
    r"AGV\s+(?P<agv>[A-Za-z0-9_]+)沒有找到震動值數據"
)


def parse_flood_line(line):
    """Return dict for flood/recovery/watchdog line, or None."""
    m = _FLOOD_DETECT_RE.match(line)
    if m:
        return {
            "kind": "flood_detected",
            "ts": _parse_ts(m.group("ts")),
            "topic": m.group("topic").strip(),
            "n_msgs": int(m.group("n_msgs")),
            "burst_secs": float(m.group("secs")),
            "cooldown_secs": int(m.group("cool")),
        }
    m = _FLOOD_RECOVER_RE.match(line)
    if m:
        return {
            "kind": "flood_recovery",
            "ts": _parse_ts(m.group("ts")),
            "topic": m.group("topic"),
            "attempt": int(m.group("attempt")),
        }
    m = _WATCHDOG_RE.match(line)
    if m:
        return {
            "kind": "watchdog_" + ("resumed" if "resumed" in m.group("action") else "stopped"),
            "ts": _parse_ts(m.group("ts")),
            "topic": m.group("topic"),
        }
    return None


def parse_missing_vib_line(line):
    m = _MISSING_VIB_RE.match(line)
    if not m:
        return None
    return {
        "kind": "missing_vib",
        "ts": _parse_ts(m.group("ts")),
        "agv": m.group("agv"),
    }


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
    return {"ts": ts, "topic": topic}
