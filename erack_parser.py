"""Erack API log parsers (feature D).

Two sources feed the analytics:

* `erack_api_logger.log*` — the `tool.py` helper logs each API call as
  `完整 URL: <url>` then `狀態碼: <code>` on the next line (same thread,
  ms apart). We correlate them into one event via a per-thread pending buffer.

* `error.log*` — `requests` ConnectTimeout / connection error stack traces
  land here (not in the api logger). We match the URL + error type.
"""
import re
from datetime import datetime


_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})--"
    r"\[(?P<file>[^\]]+)\]--"
    r"\[(?P<func>[^\]]+)\]--"
    r"\[line:\d+\]--"
    r"\[(?P<level>[^\]]+)\]--"
    r"\[(?P<thread>[^\]]+)\]--"
    r"(?P<msg>.*)$"
)


def _parse_ts(s):
    dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    return dt.replace(microsecond=int(s[20:23]) * 1000)


def _url_parts(url):
    """(host, port, path, unit) from http://host:port/path?Unit=X"""
    m = re.match(r"https?://([^:/]+)(?::(\d+))?(/[^?]*)?(?:\?(.*))?$", url)
    if not m:
        return url, None, "", None
    host = m.group(1)
    port = int(m.group(2)) if m.group(2) else None
    path = m.group(3) or "/"
    query = m.group(4) or ""
    unit = None
    for kv in query.split("&"):
        if kv.startswith("Unit="):
            unit = kv[5:]
            break
    return host, port, path, unit


class ErackApiState:
    """Track pending URL per thread to pair with the next 狀態碼 line."""

    def __init__(self):
        self.pending = {}


def parse_erack_api_line(line, state):
    """Return an event dict on `狀態碼: N` lines; else None. Mutates state."""
    m = _LINE_RE.match(line)
    if not m:
        return None
    msg = m.group("msg").strip()
    thread = m.group("thread")

    if msg.startswith("完整 URL:"):
        url = msg[len("完整 URL:"):].strip()
        state.pending[thread] = {
            "url": url,
            "ts": _parse_ts(m.group("ts")),
            "func": m.group("func"),
        }
        return None

    if msg.startswith("狀態碼:"):
        try:
            status = int(msg[len("狀態碼:"):].strip())
        except ValueError:
            return None
        prev = state.pending.pop(thread, None)
        if not prev:
            return None
        host, port, path, unit = _url_parts(prev["url"])
        return {
            "kind": "api_call",
            "ts": _parse_ts(m.group("ts")),
            "start_ts": prev["ts"],
            "thread": thread,
            "url": prev["url"],
            "host": host,
            "port": port,
            "path": path,
            "unit": unit,
            "status": status,
            "function": prev["func"],
            "success": status == 200,
        }
    return None


_ERR_URL_RE = re.compile(r"host='([^']+)',\s*port=(\d+)\).*?url:\s*(\S+)")
_ERR_TYPE_RE = re.compile(r"\[(\w+(?:Timeout|Error|Exception))\]")


def parse_error_line(line):
    """Return a failure event dict if the line references a :6060 API host."""
    m = _LINE_RE.match(line)
    if not m:
        return None
    msg = m.group("msg")
    um = _ERR_URL_RE.search(msg)
    if not um:
        return None
    host, port, path = um.group(1), int(um.group(2)), um.group(3).rstrip(")")
    et = _ERR_TYPE_RE.search(msg)
    err_type = et.group(1) if et else "Unknown"
    return {
        "kind": "api_error",
        "ts": _parse_ts(m.group("ts")),
        "thread": m.group("thread"),
        "host": host,
        "port": port,
        "path": path,
        "url": f"http://{host}:{port}{path}",
        "unit": None,
        "status": None,
        "function": m.group("func"),
        "error_type": err_type,
        "success": False,
    }
