"""System / error log parsers (feature E).

Four sources, four line shapes:

* `error.log*` — pipe-format Python exceptions. Message body carries the
  actual source location as `File "path", line N, in func: [Type] msg`.
* `db-error3000/3030.log` — SQLAlchemy `[TS] [LEVEL] [...] : Error Code ...`.
  Only the first line of each record is parsed; the SQL / parameters
  lines that follow are ignored.
* `backup_cron.log` — cron stdout, mix of `  adding: <file>` (zip output)
  and `/bin/sh: ...: Permission denied` (cron misfired).
* `put_log_to_sftp.log*` — `TS [LEVEL] [TAG] ...` where TAG ∈ {MKDIR, PUT}
  gives us upload activity.
"""
import re
from datetime import datetime


# ---------- error.log ---------------------------------------------------

_ERR_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})--"
    r"\[(?P<logger_file>[^\]]+)\]--"
    r"\[(?P<logger_func>[^\]]+)\]--"
    r"\[line:\d+\]--"
    r"\[(?P<level>[^\]]+)\]--"
    r"\[(?P<thread>[^\]]+)\]--"
    r"(?P<msg>.*)$"
)

# Inside message: File "path", line N, in func: [ExceptionType] message
_ERR_MSG_RE = re.compile(
    r'File\s+"(?P<src>[^"]+)",\s+line\s+(?P<src_line>\d+),\s+in\s+(?P<src_func>\w+):\s+'
    r"\[(?P<etype>[A-Za-z_][A-Za-z_0-9]*)\]\s*(?P<emsg>.*)$"
)


def _parse_ts(s):
    dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    return dt.replace(microsecond=int(s[20:23]) * 1000)


def parse_error_line(line):
    m = _ERR_LINE_RE.match(line)
    if not m:
        return None
    msg = m.group("msg")
    body = _ERR_MSG_RE.search(msg)
    src_file = None
    src_func = None
    src_line = None
    etype = None
    emsg = msg
    if body:
        src_file = body.group("src").split("/")[-1]
        src_func = body.group("src_func")
        src_line = int(body.group("src_line"))
        etype = body.group("etype")
        emsg = body.group("emsg").strip()
    return {
        "ts": _parse_ts(m.group("ts")),
        "level": m.group("level"),
        "thread": m.group("thread"),
        "logger_file": m.group("logger_file"),
        "logger_func": m.group("logger_func"),
        "src_file": src_file,
        "src_func": src_func,
        "src_line": src_line,
        "exception_type": etype or "Unknown",
        "exception_msg": emsg,
    }


# ---------- db-error*.log -----------------------------------------------

_DB_ERR_RE = re.compile(
    r"^\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\]\s+"
    r"\[(?P<level>[A-Z]+)\]\s+"
    r"\[(?P<user1>[^\]]+)\]\s+"
    r"\[(?P<user2>[^\]]+)\]\s+"
    r"\[(?P<version>[^\]]+)\]:\s+"
    r"Error Code `(?P<code>[A-Za-z_]+)`\s+"
    r"occurs during retrying function `(?P<func>[A-Za-z_0-9]+)`,\s+"
    r"Error Message:\s*(?P<msg>.+)$"
)

_DB_MSGCODE_RE = re.compile(r"\((?P<db>[A-Za-z_.]+)\)\s+\((?P<num>\d+),\s*'(?P<txt>[^']+)'")


def parse_db_error_line(line, source_name=""):
    """Return event dict for the *first* line of each DB error record."""
    m = _DB_ERR_RE.match(line)
    if not m:
        return None
    detail = _DB_MSGCODE_RE.search(m.group("msg"))
    return {
        "ts": _parse_ts(m.group("ts")),
        "level": m.group("level"),
        "code": m.group("code"),
        "function": m.group("func"),
        "db_class": detail.group("db") if detail else "",
        "db_errno": int(detail.group("num")) if detail else None,
        "db_msg": detail.group("txt") if detail else m.group("msg")[:160],
        "source_file": source_name,
    }


# ---------- backup_cron.log --------------------------------------------

_BACKUP_ADD_RE = re.compile(r"^\s*adding:\s+(?P<path>\S+)")
_BACKUP_ERR_RE = re.compile(r"(Permission denied|No such file|cannot|error)", re.IGNORECASE)
_BACKUP_DATE_RE = re.compile(r"_(\d{8})\d{6}/")   # ..._20260604030001/...


def parse_backup_line(line):
    """Return ('add', run_date) / ('err', msg) / None."""
    m = _BACKUP_ADD_RE.match(line)
    if m:
        run = _BACKUP_DATE_RE.search(m.group("path"))
        run_date = run.group(1) if run else None  # 20260604 → 2026-06-04
        if run_date:
            run_date = f"{run_date[:4]}-{run_date[4:6]}-{run_date[6:8]}"
        return ("add", run_date)
    if _BACKUP_ERR_RE.search(line):
        return ("err", line.strip()[:200])
    return None


# ---------- put_log_to_sftp.log* ---------------------------------------

_SFTP_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+"
    r"\[(?P<level>[A-Z]+)\]\s+"
    r"(?:\[(?P<tag>[A-Z]+)\]\s+)?"
    r"(?P<rest>.*)$"
)


def parse_sftp_line(line):
    """Return event dict or None. `tag` is 'MKDIR' / 'PUT' when present."""
    m = _SFTP_RE.match(line)
    if not m:
        return None
    return {
        "ts": _parse_ts(m.group("ts")),
        "level": m.group("level"),
        "tag": m.group("tag"),  # None if no [TAG]
        "msg": m.group("rest").strip(),
    }
