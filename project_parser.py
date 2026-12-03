"""Project parser for the dispatch generation page.

Reads the main project JSON (and optional CSVs) and produces a clean
structure the frontend can render on top of the floor PNG maps.

For each shape with ports we emit a 'station' with:
    id, floor, x, y, w, type (chargestation/stoplocation/...),
    stationname, zone (declared), ports (list of port objects),
    rack_hint ('rack' / 'machine' / 'other' — derived from port-name
    prefix per user's zone-keyword rule).

A 'port' object inside a station:
    name, is_ng  (True if 'NG' appears anywhere in the port name)
"""
import json
import re


# Port-name prefix → rack vs machine (per user's rule):
#   CRR / CST / MGZ / BBC  → rack (貨架)
#   anything else          → machine (機台)
_RACK_PREFIXES = ("CRR", "CST", "MGZ", "BBC")

# Floor index → human label
FLOOR_LABEL = {0: "1F", 1: "2F", 2: "5F"}


def _rack_hint_from_port(port_name):
    if not port_name:
        return "other"
    pn = port_name.upper()
    for px in _RACK_PREFIXES:
        if pn.startswith(px):
            return "rack"
    return "machine"


def _is_ng(port_name):
    return bool(port_name) and "NG" in port_name.upper()


# Ports that are never dispatch targets — dropped from dispatch generation:
#   ST     : ST01..ST07 (standby/handoff points)
#   NG_PORT: CRR_NG_PORT_01, BIB_NG_PORT, ...
#   TBS    : TBS01..TBS13
_EXCLUDED_PORT_RE = re.compile(r"^ST\d+$|^TBS\d+$|NG_PORT", re.IGNORECASE)


def _is_standby_port(port_name):
    return bool(port_name) and bool(_EXCLUDED_PORT_RE.search(port_name))


# Zone keyword mapping — checked in order (first match wins). Keywords are
# matched (case-insensitive) against the concatenation of port names, station
# name, and station id. The resulting zone follows the project's naming
# convention: zone_<floor>_<keyword>.
_ZONE_KEYWORDS = [
    ("MGZ_OVEN", "MGZ_OVEN"),
    ("OVEN",     "MGZ_OVEN"),
    ("MGZ_WB",   "MGZ_WB"),
    ("WB",       "MGZ_WB"),
    ("MGZ",      "MGZ"),
    # 2800 is a magazine-family equipment (e.g. '2800_D08' station name).
    # Without this entry 5F 2800 machines fall through to "_other" and
    # inherit the FOUP12 default, producing wrong-type dispatches.
    ("2800",     "MGZ"),
    ("CRR",      "CRR"),
    ("CST",      "CST"),
    ("BBC",      "BIB"),
    ("BIB",      "BIB"),
    ("TUBE",     "TUBE"),
]

# Port-name suffix pattern used by 2800 equipment (lower-load / lower-unload /
# upper-load / upper-unload). Example port names: `E0184370_LL`, `E0184370_UU`.
_SUFFIX_RE = re.compile(r"_(LL|LU|UL|UU)$")


def _derive_zone(station):
    text = " | ".join([p["name"] for p in station["ports"]]
                      + [station.get("stationname") or "",
                         station.get("id") or ""]).upper()
    for kw, zkey in _ZONE_KEYWORDS:
        if kw in text:
            return "zone_" + station["floor_label"] + "_" + zkey
    return "zone_" + station["floor_label"] + "_other"


def _is_2800(station):
    """Whether a station belongs to the special 2800 equipment family."""
    text = (station.get("id") or "") + " " + (station.get("stationname") or "")
    return "2800" in text


def _port_suffix(port_name):
    """Return 'LL' / 'LU' / 'UL' / 'UU' or None."""
    m = _SUFFIX_RE.search(port_name or "")
    return m.group(1) if m else None


def _equipment_prefix(port_name):
    """For `E0184370_LL` → `E0184370`. For non-matching returns the input."""
    return _SUFFIX_RE.sub("", port_name or "")


# Project zone IDs (e.g. `zone_5F_AMR_MGZ_WB`) are now used verbatim — no
# stripping. Previously the parser dropped `_AMR`/`_AGV` segments, which
# fabricated zones that didn't exist in the project and lost the family
# relationship WB/OVEN↔MGZ.
def _normalise_xlsx_zone(zone_id):
    return (zone_id or None) if zone_id else None


def _build_port_zone_map(d):
    """Scan `d["workstations"]` and return {portID: zoneID}.

    This is the authoritative source — each port's zone is declared in the
    project itself, so there's no need to guess from keywords.
    """
    out = {}
    for ws_floor in d.get("workstations", []) or []:
        if not isinstance(ws_floor, dict):
            continue
        for group in ws_floor.get("stations", []) or []:
            if not isinstance(group, list):
                continue
            for p in group:
                if not isinstance(p, dict):
                    continue
                pid = p.get("portID") or p.get("id")
                z = p.get("zoneID")
                if pid and z:
                    out[str(pid)] = str(z)
    return out


def load_device_zone_map_from_xlsx(xlsx_path):
    """Read a Workstation_*.xlsx and return {Device_ID: normalised_zone}.
    Returns {} on any failure (missing openpyxl, unreadable file, etc.)."""
    try:
        import openpyxl
    except ImportError:
        return {}
    try:
        wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    except Exception:
        return {}
    ws = wb["Workstation"] if "Workstation" in wb.sheetnames else wb[wb.sheetnames[0]]
    out = {}
    # Columns per Workstation sheet: Device_ID @ col D (idx 3), Zone_ID @ col G (idx 6)
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or len(row) < 7:
            continue
        did = row[3]
        zid = row[6]
        if not did or not zid:
            continue
        norm = _normalise_xlsx_zone(str(zid))
        if norm:
            out[str(did)] = norm
    return out


def parse_project(json_text, device_zone_overrides=None):
    """Return {projectName, floors: [{z, label, file, width, height}],
    stations: [...], carrier_type_prefixes: [...], warnings}."""
    try:
        d = json.loads(json_text)
    except Exception as e:
        return {"error": f"invalid JSON: {e}"}

    warnings = []

    # Floor / map info — one entry per routemap
    floors = []
    logical = d.get("logical") or []
    for rm in d.get("routemaps", []):
        level = rm.get("level") or ""
        # 'level' comes as "1F", "2F", "5F" — derive numeric z by index
        file_ = rm.get("file") or ""
        z = len(floors)   # use order index
        w = h = None
        if z < len(logical) and isinstance(logical[z], dict):
            w = logical[z].get("width")
            h = logical[z].get("height")
        floors.append({
            "z": z,
            "label": level or FLOOR_LABEL.get(z, f"Floor {z}"),
            "file": file_,
            "width": w,
            "height": h,
        })
    if not floors:
        warnings.append("project 內無 routemaps,無法顯示地圖")

    # Carrier type master list from TSCSettings
    ct_prefixes = []
    settings = d.get("settings") or {}
    tsc = settings.get("TSCSettings") if isinstance(settings, dict) else None
    if isinstance(tsc, dict):
        cts = tsc.get("CassetteTypeSensitive") or {}
        raw = (cts.get("CassetteTypePrefix") or "").strip() if isinstance(cts, dict) else ""
        if raw:
            ct_prefixes = [p.strip() for p in raw.split(",") if p.strip()]

    # Port → zoneID map from the project itself (authoritative).
    port_zone_map = _build_port_zone_map(d)

    # Stations — iterate shapes with ports
    stations = []
    for s in d.get("shapes", []):
        ports_raw = s.get("ports")
        if not ports_raw:
            continue
        # Each port is a list like ['TBS01', 0, True, 0, True, 1]
        ports = []
        hints = set()
        for p in ports_raw:
            if not isinstance(p, list) or not p:
                continue
            name = p[0]
            if not isinstance(name, str) or not name:
                continue
            if _is_standby_port(name):
                continue
            port_zone = port_zone_map.get(name)
            ports.append({"name": name, "is_ng": _is_ng(name), "zone": port_zone})
            hints.add(_rack_hint_from_port(name))
        if not ports:
            continue
        # If a station has mixed hints, prefer rack > machine > other
        if "rack" in hints:
            rack_hint = "rack"
        elif "machine" in hints:
            rack_hint = "machine"
        else:
            rack_hint = "other"
        # Coord: shape has top-level x/y (shape center) and also points[0]
        try:
            x = float(s.get("x"))
            y = float(s.get("y"))
        except (TypeError, ValueError):
            x = y = None
        if x is None or y is None:
            pts = s.get("points") or []
            if pts and isinstance(pts[0], dict):
                x = pts[0].get("x")
                y = pts[0].get("y")
        try:
            w = float(s.get("w")) if s.get("w") is not None else 0
        except (TypeError, ValueError):
            w = 0
        floor_z = int(s.get("z") or 0)
        # Enrich ports with suffix / equipment_prefix (for 2800 chain pairing)
        for p in ports:
            p["suffix"] = _port_suffix(p["name"])
            p["equipment_prefix"] = _equipment_prefix(p["name"])
        station = {
            "id": s.get("id") or s.get("station_id") or "",
            "stationname": s.get("stationname") or "",
            "type": s.get("type") or "",
            "zone_raw": s.get("zone") or "other",
            "floor": floor_z,
            "floor_label": FLOOR_LABEL.get(floor_z, f"Floor {floor_z}"),
            "x": x, "y": y, "w": w,
            "ports": ports,
            "port_count": len(ports),
            "has_ng": any(p["is_ng"] for p in ports),
            "all_ng": all(p["is_ng"] for p in ports),
            "rack_hint": rack_hint,
        }
        station["is_2800"] = _is_2800(station)
        # Zone source priority:
        #   1. port_zone_map (from d["workstations"] — authoritative)
        #   2. device_zone_overrides (external xlsx — supplemental)
        #   3. keyword-derived zone (final fallback)
        for p in ports:
            if not p.get("zone") and device_zone_overrides:
                z = device_zone_overrides.get(p["name"])
                if z:
                    p["zone"] = z
        # Station's primary zone = most-common port zone (excluding missing).
        port_zones = [p["zone"] for p in ports if p.get("zone")]
        if port_zones:
            # Counter-free most-common for Python 3.6 compatibility
            counts = {}
            for z in port_zones:
                counts[z] = counts.get(z, 0) + 1
            station["zone"] = max(counts.items(), key=lambda kv: kv[1])[0]
        else:
            # No port zone info anywhere — fall back to legacy keyword rule
            station["zone"] = _derive_zone(station)
        # Any port still missing a zone inherits the station's zone
        for p in ports:
            if not p.get("zone"):
                p["zone"] = station["zone"]
        stations.append(station)

    # Zone summary — iterate PORTS so sub-zone ports attached to a station
    # whose primary zone is different still show up (e.g. one WB port on a
    # mostly-MGZ station). `stations` field is a de-duped count of distinct
    # station IDs contributing to that zone.
    zone_agg = {}
    for s in stations:
        for p in s["ports"]:
            z = p.get("zone")
            if not z:
                continue
            za = zone_agg.setdefault(z, {
                "zone": z, "floor": s["floor"], "floor_label": s["floor_label"],
                "station_ids": set(), "rack_ids": set(), "machine_ids": set(),
                "has_2800": False,
            })
            za["station_ids"].add(s["id"])
            if s["rack_hint"] == "rack":
                za["rack_ids"].add(s["id"])
            elif s["rack_hint"] == "machine":
                za["machine_ids"].add(s["id"])
            if s["is_2800"]:
                za["has_2800"] = True
    zone_summary = {z: {
        "zone": za["zone"], "floor": za["floor"], "floor_label": za["floor_label"],
        "stations": len(za["station_ids"]),
        "rack": len(za["rack_ids"]),
        "machine": len(za["machine_ids"]),
        "has_2800": za["has_2800"],
        "default_carrier_type": _default_carrier_for_zone(z),
    } for z, za in zone_agg.items()}
    # Hide unmanaged zones from Step 3: literal "other" (what the project
    # uses for ports with no real zone) and any legacy `*_other` fallback.
    def _is_other_zone(zname):
        if not zname: return True
        zn = zname.lower()
        return zn == "other" or zn.endswith("_other")
    zones = sorted(
        (z for z in zone_summary.values() if not _is_other_zone(z["zone"])),
        key=lambda z: (z["floor"] or 0, z["zone"]),
    )

    return {
        "projectName": d.get("projectName") or d.get("filename") or "",
        "filename": d.get("filename") or "",
        "floors": floors,
        "stations": stations,
        "zones": zones,
        "carrier_type_prefixes": ct_prefixes,
        "warnings": warnings,
        "counts": {
            "stations": len(stations),
            "floors": len(floors),
            "rack": sum(1 for s in stations if s["rack_hint"] == "rack"),
            "machine": sum(1 for s in stations if s["rack_hint"] == "machine"),
            "other": sum(1 for s in stations if s["rack_hint"] == "other"),
            "ng_stations": sum(1 for s in stations if s["all_ng"]),
            "total_ports": sum(s["port_count"] for s in stations),
            "zones": len(zones),
        },
    }


# Default CarrierType guesses per zone keyword (user can override in UI).
_DEFAULT_CT_MAP = {
    "CRR":      "CARRIER",
    "CST":      "FOUP12",
    "MGZ":      "MAG1",
    "MGZ_OVEN": "MAG1",   # MGZ family (OVEN/OVEN1/OVEN2/WB/MANY) all use MAG1
    "MGZ_WB":   "MAG1",
    "BIB":      "F08",
    "TUBE":     "TUBE",
}


def _default_carrier_for_zone(zone_name):
    """Guess a sensible CarrierType for a zone by matching keyword."""
    up = (zone_name or "").upper()
    # Longer keywords first
    for kw in ("MGZ_OVEN", "MGZ_WB", "MGZ", "CRR", "CST", "BBC", "BIB", "TUBE"):
        if kw in up:
            return _DEFAULT_CT_MAP.get(kw, "FOUP12")
    return "FOUP12"
