"""action_logger.log parser for inside/outside BUF conflict check.

Rules per the user:
    MG501–MG504 forehand point:  odd BUF = inside, even BUF = outside
    MG501–MG504 reverse point:   odd BUF = outside, even BUF = inside
    MG505–MG509 forehand point:  even BUF = inside, odd BUF = outside
    MG505–MG509 reverse point:   odd BUF = inside, even BUF = outside

Reverse points (and their only ports) at the moment:
    2600_Plus_R  → E0174990_UL, E0174990_UU
    2600_Plus_L  → E0174990_LL, E0174990_LU

Only MG505–MG509 may handle two cargos per action; MG501–MG504 is single-cargo.

Access rule (what counts as a conflict):
    Each BUF slot is one of a physical pair (BUF1+BUF2, BUF3+BUF4, BUF5+BUF6,
    BUF7+BUF8). Within a pair one is "inside", the other is "outside". To
    reach the inside slot the outside slot must be empty — otherwise the
    outside cargo blocks the way. So:
        - ACQUIRE into inside BUF  → outside BUF of the pair must be empty
        - DEPOSIT from inside BUF  → outside BUF of the pair must be empty
        - Outside BUF is always accessible

Two-cargo action also requires BUFs to be a valid consecutive pair.
MG501–MG504 should never emit a two-cargo action.

The parser consumes blocks printed by `print_actions` and simulates the BUF
state through each action, emitting conflicts with reason text.
"""
import re
from datetime import datetime


REVERSE_POINTS = {"2600_Plus_R", "2600_Plus_L"}

MG_RE = re.compile(r"MG(\d{3})")
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3})")

# Match the main action line coming out of print_actions, e.g.
#   "   1. ACQUIRE cargo1=GY000005     port=MGZ_05_004      point=WB_Erack_01     BUF08"
#   "  11. DEPOSIT cargo1=GY000018     port=E0174990_LU     point=2600_Plus_L     BUF06"
#   "   1. SHIFT   cargo=GY000001      port=E0184341_LL     point=2800_F25        -> E0184341_UL"
_ACTION_RE = re.compile(
    r"^\s*(\d+)\.\s+"
    r"(ACQUIRE|DEPOSIT|SHIFT)\s+"
    r"(?P<rest>.+)$"
)
# cargo1 / cargo field inside the first line
_C1_RE = re.compile(r"cargo1?=(\S+)")
# subsequent cargo2 continuation (no step number, no action keyword)
_C2_RE = re.compile(
    r"^\s+cargo2=(?P<carrier>\S+)\s+BUF(?P<buf>\d{2})\s*$"
)
_PORT_RE = re.compile(r"port=(\S+)")
_POINT_RE = re.compile(r"point=(\S+)")
_BUF_RE = re.compile(r"BUF(\d{2})")
_SHIFT_TAIL_RE = re.compile(r"->\s*(\S+)")

# usable buffers line, e.g.
#   "[MG505] usable buffers: ['BUF01','BUF02',...] (valid_mask=0xFF, num=8)"
_USABLE_RE = re.compile(r"usable buffers:\s*\[([^\]]*)\]")
_USABLE_BUF_RE = re.compile(r"BUF(\d{2})")

_BLOCK_START_RE = re.compile(r"===+")
_PRINT_ACTIONS_TAG = "[print_actions]"
_TASK_GEN_TAG = "[task_generate]"


def _parse_ts(line):
    m = TS_RE.match(line)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.replace(microsecond=int(m.group(2)) * 1000)


def _mg_num(mg):
    m = MG_RE.search(mg or "")
    return int(m.group(1)) if m else -1


def is_two_cargo_mg(mg):
    """MG505–MG509 may do dual-cargo actions."""
    n = _mg_num(mg)
    return 505 <= n <= 509


def is_reverse_point(point):
    return (point or "") in REVERSE_POINTS


def inside_outside_of(mg, point, buf):
    """Return 'inside' or 'outside' for this (MG, point, BUF). Unknown MG → ''."""
    n = _mg_num(mg)
    odd = (buf % 2) == 1
    reverse = is_reverse_point(point)
    if 501 <= n <= 504:
        if reverse:
            return "outside" if odd else "inside"
        return "inside" if odd else "outside"
    if 505 <= n <= 509:
        if reverse:
            return "inside" if odd else "outside"
        return "inside" if (not odd) else "outside"
    return ""


def pair_of(buf):
    """Return the BUF # on the other side of the same physical pair.
    Pairs are (1,2), (3,4), (5,6), (7,8)."""
    return buf + 1 if buf % 2 == 1 else buf - 1


def _after_line_content(line):
    """Strip the common 6-field prefix and return only the message body.

    Format: ``TS--[file]--[func]--[line:N]--[LVL]--[thread]--<body>``.
    If the line does not match, return the raw line.
    """
    parts = line.split("--", 6)
    if len(parts) >= 7:
        return parts[6]
    return line


def _parse_block_header_mg(line):
    """Pull [MGxxx] token out of a print_actions / task_generate log line."""
    # Thread field is the 6th segment: ...--[LVL]--[MGxxx]--
    parts = line.split("--")
    for seg in parts:
        seg = seg.strip()
        if seg.startswith("[MG") and seg.endswith("]"):
            return seg[1:-1]
    return ""


def iter_action_blocks(reader):
    """Yield (block_meta, [action, ...]) for every print_actions block.

    block_meta = {
        'ts': datetime | None,     # first ts seen in the block
        'mg': 'MG501',             # from the [thread] tag
        'usable_bufs': set[int] | None,  # from the most-recent task_generate line, if any
    }
    action = {
        'step': int,
        'type': 'ACQUIRE' | 'DEPOSIT' | 'SHIFT',
        'port': str, 'point': str, 'shift_to': str | None,
        'cargos': [{'carrier': str, 'buf': int | None}, ...],
        'raw': str,                # the main log line as-is
    }
    """
    usable_by_mg = {}        # MG -> set[int]
    in_block = False
    cur_meta = None
    cur_actions = []
    cur_action = None        # last action, for cargo2 continuation

    for raw in reader:
        line = raw.rstrip("\n")

        # Track usable_buffers lines (task_generate)
        if _TASK_GEN_TAG in line and "usable buffers" in line:
            mg = _parse_block_header_mg(line)
            m = _USABLE_RE.search(line)
            if mg and m:
                usable_by_mg[mg] = {
                    int(x) for x in _USABLE_BUF_RE.findall(m.group(1))
                }
            continue

        if _PRINT_ACTIONS_TAG not in line:
            # Could be a cargo2 continuation (no timestamp, no tags)
            if cur_action is not None:
                m2 = _C2_RE.match(line)
                if m2:
                    cur_action["cargos"].append({
                        "carrier": m2.group("carrier"),
                        "buf": int(m2.group("buf")),
                    })
            continue

        body = _after_line_content(line).lstrip()
        mg = _parse_block_header_mg(line)
        ts = _parse_ts(line)

        # Block delimiter (===...===)
        if _BLOCK_START_RE.match(body):
            if in_block and cur_meta is not None:
                yield cur_meta, cur_actions
            in_block = True
            cur_meta = {
                "ts": ts,
                "mg": mg,
                "usable_bufs": usable_by_mg.get(mg),
            }
            cur_actions = []
            cur_action = None
            continue

        # "cost: N" and other non-action print_actions lines
        if not in_block:
            continue
        am = _ACTION_RE.match(body)
        if not am:
            cur_action = None
            continue

        step = int(am.group(1))
        atype = am.group(2)
        rest = am.group("rest")
        port = (_PORT_RE.search(rest) or [None, ""])
        port = port.group(1) if hasattr(port, "group") else ""
        pt = _POINT_RE.search(rest)
        point = pt.group(1) if pt else ""
        act = {
            "step": step,
            "type": atype,
            "port": port,
            "point": point,
            "shift_to": None,
            "cargos": [],
            "raw": body,
        }
        if atype == "SHIFT":
            m = _SHIFT_TAIL_RE.search(rest)
            if m:
                act["shift_to"] = m.group(1)
            cm = _C1_RE.search(rest)
            if cm:
                act["cargos"].append({"carrier": cm.group(1), "buf": None})
        else:
            cm = _C1_RE.search(rest)
            bm = _BUF_RE.search(rest)
            carrier = cm.group(1) if cm else ""
            buf = int(bm.group(1)) if bm else None
            act["cargos"].append({"carrier": carrier, "buf": buf})
        cur_actions.append(act)
        cur_action = act

    if in_block and cur_meta is not None:
        yield cur_meta, cur_actions


def simulate_block(meta, actions):
    """Walk one block's actions, return list of per-action records with any
    conflicts flagged.

    Each record = {
        'step', 'type', 'port', 'point', 'cargos', 'shift_to',
        'is_reverse', 'is_two_cargo',
        'buf_states': {buf: inside/outside},   # for the acting cargos
        'conflicts': [reason_str, ...],
        'bufs_before': {buf: carrier or None, ...},
        'bufs_after':  {...},
        'raw',
    }
    """
    mg = meta.get("mg") or ""
    usable = meta.get("usable_bufs")
    # Start state: BUF1..BUF8 — a BUF is "occupied with unknown cargo" if it's
    # not in usable_bufs, otherwise it starts empty.
    bufs = {}
    for b in range(1, 9):
        if usable is None:
            bufs[b] = None   # treat as empty when we don't know
        elif b in usable:
            bufs[b] = None
        else:
            bufs[b] = "?"    # occupied, unknown carrier
    records = []
    for act in actions:
        conflicts = []
        buf_info = {}
        bufs_before = dict(bufs)

        atype = act["type"]
        point = act["point"]
        cargos = act["cargos"]
        is_rev = is_reverse_point(point)
        two_cargo = len(cargos) >= 2

        if atype in ("ACQUIRE", "DEPOSIT"):
            # Rule check: MG501-504 should not do dual-cargo per user spec
            if two_cargo and not is_two_cargo_mg(mg):
                conflicts.append({
                    "severity": "warn",
                    "msg": f"{mg} 不應該一次做雙 cargo (僅 MG505–MG509 允許)",
                })
            # Validate the BUF pair for two-cargo actions
            if two_cargo:
                b1 = cargos[0].get("buf")
                b2 = cargos[1].get("buf")
                if b1 and b2:
                    pair = {b1, b2}
                    expected = [{1, 2}, {3, 4}, {5, 6}, {7, 8}]
                    if pair not in expected:
                        conflicts.append({
                            "severity": "error",
                            "msg": f"雙 cargo BUF 必須成對 (1+2 / 3+4 / 5+6 / 7+8); 本次為 BUF{b1:02d}+BUF{b2:02d}",
                        })

            # Side (inside/outside) + occupancy check for each cargo
            for c in cargos:
                b = c.get("buf")
                if not b:
                    continue
                side = inside_outside_of(mg, point, b)
                buf_info[b] = side
                if side == "inside":
                    other = pair_of(b)
                    occ = bufs.get(other)
                    # If the other slot is being accessed in the SAME dual
                    # action, treat as simultaneous and don't flag.
                    other_in_action = any(cc.get("buf") == other for cc in cargos)
                    if occ is not None and not other_in_action:
                        conflicts.append({
                            "severity": "error",
                            "msg": f"BUF{b:02d} 為內側, 但外側 BUF{other:02d} 已有料 ({occ}) 擋住 → 無法 {atype}",
                        })

            # Apply state transitions
            for c in cargos:
                b = c.get("buf")
                carrier = c.get("carrier") or "?"
                if not b:
                    continue
                if atype == "ACQUIRE":
                    if bufs.get(b) is not None:
                        conflicts.append({
                            "severity": "error",
                            "msg": f"ACQUIRE 到 BUF{b:02d}, 但該 BUF 已有料 ({bufs[b]})",
                        })
                    bufs[b] = carrier
                else:  # DEPOSIT
                    bufs[b] = None
        # SHIFT: no BUF state change (cargo moves inside the port)

        rec = {
            "step": act["step"],
            "type": atype,
            "port": act["port"],
            "point": act["point"],
            "shift_to": act.get("shift_to"),
            "cargos": [
                {"carrier": c.get("carrier"), "buf": c.get("buf")}
                for c in cargos
            ],
            "is_reverse": is_rev,
            "is_two_cargo": two_cargo,
            "buf_sides": buf_info,
            "conflicts": conflicts,
            "bufs_before": bufs_before,
            "bufs_after": dict(bufs),
            "raw": act["raw"],
        }
        records.append(rec)
    return records


def parse_log(reader):
    """Top-level: iterate blocks, simulate each, yield (meta, records)."""
    for meta, actions in iter_action_blocks(reader):
        if not actions:
            continue
        records = simulate_block(meta, actions)
        yield meta, records
