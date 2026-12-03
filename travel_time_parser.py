"""Travel-time analysis for TSC UI output logs (output*.log*).

Web port of travel_time/extract_events.py. Same three analyses, same pairing
rules, but no matplotlib — the /stats page draws the charts with Chart.js.

  交管 (blocking)  VehicleBlocking  → first later VehicleRoutesPlan / VehiclePauseSet
  移動 (movement)  VehicleDeparted  → first later VehicleArrived / VehiclePauseSet
  命令 (transfer)  TransferCompleted, ResultCode 0 = success, anything else = fail

Pairing is per VehicleID. Like the original, a clear event can close several
earlier blockings (each blocking pairs with the *first* clear after it).

Differences from the original script:
  * All files are merged and sorted by time before pairing, so a blocking or
    trip that spans two log files (e.g. across midnight) is still paired.
  * Identical lines (same file uploaded twice, or as both 現場 and 本地) are
    counted once.
  * Each record belongs to the day of its own start time, not the day of the
    first line of its file.
"""
import csv
import io
import re
import zipfile
from collections import Counter, defaultdict
from datetime import datetime

EVENT_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d+)\] \[.*?\] \[(\w+)\]"
)

BLOCK_START = "VehicleBlocking"
BLOCK_CLEAR = frozenset(("VehicleRoutesPlan", "VehiclePauseSet"))
MOVE_START = "VehicleDeparted"
MOVE_END = frozenset(("VehicleArrived", "VehiclePauseSet"))
TRANSFER = "TransferCompleted"
WANTED = frozenset((BLOCK_START, MOVE_START, TRANSFER)) | BLOCK_CLEAR | MOVE_END

# Raw-event groups used for the per-day CSVs (same as the original script).
BLOCK_EVENTS = frozenset((BLOCK_START,)) | BLOCK_CLEAR
MOVE_EVENTS = frozenset((MOVE_START,)) | MOVE_END

_FIELD_RE_CACHE = {}


def _field(line, key):
    pat = _FIELD_RE_CACHE.get(("s", key))
    if pat is None:
        pat = re.compile(r"'%s'\s*:\s*'([^']*)'" % re.escape(key))
        _FIELD_RE_CACHE[("s", key)] = pat
    m = pat.search(line)
    return m.group(1) if m else ""


def _num(line, key):
    pat = _FIELD_RE_CACHE.get(("n", key))
    if pat is None:
        pat = re.compile(r"'%s'\s*:\s*(\d+)" % re.escape(key))
        _FIELD_RE_CACHE[("n", key)] = pat
    m = pat.search(line)
    return m.group(1) if m else ""


def _to_dt(t):
    """'2026-09-14 11:26:41,695' → datetime (fast path, no strptime)."""
    frac = t[20:]
    us = int((frac + "000000")[:6]) if frac else 0
    return datetime(int(t[0:4]), int(t[5:7]), int(t[8:10]),
                    int(t[11:13]), int(t[14:16]), int(t[17:19]), us)


def _secs(t0, t1):
    return int((_to_dt(t1) - _to_dt(t0)).total_seconds())


def parse_line(line):
    """Return an event dict for one log line, or None if it isn't relevant."""
    if "[Vehicle" not in line and "[TransferCompleted]" not in line:
        return None
    m = EVENT_RE.match(line)
    if not m:
        return None
    ev = m.group(2)
    if ev not in WANTED:
        return None
    vid = _field(line, "VehicleID")
    if not vid:
        return None
    r = {"t": m.group(1), "ev": ev, "vid": vid}
    if ev == BLOCK_START:
        r["at"] = _field(line, "BlockedAt")
        r["by"] = _field(line, "BlockedBy")
    elif ev == MOVE_START:
        r["cmd"] = _field(line, "CommandID")
        r["dest"] = _field(line, "Dest")
        r["action"] = _field(line, "Action")
        r["carrier"] = _field(line, "CarrierID")
        r["travel"] = _num(line, "Travel")
    elif ev == "VehicleArrived":
        r["cmd"] = _field(line, "CommandID")
        r["point"] = _field(line, "Point")
        r["rc"] = _num(line, "ResultCode")
    elif ev == "VehiclePauseSet":
        r["cmd"] = _field(line, "CommandID")
        r["alarm"] = _num(line, "AlarmCode")
        r["msg"] = _field(line, "Message")
    elif ev == TRANSFER:
        r["cmd"] = _field(line, "CommandID")
        r["src"] = _field(line, "SourcePort")
        r["dst"] = _field(line, "DestPort")
        r["carrier"] = _field(line, "CarrierID")
        r["ctype"] = _field(line, "CarrierType")
        r["travel"] = _num(line, "Travel")
        r["dtype"] = _field(line, "DestType")
        r["rc"] = _num(line, "ResultCode")
        r["msg"] = _field(line, "Message")
    # VehicleRoutesPlan only needs t / ev / vid.
    return r


class TravelCollector(object):
    """Feed log lines from any number of files, then call analyze()."""

    def __init__(self, vehicles=None):
        self.vehicles = set(vehicles) if vehicles else None
        self.events = []
        self._seen = set()

    def feed(self, lines):
        """Consume an iterable of lines. Returns (lines, events kept)."""
        n_lines = n_events = 0
        for line in lines:
            n_lines += 1
            r = parse_line(line)
            if r is None:
                continue
            if self.vehicles is not None and r["vid"] not in self.vehicles:
                continue
            key = hash(line.rstrip())
            if key in self._seen:
                continue
            self._seen.add(key)
            self.events.append(r)
            n_events += 1
        return n_lines, n_events

    def analyze(self):
        events = sorted(self.events, key=lambda r: r["t"])  # stable
        by_vid = defaultdict(list)
        for r in events:
            by_vid[r["vid"]].append(r)

        blocks, trips = [], []
        for vid, rows in by_vid.items():
            # Walk backwards so "first clear after i" is known in O(1).
            next_clear = next_end = None
            for r in reversed(rows):
                ev = r["ev"]
                if ev == BLOCK_START and next_clear is not None:
                    c = next_clear
                    blocks.append({
                        "t": r["t"], "vid": vid, "at": r["at"], "by": r["by"],
                        "clear_t": c["t"], "clear_ev": c["ev"],
                        "wait": _secs(r["t"], c["t"]),
                    })
                elif ev == MOVE_START and next_end is not None:
                    c = next_end
                    arrived = c["ev"] == "VehicleArrived"
                    trips.append({
                        "t": r["t"], "vid": vid, "cmd": r["cmd"],
                        "dest": r["dest"], "action": r["action"],
                        "carrier": r["carrier"], "travel": r["travel"],
                        "end_t": c["t"], "end_ev": c["ev"],
                        "point": c.get("point", "") if arrived else "",
                        "rc": c.get("rc", "") if arrived else "",
                        "alarm": "" if arrived else c.get("alarm", ""),
                        "sec": _secs(r["t"], c["t"]),
                    })
                if ev in BLOCK_CLEAR:
                    next_clear = r
                if ev in MOVE_END:
                    next_end = r

        blocks.sort(key=lambda x: x["t"])
        trips.sort(key=lambda x: x["t"])
        transfers = [r for r in events if r["ev"] == TRANSFER]
        return {"events": events, "blocks": blocks, "trips": trips,
                "transfers": transfers}


# ---------------------------------------------------------------------------
# JSON summary for the /stats page
# ---------------------------------------------------------------------------

def _day(t):
    return t[:10]


def _bucket_key(t, bucket):
    return t[:10] if bucket == "day" else t[:13] + ":00"


def _pct(part, whole):
    return (part / whole) if whole else 0.0


def _ranked(totals, counts):
    grand = sum(totals.values())
    rows = []
    for k, tot in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0])):
        n = counts[k]
        rows.append({"name": k, "count": n, "total": tot,
                     "avg": int(tot / n) if n else 0, "pct": _pct(tot, grand)})
    return rows


def summarize(res, bucket="day", top_n=9, detail_limit=200):
    events, blocks, trips, transfers = (
        res["events"], res["blocks"], res["trips"], res["transfers"])
    bucket = "hour" if bucket == "hour" else "day"

    # --- per day (always) + per bucket (chart) ---
    def _blank():
        return {"trip_sec": 0, "trips": 0, "block_sec": 0, "blocks": 0,
                "total": 0, "success": 0, "fail": 0}

    daily = defaultdict(_blank)
    series = defaultdict(_blank)
    for b in blocks:
        for agg, k in ((daily, _day(b["t"])), (series, _bucket_key(b["t"], bucket))):
            agg[k]["block_sec"] += b["wait"]
            agg[k]["blocks"] += 1
    for tr in trips:
        for agg, k in ((daily, _day(tr["t"])), (series, _bucket_key(tr["t"], bucket))):
            agg[k]["trip_sec"] += tr["sec"]
            agg[k]["trips"] += 1
    for x in transfers:
        ok = x["rc"] == "0"
        for agg, k in ((daily, _day(x["t"])), (series, _bucket_key(x["t"], bucket))):
            agg[k]["total"] += 1
            agg[k]["success" if ok else "fail"] += 1

    daily_rows = []
    for d in sorted(daily):
        row = dict(daily[d])
        row["date"] = d
        row["rate"] = _pct(row["success"], row["total"]) if row["total"] else None
        daily_rows.append(row)

    buckets = sorted(series)
    timeseries = {
        "buckets": buckets,
        "trip_sec": [series[k]["trip_sec"] for k in buckets],
        "block_sec": [series[k]["block_sec"] for k in buckets],
        "success": [series[k]["success"] for k in buckets],
        "fail": [series[k]["fail"] for k in buckets],
    }

    # --- blocking by point / trip by dest ---
    pt_tot, pt_cnt = Counter(), Counter()
    for b in blocks:
        pt_tot[b["at"] or "(unknown)"] += b["wait"]
        pt_cnt[b["at"] or "(unknown)"] += 1
    by_point = _ranked(pt_tot, pt_cnt)

    dest_tot, dest_cnt = Counter(), Counter()
    for tr in trips:
        if tr["dest"]:
            dest_tot[tr["dest"]] += tr["sec"]
            dest_cnt[tr["dest"]] += 1
    by_dest = _ranked(dest_tot, dest_cnt)

    # --- top-N blocking points, trended per bucket ---
    top_points = [r["name"] for r in by_point[:top_n]]
    pt_series = defaultdict(Counter)
    top_set = set(top_points)
    for b in blocks:
        p = b["at"] or "(unknown)"
        if p in top_set:
            pt_series[p][_bucket_key(b["t"], bucket)] += b["wait"]
    point_trend = {
        "points": top_points,
        "series": {p: [pt_series[p].get(k, 0) for k in buckets] for p in top_points},
    }

    # --- per vehicle ---
    def _veh():
        return {"trips": 0, "trip_sec": 0, "paused_trips": 0, "blocks": 0,
                "block_sec": 0, "blocking_others": 0, "total": 0,
                "success": 0, "fail": 0}

    veh = defaultdict(_veh)
    for tr in trips:
        v = veh[tr["vid"]]
        v["trips"] += 1
        v["trip_sec"] += tr["sec"]
        if tr["end_ev"] == "VehiclePauseSet":
            v["paused_trips"] += 1
    for b in blocks:
        veh[b["vid"]]["blocks"] += 1
        veh[b["vid"]]["block_sec"] += b["wait"]
        if b["by"]:
            veh[b["by"]]["blocking_others"] += 1
    for x in transfers:
        v = veh[x["vid"]]
        v["total"] += 1
        v["success" if x["rc"] == "0" else "fail"] += 1
    per_vehicle = []
    for vid in sorted(veh):
        row = dict(veh[vid])
        row["vehicle"] = vid
        row["avg_trip"] = int(row["trip_sec"] / row["trips"]) if row["trips"] else 0
        row["rate"] = _pct(row["success"], row["total"]) if row["total"] else None
        per_vehicle.append(row)

    # --- transfer failures ---
    fails = [x for x in transfers if x["rc"] != "0"]
    rc_cnt, rc_msg = Counter(), {}
    for x in fails:
        rc_cnt[x["rc"] or "?"] += 1
        if x["msg"]:
            rc_msg.setdefault(x["rc"] or "?", x["msg"])
    result_codes = [{"code": c, "count": n, "message": rc_msg.get(c, "")}
                    for c, n in rc_cnt.most_common()]
    fail_detail = [{"t": x["t"], "vid": x["vid"], "cmd": x["cmd"], "src": x["src"],
                    "dst": x["dst"], "carrier": x["carrier"], "rc": x["rc"],
                    "msg": x["msg"]}
                   for x in sorted(fails, key=lambda x: x["t"], reverse=True)[:detail_limit]]

    top_blocks = sorted(blocks, key=lambda b: -b["wait"])[:detail_limit]
    top_trips = [{k: tr[k] for k in ("t", "vid", "cmd", "dest", "action", "end_t",
                                     "end_ev", "point", "alarm", "sec")}
                 for tr in sorted(trips, key=lambda tr: -tr["sec"])[:detail_limit]]

    n_success = sum(1 for x in transfers if x["rc"] == "0")
    return {
        "range": {"min": events[0]["t"] if events else None,
                  "max": events[-1]["t"] if events else None},
        "summary": {
            "days": len(daily_rows),
            "events": len(events),
            "trips": len(trips),
            "trip_sec": sum(tr["sec"] for tr in trips),
            "paused_trips": sum(1 for tr in trips if tr["end_ev"] == "VehiclePauseSet"),
            "blocks": len(blocks),
            "block_sec": sum(b["wait"] for b in blocks),
            "block_points": len(by_point),
            "transfers": len(transfers),
            "success": n_success,
            "fail": len(transfers) - n_success,
            "vehicles": len(per_vehicle),
        },
        "bucket": bucket,
        "daily": daily_rows,
        "timeseries": timeseries,
        "point_trend": point_trend,
        "by_point": by_point,
        "by_dest": by_dest,
        "per_vehicle": per_vehicle,
        "result_codes": result_codes,
        "fail_detail": fail_detail,
        "top_blocks": top_blocks,
        "top_trips": top_trips,
    }


# ---------------------------------------------------------------------------
# CSV ZIP — same files / columns as travel_time/extract_events.py
# ---------------------------------------------------------------------------

def _yymmdd(t):
    return t[2:4] + t[5:7] + t[8:10]


def _csv_bytes(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def build_csv_zip(res, top_n=9):
    """Return zip bytes laid out like the original timefilter/ folder."""
    by_day = defaultdict(lambda: {"blk_ev": [], "mov_ev": [], "xfer": [],
                                  "blocks": [], "trips": []})
    for r in res["events"]:
        d = by_day[_yymmdd(r["t"])]
        if r["ev"] in BLOCK_EVENTS:
            d["blk_ev"].append(r)
        if r["ev"] in MOVE_EVENTS:
            d["mov_ev"].append(r)
        if r["ev"] == TRANSFER:
            d["xfer"].append(r)
    for b in res["blocks"]:
        by_day[_yymmdd(b["t"])]["blocks"].append(b)
    for tr in res["trips"]:
        by_day[_yymmdd(tr["t"])]["trips"].append(tr)

    out = io.BytesIO()
    block_summary, move_summary, xfer_summary = [], [], []
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for day in sorted(by_day):
            d = by_day[day]

            def put(name, header, rows):
                zf.writestr("%s/%s" % (day, name), _csv_bytes(header, rows))

            # 交管
            put("vehicle_events.csv", ["time", "event", "VehicleID", "BlockedAt", "BlockedBy"],
                [[r["t"], r["ev"], r["vid"], r.get("at", ""), r.get("by", "")] for r in d["blk_ev"]])
            put("vehicle_blocking_analysis.csv",
                ["block_start_time", "VehicleID", "BlockedAt", "BlockedBy",
                 "clear_jam_time", "clear_event", "block_wait_time(s)"],
                [[b["t"], b["vid"], b["at"], b["by"], b["clear_t"], b["clear_ev"], b["wait"]]
                 for b in d["blocks"]])
            pt = Counter()
            for b in d["blocks"]:
                pt[b["at"]] += b["wait"]
            pt_rows = sorted(pt.items(), key=lambda kv: kv[1], reverse=True)
            grand = sum(pt.values())
            put("vehicle_blocking_by_point.csv", ["block_point", "block_total_time(s)", "block_percent"],
                [[p, s, "%.1f%%" % (100.0 * s / grand) if grand else "0.0%"] for p, s in pt_rows])
            row = [day, grand]
            for p, s in pt_rows[:top_n]:
                row += [p, s]
            row += ["", ""] * (top_n - len(pt_rows[:top_n]))
            block_summary.append(row)

            # 移動
            put("vehicle_move_events.csv",
                ["time", "event", "VehicleID", "CommandID", "Dest", "Action", "CarrierID",
                 "Travel(mm)", "ArrivalPoint", "ResultCode", "AlarmCode", "Message"],
                [[r["t"], r["ev"], r["vid"], r.get("cmd", ""),
                  r.get("dest", ""), r.get("action", ""), r.get("carrier", ""), r.get("travel", ""),
                  r.get("point", ""), r.get("rc", ""), r.get("alarm", ""), r.get("msg", "")]
                 for r in d["mov_ev"]])
            put("vehicle_move_analysis.csv",
                ["depart_time", "VehicleID", "CommandID", "Dest", "Action", "CarrierID",
                 "Travel(mm)", "end_time", "end_event", "ArrivalPoint", "ResultCode",
                 "AlarmCode", "trip_time(s)"],
                [[tr["t"], tr["vid"], tr["cmd"], tr["dest"], tr["action"], tr["carrier"],
                  tr["travel"], tr["end_t"], tr["end_ev"], tr["point"], tr["rc"],
                  tr["alarm"], tr["sec"]] for tr in d["trips"]])
            dt, dc = Counter(), Counter()
            for tr in d["trips"]:
                if tr["dest"]:
                    dt[tr["dest"]] += tr["sec"]
                    dc[tr["dest"]] += 1
            d_rows = sorted(dt.items(), key=lambda kv: kv[1], reverse=True)
            grand = sum(dt.values())
            put("vehicle_move_by_dest.csv",
                ["Dest", "trip_count", "total_trip_time(s)", "avg_trip_time(s)", "time_percent"],
                [[k, dc[k], s, int(s / dc[k]) if dc[k] else 0,
                  "%.1f%%" % (100.0 * s / grand) if grand else "0.0%"] for k, s in d_rows])
            row = [day, grand]
            for k, s in d_rows[:top_n]:
                row += [k, s]
            row += ["", ""] * (top_n - len(d_rows[:top_n]))
            move_summary.append(row)

            # 命令
            xf = d["xfer"]
            put("transfer_events.csv",
                ["time", "VehicleID", "CommandID", "SourcePort", "DestPort", "CarrierID",
                 "CarrierType", "Travel(mm)", "DestType", "ResultCode", "Message"],
                [[x["t"], x["vid"], x["cmd"], x["src"], x["dst"], x["carrier"], x["ctype"],
                  x["travel"], x["dtype"], x["rc"], x["msg"]] for x in xf])
            vt, vs = Counter(), Counter()
            for x in xf:
                vt[x["vid"]] += 1
                if x["rc"] == "0":
                    vs[x["vid"]] += 1
            put("transfer_result_by_vehicle.csv",
                ["VehicleID", "total", "success", "fail", "success_rate"],
                [[v, vt[v], vs[v], vt[v] - vs[v], "%.1f%%" % (100.0 * vs[v] / vt[v])]
                 for v in sorted(vt)])
            put("transfer_fail_detail.csv",
                ["time", "VehicleID", "CommandID", "SourcePort", "DestPort", "CarrierID",
                 "ResultCode", "Message"],
                [[x["t"], x["vid"], x["cmd"], x["src"], x["dst"], x["carrier"], x["rc"], x["msg"]]
                 for x in xf if x["rc"] != "0"])
            tot, ok = len(xf), sum(vs.values())
            xfer_summary.append([day, tot, ok, tot - ok,
                                 "%.1f%%" % (100.0 * ok / tot) if tot else "0.0%"])

        hdr_b, hdr_m = ["date_time", "TOTAL_WAIT"], ["date_time", "TOTAL_TRIP_TIME"]
        for n in range(1, top_n + 1):
            hdr_b += ["TOP%d_point" % n, "TOP%d_wait_time" % n]
            hdr_m += ["TOP%d_dest" % n, "TOP%d_trip_time" % n]
        zf.writestr("blocking_top9_summary.csv", _csv_bytes(hdr_b, block_summary))
        zf.writestr("move_top9_summary.csv", _csv_bytes(hdr_m, move_summary))
        zf.writestr("transfer_daily_summary.csv",
                    _csv_bytes(["date", "total", "success", "fail", "success_rate"], xfer_summary))
    return out.getvalue()
