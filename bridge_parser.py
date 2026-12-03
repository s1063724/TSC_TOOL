"""Bridge log parser (feature: Bridge 分析).

Parse ALL acsbridge.log* message lines (not just R007 dispatch commands)
into events keyed by CMD_ID / ID_DESC / direction / target.

Line format:
    TS--[file]--[func]--[line:N]--[LVL]--[thread]--acsbridge <dir> <tgt>:{dict}
where
    <dir>  = '<<' (incoming) or '>>' (outgoing); acsbridge also writes
             '>>a' (alarm S007/S008) and '>>tr' (A015/A017) — reported as '>>'
    <tgt>  = 'mes' or 'mcs' (destination/source system)
    {dict} = Python dict repr with CMD, CMD_ID, TID, ID_DESC, MESSAGE,
             Result, Result_Code, Result_Message, ...
"""
import ast
import re
from datetime import datetime


_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3})")
# Suffix letters only count when followed by whitespace, so '>>mes:' still
# parses as direction '>>' + target 'mes'.
_ACS_LINE_RE = re.compile(r"acsbridge\s*(<<|>>)(?:[a-z]+(?=\s))?\s*(\w+)\s*:(\{.+\})\s*$")


def _parse_ts(line):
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


def parse_bridge_line(line):
    """Return dict for one acsbridge <<|>> line, or None.

    Keys: ts, direction ('<<' or '>>'), target ('mes'/'mcs'/...),
          cmd, cmd_id, id_desc, tid, result_code, result_message, message
          (message = original MESSAGE dict so callers can introspect fields
           specific to a particular CMD_ID, e.g. A020 CLIP check),
          raw_message (MESSAGE as sent — R007 / S017 carry a list),
          result (the reply's Result, e.g. A016 OK / PASS / NG)
    """
    ts = _parse_ts(line)
    if ts is None:
        return None
    m = _ACS_LINE_RE.search(line)
    if not m:
        return None
    d = _safe_eval(m.group(3))
    if not isinstance(d, dict):
        return None
    return {
        "ts": ts,
        "direction": m.group(1),
        "target": m.group(2),
        "cmd": d.get("CMD"),
        "cmd_id": d.get("CMD_ID"),
        "id_desc": d.get("ID_DESC"),
        "tid": d.get("TID"),
        "result_code": d.get("Result_Code"),
        "result_message": d.get("Result_Message"),
        "message": d.get("MESSAGE") if isinstance(d.get("MESSAGE"), dict) else None,
        "raw_message": d.get("MESSAGE"),
        "result": d.get("Result"),
    }
