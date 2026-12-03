"""Settings snapshot parsers + diff (feature F).

Each `*Settings.txt` file is JSON. Two flavours:

* **List of items with a natural key** — EqSettings (portID), VehicleSettings
  (vehicleID), ZoneSettings (zoneID). Diff shows added / removed / modified.

* **Dict / nested object** — TSCSettings, MapSettings, SectorSettings.
  Diff walks the key path recursively.

Empty snapshots (`[]` / `{}`) are handled cleanly.
"""
import json
import re
from typing import Any, Dict, List, Optional, Tuple


# filename base → (kind, natural_key_field_or_None)
_KIND_KEY = {
    "EqSettings":      "portID",
    "VehicleSettings": "vehicleID",
    "ZoneSettings":    "zoneID",
    "SectorSettings":  None,   # dict-shaped
    "MapSettings":     None,   # dict-shaped
    "TSCSettings":     None,   # dict-shaped
    "IOTSettings":     None,
    "eRackSettings":   None,
}


def kind_of(filename: str) -> Optional[str]:
    """Return the settings kind for a filename (basename)."""
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    m = re.match(r"^(\w+Settings)\.txt$", base)
    if not m:
        return None
    k = m.group(1)
    return k if k in _KIND_KEY else None


def natural_key(kind: str) -> Optional[str]:
    return _KIND_KEY.get(kind)


def parse_text(text: str) -> Any:
    """Parse settings JSON; tolerate BOM and trailing whitespace."""
    if text.startswith("﻿"):
        text = text[1:]
    return json.loads(text)


# ---------- summary ----------

def summarize(data: Any, kind: str) -> Dict[str, Any]:
    if isinstance(data, list):
        return {
            "shape": "list",
            "count": len(data),
            "kind_key": natural_key(kind),
        }
    if isinstance(data, dict):
        return {
            "shape": "dict",
            "top_level_keys": sorted(data.keys()),
        }
    return {"shape": type(data).__name__}


# ---------- list diff (keyed) ----------

def _index_by(items: List[Dict], key: str) -> Dict[str, Dict]:
    out = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        k = it.get(key)
        if k is None:
            continue
        out[str(k)] = it
    return out


def _field_changes(a: Dict, b: Dict) -> List[Dict[str, Any]]:
    """Return list of {'field', 'old', 'new'} entries for value differences."""
    fields = set(a.keys()) | set(b.keys())
    changes = []
    for f in sorted(fields):
        av = a.get(f)
        bv = b.get(f)
        if av != bv:
            changes.append({
                "field": f,
                "old": _short(av),
                "new": _short(bv),
            })
    return changes


def _short(v: Any) -> Any:
    """Compact non-primitive values to keep diff rows small."""
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, list):
        return f"[list × {len(v)}]"
    if isinstance(v, dict):
        return f"{{dict × {len(v)}}}"
    return str(v)[:80]


def diff_lists(old: List[Dict], new: List[Dict], key: str) -> Dict[str, Any]:
    a = _index_by(old, key)
    b = _index_by(new, key)
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    modified = []
    for k in sorted(set(a) & set(b)):
        changes = _field_changes(a[k], b[k])
        if changes:
            modified.append({"key": k, "changes": changes})
    return {
        "added":    [{"key": k, "item": b[k]} for k in added],
        "removed":  [{"key": k, "item": a[k]} for k in removed],
        "modified": modified,
        "unchanged": len(set(a) & set(b)) - len(modified),
    }


# ---------- dict diff (recursive) ----------

def diff_dicts(old: Any, new: Any, path: str = "") -> List[Dict[str, Any]]:
    """Return a flat list of {'path', 'old', 'new'} entries for every leaf
    value that differs. Nested lists are compared by index (like project
    JSON diff)."""
    out: List[Dict[str, Any]] = []
    if type(old) != type(new):
        out.append({"path": path or "(root)", "old": _short(old), "new": _short(new)})
        return out
    if isinstance(old, dict):
        keys = set(old.keys()) | set(new.keys())
        for k in sorted(keys):
            sub_path = f"{path}.{k}" if path else k
            if k not in old:
                out.append({"path": sub_path, "old": None, "new": _short(new[k])})
            elif k not in new:
                out.append({"path": sub_path, "old": _short(old[k]), "new": None})
            else:
                out.extend(diff_dicts(old[k], new[k], sub_path))
        return out
    if isinstance(old, list):
        n = max(len(old), len(new))
        for i in range(n):
            sub_path = f"{path}[{i}]"
            if i >= len(old):
                out.append({"path": sub_path, "old": None, "new": _short(new[i])})
            elif i >= len(new):
                out.append({"path": sub_path, "old": _short(old[i]), "new": None})
            else:
                out.extend(diff_dicts(old[i], new[i], sub_path))
        return out
    if old != new:
        out.append({"path": path or "(root)", "old": _short(old), "new": _short(new)})
    return out
