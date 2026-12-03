#!/usr/bin/env python3
"""Ingest MCS dispatch pipeline logs into DB.

Scans log/ for rotated acsbridge / tsc / Gyro_tsc files, extracts
R007 dispatch commands, the S6F11 event stream, and per-command
allowed AGV candidate lists. Resumable via log_ingest_state.

Manual run:   python3 dispatch_ingest.py
Cron sample:  */5 * * * * cd /home/mcsadmin/TSC_TOOL && \
              python3 dispatch_ingest.py >> log/dispatch_ingest.log 2>&1
"""
import ast
import configparser
import glob
import os
import re
import sys
from datetime import datetime

import pymysql

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "log")
CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")

_cfg = configparser.ConfigParser()
_cfg.read(CONFIG_PATH)
DB = {
    "host": _cfg.get("db", "host"),
    "port": _cfg.getint("db", "port"),
    "user": _cfg.get("db", "user"),
    "password": _cfg.get("db", "password"),
    "database": _cfg.get("db", "database"),
    "charset": "utf8mb4",
    "autocommit": False,
    "cursorclass": pymysql.cursors.DictCursor,
}

CHUNK = 2000

_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3})")


def parse_ts(line):
    m = _TS_RE.match(line)
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    return dt.replace(microsecond=int(m.group(2)) * 1000)


def _safe_eval(payload):
    try:
        return ast.literal_eval(payload)
    except Exception:
        return None


# ---------- acsbridge: R007 dispatch requests ----------

_ACS_MES_RE = re.compile(r"acsbridge << mes:(\{.+\})\s*$")


def parse_acsbridge_line(line):
    ts = parse_ts(line)
    if ts is None:
        return None, None
    m = _ACS_MES_RE.search(line)
    if not m:
        return None, None
    d = _safe_eval(m.group(1))
    if not isinstance(d, dict):
        return None, None
    if d.get("CMD") != "ROBOT" or d.get("CMD_ID") != "R007":
        return None, None
    msgs = d.get("MESSAGE") or []
    if not isinstance(msgs, list) or not msgs or not isinstance(msgs[0], dict):
        return None, None
    m0 = msgs[0]
    cids = m0.get("CARRIERID") or []
    ev = {
        "command_id": str(m0.get("TRANSID") or d.get("TID") or ""),
        "event_type": "r007_received",
        "ts": ts,
        "source_port": m0.get("SOURCEPORT"),
        "dest_port": m0.get("DESTPORT"),
        "carrier_id": cids[0] if cids else None,
        "carrier_type": m0.get("TYPE"),
        "priority": m0.get("PRIORITY"),
    }
    allow = []
    for a in (m0.get("ALLOW_AGV") or []):
        if isinstance(a, dict) and a.get("AGV_ID"):
            allow.append((ev["command_id"], str(a["AGV_ID"]), ts))
    return ev, allow


# ---------- tsc.log: S6F11 event stream ----------

_TSC_EVENT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}.*"
    r"secsgem_gemHandler_callback_S6F11\]:([A-Za-z]+\d*):\s*(\{.+\})\s*$"
)
_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")


def _snake(name):
    return _CAMEL_RE.sub("_", name).lower()


_SRC_EVENTS = {"vehicle_acquire_started", "vehicle_acquire_completed",
               "tr_load_req", "eq_load_complete"}
_DST_EVENTS = {"vehicle_deposit_started", "vehicle_deposit_completed",
               "tr_un_load_req", "eq_unload_complete"}


def parse_tsc_line(line):
    ts = parse_ts(line)
    if ts is None:
        return []
    m = _TSC_EVENT_RE.match(line)
    if not m:
        return []
    raw_name, payload = m.group(1), m.group(2)
    d = _safe_eval(payload)
    if not isinstance(d, dict):
        return []

    alarm_id = None
    m_alarm = re.match(r"^(AlarmSet|AlarmClear)(\d+)$", raw_name)
    if m_alarm:
        ev_name = _snake(m_alarm.group(1))
        alarm_id = int(m_alarm.group(2))
    else:
        ev_name = _snake(raw_name)

    port_id = d.get("PortID")
    carrier = d.get("CarrierID")
    if isinstance(carrier, list):
        carrier = carrier[0] if carrier else None

    common = {
        "event_type": ev_name,
        "ts": ts,
        "source_port": port_id if ev_name in _SRC_EVENTS else None,
        "dest_port": port_id if ev_name in _DST_EVENTS else None,
        "carrier_id": carrier,
        "vehicle_id": d.get("VehicleID") or d.get("UnitID"),
        "alarm_id": alarm_id,
        "alarm_level": d.get("Level"),
        "alarm_sub_code": d.get("SubCode"),
    }

    if raw_name == "VehicleAssigned" and isinstance(d.get("CommandIDList"), list):
        return [dict(common, command_id=str(cid)) for cid in d["CommandIDList"]]

    cmd = d.get("CommandID") or d.get("TransferID") or ""
    # TransferCompleted uses CommandInfo=[cmd_id, ...] instead of CommandID.
    if not cmd:
        ci = d.get("CommandInfo")
        if isinstance(ci, list) and ci:
            cmd = ci[0]
    return [dict(common, command_id=str(cmd))]


# ---------- Gyro_tsc.log: TSC-side allowed vehicle candidate list ----------

_GYRO_ALLOW_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} \[tsc\.py\] \[INFO\]: "
    r"allowed vehicle for command (\d+):(\[.+\])\s*$"
)


def parse_gyro_tsc_line(line):
    ts = parse_ts(line)
    if ts is None:
        return []
    m = _GYRO_ALLOW_RE.match(line)
    if not m:
        return []
    lst = _safe_eval(m.group(2))
    if not isinstance(lst, list):
        return []
    cid = m.group(1)
    return [(cid, str(a), ts) for a in lst if a]


# ---------- file walker + DB writer ----------

# glob pattern → parser kind. Order matters: Gyro_tsc must match before tsc.
FILE_KINDS = [
    ("Gyro_tsc.log*", "gyro_tsc"),
    ("acsbridge.log*", "acsbridge"),
    ("tsc.log*", "tsc"),
]


def discover_files():
    seen = set()
    for pat, kind in FILE_KINDS:
        for p in sorted(glob.glob(os.path.join(LOG_DIR, pat))):
            if p in seen:
                continue
            seen.add(p)
            yield (os.path.basename(p), p, kind)


EVT_COLS = [
    "command_id", "event_type", "ts", "source_port", "dest_port",
    "carrier_id", "carrier_type", "priority", "zone_id", "sub_zone",
    "vehicle_id", "alarm_id", "alarm_level", "alarm_sub_code",
]
EVT_SQL = (
    "INSERT IGNORE INTO dispatch_events ("
    + ",".join(EVT_COLS + ["source_file"])
    + ") VALUES ("
    + ",".join(["%s"] * (len(EVT_COLS) + 1))
    + ")"
)

ALLOW_SQL = (
    "INSERT IGNORE INTO dispatch_allowed_agv "
    "(command_id, vehicle_id, ts, source_file) VALUES (%s,%s,%s,%s)"
)


def _flush_events(cur, evts, fname):
    if not evts:
        return 0
    rows = [tuple(e.get(c) for c in EVT_COLS) + (fname,) for e in evts]
    cur.executemany(EVT_SQL, rows)
    return len(rows)


def _flush_allow(cur, allows, fname):
    if not allows:
        return 0
    rows = [(cid, agv, ts, fname) for (cid, agv, ts) in allows]
    cur.executemany(ALLOW_SQL, rows)
    return len(rows)


def get_state(cur, fname):
    cur.execute(
        "SELECT file_size, last_offset FROM log_ingest_state WHERE source_file=%s",
        (fname,),
    )
    return cur.fetchone()


def upsert_state(cur, fname, fsize, mtime, offset, added, status):
    cur.execute(
        "INSERT INTO log_ingest_state "
        "(source_file, file_size, file_mtime, last_offset, rows_ingested, status) "
        "VALUES (%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE file_size=VALUES(file_size), "
        "file_mtime=VALUES(file_mtime), last_offset=VALUES(last_offset), "
        "rows_ingested=rows_ingested+VALUES(rows_ingested), status=VALUES(status)",
        (fname, fsize, mtime, offset, added, status),
    )


def ingest_file(cur, fname, path, kind):
    st = os.stat(path)
    fsize = st.st_size
    mtime = datetime.fromtimestamp(st.st_mtime)
    state = get_state(cur, fname)
    offset = state["last_offset"] if state else 0
    if state and fsize < state["file_size"]:
        offset = 0
    if fsize == offset:
        return 0

    evts, allows = [], []
    n_inserted = 0
    with open(path, "rb") as f:
        f.seek(offset)
        while True:
            raw = f.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace")
            if kind == "acsbridge":
                ev, allow = parse_acsbridge_line(line)
                if ev:
                    evts.append(ev)
                if allow:
                    allows.extend(allow)
            elif kind == "tsc":
                evts.extend(parse_tsc_line(line))
            elif kind == "gyro_tsc":
                allows.extend(parse_gyro_tsc_line(line))
            if len(evts) >= CHUNK:
                n_inserted += _flush_events(cur, evts, fname)
                evts = []
            if len(allows) >= CHUNK:
                n_inserted += _flush_allow(cur, allows, fname)
                allows = []
        new_offset = f.tell()

    n_inserted += _flush_events(cur, evts, fname)
    n_inserted += _flush_allow(cur, allows, fname)
    upsert_state(cur, fname, fsize, mtime, new_offset, n_inserted, "ok")
    return n_inserted


def main():
    conn = pymysql.connect(**DB)
    total = 0
    try:
        with conn.cursor() as cur:
            for fname, path, kind in discover_files():
                try:
                    n = ingest_file(cur, fname, path, kind)
                    conn.commit()
                    if n:
                        print(f"[{kind:9s}] {fname} +{n}")
                    total += n
                except Exception as e:
                    conn.rollback()
                    print(f"[{kind:9s}] {fname} ERROR: {e}", file=sys.stderr)
        print(f"total {total} rows ingested")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
