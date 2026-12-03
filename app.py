#!/usr/bin/env python3
"""Flask backend for TSC TOOL.

Serves index.html and provides a small settings key-value API
(currently storing the shared exclude-devices list).
Config in config.ini (chmod 600).
"""
import configparser
import os
import re
import shutil
import time
import uuid
from datetime import datetime

import pymysql
from flask import Flask, jsonify, redirect, render_template, request, send_file, send_from_directory
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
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
    "autocommit": True,
    "cursorclass": pymysql.cursors.DictCursor,
}
SERVER_HOST = _cfg.get("server", "host", fallback="0.0.0.0")
SERVER_PORT = _cfg.getint("server", "port", fallback=9000)

app = Flask(__name__, template_folder=TEMPLATES_DIR, static_folder=None)
# Jinja2 defaults to caching compiled templates in production; enable auto-reload
# so template edits show up without a service restart.
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True
# Per-request upload cap. Very large log directories (e.g. 2GB+ A010.log
# rotations) are chunked client-side into batches under this limit.
app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024  # 300 MB / request


# ---------- shared log session (uploaded once, consumed by all pages) ----------

SESSION_ROOT = "/tmp/tsc_tool_sessions"
SESSION_TTL_SECS = 14 * 24 * 3600   # 14 days
SESSION_COOKIE = "tsc_session"
SESSION_WARN_BYTES = 4 * 1024 ** 3   # 4 GB — soft nudge to clean up
SESSION_HARD_BYTES = 5 * 1024 ** 3   # 5 GB — reject further uploads
_SID_RE = re.compile(r"^[0-9a-f]{16,32}$")
LOG_ORIGINS = ("site", "local")   # 現場 / 本地 — stored as sub-dirs
LOG_ORIGIN_DEFAULT = "site"

# Feature grouping — a single filename maps to exactly one "kind";
# multiple kinds group into a "feature" (matches the B/D/E/F/A/C plan).
LOG_KIND_PATTERNS = [
    ("acsbridge",    r"^acsbridge\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("tsc",          r"^tsc\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("gyro_tsc",     r"^Gyro_tsc\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("action",       r"^action_logger( ?\(\d+\))?\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("mythread",     r"^mythread\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("erack_api",    r"^erack_api_logger\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("error",        r"^error\.log(\.\d{4}-\d{2}-\d{2}(_\d{2}-\d{2})?)?$"),
    ("server_error", r"^server-error\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("db_error",     r"^db-error\d+\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("backup_cron",  r"^backup_cron\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("sftp",         r"^put_log_to_sftp\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("settings",     r"^\w+Settings\.txt$"),
    ("cache",        r"^A010\.log(\.\d{4}-\d{2}-\d{2}(_\d+)?)?$"),
    ("vibration",    r"^vibration\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("state_stream", r"^state-\d{4}-\d{2}-\d{2}\.jsonl$"),
    ("robot_state",  r"^ASEK-.*\.jsonl$"),
    ("flood",        r"^flood\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("disconnect",   r"^disconnect\.log(\.\d{4}-\d{2}-\d{2})?$"),
    ("output_ui",    r"^output\d+\.log(\.\d{4}-\d{2}-\d{2})?$"),
]
_LOG_KIND_MATCH = [(k, re.compile(p)) for k, p in LOG_KIND_PATTERNS]

LOG_FEATURES = [
    ("dispatch", "派令流量 (B)",     ["acsbridge", "tsc", "gyro_tsc", "action", "mythread"]),
    ("erack",    "Erack API (D)",    ["erack_api"]),
    ("system",   "系統 / 錯誤 (E)", ["error", "server_error", "db_error", "backup_cron", "sftp"]),
    ("settings", "設定快照 (F)",     ["settings"]),
    ("fleet",    "車隊健康 (A)",    ["cache", "vibration", "state_stream", "robot_state"]),
    ("mqtt",     "MQTT 連線 (C)",   ["flood", "disconnect"]),
    ("ui_stats", "TSC UI log",       ["output_ui"]),
]
_KIND_TO_FEATURE = {k: feat for feat, _, kinds in LOG_FEATURES for k in kinds}


def _classify_kind(name):
    for k, pat in _LOG_KIND_MATCH:
        if pat.match(name):
            return k
    return "unknown"


def _feature_of(kind):
    return _KIND_TO_FEATURE.get(kind, "unknown")


def _sweep_stale_sessions():
    """Remove session dirs older than TTL. Called opportunistically."""
    if not os.path.isdir(SESSION_ROOT):
        return
    now = time.time()
    for name in os.listdir(SESSION_ROOT):
        p = os.path.join(SESSION_ROOT, name)
        try:
            if os.path.isdir(p) and (now - os.stat(p).st_mtime) > SESSION_TTL_SECS:
                shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass


def _session_dir(sid, create=False):
    p = os.path.join(SESSION_ROOT, sid)
    if create:
        os.makedirs(p, exist_ok=True)
    return p


def _origin_dir(sid, origin, create=False):
    if origin not in LOG_ORIGINS:
        origin = LOG_ORIGIN_DEFAULT
    p = os.path.join(_session_dir(sid, create=create), origin)
    if create:
        os.makedirs(p, exist_ok=True)
    return p


def _migrate_legacy_session(sid):
    """Move loose files at <session>/ into <session>/site/ so the pre-origin
    layout keeps working after this change. One-shot per session."""
    d = _session_dir(sid)
    if not os.path.isdir(d):
        return
    loose = [n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n))]
    if not loose:
        return
    site_dir = os.path.join(d, "site")
    os.makedirs(site_dir, exist_ok=True)
    for n in loose:
        src = os.path.join(d, n)
        dst = os.path.join(site_dir, n)
        try:
            os.rename(src, dst)
        except OSError:
            pass


def _iter_session_files(sid, origin=None):
    """Yield (name, kind, absolute_path, origin) across all origin dirs.
    Pass origin='site' or 'local' to filter."""
    d = _session_dir(sid)
    if not os.path.isdir(d):
        return
    origins = (origin,) if origin in LOG_ORIGINS else LOG_ORIGINS
    for o in origins:
        odir = os.path.join(d, o)
        if not os.path.isdir(odir):
            continue
        for name in sorted(os.listdir(odir)):
            p = os.path.join(odir, name)
            if os.path.isfile(p):
                yield (name, _classify_kind(name), p, o)


def _current_session_id():
    sid = request.cookies.get(SESSION_COOKIE)
    if sid and _SID_RE.match(sid):
        return sid
    return None


def _new_session_id():
    return uuid.uuid4().hex[:24]


def _session_files_by_feature(sid):
    """Return {feature: [{name, kind, size, origin}]} for the session.
    Runs the legacy migration on first touch."""
    _migrate_legacy_session(sid)
    out = {feat: [] for feat, _, _ in LOG_FEATURES}
    out["unknown"] = []
    for name, kind, path, origin in _iter_session_files(sid):
        feat = _feature_of(kind)
        try:
            size = os.stat(path).st_size
        except Exception:
            size = 0
        out.setdefault(feat, []).append({
            "name": name, "kind": kind, "size": size, "origin": origin,
        })
    return out


def _session_summary(sid):
    """Total files, bytes, feature breakdown + per-origin totals."""
    grouped = _session_files_by_feature(sid)
    total_files = 0
    total_bytes = 0
    counts = {}
    per_origin = {o: {"files": 0, "bytes": 0} for o in LOG_ORIGINS}
    for feat, files in grouped.items():
        counts[feat] = len(files)
        total_files += len(files)
        for f in files:
            total_bytes += f["size"]
            o = f.get("origin") or LOG_ORIGIN_DEFAULT
            slot = per_origin.setdefault(o, {"files": 0, "bytes": 0})
            slot["files"] += 1
            slot["bytes"] += f["size"]
    return {
        "session_id": sid,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "counts": counts,
        "features": grouped,
        "ttl_secs": SESSION_TTL_SECS,
        "warn_bytes": SESSION_WARN_BYTES,
        "hard_bytes": SESSION_HARD_BYTES,
        "origins": per_origin,
    }


def db():
    return pymysql.connect(**DB)


# ---------- pages (Jinja templates) ----------

def parse_changelog(path, limit=4):
    """Parse CHANGELOG.md into a list of {version, entries: [{kind, text}]} dicts."""
    out = []
    if not os.path.isfile(path):
        return out
    current = None
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip()
            m = re.match(r"^##\s+(v[\d.]+)(?:\s+—\s+(.+))?", line)
            if m:
                if current:
                    out.append(current)
                    if len(out) >= limit:
                        return out
                current = {"version": m.group(1), "note": (m.group(2) or "").strip(), "entries": []}
                continue
            if current is None:
                continue
            m2 = re.match(r"^\*\s+\*\*(\w+):\*\*\s+(.+)$", line)
            if m2:
                text = m2.group(2)
                # Convert markdown `code` and **bold** to HTML for safe rendering
                text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
                text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
                current["entries"].append({"kind": m2.group(1), "text": text})
    if current and len(out) < limit:
        out.append(current)
    return out


def read_exclude_devices():
    try:
        conn = db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT `value`, updated_at FROM settings WHERE `name` = %s",
                ("exclude_devices",),
            )
            row = cur.fetchone()
        conn.close()
        if not row:
            return {"value": "", "updated_at": None}
        return {
            "value": row["value"] or "",
            "updated_at": row["updated_at"].strftime("%Y-%m-%d %H:%M:%S") if row["updated_at"] else None,
        }
    except Exception:
        return {"value": "", "updated_at": None}


@app.route("/home")
def home_page():
    changelog = parse_changelog(os.path.join(BASE_DIR, "CHANGELOG.md"), limit=4)
    excl = read_exclude_devices()
    excl_chips = [s.strip() for s in excl["value"].split(",") if s.strip()]
    return render_template(
        "home.html",
        active="home",
        changelog=changelog,
        exclude_chips=excl_chips,
        exclude_updated_at=excl["updated_at"],
        server_port=SERVER_PORT,
    )


@app.route("/")
def index():
    return render_template("index.html", active="index")


@app.route("/check")
def check_page():
    return render_template("check.html", active="check")


@app.route("/stats")
def stats_page():
    return render_template("stats.html", active="stats")


@app.route("/alarms")
def alarms_page():
    # 異常統計 is now a tab inside /stats. Kept for old bookmarks.
    return redirect("/stats#alarm", code=302)


@app.route("/vehicle")
def vehicle_page():
    return render_template("vehicle.html", active="vehicle")


@app.route("/buf-check")
def buf_check_page():
    # 內外 BUF 檢查已整併進 /stats#bufcheck,舊書籤導向過去
    return redirect("/stats#bufcheck", code=302)


# ---------- BUF inside/outside conflict check (action_logger) ----------

@app.route("/api/buf-check/parse", methods=["GET", "POST"])
def api_buf_check_parse():
    """Parse action_logger.log* files and flag inside/outside BUF conflicts.

    Two input modes:
      - POST with multipart ``files``: parse the uploaded files directly.
      - GET/POST ``?use_session=1``: pull action_logger.log* out of the
        shared /logs session for the current cookie.
    """
    import io
    from action_logger_parser import parse_log

    use_session = request.args.get("use_session") == "1"
    origin_filter = (
        request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    )

    sources = []   # (name, origin, opener)
    warnings = []

    def _is_action_log(name):
        return _classify_kind(name) == "action"

    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, _k, path, origin in _iter_session_files(sid, origin=origin_filter):
            if _is_action_log(name):
                sources.append((name, origin, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            if not _is_action_log(name):
                warnings.append(f"忽略 {name}: 檔名需為 action_logger.log[.YYYY-MM-DD](可帶 (N) 後綴)")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, "upload", _mk))

    if not sources:
        return jsonify({"error": "no matching files", "warnings": warnings}), 400

    # Sort file names so action_logger.log (today) comes after its dated
    # rotations, which approximates chronological order on disk.
    def _sort_key(s):
        name = s[0]
        m = re.search(r"(\d{4}-\d{2}-\d{2})$", name)
        return (m.group(1) if m else "9999-12-31", name)
    sources.sort(key=_sort_key)

    blocks = []
    files_summary = []
    for name, origin, opener in sources:
        n_blocks = n_err = n_warn = 0
        try:
            reader = opener()
            for meta, records in parse_log(reader):
                if not records:
                    continue
                n_blocks += 1
                for r in records:
                    for c in r["conflicts"]:
                        if c["severity"] == "error":
                            n_err += 1
                        else:
                            n_warn += 1
                ts = meta.get("ts")
                blocks.append({
                    "file": name,
                    "origin": origin,
                    "ts": ts.isoformat() if ts else None,
                    "mg": meta.get("mg"),
                    "usable_bufs": sorted(list(meta.get("usable_bufs") or [])) or None,
                    "records": [
                        {
                            "step": r["step"],
                            "type": r["type"],
                            "port": r["port"],
                            "point": r["point"],
                            "shift_to": r.get("shift_to"),
                            "is_reverse": r["is_reverse"],
                            "is_two_cargo": r["is_two_cargo"],
                            "cargos": r["cargos"],
                            "buf_sides": r["buf_sides"],
                            "conflicts": r["conflicts"],
                            "bufs_before": {
                                str(k): v for k, v in r["bufs_before"].items()
                            },
                            "bufs_after": {
                                str(k): v for k, v in r["bufs_after"].items()
                            },
                            "raw": r["raw"],
                        }
                        for r in records
                    ],
                })
            try:
                reader.close()
            except Exception:
                pass
        except Exception as e:
            warnings.append(f"{name}: 解析失敗 — {e}")
            continue
        files_summary.append({
            "name": name, "origin": origin,
            "blocks": n_blocks, "errors": n_err, "warnings": n_warn,
        })

    # Chronological-ish ordering of blocks
    blocks.sort(key=lambda b: (b.get("ts") or "", b.get("file"), b.get("mg") or ""))

    totals = {
        "files": len(files_summary),
        "blocks": sum(f["blocks"] for f in files_summary),
        "errors": sum(f["errors"] for f in files_summary),
        "warnings": sum(f["warnings"] for f in files_summary),
    }
    return jsonify({
        "totals": totals,
        "files": files_summary,
        "blocks": blocks,
        "warnings": warnings,
    })


# ---------- spec API (vehicle-log analysis) ----------

@app.route("/api/specs", methods=["GET"])
def list_specs():
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, `version`, label, source, is_default, "
                "updated_at FROM spec_versions ORDER BY `version`"
            )
            rows = cur.fetchall()
        for r in rows:
            if r.get("updated_at"):
                r["updated_at"] = r["updated_at"].isoformat()
        return jsonify({"specs": rows})
    finally:
        conn.close()


@app.route("/api/specs/<int:spec_id>/messages", methods=["GET"])
def list_spec_messages(spec_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT msg_id, description, direction, structure, "
                "fields, raw_text FROM spec_messages WHERE spec_id = %s "
                "ORDER BY msg_id",
                (spec_id,),
            )
            rows = cur.fetchall()
        import json as _json
        out = {}
        for r in rows:
            r["fields"] = _json.loads(r["fields"]) if r["fields"] else []
            out[r["msg_id"]] = r
        return jsonify({"spec_id": spec_id, "messages": out})
    finally:
        conn.close()


@app.route("/api/specs/<int:spec_id>/messages/<msg_id>", methods=["PUT"])
def update_spec_message(spec_id, msg_id):
    import json as _json
    data = request.get_json(silent=True) or {}
    fields = data.get("fields")
    if fields is None or not isinstance(fields, list):
        return jsonify({"error": "fields (list) is required"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE spec_messages SET fields=%s WHERE spec_id=%s AND msg_id=%s",
                (_json.dumps(fields, ensure_ascii=False), spec_id, msg_id),
            )
            if cur.rowcount == 0:
                # insert if new
                cur.execute(
                    "INSERT INTO spec_messages (spec_id, msg_id, description, "
                    "direction, structure, fields) VALUES (%s, %s, %s, %s, %s, %s)",
                    (spec_id, msg_id, data.get("description", ""),
                     data.get("direction", ""), data.get("structure", ""),
                     _json.dumps(fields, ensure_ascii=False)),
                )
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/specs/<int:spec_id>", methods=["DELETE"])
def delete_spec(spec_id):
    """Remove a spec version. Cascade drops spec_messages via FK."""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM spec_versions WHERE id=%s", (spec_id,))
            n = cur.rowcount
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


CSV_TEMPLATE_TEXT = (
    "version,msg_id,description,direction,structure,byte_start,byte_end,label,enum\n"
    "5.0,P00,Handshake,TSC->Loc,fixed,0,3,Header,\n"
    "5.0,P00,,,,4,4,Status,\"0:Idle,1:Working,2:Pause\"\n"
    "5.0,P00,,,,5,6,Sequence,\n"
    "5.0,S01,Ack from Loc,TSC<-Loc,fixed,0,0,ResultCode,\"0:OK,1:Fail\"\n"
    "5.0,S01,,,,1,4,Reserved,\n"
)


@app.route("/api/specs/csv-template", methods=["GET"])
def spec_csv_template():
    """Download a sample CSV so users know the expected columns."""
    from flask import Response
    resp = Response(CSV_TEMPLATE_TEXT, mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = "attachment; filename=spec_template.csv"
    return resp


def _parse_enum_csv(text):
    """'0:Idle,1:Working,P:Pos' → {'0':'Idle', '1':'Working', 'P':'Pos'}"""
    out = {}
    if not text:
        return out
    for pair in text.split(","):
        pair = pair.strip()
        if ":" in pair:
            k, v = pair.split(":", 1)
            k = k.strip(); v = v.strip()
            if k:
                out[k] = v
    return out


@app.route("/api/specs/import-csv", methods=["POST"])
def spec_import_csv():
    """Upsert a spec from a CSV upload (one row per byte-range field).

    Multipart form:
      files=<csv file>              (or `file`)
      version=<override>            (optional; else taken from CSV rows)
      label=<display name>          (optional; defaults to version)
      source=<note>                 (optional; defaults to filename)
      is_default=1                  (optional; also clears other defaults)
    """
    import csv as _csv
    import io
    import json as _json

    up = request.files.get("files") or request.files.get("file")
    if not up:
        ups = request.files.getlist("files")
        up = ups[0] if ups else None
    if not up:
        return jsonify({"error": "no CSV file uploaded (field name: 'files' or 'file')"}), 400

    version_override = (request.form.get("version") or "").strip()
    label_form = (request.form.get("label") or "").strip()
    source_form = (request.form.get("source") or up.filename or "").strip()
    is_default = (request.form.get("is_default") or "").strip().lower() in ("1", "true", "yes", "on")

    try:
        raw = up.stream.read().decode("utf-8-sig", errors="replace")
    except Exception as e:
        return jsonify({"error": f"failed to read CSV: {e}"}), 400
    reader = _csv.DictReader(io.StringIO(raw))
    if not reader.fieldnames:
        return jsonify({"error": "CSV has no header row"}), 400

    # Normalise header names (case-insensitive, snake)
    def norm(k):
        return (k or "").strip().lower().replace(" ", "_")
    header_map = {norm(h): h for h in reader.fieldnames}

    def col(row, key):
        h = header_map.get(key)
        return (row.get(h, "") or "").strip() if h else ""

    messages = {}   # msg_id → {description, direction, structure, fields: [...]}
    version = version_override
    warnings = []
    line_no = 1  # DictReader starts at 2 (header is 1)
    for row in reader:
        line_no += 1
        # Version tracking
        v = col(row, "version")
        if v:
            if not version:
                version = v
            elif v != version:
                warnings.append(f"line {line_no}: version '{v}' differs from '{version}',已忽略此列")
                continue
        mid = col(row, "msg_id")
        if not mid:
            continue   # blank spacer row
        msg = messages.setdefault(mid, {
            "description": "", "direction": "", "structure": "", "fields": [],
        })
        # Per-message fields (first non-empty value wins)
        for k in ("description", "direction", "structure"):
            v = col(row, k)
            if v and not msg[k]:
                msg[k] = v
        # Byte-range field
        bs = col(row, "byte_start")
        be = col(row, "byte_end")
        label = col(row, "label")
        enum_text = col(row, "enum")
        if not (bs or be or label or enum_text):
            continue   # header-only row (defining msg metadata)
        field = {}
        if bs:
            try:
                field["start"] = int(bs)
                field["end"] = int(be) if be else field["start"]
            except ValueError:
                warnings.append(f"line {line_no}: byte_start/end not int, skipped")
                continue
        if label:
            field["label"] = label
        if enum_text:
            field["enum"] = _parse_enum_csv(enum_text)
        msg["fields"].append(field)

    if not version:
        return jsonify({"error": "CSV 內沒有 version 欄位,也沒傳 version 表單"}), 400
    if not messages:
        return jsonify({"error": "CSV 沒有可辨識的 msg 資料"}), 400

    label = label_form or version

    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM spec_versions WHERE version=%s", (version,))
            row = cur.fetchone()
            if row:
                spec_id = row["id"]
                # Replace all messages for this spec
                cur.execute("DELETE FROM spec_messages WHERE spec_id=%s", (spec_id,))
                cur.execute(
                    "UPDATE spec_versions SET label=%s, source=%s WHERE id=%s",
                    (label, source_form or None, spec_id),
                )
                mode = "replaced"
            else:
                cur.execute(
                    "INSERT INTO spec_versions (version, label, source, is_default) "
                    "VALUES (%s, %s, %s, %s)",
                    (version, label, source_form or None, 1 if is_default else 0),
                )
                spec_id = cur.lastrowid
                mode = "created"

            if is_default:
                cur.execute("UPDATE spec_versions SET is_default = CASE WHEN id=%s THEN 1 ELSE 0 END",
                            (spec_id,))

            n_msgs = 0
            for mid, m in messages.items():
                cur.execute(
                    "INSERT INTO spec_messages (spec_id, msg_id, description, "
                    "direction, structure, fields) VALUES (%s, %s, %s, %s, %s, %s)",
                    (spec_id, mid, m["description"], m["direction"], m["structure"],
                     _json.dumps(m["fields"], ensure_ascii=False)),
                )
                n_msgs += 1
        return jsonify({
            "ok": True, "mode": mode, "spec_id": spec_id,
            "version": version, "label": label,
            "messages": n_msgs, "warnings": warnings,
        })
    finally:
        conn.close()


# ---------- shared logs API ----------

@app.route("/logs")
def logs_page():
    return render_template("logs.html", active="logs")


@app.route("/api/session", methods=["GET"])
def api_session():
    """Return session summary. Creates + sets cookie if none exists."""
    _sweep_stale_sessions()
    sid = _current_session_id()
    is_new = False
    if not sid:
        sid = _new_session_id()
        is_new = True
    # Touch dir mtime so TTL restarts on activity
    d = _session_dir(sid, create=is_new)
    if not is_new and os.path.isdir(d):
        try:
            os.utime(d, None)
        except Exception:
            pass
    resp = jsonify(_session_summary(sid))
    if is_new:
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_SECS, httponly=False)
    return resp


@app.route("/api/logs/upload", methods=["POST"])
def api_logs_upload():
    sid = _current_session_id() or _new_session_id()
    _migrate_legacy_session(sid)
    origin = (request.args.get("origin") or request.form.get("origin") or LOG_ORIGIN_DEFAULT).strip()
    if origin not in LOG_ORIGINS:
        return jsonify({"error": f"origin must be one of {LOG_ORIGINS}"}), 400
    dest = _origin_dir(sid, origin, create=True)
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "no files (field name must be 'files')"}), 400

    # Hard cap enforcement: sum bytes across ALL origin subfolders.
    current_bytes = 0
    for _n, _k, path, _o in _iter_session_files(sid):
        try:
            current_bytes += os.stat(path).st_size
        except Exception:
            pass
    incoming_bytes = 0
    for up in files:
        try:
            up.stream.seek(0, 2)
            incoming_bytes += up.stream.tell()
            up.stream.seek(0)
        except Exception:
            pass
    if current_bytes + incoming_bytes > SESSION_HARD_BYTES:
        resp = jsonify({
            "error": (
                f"session 已達 {SESSION_HARD_BYTES // 1024**3} GB 上限 — "
                f"目前 {current_bytes / 1024**3:.2f} GB,本次還要上傳 "
                f"{incoming_bytes / 1024**3:.2f} GB。請到 /logs 先清理再上傳。"
            ),
            "current_bytes": current_bytes,
            "incoming_bytes": incoming_bytes,
            "hard_bytes": SESSION_HARD_BYTES,
            "code": "session_full",
        })
        resp.status_code = 413
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_SECS, httponly=False)
        return resp

    accepted = []
    warnings = []
    for up in files:
        name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        safe = secure_filename(name)
        if not safe:
            warnings.append(f"skip unnamed upload")
            continue
        if re.match(r"^[\w.\-]+$", name):
            safe = name
        dst = os.path.join(dest, safe)
        try:
            up.save(dst)
        except Exception as e:
            warnings.append(f"{safe}: save failed — {e}")
            continue
        kind = _classify_kind(safe)
        accepted.append({
            "name": safe,
            "kind": kind,
            "feature": _feature_of(kind),
            "size": os.stat(dst).st_size,
            "origin": origin,
        })
    payload = _session_summary(sid)
    payload["accepted"] = accepted
    payload["warnings"] = warnings
    payload["uploaded_origin"] = origin
    resp = jsonify(payload)
    resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_SECS, httponly=False)
    return resp


@app.route("/api/logs/clear", methods=["POST", "DELETE"])
def api_logs_clear():
    """Clear either an origin subfolder (?origin=site|local) or the whole
    session (no origin)."""
    sid = _current_session_id()
    if not sid:
        return jsonify({"ok": True, "session_id": None})
    origin = (request.args.get("origin") or "").strip()
    if origin in LOG_ORIGINS:
        shutil.rmtree(_origin_dir(sid, origin), ignore_errors=True)
        _origin_dir(sid, origin, create=True)
    else:
        shutil.rmtree(_session_dir(sid), ignore_errors=True)
        _session_dir(sid, create=True)
    return jsonify({"ok": True, "session_id": sid, "cleared_origin": origin or "all"})


def _find_file_across_origins(sid, safe_name, prefer_origin=None):
    """Return (absolute_path, origin) or (None, None). If prefer_origin is
    given and the file exists there, use it; otherwise fall back."""
    if prefer_origin in LOG_ORIGINS:
        p = os.path.join(_origin_dir(sid, prefer_origin), safe_name)
        if os.path.isfile(p):
            return p, prefer_origin
    for o in LOG_ORIGINS:
        p = os.path.join(_origin_dir(sid, o), safe_name)
        if os.path.isfile(p):
            return p, o
    return None, None


@app.route("/api/logs/<name>", methods=["GET"])
def api_logs_get_one(name):
    """Stream a single session log file. Optional ?origin=site|local to
    disambiguate when the same filename exists in both origins."""
    sid = _current_session_id()
    if not sid:
        return jsonify({"error": "no session"}), 400
    _migrate_legacy_session(sid)
    safe = name if re.match(r"^[\w.\-]+$", name) else secure_filename(name)
    origin = request.args.get("origin")
    path, _o = _find_file_across_origins(sid, safe, prefer_origin=origin)
    if not path:
        return jsonify({"error": "not found"}), 404
    return send_from_directory(os.path.dirname(path), safe, mimetype="text/plain")


@app.route("/api/logs/<name>", methods=["DELETE"])
def api_logs_delete_one(name):
    sid = _current_session_id()
    if not sid:
        return jsonify({"error": "no session"}), 400
    _migrate_legacy_session(sid)
    safe = secure_filename(name) if not re.match(r"^[\w.\-]+$", name) else name
    origin = request.args.get("origin")
    path, _o = _find_file_across_origins(sid, safe, prefer_origin=origin)
    if path:
        try:
            os.remove(path)
        except Exception as e:
            return jsonify({"error": str(e)}), 500
    return jsonify(_session_summary(sid))


# ---------- dispatch analytics API (feature B, upload-based) ----------

def _dispatch_kind_from_name(name):
    if name.startswith("Gyro_tsc"):
        return "gyro_tsc"
    if name.startswith("acsbridge"):
        return "acsbridge"
    if name.startswith("tsc.log"):
        return "tsc"
    return None


@app.route("/api/dispatch/parse", methods=["GET", "POST"])
def dispatch_parse():
    """Parse acsbridge / tsc / Gyro_tsc log lines and return aggregates.

    Two modes:
      POST with multipart form (files=...) — one-shot upload
      GET or POST ?use_session=1          — read from shared logs session dir
    """
    import io
    from collections import Counter, defaultdict
    from dispatch_ingest import (
        parse_acsbridge_line, parse_tsc_line, parse_gyro_tsc_line,
    )

    bucket = request.args.get("bucket", "hour")
    fmt = {"day": "%Y-%m-%d", "minute": "%Y-%m-%d %H:%M"}.get(
        bucket, "%Y-%m-%d %H:00")

    # Build source list: [(name, kind, opener)] — opener is a callable
    # returning a text-mode line iterator.
    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload logs on /logs first"}), 400
        for name, _cls_kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            kind = _dispatch_kind_from_name(name)
            if not kind:
                continue
            sources.append((name, kind, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        uploads = request.files.getlist("files")
        if not uploads:
            return jsonify({"error": "no files uploaded (field name must be 'files')"}), 400
        for up in uploads:
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            kind = _dispatch_kind_from_name(name)
            if not kind:
                warnings.append(f"忽略 {name}: 檔名需為 acsbridge.log* / tsc.log* / Gyro_tsc.log*")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, kind, _mk))

    if not sources:
        return jsonify({"error": "no matching files (need acsbridge/tsc/Gyro_tsc)"}), 400

    counts = Counter()
    ts_series = defaultdict(Counter)   # bucket_label → {event_type: n}
    src_ports = Counter()
    dst_ports = Counter()
    assigned_cmds = defaultdict(set)   # vehicle_id → command_ids
    candidate_cmds = defaultdict(set)
    alarm_agg = defaultdict(lambda: {"level": None, "count": 0, "vehicles": set()})
    r007_ts = {}
    completed_ts = {}
    min_ts = None
    max_ts = None
    per_file = []
    warnings = []

    def record(ev):
        nonlocal min_ts, max_ts
        et = ev.get("event_type")
        ts = ev.get("ts")
        if not et or ts is None:
            return
        counts[et] += 1
        ts_series[ts.strftime(fmt)][et] += 1
        if min_ts is None or ts < min_ts:
            min_ts = ts
        if max_ts is None or ts > max_ts:
            max_ts = ts
        cid = ev.get("command_id") or ""
        if et == "r007_received":
            if ev.get("source_port"):
                src_ports[ev["source_port"]] += 1
            if ev.get("dest_port"):
                dst_ports[ev["dest_port"]] += 1
            if cid:
                r007_ts[cid] = ts
        elif et == "transfer_completed":
            if cid:
                completed_ts[cid] = ts
        elif et == "vehicle_assigned" and ev.get("vehicle_id"):
            assigned_cmds[ev["vehicle_id"]].add(cid)
        elif et == "alarm_set" and ev.get("alarm_id") is not None:
            a = alarm_agg[ev["alarm_id"]]
            a["count"] += 1
            if not a["level"] and ev.get("alarm_level"):
                a["level"] = ev["alarm_level"]
            # VehicleID sometimes carries multiple IDs joined by comma
            # (e.g. 'CS501,CS502'). Split for accurate distinct count.
            vid = ev.get("vehicle_id")
            if vid:
                for v in str(vid).split(","):
                    v = v.strip()
                    if v:
                        a["vehicles"].add(v)

    for name, kind, opener in sources:
        n_lines = n_evts = 0
        reader = None
        try:
            reader = opener()
            for line in reader:
                n_lines += 1
                if kind == "acsbridge":
                    ev, allow = parse_acsbridge_line(line)
                    if ev:
                        record(ev)
                        n_evts += 1
                    if allow:
                        for (cid, agv, _ts) in allow:
                            candidate_cmds[agv].add(cid)
                elif kind == "tsc":
                    for ev in parse_tsc_line(line):
                        record(ev)
                        n_evts += 1
                else:  # gyro_tsc
                    for (cid, agv, _ts) in parse_gyro_tsc_line(line):
                        candidate_cmds[agv].add(cid)
        except Exception as e:
            warnings.append(f"{name}: parse error — {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "kind": kind, "lines": n_lines, "events": n_evts})

    # Lifecycle avg (R007 → transfer_completed for the same command_id)
    diffs = [(completed_ts[c] - r007_ts[c]).total_seconds()
             for c in completed_ts if c in r007_ts]
    avg_lifecycle = sum(diffs) / len(diffs) if diffs else None

    tracked = ["r007_received", "transfer_initiated", "transfer_completed", "alarm_set"]
    buckets = sorted(ts_series.keys())
    series = {t: [ts_series[b].get(t, 0) for b in buckets] for t in tracked}

    all_vids = sorted(set(assigned_cmds) | set(candidate_cmds))
    agv_rows = []
    for v in all_vids:
        a = len(assigned_cmds.get(v, set()))
        c = len(candidate_cmds.get(v, set()))
        agv_rows.append({
            "vehicle_id": v, "assigned": a, "candidate": c,
            "hit_rate": (a / c) if c else None,
        })
    agv_rows.sort(key=lambda x: x["assigned"], reverse=True)

    alarm_rows = sorted(
        [{
            "alarm_id": aid,
            "alarm_level": v["level"],
            "c": v["count"],
            "vehicles": len(v["vehicles"]),
            "vehicle_list": ",".join(sorted(v["vehicles"])),
        } for aid, v in alarm_agg.items()],
        key=lambda x: x["c"], reverse=True,
    )[:20]

    r007_n = counts.get("r007_received", 0)
    done = counts.get("transfer_completed", 0)
    return jsonify({
        "range": {
            "min": min_ts.isoformat() if min_ts else None,
            "max": max_ts.isoformat() if max_ts else None,
        },
        "summary": {
            "r007": r007_n,
            "transfer_initiated": counts.get("transfer_initiated", 0),
            "transfer_completed": done,
            "completion_rate": (done / r007_n) if r007_n else None,
            "alarm_set": counts.get("alarm_set", 0),
            "vehicle_assigned": counts.get("vehicle_assigned", 0),
            "avg_lifecycle_sec": avg_lifecycle,
            "counts_by_type": dict(counts),
        },
        "timeseries": {"buckets": buckets, "series": series},
        "ports": {
            "source": [{"p": p, "c": n} for p, n in src_ports.most_common(15)],
            "dest":   [{"p": p, "c": n} for p, n in dst_ports.most_common(15)],
        },
        "agv": agv_rows,
        "alarms": alarm_rows,
        "files": per_file,
        "warnings": warnings,
    })


# ---------- Erack API analytics (feature D) ----------

@app.route("/api/erack/parse", methods=["POST"])
def erack_parse():
    """Parse erack_api_logger.log* + error.log* (Erack ConnectTimeout
    entries) and return API call metrics + failure breakdown.

    Modes: multipart form (files=...) OR ?use_session=1."""
    import io
    from collections import Counter, defaultdict
    from erack_parser import (
        parse_erack_api_line, parse_error_line, ErackApiState,
    )

    bucket = request.args.get("bucket", "hour")
    fmt = {"day": "%Y-%m-%d", "minute": "%Y-%m-%d %H:%M"}.get(
        bucket, "%Y-%m-%d %H:00")

    def _erack_role(name):
        kind = _classify_kind(name)
        if kind == "erack_api":
            return "erack_api"
        if kind in ("error", "server_error", "db_error"):
            return "error"
        return None

    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, _cls_kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            role = _erack_role(name)
            if role:
                sources.append((name, role, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            role = _erack_role(name)
            if not role:
                warnings.append(f"忽略 {name}: 需為 erack_api_logger.log* 或 error.log*")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, role, _mk))

    if not sources:
        return jsonify({"error": "no matching files (need erack_api_logger.log* / error.log*)"}), 400

    total_calls = 0
    successes = 0
    failures = 0
    path_calls = Counter()
    path_success = Counter()
    unit_counts = Counter()
    func_counts = Counter()
    host_counts = Counter()
    status_counts = Counter()
    ts_series_ok = defaultdict(int)   # bucket → success count
    ts_series_err = defaultdict(int)  # bucket → failure count
    error_type_counts = Counter()
    error_rows = []  # (ts, host:port, path, error_type, function, thread)
    unit_by_fail = Counter()
    min_ts = None
    max_ts = None
    per_file = []

    def track_ts(ts):
        nonlocal min_ts, max_ts
        if min_ts is None or ts < min_ts:
            min_ts = ts
        if max_ts is None or ts > max_ts:
            max_ts = ts

    for name, role, opener in sources:
        n_lines = n_events = 0
        state = ErackApiState() if role == "erack_api" else None
        reader = None
        try:
            reader = opener()
            for line in reader:
                n_lines += 1
                if role == "erack_api":
                    ev = parse_erack_api_line(line, state)
                else:
                    ev = parse_error_line(line)
                if not ev:
                    continue
                n_events += 1
                ts = ev["ts"]
                track_ts(ts)
                b = ts.strftime(fmt)
                total_calls += 1
                path = ev.get("path") or "/"
                host = ev.get("host") or "?"
                port = ev.get("port")
                host_key = f"{host}:{port}" if port else host
                path_calls[path] += 1
                host_counts[host_key] += 1
                if ev.get("function"):
                    func_counts[ev["function"]] += 1
                if ev.get("unit"):
                    unit_counts[ev["unit"]] += 1
                if ev.get("success"):
                    successes += 1
                    ts_series_ok[b] += 1
                    path_success[path] += 1
                    status_counts[ev.get("status") or 200] += 1
                else:
                    failures += 1
                    ts_series_err[b] += 1
                    et = ev.get("error_type") or (
                        f"HTTP {ev.get('status')}" if ev.get("status") else "Unknown")
                    error_type_counts[et] += 1
                    if ev.get("unit"):
                        unit_by_fail[ev["unit"]] += 1
                    if len(error_rows) < 200:
                        error_rows.append({
                            "ts": ts.isoformat(),
                            "host_port": host_key,
                            "path": path,
                            "error_type": et,
                            "function": ev.get("function") or "",
                            "thread": ev.get("thread") or "",
                        })
        except Exception as e:
            warnings.append(f"{name}: parse error — {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "role": role, "lines": n_lines, "events": n_events})

    buckets = sorted(set(list(ts_series_ok) + list(ts_series_err)))
    series_ok = [ts_series_ok.get(b, 0) for b in buckets]
    series_err = [ts_series_err.get(b, 0) for b in buckets]

    paths = []
    for p, c in path_calls.most_common(15):
        s = path_success.get(p, 0)
        paths.append({
            "path": p, "calls": c, "success": s,
            "success_rate": (s / c) if c else None,
        })

    units_top = [{"unit": u, "c": c} for u, c in unit_counts.most_common(20)]
    funcs_top = [{"function": f, "c": c} for f, c in func_counts.most_common(15)]
    hosts_top = [{"host_port": h, "c": c} for h, c in host_counts.most_common(10)]
    err_types = [{"error_type": e, "c": c} for e, c in error_type_counts.most_common(10)]

    return jsonify({
        "range": {
            "min": min_ts.isoformat() if min_ts else None,
            "max": max_ts.isoformat() if max_ts else None,
        },
        "summary": {
            "total_calls": total_calls,
            "success": successes,
            "failure": failures,
            "success_rate": (successes / total_calls) if total_calls else None,
            "unique_units": len(unit_counts),
            "unique_paths": len(path_calls),
            "unique_hosts": len(host_counts),
            "status_counts": dict(status_counts),
        },
        "timeseries": {
            "buckets": buckets,
            "success": series_ok,
            "failure": series_err,
        },
        "paths": paths,
        "units": units_top,
        "functions": funcs_top,
        "hosts": hosts_top,
        "error_types": err_types,
        "error_rows": error_rows,
        "files": per_file,
        "warnings": warnings,
    })


# ---------- System / error analytics (feature E) ----------

@app.route("/api/system/parse", methods=["POST"])
def system_parse():
    """Aggregate error.log* / db-error*.log / backup_cron.log /
    put_log_to_sftp.log* into a single system-health report."""
    import io
    from collections import Counter, defaultdict
    from system_parser import (
        parse_error_line, parse_db_error_line,
        parse_backup_line, parse_sftp_line,
    )

    bucket = request.args.get("bucket", "hour")
    fmt = {"day": "%Y-%m-%d", "minute": "%Y-%m-%d %H:%M"}.get(
        bucket, "%Y-%m-%d %H:00")

    def _role(name):
        k = _classify_kind(name)
        if k in ("error", "server_error"):
            return "error"
        if k == "db_error":
            return "db_error"
        if k == "backup_cron":
            return "backup"
        if k == "sftp":
            return "sftp"
        return None

    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, _cls_kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            role = _role(name)
            if role:
                sources.append((name, role, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            role = _role(name)
            if not role:
                warnings.append(f"忽略 {name}: 需為 error/db-error/backup_cron/put_log_to_sftp")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, role, _mk))

    if not sources:
        return jsonify({"error": "no matching files"}), 400

    # Per-role aggregators
    err_type_counts = Counter()
    err_hotspot_counts = Counter()      # (src_file, src_func) → n
    err_by_thread = Counter()
    err_ts_bucket = defaultdict(int)
    err_rows = []                       # last N errors

    db_by_code = Counter()
    db_by_func = Counter()
    db_by_source = Counter()
    db_ts_bucket = defaultdict(int)
    db_rows = []

    backup_add = 0
    backup_fail = 0
    backup_days = Counter()
    backup_errs = []
    sftp_by_tag = Counter()
    sftp_rows = 0
    sftp_ts_bucket = defaultdict(int)   # per bucket PUT count
    sftp_last_run = None

    min_ts = None
    max_ts = None
    per_file = []

    def track(ts):
        nonlocal min_ts, max_ts
        if min_ts is None or ts < min_ts:
            min_ts = ts
        if max_ts is None or ts > max_ts:
            max_ts = ts

    for name, role, opener in sources:
        n_lines = n_events = 0
        reader = None
        try:
            reader = opener()
            for line in reader:
                n_lines += 1
                if role == "error":
                    ev = parse_error_line(line)
                    if not ev:
                        continue
                    n_events += 1
                    ts = ev["ts"]; track(ts)
                    err_type_counts[ev["exception_type"]] += 1
                    key = (ev.get("src_file") or "?", ev.get("src_func") or "?")
                    err_hotspot_counts[key] += 1
                    err_by_thread[ev.get("thread") or "?"] += 1
                    err_ts_bucket[ts.strftime(fmt)] += 1
                    if len(err_rows) < 200:
                        err_rows.append({
                            "ts": ts.isoformat(),
                            "type": ev["exception_type"],
                            "src_file": ev.get("src_file") or "",
                            "src_func": ev.get("src_func") or "",
                            "src_line": ev.get("src_line"),
                            "thread": ev.get("thread") or "",
                            "msg": ev.get("exception_msg", "")[:200],
                        })
                elif role == "db_error":
                    ev = parse_db_error_line(line, source_name=name)
                    if not ev:
                        continue
                    n_events += 1
                    ts = ev["ts"]; track(ts)
                    db_by_code[ev["code"]] += 1
                    db_by_func[ev["function"]] += 1
                    db_by_source[name] += 1
                    db_ts_bucket[ts.strftime(fmt)] += 1
                    if len(db_rows) < 100:
                        db_rows.append({
                            "ts": ts.isoformat(),
                            "code": ev["code"],
                            "function": ev["function"],
                            "source": name,
                            "db_errno": ev.get("db_errno"),
                            "db_msg": ev.get("db_msg", "")[:200],
                        })
                elif role == "backup":
                    r = parse_backup_line(line)
                    if not r:
                        continue
                    n_events += 1
                    if r[0] == "add":
                        backup_add += 1
                        if r[1]:
                            backup_days[r[1]] += 1
                    else:
                        backup_fail += 1
                        if len(backup_errs) < 20:
                            backup_errs.append(r[1])
                elif role == "sftp":
                    ev = parse_sftp_line(line)
                    if not ev:
                        continue
                    n_events += 1
                    ts = ev["ts"]; track(ts)
                    tag = ev.get("tag") or "INFO"
                    sftp_by_tag[tag] += 1
                    if tag == "PUT":
                        sftp_ts_bucket[ts.strftime(fmt)] += 1
                        sftp_rows += 1
                    if sftp_last_run is None or ts > sftp_last_run:
                        sftp_last_run = ts
        except Exception as e:
            warnings.append(f"{name}: {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "role": role, "lines": n_lines, "events": n_events})

    err_types = [{"type": t, "c": c} for t, c in err_type_counts.most_common(15)]
    err_hotspots = [
        {"src": f"{f}:{fn}", "src_file": f, "src_func": fn, "c": c}
        for (f, fn), c in err_hotspot_counts.most_common(15)
    ]
    err_threads = [{"thread": t, "c": c} for t, c in err_by_thread.most_common(15)]
    err_buckets = sorted(err_ts_bucket.keys())
    err_series = [err_ts_bucket[b] for b in err_buckets]

    db_codes = [{"code": c, "n": n} for c, n in db_by_code.most_common(10)]
    db_funcs = [{"function": f, "n": n} for f, n in db_by_func.most_common(10)]
    db_buckets = sorted(db_ts_bucket.keys())
    db_series = [db_ts_bucket[b] for b in db_buckets]

    return jsonify({
        "range": {
            "min": min_ts.isoformat() if min_ts else None,
            "max": max_ts.isoformat() if max_ts else None,
        },
        "summary": {
            "app_errors": sum(err_type_counts.values()),
            "err_by_type": dict(err_type_counts),
            "db_errors": sum(db_by_code.values()),
            "db_by_source": dict(db_by_source),
            "backup_add": backup_add,
            "backup_fail": backup_fail,
            "backup_days": len(backup_days),
            "sftp_puts": sftp_by_tag.get("PUT", 0),
            "sftp_mkdirs": sftp_by_tag.get("MKDIR", 0),
            "sftp_last_run": sftp_last_run.isoformat() if sftp_last_run else None,
        },
        "err_timeseries": {"buckets": err_buckets, "series": err_series},
        "err_types": err_types,
        "err_hotspots": err_hotspots,
        "err_threads": err_threads,
        "err_rows": err_rows,
        "db_timeseries": {"buckets": db_buckets, "series": db_series},
        "db_codes": db_codes,
        "db_funcs": db_funcs,
        "db_rows": db_rows,
        "backup_by_day": [{"day": d, "n": n} for d, n in sorted(backup_days.items())],
        "backup_errs": backup_errs,
        "files": per_file,
        "warnings": warnings,
    })


# ---------- Settings snapshot list + diff (feature F) ----------

@app.route("/api/settings/list", methods=["GET"])
def settings_list_session():
    """List *Settings.txt files currently in the shared session (both origins)."""
    from settings_parser import kind_of
    sid = _current_session_id()
    files = []
    if sid:
        for name, _cls, path, origin in _iter_session_files(sid):
            k = kind_of(name)
            if k:
                files.append({
                    "name": name, "kind": k, "origin": origin,
                    "size": os.stat(path).st_size,
                })
    return jsonify({"files": files})


def _load_settings_side(slot):
    """Return (data, filename, kind, warning). slot is 'a' or 'b'.

    Sources (checked in order):
      1. Session file name via form field  `from_session_<slot>`
      2. Multipart upload         `file_<slot>`
    """
    from settings_parser import kind_of, parse_text
    session_name = (request.form.get(f"from_session_{slot}") or "").strip()
    if session_name:
        sid = _current_session_id()
        if not sid:
            return None, None, None, f"{slot}: no session"
        _migrate_legacy_session(sid)
        safe = session_name if re.match(r"^[\w.\-]+$", session_name) else secure_filename(session_name)
        preferred = request.form.get(f"origin_{slot}")
        p, _o = _find_file_across_origins(sid, safe, prefer_origin=preferred)
        if not p:
            return None, None, None, f"{slot}: session file '{safe}' not found"
        k = kind_of(safe)
        if not k:
            return None, None, None, f"{slot}: '{safe}' is not a Settings file"
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        try:
            return parse_text(text), safe, k, None
        except Exception as e:
            return None, safe, k, f"{slot}: parse error — {e}"
    up = request.files.get(f"file_{slot}")
    if up and up.filename:
        name = up.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        k = kind_of(name)
        if not k:
            return None, name, None, f"{slot}: '{name}' is not a Settings file"
        text = up.stream.read().decode("utf-8", errors="replace")
        try:
            return parse_text(text), name, k, None
        except Exception as e:
            return None, name, k, f"{slot}: parse error — {e}"
    return None, None, None, None


@app.route("/api/settings/diff", methods=["POST"])
def settings_diff():
    """Compare two Settings snapshots (or summarize one).

    Form fields per side (a, b):
      - from_session_<slot> = <filename in session>, OR
      - file_<slot> = uploaded file

    Both sides optional; at least one is required. If both present and
    of the same kind, returns a full diff; otherwise a per-side summary.
    """
    from settings_parser import (
        summarize, natural_key, diff_lists, diff_dicts,
    )
    a_data, a_name, a_kind, a_warn = _load_settings_side("a")
    b_data, b_name, b_kind, b_warn = _load_settings_side("b")
    warnings = [w for w in (a_warn, b_warn) if w]

    if a_data is None and b_data is None:
        return jsonify({"error": "no snapshot provided", "warnings": warnings}), 400

    sides = {}
    if a_data is not None:
        sides["a"] = {"name": a_name, "kind": a_kind, "summary": summarize(a_data, a_kind)}
    if b_data is not None:
        sides["b"] = {"name": b_name, "kind": b_kind, "summary": summarize(b_data, b_kind)}

    if a_data is None or b_data is None:
        return jsonify({"mode": "single", "sides": sides, "warnings": warnings})

    if a_kind != b_kind:
        return jsonify({
            "error": f"kind mismatch: A={a_kind} vs B={b_kind}",
            "sides": sides,
            "warnings": warnings,
        }), 400

    nk = natural_key(a_kind)
    if nk and isinstance(a_data, list) and isinstance(b_data, list):
        diff = diff_lists(a_data, b_data, nk)
        return jsonify({
            "mode": "list_diff", "sides": sides,
            "key_field": nk, "diff": diff, "warnings": warnings,
        })
    # dict-shaped (TSCSettings / MapSettings / SectorSettings) or unkeyed list
    changes = diff_dicts(a_data, b_data)
    return jsonify({
        "mode": "path_diff", "sides": sides,
        "diff": {"changes": changes, "count": len(changes)},
        "warnings": warnings,
    })


# ---------- Fleet health analytics (feature A) ----------

@app.route("/api/fleet/parse", methods=["POST"])
def fleet_parse():
    """Aggregate wheel mileage + vibration + online-rate per robot.

    Preferred source is ASEK-*.jsonl (small, clean). Falls back to A010.log*
    if the user only has server-side aggregation. state-*.jsonl adds
    heartbeat-only online rate."""
    import io
    import math
    from collections import defaultdict
    from fleet_parser import (
        parse_asek_line, parse_a010_line, parse_state_jsonl_line,
    )

    bucket = request.args.get("bucket", "hour")
    fmt = {"day": "%Y-%m-%d", "minute": "%Y-%m-%d %H:%M"}.get(
        bucket, "%Y-%m-%d %H:00")

    def _role(name):
        k = _classify_kind(name)
        if k == "robot_state":
            return "asek"
        if k == "cache":
            return "a010"
        if k == "state_stream":
            return "state"
        return None

    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, _cls_kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            role = _role(name)
            if role:
                sources.append((name, role, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            role = _role(name)
            if not role:
                warnings.append(f"忽略 {name}: 需為 ASEK-*.jsonl / A010.log* / state-*.jsonl")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, role, _mk))

    if not sources:
        return jsonify({"error": "no matching files"}), 400

    # If both ASEK and A010 uploaded, prefer ASEK (skip A010 — duplicate data)
    have_asek = any(r == "asek" for _, r, _ in sources)
    if have_asek:
        sources = [(n, r, o) for (n, r, o) in sources if r != "a010"]
        warnings.append("同時有 ASEK-*.jsonl 與 A010.log — 用 ASEK,略過 A010 (資料重複)")

    per_robot = defaultdict(lambda: {
        "n": 0,
        "wheel_last": None,           # last full wheel dict
        "wheel_first": None,          # first for delta calc
        "vib_sum2": 0.0,              # sum of x²+y²+z² for RMS
        "vib_n": 0,
        "vib_max_mag": 0.0,           # peak magnitude sqrt(x²+y²+z²)
        "first_ts": None,
        "last_ts": None,
        "agv_id": None,               # from A010 if present
    })

    wheel_series = defaultdict(lambda: defaultdict(lambda: None))  # robot → bucket → wheel dict (last-in-bucket)
    vib_series = defaultdict(lambda: defaultdict(lambda: {"sum2": 0.0, "n": 0}))  # robot → bucket → agg
    online_series = defaultdict(lambda: defaultdict(int))          # robot → bucket → msg count

    min_ts = None
    max_ts = None
    per_file = []

    def track(ts):
        nonlocal min_ts, max_ts
        if min_ts is None or ts < min_ts:
            min_ts = ts
        if max_ts is None or ts > max_ts:
            max_ts = ts

    for name, role, opener in sources:
        n_lines = n_events = 0
        reader = None
        try:
            reader = opener()
            for line in reader:
                n_lines += 1
                if role == "asek":
                    ev = parse_asek_line(line)
                elif role == "a010":
                    ev = parse_a010_line(line)
                else:  # state
                    ev = parse_state_jsonl_line(line)
                if not ev:
                    continue
                n_events += 1
                ts = ev["ts"]; track(ts)
                b = ts.strftime(fmt)
                robot = ev.get("robot") or ev.get("agv_id") or "?"
                pr = per_robot[robot]
                pr["n"] += 1
                if pr["first_ts"] is None or ts < pr["first_ts"]:
                    pr["first_ts"] = ts
                if pr["last_ts"] is None or ts > pr["last_ts"]:
                    pr["last_ts"] = ts
                if ev.get("agv_id") and not pr["agv_id"]:
                    pr["agv_id"] = ev["agv_id"]
                online_series[robot][b] += 1

                w = ev.get("wheel") if role != "state" else None
                if w:
                    pr["wheel_last"] = w
                    if pr["wheel_first"] is None:
                        pr["wheel_first"] = w
                    wheel_series[robot][b] = w

                v = ev.get("vibration") if role != "state" else None
                if v and all(v.get(k) is not None for k in ("x", "y", "z")):
                    mag2 = v["x"] ** 2 + v["y"] ** 2 + v["z"] ** 2
                    mag = math.sqrt(mag2)
                    pr["vib_sum2"] += mag2
                    pr["vib_n"] += 1
                    if mag > pr["vib_max_mag"]:
                        pr["vib_max_mag"] = mag
                    vs = vib_series[robot][b]
                    vs["sum2"] += mag2
                    vs["n"] += 1
        except Exception as e:
            warnings.append(f"{name}: {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "role": role, "lines": n_lines, "events": n_events})

    # Per-robot summary rows
    robot_rows = []
    for robot in sorted(per_robot):
        pr = per_robot[robot]
        w0 = pr["wheel_first"]; w1 = pr["wheel_last"]
        def _delta(k):
            if w0 and w1 and w0.get(k) is not None and w1.get(k) is not None:
                return round(w1[k] - w0[k], 3)
            return None
        vib_rms = math.sqrt(pr["vib_sum2"] / pr["vib_n"]) if pr["vib_n"] else None
        robot_rows.append({
            "robot": robot,
            "agv_id": pr["agv_id"],
            "n_msgs": pr["n"],
            "first_ts": pr["first_ts"].isoformat() if pr["first_ts"] else None,
            "last_ts": pr["last_ts"].isoformat() if pr["last_ts"] else None,
            "wheel_fl_last": w1["fl"] if w1 else None,
            "wheel_fr_last": w1["fr"] if w1 else None,
            "wheel_rl_last": w1["rl"] if w1 else None,
            "wheel_rr_last": w1["rr"] if w1 else None,
            "center_last": w1["center"] if w1 else None,
            "today_m_last": w1["today"] if w1 else None,
            "wheel_fl_delta": _delta("fl"),
            "wheel_rl_delta": _delta("rl"),
            "center_delta": _delta("center"),
            "vibration_rms": vib_rms,
            "vibration_max": pr["vib_max_mag"] if pr["vib_max_mag"] else None,
        })
    robot_rows.sort(key=lambda r: r["center_delta"] or 0, reverse=True)

    # Wheel mileage timeseries (center_total per bucket)
    all_buckets = set()
    for rmap in wheel_series.values():
        all_buckets.update(rmap.keys())
    for rmap in vib_series.values():
        all_buckets.update(rmap.keys())
    for rmap in online_series.values():
        all_buckets.update(rmap.keys())
    buckets = sorted(all_buckets)

    def _wheel_series_for(robot, field):
        return [
            (wheel_series[robot][b][field] if wheel_series[robot].get(b) and wheel_series[robot][b].get(field) is not None else None)
            for b in buckets
        ]

    def _vib_series_for(robot):
        out = []
        for b in buckets:
            agg = vib_series[robot].get(b)
            if agg and agg["n"]:
                out.append(round(math.sqrt(agg["sum2"] / agg["n"]), 6))
            else:
                out.append(None)
        return out

    def _online_series_for(robot):
        return [online_series[robot].get(b, 0) for b in buckets]

    robots = [r["robot"] for r in robot_rows]
    timeseries = {
        "buckets": buckets,
        "center": {r: _wheel_series_for(r, "center") for r in robots},
        "vibration_rms": {r: _vib_series_for(r) for r in robots},
        "online": {r: _online_series_for(r) for r in robots},
    }

    return jsonify({
        "range": {
            "min": min_ts.isoformat() if min_ts else None,
            "max": max_ts.isoformat() if max_ts else None,
        },
        "summary": {
            "robots": len(robot_rows),
            "total_events": sum(r["n_msgs"] for r in robot_rows),
        },
        "robots": robot_rows,
        "timeseries": timeseries,
        "files": per_file,
        "warnings": warnings,
    })


# ---------- MQTT connectivity analytics (feature C) ----------

@app.route("/api/mqtt/parse", methods=["POST"])
def mqtt_parse():
    """Parse flood.log* / disconnect.log* / vibration.log* / state-*.jsonl
    and return flood-event pairing, watchdog resumes, missing-data warnings
    per AGV, and per-topic message rate."""
    import io
    from collections import Counter, defaultdict
    from mqtt_parser import (
        parse_flood_line, parse_missing_vib_line, parse_state_jsonl_line,
    )

    bucket = request.args.get("bucket", "hour")
    fmt = {"day": "%Y-%m-%d", "minute": "%Y-%m-%d %H:%M"}.get(
        bucket, "%Y-%m-%d %H:00")

    def _role(name):
        k = _classify_kind(name)
        if k in ("flood", "disconnect"):
            return "flood"
        if k == "vibration":
            return "vibration"
        if k == "state_stream":
            return "state"
        return None

    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, _cls_kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            role = _role(name)
            if role:
                sources.append((name, role, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            role = _role(name)
            if not role:
                warnings.append(f"忽略 {name}: 需為 flood/disconnect/vibration/state-*.jsonl")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, role, _mk))

    if not sources:
        return jsonify({"error": "no matching files"}), 400

    floods = []                # list of flood_detected event dicts
    recoveries = []            # list of flood_recovery
    watchdogs = []             # list of watchdog events
    missing_per_agv = Counter()
    missing_by_agv_bucket = defaultdict(Counter)  # agv → bucket → count
    topic_rate = defaultdict(lambda: defaultdict(int))  # topic → bucket → n
    topic_totals = Counter()
    min_ts = None
    max_ts = None
    per_file = []

    def track(ts):
        nonlocal min_ts, max_ts
        if min_ts is None or ts < min_ts:
            min_ts = ts
        if max_ts is None or ts > max_ts:
            max_ts = ts

    for name, role, opener in sources:
        n_lines = n_events = 0
        reader = None
        try:
            reader = opener()
            for line in reader:
                n_lines += 1
                if role == "flood":
                    ev = parse_flood_line(line)
                    if not ev or ev["ts"] is None:
                        continue
                    n_events += 1
                    track(ev["ts"])
                    if ev["kind"] == "flood_detected":
                        floods.append(ev)
                    elif ev["kind"] == "flood_recovery":
                        recoveries.append(ev)
                    else:
                        watchdogs.append(ev)
                elif role == "vibration":
                    # vibration.log is big; only WARNING lines carry the
                    # missing-data warning we care about here.
                    if "沒有找到震動值數據" not in line:
                        continue
                    ev = parse_missing_vib_line(line)
                    if not ev or ev["ts"] is None:
                        continue
                    n_events += 1
                    track(ev["ts"])
                    missing_per_agv[ev["agv"]] += 1
                    missing_by_agv_bucket[ev["agv"]][ev["ts"].strftime(fmt)] += 1
                else:  # state
                    ev = parse_state_jsonl_line(line)
                    if not ev:
                        continue
                    n_events += 1
                    track(ev["ts"])
                    topic_rate[ev["topic"]][ev["ts"].strftime(fmt)] += 1
                    topic_totals[ev["topic"]] += 1
        except Exception as e:
            warnings.append(f"{name}: {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "role": role, "lines": n_lines, "events": n_events})

    # Pair floods with their recovery by topic + monotonic time.
    # Multiple floods on the same topic are matched in order.
    pending = defaultdict(list)   # topic → list of flood dicts (chronological)
    for f in sorted(floods, key=lambda x: x["ts"]):
        pending[f["topic"]].append(f)
    for r in sorted(recoveries, key=lambda x: x["ts"]):
        q = pending.get(r["topic"])
        if q:
            f = q.pop(0)
            f["recovered_ts"] = r["ts"]
            f["recovery_delay_sec"] = (r["ts"] - f["ts"]).total_seconds()

    flood_rows = [{
        "ts": f["ts"].isoformat(),
        "topic": f["topic"],
        "n_msgs": f["n_msgs"],
        "burst_secs": f["burst_secs"],
        "cooldown_secs": f["cooldown_secs"],
        "recovered_ts": f["recovered_ts"].isoformat() if f.get("recovered_ts") else None,
        "recovery_delay_sec": f.get("recovery_delay_sec"),
    } for f in floods]
    flood_rows.sort(key=lambda x: x["ts"])

    watchdog_rows = sorted([{
        "ts": w["ts"].isoformat(),
        "topic": w["topic"],
        "action": w["kind"].replace("watchdog_", ""),
    } for w in watchdogs], key=lambda x: x["ts"])

    # Missing-data per AGV table
    missing_rows = [{"agv": a, "n": n} for a, n in missing_per_agv.most_common()]

    # Per-topic message rate table + timeseries
    all_buckets = set()
    for m in topic_rate.values():
        all_buckets.update(m.keys())
    buckets = sorted(all_buckets)
    topic_rate_series = {t: [topic_rate[t].get(b, 0) for b in buckets] for t in topic_totals}
    topics_ranked = [{"topic": t, "n": n} for t, n in topic_totals.most_common()]

    # Flood per-topic count
    flood_per_topic = Counter(f["topic"] for f in floods)

    return jsonify({
        "range": {
            "min": min_ts.isoformat() if min_ts else None,
            "max": max_ts.isoformat() if max_ts else None,
        },
        "summary": {
            "flood_events": len(floods),
            "flood_recoveries": len([f for f in floods if f.get("recovered_ts")]),
            "watchdog_resumes": len([w for w in watchdogs if w["kind"] == "watchdog_resumed"]),
            "unique_flooded_topics": len(flood_per_topic),
            "missing_vib_total": sum(missing_per_agv.values()),
            "missing_vib_agvs": len(missing_per_agv),
            "unique_topics_heartbeat": len(topic_totals),
        },
        "flood_rows": flood_rows,
        "flood_per_topic": [{"topic": t, "n": n} for t, n in flood_per_topic.most_common()],
        "watchdog_rows": watchdog_rows,
        "missing_rows": missing_rows,
        "missing_timeseries": {
            "buckets": buckets,
            "series": {a: [missing_by_agv_bucket[a].get(b, 0) for b in buckets] for a in missing_per_agv},
        },
        "topic_rate": {
            "buckets": buckets,
            "series": topic_rate_series,
            "totals": topics_ranked,
        },
        "files": per_file,
        "warnings": warnings,
    })


# ---------- Bridge analytics (feature G: acsbridge CMD distribution) ----------

@app.route("/api/bridge/parse", methods=["POST"])
def bridge_parse():
    """Aggregate every acsbridge <<|>> line into CMD_ID / ID_DESC
    distributions, direction counts, timeseries. Covers all commands,
    not just the R007 dispatch pipeline that 派令流量 focuses on."""
    import io
    from collections import Counter, defaultdict
    from bridge_parser import parse_bridge_line

    bucket = request.args.get("bucket", "hour")
    fmt = {"day": "%Y-%m-%d", "minute": "%Y-%m-%d %H:%M"}.get(
        bucket, "%Y-%m-%d %H:00")

    def _is_acsbridge(name):
        return name.startswith("acsbridge.log")

    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, _cls_kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            if _is_acsbridge(name):
                sources.append((name, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            if not _is_acsbridge(name):
                warnings.append(f"忽略 {name}: 需為 acsbridge.log*")
                continue
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, _mk))

    if not sources:
        return jsonify({"error": "no matching files (need acsbridge.log*)"}), 400

    # Aggregators
    total = 0
    direction_counts = Counter()        # '<<' / '>>'
    target_counts = Counter()           # 'mes' / 'mcs' / ...
    dir_tgt_counts = Counter()          # ('<<', 'mes') etc.
    cmd_counts = Counter()              # CMD_ID → n
    desc_counts = Counter()             # ID_DESC → n
    cmd_direction = defaultdict(Counter)  # CMD_ID → {'<<': n, '>>': n}
    cmd_to_desc = defaultdict(Counter)  # CMD_ID → {ID_DESC: n}
    result_codes = Counter()            # Result_Code → n (for responses)
    ts_series = defaultdict(Counter)    # bucket → {direction: n}
    cmd_ts_series = defaultdict(Counter)  # bucket → {CMD_ID: n} (top-N later)
    # A020 CHECK_CLIPID — compare ORI_CLIP_ID (dispatched) vs CLIP_ID (read).
    # Dedupe by TID so one request+response pair counts once.
    a020_by_tid = {}
    min_ts = None
    max_ts = None
    per_file = []

    for name, opener in sources:
        n_lines = n_events = 0
        reader = None
        try:
            reader = opener()
            for line in reader:
                n_lines += 1
                ev = parse_bridge_line(line)
                if not ev:
                    continue
                n_events += 1
                total += 1
                ts = ev["ts"]
                if min_ts is None or ts < min_ts:
                    min_ts = ts
                if max_ts is None or ts > max_ts:
                    max_ts = ts
                b = ts.strftime(fmt)
                d = ev["direction"] or "?"
                t = ev["target"] or "?"
                cid = ev["cmd_id"] or "(unknown)"
                desc = ev["id_desc"] or "(unknown)"
                direction_counts[d] += 1
                target_counts[t] += 1
                dir_tgt_counts[(d, t)] += 1
                cmd_counts[cid] += 1
                desc_counts[desc] += 1
                cmd_direction[cid][d] += 1
                cmd_to_desc[cid][desc] += 1
                ts_series[b][d] += 1
                cmd_ts_series[b][cid] += 1
                rc = ev.get("result_code")
                if rc is not None and rc != "":
                    result_codes[str(rc)] += 1

                # A020 CHECK_CLIPID field validation
                if cid == "A020" and ev.get("message"):
                    msg = ev["message"]
                    ori = msg.get("ORI_CLIP_ID")
                    read = msg.get("CLIP_ID")
                    tid = ev.get("tid") or ""
                    if ori is not None and read is not None:
                        # Prefer the >> (outgoing) record if we see both directions
                        # for the same TID (both carry the same data, outgoing is
                        # when acsbridge first sends the check out).
                        prev = a020_by_tid.get(tid)
                        if prev is None or (prev["direction"] == "<<" and d == ">>"):
                            a020_by_tid[tid] = {
                                "ts": ts.isoformat(),
                                "direction": d,
                                "agv_id": msg.get("AGV_ID"),
                                "curr_loc": msg.get("CURR_LOC"),
                                "ori_clip_id": ori,
                                "clip_id": read,
                                "match": (ori == read),
                                "tid": tid,
                                "inner_cmd_id": msg.get("CMD_ID"),
                            }
        except Exception as e:
            warnings.append(f"{name}: parse error — {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "lines": n_lines, "events": n_events})

    buckets = sorted(ts_series.keys())
    series_in  = [ts_series[b].get("<<", 0) for b in buckets]
    series_out = [ts_series[b].get(">>", 0) for b in buckets]

    # Top CMD_IDs for timeseries overlay (keep response light)
    top_cmd_ids = [c for c, _ in cmd_counts.most_common(5)]
    cmd_series = {c: [cmd_ts_series[b].get(c, 0) for b in buckets] for c in top_cmd_ids}

    # CMD_ID distribution rows (sorted, with description + direction split)
    cmd_rows = []
    for cid, n in cmd_counts.most_common():
        descs = cmd_to_desc[cid]
        top_desc = descs.most_common(1)[0][0] if descs else ""
        cmd_rows.append({
            "cmd_id": cid,
            "count": n,
            "incoming": cmd_direction[cid].get("<<", 0),
            "outgoing": cmd_direction[cid].get(">>", 0),
            "id_desc": top_desc,
        })

    desc_rows = [{"id_desc": d, "count": n} for d, n in desc_counts.most_common()]
    dir_tgt_rows = [{"direction": d, "target": t, "count": n}
                    for (d, t), n in dir_tgt_counts.most_common()]
    result_rows = [{"code": c, "count": n} for c, n in result_codes.most_common(15)]

    # A020 CHECK_CLIPID summary (deduped by TID)
    a020_events = list(a020_by_tid.values())
    a020_events.sort(key=lambda x: x["ts"])
    a020_total = len(a020_events)
    a020_match = sum(1 for x in a020_events if x["match"])
    a020_mismatches = [x for x in a020_events if not x["match"]]
    # Per-AGV breakdown
    per_agv = defaultdict(lambda: {"total": 0, "match": 0, "mismatch": 0})
    for x in a020_events:
        agv = x.get("agv_id") or "?"
        per_agv[agv]["total"] += 1
        if x["match"]:
            per_agv[agv]["match"] += 1
        else:
            per_agv[agv]["mismatch"] += 1
    a020_per_agv = [
        {"agv_id": k, "total": v["total"], "match": v["match"], "mismatch": v["mismatch"],
         "accuracy": (v["match"] / v["total"]) if v["total"] else None}
        for k, v in sorted(per_agv.items(), key=lambda it: -it[1]["total"])
    ]

    return jsonify({
        "range": {
            "min": min_ts.isoformat() if min_ts else None,
            "max": max_ts.isoformat() if max_ts else None,
        },
        "summary": {
            "total": total,
            "incoming": direction_counts.get("<<", 0),
            "outgoing": direction_counts.get(">>", 0),
            "unique_cmd_ids": len(cmd_counts),
            "unique_descs": len(desc_counts),
            "alarm_count": cmd_counts.get("S007", 0),
            "event_count": cmd_counts.get("S020", 0),
            "r007_count": cmd_counts.get("R007", 0),
        },
        "timeseries": {
            "buckets": buckets,
            "incoming": series_in,
            "outgoing": series_out,
            "top_cmd_ids": top_cmd_ids,
            "cmd_series": cmd_series,
        },
        "cmd_distribution": cmd_rows,
        "desc_distribution": desc_rows,
        "direction_target": dir_tgt_rows,
        "result_codes": result_rows,
        "a020_check": {
            "total": a020_total,
            "match": a020_match,
            "mismatch": len(a020_mismatches),
            "accuracy": (a020_match / a020_total) if a020_total else None,
            "mismatches": a020_mismatches,
            "per_agv": a020_per_agv,
        },
        "files": per_file,
        "warnings": warnings,
    })


# ---------- Travel time (行駛時間: blocking / trip / transfer from output*.log) ----------

@app.route("/api/travel/parse", methods=["POST"])
def travel_parse():
    """Port of travel_time/extract_events.py. Pairs VehicleBlocking → clear
    and VehicleDeparted → arrive/pause per vehicle, counts TransferCompleted.
    ?format=zip returns the same per-day CSVs the original script wrote."""
    import io
    from travel_time_parser import TravelCollector, summarize, build_csv_zip

    bucket = "hour" if request.args.get("bucket") == "hour" else "day"
    try:
        top_n = max(1, min(30, int(request.args.get("top", 9))))
    except ValueError:
        top_n = 9
    vehicles = [v.strip() for v in (request.args.get("vehicles") or "").split(",") if v.strip()]

    sources = []
    warnings = []
    use_session = request.args.get("use_session") == "1"
    origin_filter = request.args.get("origin") if request.args.get("origin") in LOG_ORIGINS else None
    if use_session:
        sid = _current_session_id()
        if not sid:
            return jsonify({"error": "no session cookie — upload on /logs first"}), 400
        for name, kind, path, _origin in _iter_session_files(sid, origin=origin_filter):
            if kind == "output_ui":
                sources.append((name, lambda p=path: open(p, "r", encoding="utf-8", errors="replace")))
    else:
        for up in request.files.getlist("files"):
            name = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            def _mk(u=up):
                u.stream.seek(0)
                return io.TextIOWrapper(u.stream, encoding="utf-8", errors="replace")
            sources.append((name, _mk))

    if not sources:
        return jsonify({"error": "no matching files (need output*.log*)"}), 400

    collector = TravelCollector(vehicles=vehicles or None)
    per_file = []
    for name, opener in sources:
        n_lines = n_events = 0
        reader = None
        try:
            reader = opener()
            n_lines, n_events = collector.feed(reader)
        except Exception as e:
            warnings.append(f"{name}: parse error — {e}")
        finally:
            if reader is not None and use_session:
                try: reader.close()
                except Exception: pass
        per_file.append({"name": name, "lines": n_lines, "events": n_events})

    res = collector.analyze()

    if request.args.get("format") == "zip":
        if not res["events"]:
            return jsonify({"error": "no events to export"}), 400
        days = sorted({e["t"][2:10].replace("-", "") for e in res["events"]})
        fname = "travel_time_%s.zip" % (days[0] if len(days) == 1 else days[0] + "-" + days[-1])
        return send_file(io.BytesIO(build_csv_zip(res)),
                         mimetype="application/zip", as_attachment=True,
                         attachment_filename=fname)

    out = summarize(res, bucket=bucket, top_n=top_n)
    out["files"] = per_file
    out["warnings"] = warnings
    return jsonify(out)


# ---------- Dispatch project import (new 派令產生 page foundation) ----------

# Files live under the shared /tmp/tsc_tool_sessions/<sid>/dispatch_project/
# so the import survives the TTL + is wiped by clear-session like other data.
_DISPATCH_PROJECT_SUBDIR = "dispatch_project"


def _dispatch_project_dir(sid, create=False):
    p = os.path.join(_session_dir(sid, create=create), _DISPATCH_PROJECT_SUBDIR)
    if create:
        os.makedirs(p, exist_ok=True)
    return p


def _find_project_json(project_dir):
    """Return the first *.json file in project_dir (prefer one that looks like
    a project — top-level has 'routemaps' + 'shapes')."""
    import glob
    for p in sorted(glob.glob(os.path.join(project_dir, "*.json"))):
        try:
            with open(p, "r", encoding="utf-8-sig", errors="replace") as f:
                text = f.read()
            import json as _json
            d = _json.loads(text)
            if isinstance(d, dict) and "routemaps" in d and "shapes" in d:
                return p
        except Exception:
            continue
    # Fallback: first json
    files = sorted(glob.glob(os.path.join(project_dir, "*.json")))
    return files[0] if files else None


def _load_device_zone_overrides(project_dir):
    """Scan project_dir for Workstation_*.xlsx files and merge their
    Device_ID → Zone_ID maps. Returns {} when nothing is usable."""
    import glob
    from project_parser import load_device_zone_map_from_xlsx
    merged = {}
    for p in sorted(glob.glob(os.path.join(project_dir, "Workstation_*.xlsx"))):
        merged.update(load_device_zone_map_from_xlsx(p))
    # Also accept plain Workstation.xlsx
    plain = os.path.join(project_dir, "Workstation.xlsx")
    if os.path.isfile(plain):
        merged.update(load_device_zone_map_from_xlsx(plain))
    return merged


@app.route("/api/dispatch/project/import", methods=["POST"])
def api_dispatch_project_import():
    """Accept project files (multi-upload or single zip). Replaces whatever
    was previously imported for this session."""
    import io
    import zipfile
    sid = _current_session_id() or _new_session_id()
    pdir = _dispatch_project_dir(sid, create=True)
    # Wipe previous import
    for n in os.listdir(pdir):
        p = os.path.join(pdir, n)
        if os.path.isfile(p):
            try: os.remove(p)
            except Exception: pass

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "no files uploaded (field 'files')"}), 400

    saved = []
    warnings = []
    for up in files:
        base = (up.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if not base:
            continue
        # If it's a zip, extract to pdir
        if base.lower().endswith(".zip"):
            try:
                up.stream.seek(0)
                buf = up.stream.read()
                with zipfile.ZipFile(io.BytesIO(buf)) as zf:
                    for name in zf.namelist():
                        if name.endswith("/") or ".." in name or name.startswith("/"):
                            continue
                        inner = os.path.basename(name)
                        if not inner:
                            continue
                        with zf.open(name) as src:
                            dst = os.path.join(pdir, inner)
                            with open(dst, "wb") as out:
                                out.write(src.read())
                        saved.append(inner)
            except Exception as e:
                warnings.append(f"zip {base}: {e}")
            continue
        # Regular file
        safe = base if re.match(r"^[\w.\-]+$", base) else secure_filename(base)
        if not safe:
            warnings.append(f"skip {base}: invalid name")
            continue
        dst = os.path.join(pdir, safe)
        try:
            up.save(dst)
            saved.append(safe)
        except Exception as e:
            warnings.append(f"{safe}: {e}")

    json_path = _find_project_json(pdir)
    if not json_path:
        warnings.append(
            "⚠ 收下 " + str(len(saved)) + " 檔但沒偵測到有效的 project .json "
            "(需要含 routemaps + shapes 兩個頂層欄位的 JSON)。請重傳時把專案主 JSON 也選進去。"
        )
    resp = jsonify({
        "ok": True,
        "saved_files": saved,
        "project_json": os.path.basename(json_path) if json_path else None,
        "warnings": warnings,
    })
    resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_SECS, httponly=False)
    return resp


@app.route("/api/dispatch/project", methods=["GET"])
def api_dispatch_project():
    """Return the parsed project (floors + stations + CarrierType list)."""
    from project_parser import parse_project
    sid = _current_session_id()
    if not sid:
        return jsonify({"error": "沒有 session,請先點 Step 1 匯入專案"}), 400
    pdir = _dispatch_project_dir(sid)
    if not os.path.isdir(pdir):
        return jsonify({"error": "尚未匯入專案,請先完成 Step 1"}), 404
    files = sorted(os.listdir(pdir)) if os.path.isdir(pdir) else []
    json_path = _find_project_json(pdir)
    if not json_path:
        # Diagnose what the user uploaded so they know what's missing
        json_files = [f for f in files if f.lower().endswith(".json")]
        png_files = [f for f in files if f.lower().endswith(".png")]
        csv_files = [f for f in files if f.lower().endswith(".csv")]
        if not json_files:
            hint = ("你上傳了 " + str(len(files)) + " 檔("
                    + f"CSV×{len(csv_files)} + PNG×{len(png_files)})但 **缺少專案 .json 本體**。"
                    + "請重傳時把 project/ 內那個主要的 .json 檔(通常檔名跟專案一致)也選進去。")
        else:
            hint = ("找到 .json 但不是有效的 project ("
                    + "需要含 'routemaps' 和 'shapes' 兩個頂層欄位):"
                    + str(json_files))
        return jsonify({"error": hint, "uploaded_files": files}), 404
    with open(json_path, "r", encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    overrides = _load_device_zone_overrides(pdir)
    data = parse_project(text, device_zone_overrides=overrides)
    if "error" in data:
        return jsonify(data), 400
    # Add map URL per floor + sanity-check PNG exists on disk
    for fl in data.get("floors", []):
        fname = fl.get("file") or ""
        fl["url"] = ("/api/dispatch/project/map/" + str(fl["z"])) if fname and os.path.isfile(os.path.join(pdir, fname)) else None
    return jsonify(data)


@app.route("/api/dispatch/project/map/<int:floor_z>", methods=["GET"])
def api_dispatch_project_map(floor_z):
    """Serve the PNG for a given floor index."""
    from project_parser import parse_project
    sid = _current_session_id()
    if not sid:
        return jsonify({"error": "no session"}), 400
    pdir = _dispatch_project_dir(sid)
    if not os.path.isdir(pdir):
        return jsonify({"error": "no project"}), 404
    json_path = _find_project_json(pdir)
    if not json_path:
        return jsonify({"error": "no project json"}), 404
    with open(json_path, "r", encoding="utf-8-sig", errors="replace") as f:
        data = parse_project(f.read())
    floors = data.get("floors", [])
    if floor_z < 0 or floor_z >= len(floors):
        return jsonify({"error": "floor out of range"}), 404
    fname = floors[floor_z].get("file") or ""
    if not fname or not os.path.isfile(os.path.join(pdir, fname)):
        return jsonify({"error": f"map file '{fname}' missing"}), 404
    mimetype = "image/png" if fname.lower().endswith(".png") else None
    return send_from_directory(pdir, fname, mimetype=mimetype)


@app.route("/api/dispatch/project/clear", methods=["POST", "DELETE"])
def api_dispatch_project_clear():
    sid = _current_session_id()
    if not sid:
        return jsonify({"ok": True})
    pdir = _dispatch_project_dir(sid)
    if os.path.isdir(pdir):
        shutil.rmtree(pdir, ignore_errors=True)
    return jsonify({"ok": True})


# ---------- dispatch analytics API (feature B, DB-backed — optional batch) ----------

def _dispatch_range_args():
    """Return (start_ts_str, end_ts_str). Defaults to whole ingested range."""
    start = request.args.get("start")
    end = request.args.get("end")
    if start and end:
        return start, end
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT MIN(ts) mn, MAX(ts) mx FROM dispatch_events")
            row = cur.fetchone() or {}
        s = start or (row["mn"].strftime("%Y-%m-%d %H:%M:%S") if row.get("mn") else "1970-01-01 00:00:00")
        e = end or (row["mx"].strftime("%Y-%m-%d %H:%M:%S") if row.get("mx") else "2099-12-31 23:59:59")
        return s, e
    finally:
        conn.close()


@app.route("/api/dispatch/range", methods=["GET"])
def dispatch_range():
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT MIN(ts) mn, MAX(ts) mx, COUNT(*) n FROM dispatch_events")
            r = cur.fetchone() or {}
        return jsonify({
            "min": r["mn"].isoformat() if r.get("mn") else None,
            "max": r["mx"].isoformat() if r.get("mx") else None,
            "count": r.get("n", 0),
        })
    finally:
        conn.close()


@app.route("/api/dispatch/summary", methods=["GET"])
def dispatch_summary():
    s, e = _dispatch_range_args()
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT event_type, COUNT(*) c FROM dispatch_events "
                "WHERE ts BETWEEN %s AND %s GROUP BY event_type",
                (s, e),
            )
            counts = {r["event_type"]: r["c"] for r in cur.fetchall()}
            # Command lifecycle: avg seconds from R007 receive to first
            # transfer_completed for the same command.
            cur.execute(
                "SELECT AVG(TIMESTAMPDIFF(SECOND, r.ts, c.ts)) avg_s "
                "FROM dispatch_events r JOIN dispatch_events c "
                "  ON r.command_id = c.command_id "
                "WHERE r.event_type='r007_received' AND c.event_type='transfer_completed' "
                "  AND r.ts BETWEEN %s AND %s",
                (s, e),
            )
            median_sec = (cur.fetchone() or {}).get("avg_s")
    finally:
        conn.close()
    r007 = counts.get("r007_received", 0) or 0
    done = counts.get("transfer_completed", 0) or 0
    return jsonify({
        "start": s, "end": e,
        "r007": r007,
        "transfer_initiated": counts.get("transfer_initiated", 0) or 0,
        "transfer_completed": done,
        "completion_rate": (done / r007) if r007 else None,
        "alarm_set": counts.get("alarm_set", 0) or 0,
        "vehicle_assigned": counts.get("vehicle_assigned", 0) or 0,
        "median_lifecycle_sec": float(median_sec) if median_sec is not None else None,
        "counts_by_type": counts,
    })


@app.route("/api/dispatch/timeseries", methods=["GET"])
def dispatch_timeseries():
    s, e = _dispatch_range_args()
    bucket = request.args.get("bucket", "hour")
    fmt = {"hour": "%Y-%m-%d %H:00", "day": "%Y-%m-%d",
           "minute": "%Y-%m-%d %H:%i"}.get(bucket, "%Y-%m-%d %H:00")
    types = request.args.get("types",
        "r007_received,transfer_initiated,transfer_completed,alarm_set").split(",")
    types = [t.strip() for t in types if t.strip()]
    if not types:
        return jsonify({"buckets": [], "series": {}})
    placeholders = ",".join(["%s"] * len(types))
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT DATE_FORMAT(ts, %s) b, event_type, COUNT(*) c "
                f"FROM dispatch_events WHERE ts BETWEEN %s AND %s "
                f"  AND event_type IN ({placeholders}) "
                f"GROUP BY b, event_type ORDER BY b",
                (fmt, s, e, *types),
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    buckets = sorted({r["b"] for r in rows})
    idx = {b: i for i, b in enumerate(buckets)}
    series = {t: [0] * len(buckets) for t in types}
    for r in rows:
        series[r["event_type"]][idx[r["b"]]] = r["c"]
    return jsonify({"buckets": buckets, "series": series})


@app.route("/api/dispatch/ports", methods=["GET"])
def dispatch_ports():
    s, e = _dispatch_range_args()
    kind = request.args.get("kind", "source")
    col = "source_port" if kind == "source" else "dest_port"
    limit = min(int(request.args.get("limit", 15)), 100)
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {col} p, COUNT(*) c FROM dispatch_events "
                f"WHERE event_type='r007_received' AND ts BETWEEN %s AND %s "
                f"  AND {col} IS NOT NULL AND {col} <> '' "
                f"GROUP BY p ORDER BY c DESC LIMIT %s",
                (s, e, limit),
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    return jsonify({"kind": kind, "rows": rows})


@app.route("/api/dispatch/agv", methods=["GET"])
def dispatch_agv():
    """Per-AGV: assigned count vs candidate count → fairness."""
    s, e = _dispatch_range_args()
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT vehicle_id, COUNT(DISTINCT command_id) assigned "
                "FROM dispatch_events "
                "WHERE event_type='vehicle_assigned' AND vehicle_id IS NOT NULL "
                "  AND ts BETWEEN %s AND %s "
                "GROUP BY vehicle_id",
                (s, e),
            )
            asg = {r["vehicle_id"]: r["assigned"] for r in cur.fetchall()}
            cur.execute(
                "SELECT vehicle_id, COUNT(DISTINCT command_id) candidate "
                "FROM dispatch_allowed_agv "
                "WHERE ts BETWEEN %s AND %s GROUP BY vehicle_id",
                (s, e),
            )
            cand = {r["vehicle_id"]: r["candidate"] for r in cur.fetchall()}
    finally:
        conn.close()
    vids = sorted(set(asg) | set(cand))
    rows = []
    for v in vids:
        a = asg.get(v, 0)
        c = cand.get(v, 0)
        rows.append({
            "vehicle_id": v,
            "assigned": a,
            "candidate": c,
            "hit_rate": (a / c) if c else None,
        })
    rows.sort(key=lambda x: x["assigned"], reverse=True)
    return jsonify({"rows": rows})


@app.route("/api/dispatch/alarms", methods=["GET"])
def dispatch_alarms():
    s, e = _dispatch_range_args()
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT alarm_id, alarm_level, COUNT(*) c, "
                "  COUNT(DISTINCT vehicle_id) vehicles, "
                "  GROUP_CONCAT(DISTINCT vehicle_id ORDER BY vehicle_id) vehicle_list "
                "FROM dispatch_events "
                "WHERE event_type='alarm_set' AND alarm_id IS NOT NULL "
                "  AND ts BETWEEN %s AND %s "
                "GROUP BY alarm_id, alarm_level ORDER BY c DESC LIMIT 20",
                (s, e),
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    return jsonify({"rows": rows})


# ---------- Project snapshots (per-site project/ archive) ----------

PROJECTS_ROOT = os.path.join(BASE_DIR, "projects")
PROJECT_LIVE = os.path.join(BASE_DIR, "project")
_SITE_RE = re.compile(r"^[\w.\- ]{1,80}$", re.UNICODE)


@app.route("/projects")
def projects_page():
    return render_template("projects.html", active="projects")


@app.route("/api/projects", methods=["GET"])
def api_projects_list():
    """List every snapshot grouped by site (newest first).

    Each row includes `on_disk` — false when the DB row is orphaned
    (projects/<id>/ dir missing). The UI dims those rows and hides
    download/restore actions but keeps delete available for cleanup."""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, site, label, file_count, total_bytes, created_at "
                "FROM project_snapshots ORDER BY site, created_at DESC"
            )
            rows = cur.fetchall()
        for r in rows:
            if r.get("created_at"):
                r["created_at"] = r["created_at"].isoformat()
            r["on_disk"] = os.path.isdir(os.path.join(PROJECTS_ROOT, str(r["id"])))
        sites = {}
        for r in rows:
            sites.setdefault(r["site"], []).append(r)
        orphans = sum(1 for r in rows if not r["on_disk"])
        return jsonify({"sites": sites, "total": len(rows), "orphans": orphans})
    finally:
        conn.close()


@app.route("/api/projects/upload", methods=["POST"])
def api_projects_upload():
    site = (request.form.get("site") or "").strip()
    label = (request.form.get("label") or "").strip()
    if not site or not _SITE_RE.match(site):
        return jsonify({"error": "site 名稱必填 (1-80 字元,只能字母/數字/._-/空格)"}), 400
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "至少要上傳 1 個檔案"}), 400

    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO project_snapshots (site, label, file_count, total_bytes) "
                "VALUES (%s, %s, 0, 0)",
                (site, label or None),
            )
            snap_id = cur.lastrowid

        os.makedirs(PROJECTS_ROOT, exist_ok=True)
        snap_dir = os.path.join(PROJECTS_ROOT, str(snap_id))
        os.makedirs(snap_dir, exist_ok=True)

        n = 0
        total = 0
        for up in files:
            raw = up.filename or ""
            base = raw.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            safe = base if re.match(r"^[\w.\-]+$", base) else secure_filename(base)
            if not safe:
                continue
            dst = os.path.join(snap_dir, safe)
            up.save(dst)
            total += os.stat(dst).st_size
            n += 1

        with conn.cursor() as cur:
            cur.execute(
                "UPDATE project_snapshots SET file_count=%s, total_bytes=%s WHERE id=%s",
                (n, total, snap_id),
            )
            cur.execute(
                "SELECT id, site, label, file_count, total_bytes, created_at "
                "FROM project_snapshots WHERE id=%s",
                (snap_id,),
            )
            row = cur.fetchone()
        if row and row.get("created_at"):
            row["created_at"] = row["created_at"].isoformat()
        return jsonify({"ok": True, "snapshot": row})
    finally:
        conn.close()


@app.route("/api/projects/<int:snap_id>/restore", methods=["POST"])
def api_projects_restore(snap_id):
    """Restore snapshot files back to project/. Auto-backs up current
    project/ as a new snapshot first so the operation is reversible."""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, site FROM project_snapshots WHERE id=%s", (snap_id,))
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "snapshot not found"}), 404
        snap_dir = os.path.join(PROJECTS_ROOT, str(snap_id))
        if not os.path.isdir(snap_dir):
            return jsonify({"error": "snapshot files missing on disk — DB row orphaned, use delete to clean up", "code": "orphaned"}), 410

        os.makedirs(PROJECT_LIVE, exist_ok=True)
        current = [f for f in os.listdir(PROJECT_LIVE)
                   if os.path.isfile(os.path.join(PROJECT_LIVE, f))]

        backup_id = None
        if current:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO project_snapshots (site, label, file_count, total_bytes) "
                    "VALUES (%s, %s, 0, 0)",
                    (row["site"], f"auto-backup before restore from #{snap_id}"),
                )
                backup_id = cur.lastrowid
            os.makedirs(PROJECTS_ROOT, exist_ok=True)
            b_dir = os.path.join(PROJECTS_ROOT, str(backup_id))
            os.makedirs(b_dir, exist_ok=True)
            b_total = 0
            for f in current:
                src = os.path.join(PROJECT_LIVE, f)
                dst = os.path.join(b_dir, f)
                shutil.copy2(src, dst)
                b_total += os.stat(dst).st_size
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE project_snapshots SET file_count=%s, total_bytes=%s WHERE id=%s",
                    (len(current), b_total, backup_id),
                )

        # Clear project/ files then copy snapshot in
        for f in os.listdir(PROJECT_LIVE):
            p = os.path.join(PROJECT_LIVE, f)
            if os.path.isfile(p):
                os.remove(p)
        n = 0
        for f in os.listdir(snap_dir):
            src = os.path.join(snap_dir, f)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(PROJECT_LIVE, f))
                n += 1
        return jsonify({"ok": True, "restored_files": n, "backup_id": backup_id})
    finally:
        conn.close()


@app.route("/api/projects/<int:snap_id>/files", methods=["GET"])
def api_projects_files(snap_id):
    """List files inside a snapshot (for the expand-to-browse UI)."""
    snap_dir = os.path.join(PROJECTS_ROOT, str(snap_id))
    if not os.path.isdir(snap_dir):
        return jsonify({"error": "snapshot files missing"}), 404
    files = []
    for name in sorted(os.listdir(snap_dir)):
        p = os.path.join(snap_dir, name)
        if os.path.isfile(p):
            files.append({"name": name, "size": os.stat(p).st_size})
    return jsonify({"files": files})


@app.route("/api/projects/<int:snap_id>/files/<path:name>", methods=["GET"])
def api_projects_file_get(snap_id, name):
    """Download a single file from a snapshot."""
    snap_dir = os.path.join(PROJECTS_ROOT, str(snap_id))
    safe = name if re.match(r"^[\w.\-]+$", name) else secure_filename(name)
    p = os.path.join(snap_dir, safe)
    if not os.path.isfile(p):
        return jsonify({"error": "not found"}), 404
    return send_from_directory(snap_dir, safe, as_attachment=True)


@app.route("/api/projects/<int:snap_id>/zip", methods=["GET"])
def api_projects_zip(snap_id):
    """Stream a zip of all files in the snapshot as an attachment."""
    import io
    import zipfile
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, site, label, created_at FROM project_snapshots WHERE id=%s",
                (snap_id,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return jsonify({"error": "snapshot not found"}), 404
    snap_dir = os.path.join(PROJECTS_ROOT, str(snap_id))
    if not os.path.isdir(snap_dir):
        return jsonify({"error": "snapshot files missing on disk — DB row orphaned, use delete to clean up", "code": "orphaned"}), 410

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(os.listdir(snap_dir)):
            p = os.path.join(snap_dir, name)
            if os.path.isfile(p):
                zf.write(p, arcname=name)
    buf.seek(0)
    date_tag = row["created_at"].strftime("%Y%m%d_%H%M%S") if row.get("created_at") else "snapshot"
    site_tag = re.sub(r"[^\w.-]+", "_", row["site"] or "site")
    fname = f"{site_tag}_{snap_id}_{date_tag}.zip"
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        attachment_filename=fname,
    )


@app.route("/api/projects/<int:snap_id>", methods=["DELETE"])
def api_projects_delete(snap_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM project_snapshots WHERE id=%s", (snap_id,))
            n = cur.rowcount
        snap_dir = os.path.join(PROJECTS_ROOT, str(snap_id))
        if os.path.isdir(snap_dir):
            shutil.rmtree(snap_dir, ignore_errors=True)
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


@app.route("/api/projects/<int:snap_id>", methods=["PATCH"])
def api_projects_update(snap_id):
    data = request.get_json(silent=True) or {}
    label = data.get("label")
    site = data.get("site")
    updates = []
    args = []
    if label is not None:
        updates.append("label=%s")
        args.append(label.strip() or None)
    if site is not None:
        s = site.strip()
        if not _SITE_RE.match(s):
            return jsonify({"error": "site 名稱格式不合"}), 400
        updates.append("site=%s")
        args.append(s)
    if not updates:
        return jsonify({"error": "no fields to update"}), 400
    args.append(snap_id)
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE project_snapshots SET {', '.join(updates)} WHERE id=%s",
                args,
            )
        return jsonify({"ok": True})
    finally:
        conn.close()


# ---------- Remote AMR routemap.json fetcher ----------

ROUTEMAPS_DIR = os.path.join(BASE_DIR, "routemaps")
_AMR_SSH_USER = _cfg.get("amr_ssh", "user", fallback="gyro")
_AMR_SSH_PASSWORD = _cfg.get("amr_ssh", "password", fallback="asdf")
_AMR_ROUTEMAP_PATH = _cfg.get("amr_ssh", "routemap_path",
                              fallback="/home/gyro/car_info/json/routemap.json")
_AMR_SSH_TIMEOUT = _cfg.getint("amr_ssh", "timeout", fallback=10)


def _read_vehicles_from_csv():
    """Return list of {vehicle_id, ip, port, model, enabled} from
    the first *_vehicles.csv found in project/."""
    import csv
    import glob
    files = sorted(glob.glob(os.path.join(BASE_DIR, "project", "*_vehicles.csv")))
    if not files:
        return [], None
    csv_path = files[0]
    out = []
    with open(csv_path, "r", encoding="utf-8-sig") as f:  # utf-8-sig strips BOM
        for row in csv.DictReader(f):
            vid = row.get("VehicleID", "").strip()
            ip = row.get("IP", "").strip()
            if not vid or not ip:
                continue
            out.append({
                "vehicle_id": vid,
                "ip": ip,
                "port": row.get("Port", "").strip(),
                "model": row.get("Model", "").strip(),
                "enabled": row.get("Enabled", "").strip().upper() == "TRUE",
                "default_floor": row.get("DefaultFloor", "").strip(),
                "service_zone": row.get("ServiceZone", "").strip(),
            })
    return out, os.path.basename(csv_path)


def _ssh_connect(ip, timeout=None):
    """Open a paramiko SSHClient. Raises on failure."""
    import paramiko
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        ip,
        username=_AMR_SSH_USER,
        password=_AMR_SSH_PASSWORD,
        timeout=timeout or _AMR_SSH_TIMEOUT,
        allow_agent=False,
        look_for_keys=False,
        banner_timeout=timeout or _AMR_SSH_TIMEOUT,
        auth_timeout=timeout or _AMR_SSH_TIMEOUT,
    )
    return client


@app.route("/routemaps")
def routemaps_page():
    return render_template("routemaps.html", active="routemaps")


@app.route("/api/routemaps/vehicles", methods=["GET"])
def api_routemaps_vehicles():
    """Return vehicle list parsed from project/*_vehicles.csv."""
    vehicles, csv_name = _read_vehicles_from_csv()
    return jsonify({
        "vehicles": vehicles,
        "csv_file": csv_name,
        "count": len(vehicles),
        "ssh_user": _AMR_SSH_USER,
        "remote_path": _AMR_ROUTEMAP_PATH,
    })


@app.route("/api/routemaps/test", methods=["POST"])
def api_routemaps_test():
    """Just verify SSH auth to a vehicle — no file transfer."""
    data = request.get_json(silent=True) or {}
    ip = (data.get("ip") or "").strip()
    if not ip:
        return jsonify({"ok": False, "error": "ip required"}), 400
    t0 = time.time()
    try:
        client = _ssh_connect(ip, timeout=5)
        client.close()
        return jsonify({"ok": True, "elapsed_ms": int((time.time() - t0) * 1000)})
    except Exception as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}",
                        "elapsed_ms": int((time.time() - t0) * 1000)})


@app.route("/api/routemaps/fetch", methods=["POST"])
def api_routemaps_fetch():
    """Fetch routemap.json from a list of {vehicle_id, ip} targets."""
    data = request.get_json(silent=True) or {}
    targets = data.get("targets") or []
    if not isinstance(targets, list) or not targets:
        return jsonify({"error": "targets (list of {vehicle_id, ip}) required"}), 400
    note = (data.get("note") or "").strip() or None
    os.makedirs(ROUTEMAPS_DIR, exist_ok=True)
    results = []
    for t in targets:
        vid = (t.get("vehicle_id") or "").strip()
        ip = (t.get("ip") or "").strip()
        if not vid or not ip:
            results.append({"vehicle_id": vid, "ip": ip, "ok": False, "error": "missing vehicle_id/ip"})
            continue
        t0 = time.time()
        try:
            client = _ssh_connect(ip)
            sftp = client.open_sftp()
            try:
                with sftp.file(_AMR_ROUTEMAP_PATH, "rb") as f:
                    content = f.read()
            finally:
                sftp.close()
                client.close()
        except Exception as e:
            results.append({
                "vehicle_id": vid, "ip": ip, "ok": False,
                "error": f"{type(e).__name__}: {e}",
                "elapsed_ms": int((time.time() - t0) * 1000),
            })
            continue

        # Persist: DB row + file on disk
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO routemap_snapshots (vehicle_id, ip, size_bytes, note) "
                    "VALUES (%s, %s, %s, %s)",
                    (vid, ip, len(content), note),
                )
                snap_id = cur.lastrowid
        finally:
            conn.close()
        try:
            with open(os.path.join(ROUTEMAPS_DIR, f"{snap_id}.json"), "wb") as f:
                f.write(content)
        except Exception as e:
            results.append({"vehicle_id": vid, "ip": ip, "ok": False,
                            "error": f"file save failed: {e}"})
            continue
        results.append({
            "vehicle_id": vid, "ip": ip, "ok": True,
            "snap_id": snap_id, "size": len(content),
            "elapsed_ms": int((time.time() - t0) * 1000),
        })
    return jsonify({"results": results})


@app.route("/api/routemaps", methods=["GET"])
def api_routemaps_list():
    """Return snapshots grouped by vehicle_id, newest first."""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, vehicle_id, ip, size_bytes, note, fetched_at "
                "FROM routemap_snapshots ORDER BY vehicle_id, fetched_at DESC"
            )
            rows = cur.fetchall()
        for r in rows:
            if r.get("fetched_at"):
                r["fetched_at"] = r["fetched_at"].isoformat()
            r["on_disk"] = os.path.isfile(os.path.join(ROUTEMAPS_DIR, f"{r['id']}.json"))
        vehicles = {}
        for r in rows:
            vehicles.setdefault(r["vehicle_id"], []).append(r)
        orphans = sum(1 for r in rows if not r["on_disk"])
        return jsonify({"vehicles": vehicles, "total": len(rows), "orphans": orphans})
    finally:
        conn.close()


@app.route("/api/routemaps/<int:snap_id>/data", methods=["GET"])
def api_routemaps_data(snap_id):
    """Return the stored JSON inline (not as attachment) so the analysis
    tab can parse it in the browser."""
    p = os.path.join(ROUTEMAPS_DIR, f"{snap_id}.json")
    if not os.path.isfile(p):
        return jsonify({"error": "not found"}), 404
    return send_from_directory(ROUTEMAPS_DIR, f"{snap_id}.json",
                               mimetype="application/json")


@app.route("/api/routemaps/<int:snap_id>", methods=["GET"])
def api_routemaps_download(snap_id):
    """Download the stored JSON file with a friendly filename."""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT vehicle_id, ip, fetched_at FROM routemap_snapshots WHERE id=%s",
                (snap_id,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return jsonify({"error": "snapshot not found"}), 404
    p = os.path.join(ROUTEMAPS_DIR, f"{snap_id}.json")
    if not os.path.isfile(p):
        return jsonify({"error": "file missing on disk — DB row orphaned", "code": "orphaned"}), 410
    ts = row["fetched_at"].strftime("%Y%m%d_%H%M%S") if row.get("fetched_at") else "snapshot"
    vid = re.sub(r"[^\w.-]+", "_", row["vehicle_id"] or "vehicle")
    fname = f"routemap_{vid}_{snap_id}_{ts}.json"
    return send_from_directory(
        ROUTEMAPS_DIR, f"{snap_id}.json",
        as_attachment=True, attachment_filename=fname,
        mimetype="application/json",
    )


@app.route("/api/routemaps/<int:snap_id>", methods=["DELETE"])
def api_routemaps_delete(snap_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM routemap_snapshots WHERE id=%s", (snap_id,))
            n = cur.rowcount
        p = os.path.join(ROUTEMAPS_DIR, f"{snap_id}.json")
        if os.path.isfile(p):
            try:
                os.remove(p)
            except Exception:
                pass
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


# ---------- Remote TSC server log fetcher ----------

SERVER_LOGS_DIR = os.path.join(BASE_DIR, "server_logs")
_TSC_SSH_USER = _cfg.get("tsc_server_ssh", "user", fallback="mcsadmin")
_TSC_SSH_PASSWORD = _cfg.get("tsc_server_ssh", "password", fallback="")
_TSC_SSH_TIMEOUT = _cfg.getint("tsc_server_ssh", "timeout", fallback=15)

# Source definitions — map source key → (kind, path/unit)
LOG_SOURCE_DEFS = {
    "ui_mgmt": ("file", _cfg.get("tsc_server_ssh", "ui_mgmt_dir",
                                  fallback="UI_Mgmt/log"), "UI_Mgmt log/"),
    "tsc":     ("file", _cfg.get("tsc_server_ssh", "tsc_dir",
                                  fallback="tsc/log"), "tsc log/"),
    "acsbridge_k11": ("file", _cfg.get("tsc_server_ssh", "acsbridge_dir",
                                        fallback="acsbridge_K11/log"),
                      "acsbridge_K11 log/"),
    "acsbridge_status": ("file", _cfg.get("tsc_server_ssh", "acsbridge_status_dir",
                                           fallback="acsbridge_Status/log"),
                         "acsbridge_Status log/"),
    "jcat_tsc":     ("jcat", _cfg.get("tsc_server_ssh", "jcat_tsc_unit",
                                       fallback="tsc"), "journalctl tsc"),
    "jcat_ui_mgmt": ("jcat", _cfg.get("tsc_server_ssh", "jcat_ui_mgmt_unit",
                                       fallback="UI_Mgmt"), "journalctl UI_Mgmt"),
}
_SITE_NAME_RE = re.compile(r"^[\w.\- ]{1,80}$", re.UNICODE)
_IP_RE = re.compile(r"^[\w.:\-]{1,64}$")


def _tsc_ssh_connect(ip, port=22, timeout=None):
    import paramiko
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        ip, port=int(port or 22),
        username=_TSC_SSH_USER,
        password=_TSC_SSH_PASSWORD,
        timeout=timeout or _TSC_SSH_TIMEOUT,
        allow_agent=False, look_for_keys=False,
        banner_timeout=timeout or _TSC_SSH_TIMEOUT,
        auth_timeout=timeout or _TSC_SSH_TIMEOUT,
    )
    return client


@app.route("/server-logs")
def server_logs_page():
    return render_template("server_logs.html", active="server_logs")


# ---- Server (tsc_servers) CRUD --------------------------------

@app.route("/api/tsc-servers", methods=["GET"])
def api_tsc_servers_list():
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, site, ip, port, note, created_at "
                "FROM tsc_servers ORDER BY site"
            )
            rows = cur.fetchall()
        for r in rows:
            if r.get("created_at"):
                r["created_at"] = r["created_at"].isoformat()
        return jsonify({
            "servers": rows,
            "ssh_user": _TSC_SSH_USER,
            "sources": [
                {"key": k, "kind": v[0], "path": v[1], "label": v[2]}
                for k, v in LOG_SOURCE_DEFS.items()
            ],
        })
    finally:
        conn.close()


@app.route("/api/tsc-servers", methods=["POST"])
def api_tsc_servers_create():
    data = request.get_json(silent=True) or {}
    site = (data.get("site") or "").strip()
    ip = (data.get("ip") or "").strip()
    port = int(data.get("port") or 22)
    note = (data.get("note") or "").strip() or None
    if not _SITE_NAME_RE.match(site):
        return jsonify({"error": "site 名稱格式不合 (1-80 字元,字母/數字/._- 和空格)"}), 400
    if not _IP_RE.match(ip):
        return jsonify({"error": "IP 格式不合"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    "INSERT INTO tsc_servers (site, ip, port, note) VALUES (%s, %s, %s, %s)",
                    (site, ip, port, note),
                )
                sid = cur.lastrowid
            except pymysql.err.IntegrityError:
                return jsonify({"error": f"site '{site}' 已存在"}), 409
            cur.execute(
                "SELECT id, site, ip, port, note, created_at FROM tsc_servers WHERE id=%s",
                (sid,),
            )
            row = cur.fetchone()
        if row.get("created_at"):
            row["created_at"] = row["created_at"].isoformat()
        return jsonify({"ok": True, "server": row})
    finally:
        conn.close()


@app.route("/api/tsc-servers/<int:sid>", methods=["PATCH"])
def api_tsc_servers_update(sid):
    data = request.get_json(silent=True) or {}
    updates, args = [], []
    if "site" in data:
        s = (data["site"] or "").strip()
        if not _SITE_NAME_RE.match(s):
            return jsonify({"error": "site 名稱格式不合"}), 400
        updates.append("site=%s"); args.append(s)
    if "ip" in data:
        ip = (data["ip"] or "").strip()
        if not _IP_RE.match(ip):
            return jsonify({"error": "IP 格式不合"}), 400
        updates.append("ip=%s"); args.append(ip)
    if "port" in data:
        updates.append("port=%s"); args.append(int(data["port"] or 22))
    if "note" in data:
        updates.append("note=%s"); args.append((data["note"] or "").strip() or None)
    if not updates:
        return jsonify({"error": "no fields to update"}), 400
    args.append(sid)
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE tsc_servers SET {', '.join(updates)} WHERE id=%s", args)
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/tsc-servers/<int:sid>", methods=["DELETE"])
def api_tsc_servers_delete(sid):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tsc_servers WHERE id=%s", (sid,))
            n = cur.rowcount
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


# ---- Server log fetch helpers ---------------------------------

def _load_server(sid):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, site, ip, port FROM tsc_servers WHERE id=%s", (sid,)
            )
            return cur.fetchone()
    finally:
        conn.close()


def _resolve_source(source_key):
    spec = LOG_SOURCE_DEFS.get(source_key)
    if not spec:
        raise ValueError(f"unknown source '{source_key}'")
    return spec  # (kind, path_or_unit, label)


def _list_remote_dir(sftp, remote_dir, date_str, today_str):
    """Return [{name, size}] of files in remote_dir matching the date pattern.

    Today: *.log      Past: *.log.<date>"""
    try:
        entries = sftp.listdir_attr(remote_dir)
    except FileNotFoundError:
        return []
    is_today = (date_str == today_str)
    out = []
    for a in entries:
        name = a.filename
        if is_today:
            if name.endswith(".log"):
                out.append({"name": name, "size": a.st_size})
        else:
            if name.endswith(f".log.{date_str}"):
                out.append({"name": name, "size": a.st_size})
    out.sort(key=lambda x: x["name"])
    return out


def _tsc_test_endpoint():
    return None


@app.route("/api/server-logs/test", methods=["POST"])
def api_server_logs_test():
    """Just verify SSH auth to a server (no fetch)."""
    data = request.get_json(silent=True) or {}
    sid = data.get("server_id")
    srv = _load_server(int(sid)) if sid else None
    if not srv:
        return jsonify({"ok": False, "error": "server not found"}), 404
    t0 = time.time()
    try:
        client = _tsc_ssh_connect(srv["ip"], srv["port"], timeout=8)
        client.close()
        return jsonify({"ok": True, "elapsed_ms": int((time.time() - t0) * 1000)})
    except Exception as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}",
                        "elapsed_ms": int((time.time() - t0) * 1000)})


@app.route("/api/server-logs/list-remote", methods=["POST"])
def api_server_logs_list_remote():
    """Preview candidate files for a (server, source, date_from..date_to)
    combination. Response always includes `days: [...]` — one entry per
    day in the range, whether it's a single date or a range."""
    data = request.get_json(silent=True) or {}
    sid = data.get("server_id")
    source = (data.get("source") or "").strip()
    if not sid or not source:
        return jsonify({"error": "server_id / source required"}), 400
    dates, err = _parse_date_range(data)
    if err:
        return jsonify({"error": err}), 400
    srv = _load_server(int(sid))
    if not srv:
        return jsonify({"error": "server not found"}), 404
    try:
        kind, path_or_unit, label = _resolve_source(source)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if kind == "jcat":
        days = [{"date": d, "command": _build_jcat_cmd(path_or_unit, d)}
                for d in dates]
        return jsonify({
            "kind": "jcat", "source": source, "label": label,
            "days": days, "total": len(dates),
            "note": "journalctl 每天各撈一段 (一天 = 一個 snapshot),沒有多檔可選",
        })

    # file kind — one SSH session for the whole range
    try:
        client = _tsc_ssh_connect(srv["ip"], srv["port"])
        try:
            sftp = client.open_sftp()
            home = sftp.normalize(".")
            remote_dir = home.rstrip("/") + "/" + path_or_unit.lstrip("/")
            today = _now_date_str()
            days = []
            total_files = 0
            for d in dates:
                files = _list_remote_dir(sftp, remote_dir, d, today)
                days.append({"date": d, "count": len(files), "files": files})
                total_files += len(files)
            sftp.close()
        finally:
            client.close()
        return jsonify({
            "kind": "file", "source": source, "label": label,
            "remote_dir": remote_dir, "today": today,
            "days": days, "total": len(dates), "total_files": total_files,
        })
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


def _now_date_str():
    from datetime import datetime as _dt
    return _dt.now().strftime("%Y-%m-%d")


def _build_jcat_cmd(unit, date_str):
    since = f"{date_str} 00:00:00"
    until = f"{date_str} 23:59:59"
    # Shell-escape unit + timestamps
    def q(x):
        return "'" + str(x).replace("'", "'\\''") + "'"
    return f"journalctl -u {q(unit)} --since {q(since)} --until {q(until)} --no-pager"


def _parse_date_range(data):
    """Return (list_of_date_strs, err_message).

    Accepts either:
      - date_from + date_to (inclusive range)
      - date (single day, backwards compat)
    """
    from datetime import datetime as _dt, timedelta as _td
    df = (data.get("date_from") or data.get("date") or "").strip()
    dt = (data.get("date_to")   or data.get("date") or "").strip()
    if not df or not dt:
        return [], "date (or date_from + date_to) required"
    try:
        d1 = _dt.strptime(df, "%Y-%m-%d").date()
        d2 = _dt.strptime(dt, "%Y-%m-%d").date()
    except ValueError:
        return [], "invalid date format (expected YYYY-MM-DD)"
    if d2 < d1:
        d1, d2 = d2, d1
    if (d2 - d1).days > 60:
        return [], "range too large (max 60 days)"
    out = []
    cur = d1
    while cur <= d2:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += _td(days=1)
    return out, None


@app.route("/api/server-logs/fetch", methods=["POST"])
def api_server_logs_fetch():
    """Fetch logs for {server_id, source, date_from..date_to}.

    For file sources, `files` may be:
      - null / omitted → fetch all matching files for every day in range
      - a list of {date, name} → only fetch those specific per-day files
      - a list of strings (legacy) → treat as filenames for the single date
    For journalctl sources, one snapshot is created per day in the range.
    """
    data = request.get_json(silent=True) or {}
    sid = data.get("server_id")
    source = (data.get("source") or "").strip()
    only_files = data.get("files") or None
    note = (data.get("note") or "").strip() or None
    if not sid or not source:
        return jsonify({"error": "server_id / source required"}), 400
    dates, err = _parse_date_range(data)
    if err:
        return jsonify({"error": err}), 400
    srv = _load_server(int(sid))
    if not srv:
        return jsonify({"error": "server not found"}), 404
    try:
        kind, path_or_unit, label = _resolve_source(source)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    # Build filter set: per-day filename whitelist
    only_by_day = None
    if only_files:
        only_by_day = {}
        for item in only_files:
            if isinstance(item, dict) and item.get("date") and item.get("name"):
                only_by_day.setdefault(item["date"], set()).add(item["name"])
            elif isinstance(item, str) and len(dates) == 1:
                only_by_day.setdefault(dates[0], set()).add(item)

    os.makedirs(SERVER_LOGS_DIR, exist_ok=True)
    results = []
    t0 = time.time()
    try:
        client = _tsc_ssh_connect(srv["ip"], srv["port"])
    except Exception as e:
        return jsonify({"error": f"SSH 連線失敗: {type(e).__name__}: {e}",
                        "elapsed_ms": int((time.time() - t0) * 1000)}), 500

    try:
        if kind == "file":
            sftp = client.open_sftp()
            try:
                home = sftp.normalize(".")
                remote_dir = home.rstrip("/") + "/" + path_or_unit.lstrip("/")
                today = _now_date_str()
                for date_str in dates:
                    candidates = _list_remote_dir(sftp, remote_dir, date_str, today)
                    if only_by_day is not None:
                        keep = only_by_day.get(date_str, set())
                        candidates = [c for c in candidates if c["name"] in keep]
                    for c in candidates:
                        remote_path = remote_dir + "/" + c["name"]
                        r = _save_one_snapshot(
                            srv, source, date_str, c["name"], note,
                            reader_fn=lambda p=remote_path: _sftp_read_all(sftp, p),
                        )
                        r["date"] = date_str
                        results.append(r)
            finally:
                sftp.close()
        elif kind == "jcat":
            for date_str in dates:
                cmd = _build_jcat_cmd(path_or_unit, date_str)
                try:
                    content, stderr = _ssh_exec_capture(client, cmd)
                except Exception as e:
                    results.append({"ok": False, "date": date_str,
                                    "error": f"{type(e).__name__}: {e}"})
                    continue
                fake_name = f"jcat-{path_or_unit}-{date_str}.log"
                r = _save_one_snapshot(
                    srv, source, date_str, None, note,
                    content=content,
                    warn=stderr[:200] if stderr else None,
                )
                r["remote_filename"] = fake_name
                r["date"] = date_str
                if stderr:
                    r["stderr"] = stderr[:200]
                results.append(r)
    except Exception as e:
        results.append({"ok": False, "error": f"{type(e).__name__}: {e}"})
    finally:
        client.close()

    return jsonify({
        "results": results,
        "count": len(results),
        "success": sum(1 for r in results if r.get("ok")),
        "days": len(dates),
        "elapsed_ms": int((time.time() - t0) * 1000),
    })


def _sftp_read_all(sftp, remote_path):
    with sftp.file(remote_path, "rb") as f:
        return f.read()


def _ssh_exec_capture(client, cmd, timeout=30):
    """Run a command on the SSH channel, return (stdout_bytes, stderr_str)."""
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read()
    err = stderr.read().decode("utf-8", errors="replace")
    return out, err


def _save_one_snapshot(srv, source, date_str, remote_filename, note,
                       reader_fn=None, content=None, warn=None):
    """Insert DB row + save file. Returns a result dict."""
    if content is None and reader_fn is not None:
        try:
            content = reader_fn()
        except Exception as e:
            return {"ok": False, "source": source, "remote_filename": remote_filename,
                    "error": f"{type(e).__name__}: {e}"}
    if content is None:
        return {"ok": False, "source": source, "remote_filename": remote_filename,
                "error": "no content"}
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tsc_server_log_snapshots "
                "(server_id, site, ip, source, remote_filename, log_date, size_bytes, note) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (srv["id"], srv["site"], srv["ip"], source, remote_filename,
                 date_str, len(content), note),
            )
            snap_id = cur.lastrowid
    finally:
        conn.close()
    try:
        with open(os.path.join(SERVER_LOGS_DIR, f"{snap_id}.log"), "wb") as f:
            f.write(content)
    except Exception as e:
        return {"ok": False, "snap_id": snap_id, "source": source,
                "remote_filename": remote_filename,
                "error": f"file save failed: {e}"}
    r = {"ok": True, "snap_id": snap_id, "source": source,
         "remote_filename": remote_filename, "size": len(content)}
    if warn:
        r["warning"] = warn
    return r


@app.route("/api/server-logs", methods=["GET"])
def api_server_logs_list():
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, server_id, site, ip, source, remote_filename, "
                "log_date, size_bytes, fetched_at, note "
                "FROM tsc_server_log_snapshots ORDER BY fetched_at DESC LIMIT 500"
            )
            rows = cur.fetchall()
        for r in rows:
            if r.get("fetched_at"):
                r["fetched_at"] = r["fetched_at"].isoformat()
            if r.get("log_date"):
                r["log_date"] = r["log_date"].isoformat()
            r["on_disk"] = os.path.isfile(os.path.join(SERVER_LOGS_DIR, f"{r['id']}.log"))
        orphans = sum(1 for r in rows if not r["on_disk"])
        return jsonify({"snapshots": rows, "total": len(rows), "orphans": orphans})
    finally:
        conn.close()


@app.route("/api/server-logs/<int:snap_id>", methods=["GET"])
def api_server_logs_download(snap_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT site, source, remote_filename, log_date "
                "FROM tsc_server_log_snapshots WHERE id=%s", (snap_id,)
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return jsonify({"error": "not found"}), 404
    p = os.path.join(SERVER_LOGS_DIR, f"{snap_id}.log")
    if not os.path.isfile(p):
        return jsonify({"error": "file missing on disk", "code": "orphaned"}), 410
    date_str = row["log_date"].strftime("%Y%m%d") if row.get("log_date") else "unknown"
    orig = row.get("remote_filename") or f"jcat-{row['source']}-{date_str}"
    safe = re.sub(r"[^\w.-]+", "_", orig)
    site = re.sub(r"[^\w.-]+", "_", row["site"] or "site")
    fname = f"{site}_{row['source']}_{date_str}_{safe}"
    return send_from_directory(SERVER_LOGS_DIR, f"{snap_id}.log",
                               as_attachment=True, attachment_filename=fname,
                               mimetype="text/plain")


@app.route("/api/server-logs/to-session", methods=["POST"])
def api_server_logs_to_session():
    """Copy one or more fetched server-log snapshots into the shared /logs
    session, so analysis pages (/stats#flow, #erack, ...) can consume them
    without re-uploading. Default origin = 'site' (現場)."""
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "ids (list) required"}), 400
    origin = (data.get("origin") or LOG_ORIGIN_DEFAULT).strip()
    if origin not in LOG_ORIGINS:
        return jsonify({"error": f"origin must be one of {LOG_ORIGINS}"}), 400

    sid = _current_session_id() or _new_session_id()
    dest_dir = _origin_dir(sid, origin, create=True)

    placeholders = ",".join(["%s"] * len(ids))
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT id, site, source, remote_filename, log_date "
                f"FROM tsc_server_log_snapshots WHERE id IN ({placeholders})",
                tuple(int(x) for x in ids),
            )
            rows = cur.fetchall()
    finally:
        conn.close()

    # Current session bytes for quota check
    current_bytes = 0
    for _n, _k, path, _o in _iter_session_files(sid):
        try:
            current_bytes += os.stat(path).st_size
        except Exception:
            pass

    results = []
    for r in rows:
        src = os.path.join(SERVER_LOGS_DIR, f"{r['id']}.log")
        if not os.path.isfile(src):
            results.append({"id": r["id"], "ok": False, "error": "source file missing on disk"})
            continue

        # Preserve original filename so log classifier can categorize correctly.
        # For journalctl, build a synthetic filename (won't match any pattern → 'unknown' feature)
        if r["remote_filename"]:
            tgt_name = r["remote_filename"]
        else:
            date_str = r["log_date"].strftime("%Y-%m-%d") if r["log_date"] else "unknown"
            unit_map = {"jcat_tsc": "tsc", "jcat_ui_mgmt": "UI_Mgmt"}
            unit = unit_map.get(r["source"], r["source"])
            tgt_name = f"jcat-{unit}-{date_str}.log"

        # If a file with this name already exists in the destination origin,
        # prefix with site to disambiguate (site A vs site B may both have acsbridge.log)
        tgt_path = os.path.join(dest_dir, tgt_name)
        if os.path.isfile(tgt_path):
            safe_site = re.sub(r"[^\w.-]+", "_", r["site"] or "site")
            tgt_name = f"{safe_site}__{tgt_name}"
            tgt_path = os.path.join(dest_dir, tgt_name)

        try:
            size = os.stat(src).st_size
        except Exception:
            size = 0
        if current_bytes + size > SESSION_HARD_BYTES:
            results.append({
                "id": r["id"], "ok": False,
                "error": f"would exceed {SESSION_HARD_BYTES // 1024**3} GB session limit — 先清 /logs",
            })
            continue

        try:
            shutil.copy2(src, tgt_path)
            current_bytes += size
            kind = _classify_kind(tgt_name)
            results.append({
                "id": r["id"], "ok": True,
                "target_name": tgt_name,
                "size": size,
                "origin": origin,
                "kind": kind,
                "feature": _feature_of(kind),
            })
        except Exception as e:
            results.append({"id": r["id"], "ok": False, "error": str(e)})

    resp = jsonify({
        "results": results,
        "total": len(results),
        "success": sum(1 for r in results if r.get("ok")),
        "session_id": sid,
    })
    resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_SECS, httponly=False)
    return resp


@app.route("/api/server-logs/<int:snap_id>", methods=["DELETE"])
def api_server_logs_delete(snap_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tsc_server_log_snapshots WHERE id=%s", (snap_id,))
            n = cur.rowcount
        p = os.path.join(SERVER_LOGS_DIR, f"{snap_id}.log")
        if os.path.isfile(p):
            try: os.remove(p)
            except Exception: pass
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


# ---------- 驗收清單 (acceptance checklist: tsc / acsbridge) ----------
# Item template per component + one run per version update. Creating a
# run snapshots the enabled items into acceptance_results, so template
# edits only affect later runs. A closed run (closed_at set) is read-only.

_ACC_RESULTS = ("pass", "fail", "na")
_ACC_ITEM_COLS = "id, component, category, title, expected, log_key, sample_log, sort_order, enabled"
_ACC_RUN_TEXT = (("version", 80), ("site", 80), ("tester", 80), ("note", 500))
# Config file fetched over SSH per run, relative to the SSH user's home.
_ACC_CONFIG_FILES = {
    "acsbridge": _cfg.get("tsc_server_ssh", "acsbridge_config", fallback="acsbridge_K11/config.py"),
}
_ACC_CONFIG_MAX_BYTES = 2 * 1024 * 1024
# Remote dir with acsbridge.log* and tsc.log* — acsbridge writes the S6F11
# events it receives from TSC to tsc.log, so both components read here.
_ACC_LOG_DIR = LOG_SOURCE_DEFS["acsbridge_k11"][1].strip("/")
# tsc also reads Gyro_<vehicle>_raw.log* (AMR packets, P89) and
# action_logger.log* (batch plans, oven order) from tsc's own log dir.
_ACC_RAW_LOG_DIR = LOG_SOURCE_DEFS["tsc"][1].strip("/")
_ACC_PASTE_MAX_BYTES = 100 * 1024


def _acc_component(value):
    from acceptance import COMPONENTS
    return value if value in COMPONENTS else None


def _acc_iso(row):
    for k, v in row.items():
        if isinstance(v, datetime):
            row[k] = v.isoformat()
    return row


def _acc_seed_items(cur, component):
    """Insert each SEED_SETS entry the first time it's seen. The flag row in
    `settings` makes every set one-shot (and race-safe via INSERT IGNORE);
    a set seeded later is appended after the existing items, with its Spec
    from acceptance_samples.json."""
    from acceptance import SEED_SETS, load_samples
    samples = None
    for suffix, items in SEED_SETS[component]:
        cur.execute(
            "INSERT IGNORE INTO settings (`name`, `value`) VALUES (%s, '1')",
            ("acceptance_seeded_" + component + suffix,),
        )
        if cur.rowcount == 0:
            continue
        cur.execute(
            "SELECT COALESCE(MAX(sort_order), 0) AS n FROM acceptance_items WHERE component=%s",
            (component,),
        )
        base = int(cur.fetchone()["n"])
        if samples is None:
            samples = load_samples().get(component, {})
        cur.executemany(
            "INSERT INTO acceptance_items (component, category, title, expected, log_key, sample_log, sort_order) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [(component, cat, title, expected, key, samples.get(key) if key else None, base + (i + 1) * 10)
             for i, (cat, key, title, expected) in enumerate(items)],
        )
    # Spec from acceptance_samples.json, once, for items seeded before
    # samples existed; only fills empty ones so anything edited in 清單範本
    # is kept.
    cur.execute(
        "INSERT IGNORE INTO settings (`name`, `value`) VALUES (%s, '1')",
        ("acceptance_seeded_" + component + "_samples",),
    )
    if cur.rowcount:
        samples = load_samples().get(component, {})
        if samples:
            cur.executemany(
                "UPDATE acceptance_items SET sample_log=%s "
                "WHERE component=%s AND log_key=%s AND sample_log IS NULL",
                [(text, component, key) for key, text in samples.items()],
            )


def _acc_item_fields(data, partial):
    """Validate item fields from a JSON body → (fields, error)."""
    out = {}
    from acceptance import strip_log_time
    for key, limit in (("category", 80), ("title", 200), ("expected", 500), ("log_key", 64), ("sample_log", 20000)):
        if key in data:
            v = (data[key] or "").strip()
            if key == "sample_log":   # Spec: message format, no log timestamps
                v = strip_log_time(v).strip()
            if len(v) > limit:
                return None, f"{key} 最多 {limit} 字"
            out[key] = v or None
    for key in ("category", "title"):
        if (not partial or key in out) and not out.get(key):
            return None, f"{key} 必填"
    if "sort_order" in data:
        try:
            out["sort_order"] = int(data["sort_order"])
        except (TypeError, ValueError):
            return None, "sort_order 需為整數"
    if "enabled" in data:
        out["enabled"] = 1 if data["enabled"] else 0
    return out, None


def _acc_fetch_runs(cur, where, args):
    cur.execute(
        "SELECT r.id, r.component, r.version, r.site, r.tester, r.note, r.created_at, "
        "r.closed_at, r.evidence_at, r.evidence_files, r.evidence_range, "
        "c.n_total, c.n_pass, c.n_fail, c.n_na "
        "FROM acceptance_runs r LEFT JOIN ("
        "  SELECT run_id, COUNT(*) AS n_total, SUM(result='pass') AS n_pass, "
        "         SUM(result='fail') AS n_fail, SUM(result='na') AS n_na "
        "  FROM acceptance_results GROUP BY run_id"
        ") c ON c.run_id = r.id "
        f"WHERE {where} ORDER BY r.id DESC",
        args,
    )
    rows = cur.fetchall()
    for r in rows:
        for k in ("n_total", "n_pass", "n_fail", "n_na"):
            r[k] = int(r[k] or 0)   # SUM() comes back as Decimal
        _acc_iso(r)
    return rows


def _acc_run_locked(cur, run_id):
    """None if the run is open, else a (response, status) to return."""
    cur.execute("SELECT closed_at FROM acceptance_runs WHERE id=%s", (run_id,))
    row = cur.fetchone()
    if not row:
        return jsonify({"error": "驗收紀錄不存在"}), 404
    if row["closed_at"]:
        return jsonify({"error": "已完成驗收,先「重新開啟」才能修改"}), 409
    return None


@app.route("/acceptance")
def acceptance_page():
    return render_template("acceptance.html", active="acceptance")


@app.route("/api/acceptance/items", methods=["GET"])
def api_acceptance_items():
    comp = _acc_component(request.args.get("component"))
    if not comp:
        return jsonify({"error": "component 需為 tsc / acsbridge"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            _acc_seed_items(cur, comp)
            cur.execute(
                f"SELECT {_ACC_ITEM_COLS} FROM acceptance_items "
                "WHERE component=%s ORDER BY sort_order, id",
                (comp,),
            )
            rows = cur.fetchall()
        return jsonify({"items": rows})
    finally:
        conn.close()


@app.route("/api/acceptance/items", methods=["POST"])
def api_acceptance_item_create():
    data = request.get_json(silent=True) or {}
    comp = _acc_component(data.get("component"))
    if not comp:
        return jsonify({"error": "component 需為 tsc / acsbridge"}), 400
    fields, err = _acc_item_fields(data, partial=False)
    if err:
        return jsonify({"error": err}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            _acc_seed_items(cur, comp)
            if "sort_order" not in fields:
                cur.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) + 10 AS n "
                    "FROM acceptance_items WHERE component=%s",
                    (comp,),
                )
                fields["sort_order"] = int(cur.fetchone()["n"])
            cols = ["component"] + list(fields)
            cur.execute(
                f"INSERT INTO acceptance_items ({', '.join(cols)}) "
                f"VALUES ({', '.join(['%s'] * len(cols))})",
                [comp] + list(fields.values()),
            )
            cur.execute(f"SELECT {_ACC_ITEM_COLS} FROM acceptance_items WHERE id=%s", (cur.lastrowid,))
            row = cur.fetchone()
        return jsonify({"ok": True, "item": row})
    finally:
        conn.close()


@app.route("/api/acceptance/items/<int:item_id>", methods=["PATCH"])
def api_acceptance_item_update(item_id):
    fields, err = _acc_item_fields(request.get_json(silent=True) or {}, partial=True)
    if err:
        return jsonify({"error": err}), 400
    if not fields:
        return jsonify({"error": "no fields to update"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE acceptance_items SET {', '.join(k + '=%s' for k in fields)} WHERE id=%s",
                list(fields.values()) + [item_id],
            )
            cur.execute(f"SELECT {_ACC_ITEM_COLS} FROM acceptance_items WHERE id=%s", (item_id,))
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "項目不存在"}), 404
        return jsonify({"ok": True, "item": row})
    finally:
        conn.close()


@app.route("/api/acceptance/items/<int:item_id>", methods=["DELETE"])
def api_acceptance_item_delete(item_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM acceptance_items WHERE id=%s", (item_id,))
            n = cur.rowcount
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


@app.route("/api/acceptance/runs", methods=["GET"])
def api_acceptance_runs():
    comp = _acc_component(request.args.get("component"))
    if not comp:
        return jsonify({"error": "component 需為 tsc / acsbridge"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            runs = _acc_fetch_runs(cur, "r.component=%s", (comp,))
        return jsonify({"runs": runs})
    finally:
        conn.close()


@app.route("/api/acceptance/runs", methods=["POST"])
def api_acceptance_run_create():
    data = request.get_json(silent=True) or {}
    comp = _acc_component(data.get("component"))
    if not comp:
        return jsonify({"error": "component 需為 tsc / acsbridge"}), 400
    vals = {}
    for key, limit in _ACC_RUN_TEXT:
        v = (data.get(key) or "").strip()
        if len(v) > limit:
            return jsonify({"error": f"{key} 最多 {limit} 字"}), 400
        vals[key] = v or None
    if not vals["version"]:
        return jsonify({"error": "版本必填"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            _acc_seed_items(cur, comp)
            cur.execute(
                "SELECT id, category, title, expected, log_key, sample_log, sort_order FROM acceptance_items "
                "WHERE component=%s AND enabled=1 ORDER BY sort_order, id",
                (comp,),
            )
            items = cur.fetchall()
            if not items:
                return jsonify({"error": "清單範本沒有啟用中的項目"}), 400
            conn.begin()
            cur.execute(
                "INSERT INTO acceptance_runs (component, version, site, tester, note) "
                "VALUES (%s, %s, %s, %s, %s)",
                (comp, vals["version"], vals["site"], vals["tester"], vals["note"]),
            )
            run_id = cur.lastrowid
            cur.executemany(
                "INSERT INTO acceptance_results "
                "(run_id, item_id, category, title, expected, log_key, sample_log, sort_order) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [(run_id, it["id"], it["category"], it["title"], it["expected"],
                  it["log_key"], it["sample_log"], it["sort_order"]) for it in items],
            )
            conn.commit()
            run = _acc_fetch_runs(cur, "r.id=%s", (run_id,))[0]
        return jsonify({"ok": True, "run": run})
    finally:
        conn.close()


@app.route("/api/acceptance/runs/<int:run_id>", methods=["GET"])
def api_acceptance_run_get(run_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            runs = _acc_fetch_runs(cur, "r.id=%s", (run_id,))
            if not runs:
                return jsonify({"error": "驗收紀錄不存在"}), 404
            run = runs[0]
            # Runs created before an item had a Spec fall back to the template's.
            cur.execute(
                "SELECT x.id, x.item_id, x.category, x.title, x.expected, x.log_key, "
                "COALESCE(x.sample_log, i.sample_log) AS sample_log, x.sort_order, "
                "x.result, x.note, x.log_count, x.checked_at, x.pasted_log, x.pasted_hits, x.pasted_at, x.pasted_auto "
                "FROM acceptance_results x LEFT JOIN acceptance_items i ON i.id = x.item_id "
                "WHERE x.run_id=%s ORDER BY x.sort_order, x.id",
                (run_id,),
            )
            results = [_acc_iso(r) for r in cur.fetchall()]
            # Previous run of the same component → per-item result, so a
            # regression (上次通過、這次失敗) is visible at a glance.
            cur.execute(
                "SELECT id, version FROM acceptance_runs "
                "WHERE component=%s AND id<%s ORDER BY id DESC LIMIT 1",
                (run["component"], run_id),
            )
            prev = cur.fetchone()
            prev_results = {}
            if prev:
                cur.execute(
                    "SELECT item_id, result FROM acceptance_results "
                    "WHERE run_id=%s AND item_id IS NOT NULL",
                    (prev["id"],),
                )
                prev_results = {str(r["item_id"]): r["result"] for r in cur.fetchall()}
            cur.execute(
                "SELECT server_id, site, ip, remote_path, content, size_bytes, fetched_at "
                "FROM acceptance_configs WHERE run_id=%s",
                (run_id,),
            )
            config = cur.fetchone()
            # Enabled template items this run doesn't have (added to 清單範本
            # after the run was created) — offered via /sync.
            cur.execute(
                "SELECT i.id, i.category, i.title, i.log_key FROM acceptance_items i "
                "WHERE i.component=%s AND i.enabled=1 AND NOT EXISTS ("
                "  SELECT 1 FROM acceptance_results x WHERE x.run_id=%s AND x.item_id=i.id) "
                "ORDER BY i.sort_order, i.id",
                (run["component"], run_id),
            )
            missing = cur.fetchall()
        return jsonify({
            "run": run, "results": results, "prev": prev, "prev_results": prev_results,
            "config_path": _ACC_CONFIG_FILES.get(run["component"]),
            "log_dir": _ACC_LOG_DIR,
            "raw_log_dir": _ACC_RAW_LOG_DIR if run["component"] == "tsc" else None,
            "config": _acc_iso(config) if config else None,
            "missing_items": missing,
        })
    finally:
        conn.close()


@app.route("/api/acceptance/runs/<int:run_id>/sync", methods=["POST"])
def api_acceptance_run_sync(run_id):
    """Add enabled template items the run doesn't have yet (snapshotted like
    at creation). Existing results are left as they are."""
    conn = db()
    try:
        with conn.cursor() as cur:
            locked = _acc_run_locked(cur, run_id)
            if locked:
                return locked
            cur.execute(
                "INSERT INTO acceptance_results "
                "(run_id, item_id, category, title, expected, log_key, sample_log, sort_order) "
                "SELECT r.id, i.id, i.category, i.title, i.expected, i.log_key, i.sample_log, i.sort_order "
                "FROM acceptance_items i JOIN acceptance_runs r ON r.id=%s AND r.component=i.component "
                "WHERE i.enabled=1 AND NOT EXISTS ("
                "  SELECT 1 FROM acceptance_results x WHERE x.run_id=r.id AND x.item_id=i.id)",
                (run_id,),
            )
            added = cur.rowcount
        return jsonify({"ok": True, "added": added})
    finally:
        conn.close()


@app.route("/api/acceptance/runs/<int:run_id>", methods=["PATCH"])
def api_acceptance_run_update(run_id):
    data = request.get_json(silent=True) or {}
    updates, args = [], []
    for key, limit in _ACC_RUN_TEXT:
        if key not in data:
            continue
        v = (data[key] or "").strip()
        if len(v) > limit:
            return jsonify({"error": f"{key} 最多 {limit} 字"}), 400
        if key == "version" and not v:
            return jsonify({"error": "版本必填"}), 400
        updates.append(f"`{key}`=%s")
        args.append(v or None)
    if "closed" in data:
        updates.append("closed_at=" + ("NOW()" if data["closed"] else "NULL"))
    if not updates:
        return jsonify({"error": "no fields to update"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE acceptance_runs SET {', '.join(updates)} WHERE id=%s", args + [run_id])
            runs = _acc_fetch_runs(cur, "r.id=%s", (run_id,))
        if not runs:
            return jsonify({"error": "驗收紀錄不存在"}), 404
        return jsonify({"ok": True, "run": runs[0]})
    finally:
        conn.close()


@app.route("/api/acceptance/runs/<int:run_id>", methods=["DELETE"])
def api_acceptance_run_delete(run_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM acceptance_runs WHERE id=%s", (run_id,))
            n = cur.rowcount
        return jsonify({"ok": True, "deleted": n})
    finally:
        conn.close()


@app.route("/api/acceptance/results/<int:rid>", methods=["PATCH"])
def api_acceptance_result_update(rid):
    data = request.get_json(silent=True) or {}
    updates, args = [], []
    if "result" in data:
        v = data["result"] or None
        if v is not None and v not in _ACC_RESULTS:
            return jsonify({"error": "result 需為 pass / fail / na / null"}), 400
        updates.append("result=%s")
        args.append(v)
        updates.append("checked_at=" + ("NOW()" if v else "NULL"))
    if "note" in data:
        note = (data["note"] or "").strip()
        if len(note) > 500:
            return jsonify({"error": "備註最多 500 字"}), 400
        updates.append("note=%s")
        args.append(note or None)
    pasted = None
    if "pasted_log" in data:
        pasted = (data["pasted_log"] or "").strip()
        if len(pasted.encode("utf-8")) > _ACC_PASTE_MAX_BYTES:
            return jsonify({"error": "貼上的 log 最多 100 KB,只貼相關的行"}), 400
    if not updates and pasted is None:
        return jsonify({"error": "no fields to update"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT x.run_id, x.log_key, r.component FROM acceptance_results x "
                "JOIN acceptance_runs r ON r.id = x.run_id WHERE x.id=%s",
                (rid,),
            )
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "項目不存在"}), 404
            locked = _acc_run_locked(cur, row["run_id"])
            if locked:
                return locked
            if pasted is not None:
                # How many pasted lines actually carry this item's log_key,
                # so the page can flag a paste that doesn't prove the item.
                hits = None
                if pasted and row["log_key"]:
                    from acceptance import count_text, match_count
                    hits = match_count(count_text(row["component"], pasted)[0], row["log_key"])
                # Edited by the tester → no longer refreshed by the next comparison
                updates += ["pasted_log=%s", "pasted_hits=%s", "pasted_auto=0",
                            "pasted_at=" + ("NOW()" if pasted else "NULL")]
                args += [pasted or None, hits]
            cur.execute(f"UPDATE acceptance_results SET {', '.join(updates)} WHERE id=%s", args + [rid])
            cur.execute(
                "SELECT id, result, note, checked_at, pasted_hits, pasted_at, pasted_auto "
                "FROM acceptance_results WHERE id=%s",
                (rid,),
            )
            out = _acc_iso(cur.fetchone())
        return jsonify({"ok": True, "result": out})
    finally:
        conn.close()


def _acc_evidence_run(cur, run_id):
    """(component, None) for an open run, else (None, error response)."""
    locked = _acc_run_locked(cur, run_id)
    if locked:
        return None, locked
    cur.execute("SELECT component FROM acceptance_runs WHERE id=%s", (run_id,))
    return cur.fetchone()["component"], None


def _acc_store_evidence(cur, run_id, comp, counts, lo, hi, files_label, evidence):
    """Store each item's log_key count on the run, so the record keeps what
    the logs showed at acceptance time, and paste each item's exchange from
    one transfer command (Evidence.pick) into each item, replacing what an
    earlier comparison pasted but never a tester's own paste. Never sets
    pass/fail — the tester decides."""
    from acceptance import count_text, match_count
    cur.execute(
        "SELECT id, log_key, pasted_log, pasted_auto FROM acceptance_results "
        "WHERE run_id=%s AND log_key IS NOT NULL",
        (run_id,),
    )
    rows = cur.fetchall()
    per_result = {r["id"]: match_count(counts, r["log_key"]) for r in rows}
    if per_result:
        cur.executemany(
            "UPDATE acceptance_results SET log_count=%s WHERE id=%s",
            [(n, rid) for rid, n in per_result.items()],
        )
    command, picked = evidence.pick([r["log_key"] for r in rows])
    pasted, kept = [], 0
    for r in rows:
        text = picked.get(r["log_key"])
        if not text:
            continue
        if r["pasted_log"] and not r["pasted_auto"]:
            kept += 1
        elif len(text.encode("utf-8")) <= _ACC_PASTE_MAX_BYTES:
            pasted.append((text, match_count(count_text(comp, text)[0], r["log_key"]), r["id"]))
    if pasted:
        cur.executemany(
            "UPDATE acceptance_results SET pasted_log=%s, pasted_hits=%s, pasted_auto=1, pasted_at=NOW() "
            "WHERE id=%s",
            pasted,
        )
    rng = f"{lo:%Y-%m-%d %H:%M} ~ {hi:%Y-%m-%d %H:%M}" if lo else None
    cur.execute(
        "UPDATE acceptance_runs SET evidence_at=NOW(), evidence_files=%s, evidence_range=%s "
        "WHERE id=%s",
        (files_label, rng, run_id),
    )
    return {"ok": True, "range": rng, "hits": sum(1 for n in per_result.values() if n),
            "keys": len(per_result), "pasted": len(pasted), "kept": kept, "command": command,
            "counts": {str(k): v for k, v in per_result.items()}}


@app.route("/api/acceptance/runs/<int:run_id>/evidence", methods=["POST"])
def api_acceptance_run_evidence(run_id):
    """Count each item's log_key in the shared-session logs (acsbridge.log*
    or tsc.log* + Gyro_*_raw.log* + action_logger.log*)."""
    from acceptance import Evidence, count_log_keys, raw_log_vehicle
    sid = _current_session_id()
    if not sid:
        return jsonify({"error": "沒有共享 LOGS — 先到 /logs 上傳"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            comp, resp = _acc_evidence_run(cur, run_id)
            if resp:
                return resp
            files = [(name, path) for name, kind, path, _o in _iter_session_files(sid)
                     if kind == comp or (comp == "tsc" and (kind == "action" or raw_log_vehicle(name)))]
            if not files:
                return jsonify({"error": f"共享 LOGS 裡沒有 {comp}.log* 檔案"}), 400
            ev = Evidence()
            counts, lo, hi = count_log_keys(comp, [p for _, p in files], ev)
            out = _acc_store_evidence(cur, run_id, comp, counts, lo, hi,
                                      ", ".join(sorted(n for n, _ in files)), ev)
        out["files"] = len(files)
        return jsonify(out)
    finally:
        conn.close()


@app.route("/api/acceptance/runs/<int:run_id>/evidence/server", methods=["POST"])
def api_acceptance_run_evidence_server(run_id):
    """Same count, reading <component>.log* (tsc: + Gyro_*_raw.log* +
    action_logger.log*) for {date_from..date_to} straight from a registered
    server over SFTP. Nothing is saved locally."""
    from acceptance import (Evidence, action_log_name_match, count_streams, log_name_match,
                            raw_log_name_match)
    data = request.get_json(silent=True) or {}
    try:
        srv = _load_server(int(data.get("server_id")))
    except (TypeError, ValueError):
        srv = None
    if not srv:
        return jsonify({"error": "server 不存在 — 先按「＋ 新增 server」登記"}), 404
    dates, err = _parse_date_range(data)
    if err:
        return jsonify({"error": err}), 400
    where = f"{srv['site']} ({srv['ip']})"
    conn = db()
    try:
        with conn.cursor() as cur:
            comp, resp = _acc_evidence_run(cur, run_id)
            if resp:
                return resp
            try:
                client = _tsc_ssh_connect(srv["ip"], srv["port"])
            except Exception as e:
                return jsonify({"error": f"SSH 連線 {where} 失敗: {type(e).__name__}: {e}"}), 502
            try:
                sftp = client.open_sftp()
                home = sftp.normalize(".").rstrip("/")
                remote_dir = home + "/" + _ACC_LOG_DIR
                today = _now_date_str()
                names = sorted(a.filename for a in sftp.listdir_attr(remote_dir)
                               if log_name_match(comp, a.filename, dates, today))
                if not names:
                    return jsonify({"error": f"{where} ~/{_ACC_LOG_DIR}/ 沒有 "
                                             f"{dates[0]} ~ {dates[-1]} 的 {comp}.log*"}), 404
                raw_dir, raw = home + "/" + _ACC_RAW_LOG_DIR, []
                if comp == "tsc":
                    try:
                        raw = sorted(a.filename for a in sftp.listdir_attr(raw_dir)
                                     if raw_log_name_match(a.filename, dates, today)
                                     or action_log_name_match(a.filename, dates, today))
                    except IOError:
                        pass   # no tsc log dir on this server: tsc.log only

                def streams():
                    for path, name in ([(remote_dir, n) for n in names] + [(raw_dir, n) for n in raw]):
                        with sftp.open(path + "/" + name, "rb") as f:
                            f.prefetch()
                            yield name, f

                ev = Evidence()
                counts, lo, hi = count_streams(comp, streams(), ev)
            except Exception as e:
                return jsonify({"error": f"讀取 {where} ~/{_ACC_LOG_DIR}/ 失敗: {type(e).__name__}: {e}"}), 502
            finally:
                client.close()
            label = f"{where} ~/{_ACC_LOG_DIR}/: " + ", ".join(names)
            if raw:
                label += f"; ~/{_ACC_RAW_LOG_DIR}/: " + ", ".join(raw)
            out = _acc_store_evidence(cur, run_id, comp, counts, lo, hi, label, ev)
        out["files"] = len(names) + len(raw)
        return jsonify(out)
    finally:
        conn.close()


@app.route("/api/acceptance/runs/<int:run_id>/evidence/upload", methods=["POST"])
def api_acceptance_run_evidence_upload(run_id):
    """Same count over log files picked on the page (multipart `files`,
    .gz allowed). Read in place — not added to the shared LOGS."""
    from acceptance import Evidence, count_streams
    files = [f for f in request.files.getlist("files") if f.filename]
    if not files:
        return jsonify({"error": "沒有選擇檔案"}), 400
    names = [os.path.basename(f.filename.replace("\\", "/")) for f in files]
    conn = db()
    try:
        with conn.cursor() as cur:
            comp, resp = _acc_evidence_run(cur, run_id)
            if resp:
                return resp
            ev = Evidence()
            counts, lo, hi = count_streams(comp, zip(names, (f.stream for f in files)), ev)
            # Wrong files picked: keep the previous result instead of zeroing it
            if not counts:
                hint = "tsc.log* / Gyro_*_raw.log* / action_logger.log*" if comp == "tsc" else comp + ".log*"
                return jsonify({"error": f"檔案裡沒有可辨識的 {comp} log 行 — 請選 {hint}"}), 400
            out = _acc_store_evidence(cur, run_id, comp, counts, lo, hi, "匯入: " + ", ".join(names), ev)
        out["files"] = len(files)
        return jsonify(out)
    finally:
        conn.close()


def _acc_paste_config(cur, run_id, config):
    """Paste the config lines of each manual item named in CONFIG_EVIDENCE.
    Returns (pasted, kept)."""
    from acceptance import config_evidence
    header = "# %s (%s) ~/%s 撈取於 %s" % (config["site"], config["ip"], config["remote_path"],
                                         config["fetched_at"].replace("T", " "))
    picked = config_evidence(config["content"], os.path.basename(config["remote_path"]), header)
    cur.execute(
        "SELECT id, title, pasted_log, pasted_auto FROM acceptance_results "
        "WHERE run_id=%s AND log_key IS NULL",
        (run_id,),
    )
    pasted, kept = [], 0
    for r in cur.fetchall():
        text = picked.get(r["title"])
        if not text:
            continue
        if r["pasted_log"] and not r["pasted_auto"]:
            kept += 1
        else:
            pasted.append((text, r["id"]))
    if pasted:
        cur.executemany(
            "UPDATE acceptance_results SET pasted_log=%s, pasted_hits=NULL, pasted_auto=1, pasted_at=NOW() "
            "WHERE id=%s",
            pasted,
        )
    return len(pasted), kept


@app.route("/api/acceptance/runs/<int:run_id>/config", methods=["POST"])
def api_acceptance_run_config_fetch(run_id):
    """SSH into a registered server (tsc_servers) and snapshot the
    component's config file onto the run. Credentials come from config.ini,
    same as /server-logs. Re-fetching replaces the previous snapshot. The
    lines each Config item checks are pasted as its evidence, like log
    comparisons do (a tester's own paste is never replaced)."""
    data = request.get_json(silent=True) or {}
    try:
        srv = _load_server(int(data.get("server_id")))
    except (TypeError, ValueError):
        srv = None
    if not srv:
        return jsonify({"error": "server 不存在 — 先到 Server Log 頁登記"}), 404
    conn = db()
    try:
        with conn.cursor() as cur:
            locked = _acc_run_locked(cur, run_id)
            if locked:
                return locked
            cur.execute("SELECT component FROM acceptance_runs WHERE id=%s", (run_id,))
            remote_path = _ACC_CONFIG_FILES.get(cur.fetchone()["component"])
            if not remote_path:
                return jsonify({"error": "這個元件沒有設定 config 檔"}), 400
            try:
                client = _tsc_ssh_connect(srv["ip"], srv["port"])
            except Exception as e:
                return jsonify({"error": f"SSH {srv['ip']} 連線失敗 — {type(e).__name__}: {e}"}), 502
            try:
                sftp = client.open_sftp()
                size = sftp.stat(remote_path).st_size
                if size > _ACC_CONFIG_MAX_BYTES:
                    return jsonify({"error": f"{remote_path} 有 {size} bytes,超過 2 MB 上限"}), 400
                raw = _sftp_read_all(sftp, remote_path)
            except Exception as e:
                return jsonify({"error": f"讀取 {srv['site']}:~/{remote_path} 失敗 — {type(e).__name__}: {e}"}), 502
            finally:
                client.close()
            cur.execute(
                "REPLACE INTO acceptance_configs "
                "(run_id, server_id, site, ip, remote_path, content, size_bytes, fetched_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())",
                (run_id, srv["id"], srv["site"], srv["ip"], remote_path,
                 raw.decode("utf-8", errors="replace"), len(raw)),
            )
            cur.execute(
                "SELECT server_id, site, ip, remote_path, content, size_bytes, fetched_at "
                "FROM acceptance_configs WHERE run_id=%s",
                (run_id,),
            )
            config = _acc_iso(cur.fetchone())
            pasted, kept = _acc_paste_config(cur, run_id, config)
        return jsonify({"ok": True, "config": config, "pasted": pasted, "kept": kept})
    finally:
        conn.close()


# ---------- other static files (favicons, offline libs) ----------

@app.route("/<path:filename>")
def static_file(filename):
    if filename.startswith(("config", "app.py", "schema.sql", "templates", ".", "projects/", "project/", "routemaps/", "server_logs/")):
        return jsonify({"error": "forbidden"}), 403
    full = os.path.join(BASE_DIR, filename)
    if not os.path.isfile(full):
        return jsonify({"error": "not found"}), 404
    return send_from_directory(BASE_DIR, filename)


# ---------- settings API (key-value) ----------

@app.route("/api/settings/<key>", methods=["GET"])
def get_setting(key):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT `value`, updated_at FROM settings WHERE `name` = %s",
                (key,),
            )
            row = cur.fetchone()
        return jsonify({
            "key": key,
            "value": row["value"] if row else None,
            "updated_at": row["updated_at"].isoformat() if row and row["updated_at"] else None,
        })
    finally:
        conn.close()


@app.route("/api/settings/<key>", methods=["PUT"])
def put_setting(key):
    data = request.get_json(silent=True) or {}
    if "value" not in data:
        return jsonify({"error": "value is required"}), 400
    value = data["value"] if data["value"] is not None else ""
    if len(key) > 100:
        return jsonify({"error": "key too long (max 100)"}), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO settings (`name`, `value`) VALUES (%s, %s) "
                "ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
                (key, value),
            )
        return jsonify({"ok": True, "key": key})
    finally:
        conn.close()


@app.route("/api/health", methods=["GET"])
def health():
    try:
        conn = db()
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        conn.close()
        return jsonify({"ok": True, "db": "ok"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


if __name__ == "__main__":
    app.run(host=SERVER_HOST, port=SERVER_PORT, debug=False, threaded=True)
