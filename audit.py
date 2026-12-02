"""Checks on what an update did: the DB rows and the built image (invariants, not examples).

Used by auto_update.py after every run (a problem = no package) and by the tests on full data.

Rules (a "row" is one DB row; a station is ECC + PI + frequency, never the PI alone):
  row_deleted          a row that was there before is gone (an update only adds and re-points)
  row_modified         ECC / PI / type / frequency of a row changed (only LOGO_FILENAME may change)
  ford_row_added       a new row with Ford's type ('F' / 'D'); ours are '1' / '2'
  added_not_in_source  a new row whose ECC + PI + frequency the source does not list
  logo_not_in_source   a row's logo changed although the source does not list its ECC + PI + frequency
  bad_logo_name        a logo name that is not a plain file name (it becomes a path in the image)
  logo_missing_in_image  the built image lacks a logo a row points to (the car shows no logo);
                         gaps the loaded car files already had are not counted
  car_not_unique       the radio's own lookup finds 2+ rows for a station (it then keeps showing the
                       PREVIOUS station's logo); see car_lookup()
  car_unreachable      the radio's lookup can never find this row (frequency / PI text it never asks for)
  car_dab_ambiguous    2+ DAB rows with the same ECC + PI and different logos
Rules car_* count only what is new compared with the loaded car files (Ford's own data has some).
"""
from __future__ import annotations

import os
import re
import sqlite3

TABLES = (("FM", "db_fm", "fm_station_logo"), ("DAB", "db_dab", "dab_station_logo"))
_NAME_OK = re.compile(r"[A-Za-z0-9_\-]{1,40}")


def _freq_key(freq):
    """'098500' / '98500' -> 98500 (FM); anything without digits -> None."""
    s = str(freq or "").strip()
    return int(s) if s.isdigit() else None


def snapshot(cfg):
    """{"FM"|"DAB": {rowid: (ECC, PI, TYPE, FREQUENCY, LOGO)}} of the working DBs. ECC and LOGO upper
    case; PI and FREQUENCY exactly as stored (the radio compares them as text)."""
    out = {}
    for kind, key, table in TABLES:
        rows = {}
        path = cfg["paths"][key]
        if os.path.exists(path):
            conn = sqlite3.connect(path)
            try:
                for rowid, ecc, sid, typ, freq, logo in conn.execute(
                        f"SELECT rowid, ECC, STATION_ID, RECEIVER_TYPE, FREQUENCY, LOGO_FILENAME FROM {table}"):
                    rows[rowid] = ((ecc or "").upper(), str(sid or ""), str(typ or ""),
                                   str(freq or ""), (logo or "").upper())
            finally:
                conn.close()
        out[kind] = rows
    return out


def _in_source(src, kind, ecc, pi, freq):
    pi = pi.upper()
    if kind == "DAB":
        return (ecc, pi, None) in src
    f = _freq_key(freq)
    return f is not None and (ecc, pi, f"{f:06d}") in src


def check_rows(before, after, src):
    """Problems in the DB changes. src = ford_db.source_stations(): {(ECC, PI, freq_db | None)}."""
    probs = []
    for kind in ("FM", "DAB"):
        b, a = before.get(kind, {}), after.get(kind, {})
        for rowid, old in b.items():
            new = a.get(rowid)
            if new is None:
                probs.append({"rule": "row_deleted", "table": kind, "row": old})
                continue
            if new[:4] != old[:4]:
                probs.append({"rule": "row_modified", "table": kind, "row": old, "now": new})
                continue
            if new[4] != old[4]:
                if not _in_source(src, kind, new[0], new[1], new[3]):
                    probs.append({"rule": "logo_not_in_source", "table": kind, "row": old, "now": new})
                if new[4] and not _NAME_OK.fullmatch(new[4]):
                    probs.append({"rule": "bad_logo_name", "table": kind, "row": new})
        for rowid, new in a.items():
            if rowid in b:
                continue
            if new[2] in ("F", "D"):
                probs.append({"rule": "ford_row_added", "table": kind, "row": new})
            elif not _in_source(src, kind, new[0], new[1], new[3]):
                probs.append({"rule": "added_not_in_source", "table": kind, "row": new})
            if new[4] and not _NAME_OK.fullmatch(new[4]):
                probs.append({"rule": "bad_logo_name", "table": kind, "row": new})
    return probs


def _refs(snap):
    return {(r[0], r[4]) for rows in snap.values() for r in rows.values() if r[4]}


def check_image(before, after, loaded_index, built_index):
    """Logos the rows point to that the built image lacks (gaps already in the loaded car files
    don't count). *_index = usb_package.image_index(): {ECC: {NAME.PNG upper}}."""
    def missing(snap, idx):
        return {(e, n) for e, n in _refs(snap) if f"{n}.PNG" not in idx.get(e, ())}
    old_gaps = missing(before, loaded_index)
    return [{"rule": "logo_missing_in_image", "file": f"{e}/{n}.PNG"}
            for e, n in sorted(missing(after, built_index) - old_gaps)]


def car_query(freq, pi):
    """The FM lookup of the radio (Receiver_FM_DAB_Client, receiverFMDABStationLogoRequest):
    SELECT LOGO_FILENAME, ECC FROM fm_station_logo WHERE FREQUENCY = '0%d' AND STATION_ID = '%X'
    ('0%d' for 87.5 <= f < 100 MHz, else '%d'; f in kHz) - no ECC, exact text match. None if the
    row's values are no numbers (then the radio cannot ask for it at all)."""
    try:
        f, p = int(str(freq).strip()), int(str(pi).strip(), 16)
    except ValueError:
        return None
    return (("0%d" % f) if 87500 <= f < 100000 else ("%d" % f)), "%X" % p


def car_lookup(snap):
    """What the radio finds for every FM row: {rowid: "ok" | "not_unique" | "unreachable"}, plus DAB
    (ECC, PI) keys with different logos. Exact texts as stored in the DB (case and zeros matter)."""
    fm = snap.get("FM", {})
    by = {}
    for rowid, (ecc, pi, typ, freq, logo) in fm.items():
        by.setdefault((freq, pi), []).append(rowid)
    out = {}
    for rowid, (ecc, pi, typ, freq, logo) in fm.items():
        q = car_query(freq, pi)
        hits = by.get(q, []) if q else []
        out[rowid] = "unreachable" if rowid not in hits else ("not_unique" if len(hits) > 1 else "ok")
    dab = {}
    for ecc, pi, typ, freq, logo in snap.get("DAB", {}).values():
        dab.setdefault((ecc, pi), set()).add(logo)
    return out, {k for k, v in dab.items() if len(v) > 1}


def check_car(before, after):
    """New problems of the radio's own lookup (Ford's data already has some: those don't count)."""
    b_fm, b_dab = car_lookup(before)
    a_fm, a_dab = car_lookup(after)
    old_bad = {(before["FM"][r][1], before["FM"][r][3], st) for r, st in b_fm.items() if st != "ok"}
    probs = []
    for rowid, st in a_fm.items():
        row = after["FM"][rowid]
        if st != "ok" and (row[1], row[3], st) not in old_bad and row[4]:
            probs.append({"rule": f"car_{st}", "table": "FM", "row": row})
    for ecc, pi in sorted(a_dab - b_dab):
        probs.append({"rule": "car_dab_ambiguous", "table": "DAB", "row": (ecc, pi, "", "", "")})
    return probs


def summary(probs, limit=5):
    """'rule: n (e.g. ...)' lines for the console."""
    by = {}
    for p in probs:
        by.setdefault(p["rule"], []).append(p)
    out = []
    for rule, ps in sorted(by.items()):
        ex = ", ".join(str(p.get("file") or "/".join(x for x in p["row"][:2]) + " " + p["row"][3])
                       for p in ps[:limit])
        out.append(f"{rule}: {len(ps)} (e.g. {ex})")
    return out


OWN_TYPES = ("1", "2")      # rows LogosUpdater writes; Ford's are 'F' (FM) / 'D' (DAB)


def logo_key(ecc, logo):
    """"E2/NAME.PNG" for a row's LOGO_FILENAME (stored with or without .PNG); "" for no logo."""
    if not logo:
        return ""
    return f"{ecc}/{logo if logo.endswith('.PNG') else logo + '.PNG'}"


def set_problems(snap, missing):
    """What the radio will get wrong with these DBs, whoever made the rows (also the car's own files):
    shown in "③ Review changes" with an offer to fix. `missing` = logo keys ("E2/NAME.PNG") the
    package image will not have.

    ambiguous    groups the radio cannot tell apart (FM: same FREQUENCY + PI text; DAB: same ECC + PI
                 with different logos) that hold at least one of our rows - groups of Ford rows only are
                 Ford's data (468 FM rows in 03) and stay as they are. Each group: id, rows, keep = the
                 row a fix keeps by default (ours with a logo file, else any with one, else the first).
    unreachable  our FM rows the radio never asks for (PI with a leading zero, odd frequency text).
    missing      logo files rows point to that the package will not have (the car shows no logo).
    """
    def row(kind, rowid, r):
        ecc, pi, typ, freq, logo = r
        key = logo_key(ecc, logo)
        return {"table": kind, "rowid": rowid, "ecc": ecc, "pi": pi, "type": typ, "freq": freq,
                "logo": logo, "own": typ in OWN_TYPES, "logo_ok": bool(logo) and key not in missing}

    fm_state, _ = car_lookup(snap)
    groups = {}
    for rowid, st in fm_state.items():
        r = snap["FM"][rowid]
        if st == "not_unique":
            groups.setdefault(f"FM|{r[3]}|{r[1]}", []).append(row("FM", rowid, r))
    by_dab = {}
    for rowid, r in snap.get("DAB", {}).items():
        by_dab.setdefault((r[0], r[1]), []).append(row("DAB", rowid, r))
    for (ecc, pi), rows in by_dab.items():
        if len({x["logo"] for x in rows}) > 1:
            groups[f"DAB|{ecc}|{pi}"] = rows
    ambiguous = []
    for gid, rows in sorted(groups.items()):
        if not any(x["own"] for x in rows):
            continue
        rows.sort(key=lambda x: x["rowid"])
        keep = next((x for x in rows if x["own"] and x["logo_ok"]), None) \
            or next((x for x in rows if x["logo_ok"]), None) or rows[0]
        ambiguous.append({"id": gid, "rows": rows, "keep": keep["rowid"]})
    unreachable = [row("FM", rowid, snap["FM"][rowid]) for rowid, st in sorted(fm_state.items())
                   if st == "unreachable" and snap["FM"][rowid][2] in OWN_TYPES]
    miss = {}
    for kind in ("FM", "DAB"):
        for rowid, r in snap.get(kind, {}).items():
            if r[4] and logo_key(r[0], r[4]) in missing:
                miss.setdefault(logo_key(r[0], r[4]), []).append(row(kind, rowid, r))
    return {"ambiguous": ambiguous, "unreachable": unreachable,
            "missing": [{"key": k, "rows": v} for k, v in sorted(miss.items())]}


def fix_plan(problems, keep, unreachable):
    """Rows to delete for a fix the user confirmed: {"FM": [rowid], "DAB": [rowid]}.
    keep = {group id: rowid to keep} - only groups still reported, the kept row must be in the group
    (so a group never loses all its rows); unreachable = delete our unreachable FM rows."""
    out = {"FM": [], "DAB": []}
    by_id = {g["id"]: g for g in problems["ambiguous"]}
    for gid, rowid in (keep or {}).items():
        g = by_id.get(gid)
        if not g or rowid not in {x["rowid"] for x in g["rows"]}:
            raise ValueError(f"stale group {gid}")
        out[g["rows"][0]["table"]].extend(x["rowid"] for x in g["rows"] if x["rowid"] != rowid)
    if unreachable:
        out["FM"].extend(x["rowid"] for x in problems["unreachable"])
    return out
