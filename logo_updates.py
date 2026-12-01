"""Existing logos that changed at the data source: detect, hold as candidates, apply per station.

An update (``ford_db.download_missing_logos``) normally only fills logos that are MISSING. With
``update.existing_logo`` = ``overwrite`` or ``add_new`` it also downloads the source logo of every
station that already has a logo file and compares the pictures. A changed logo becomes a pending
candidate (``paths.logo_pending``); nothing in the DBs, logos_sync5/ or the styles changes until
the user decides per station (``apply``). The run's mode is the pre-selected decision.

Decisions (docs/LOGO_UPDATE_FLOW.md):
  keep       nothing changes; the same picture from the same URL is not offered again
  overwrite  new picture under the SAME file name (old one backed up); the file's pick becomes
             logos_sync5; a local style is re-rendered from the new picture with its parameters,
             an AI style is dropped (re-drawing costs money: only by hand in 🖌)
  add_new    new file; the candidate's DB rows (ECC + PI + frequency) are re-pointed to it; the old
             file and its style stay; a local style is inherited, an AI style is not
A file other rows use too is never overwritten (it would change their logo): ``add_new``.
A station is a DB row's ECC + PI + frequency, never the PI alone: Polish PI codes repeat in other
regions (one PI, two stations, two logos).

Records of what was checked live in ``paths.logo_sources`` (JSON):
  {"ECC/NAME|URL": {"url", "md5" (pixels of the source picture), "state", "time"}}
  state: same (= a base version) | pending | keep (user kept the old one: this picture is not
  offered again) | applied. Rechecked after ``update.logo_check_days`` (default 7).
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import time

from PIL import Image

logger = logging.getLogger("logos_updater")

MODES = ("keep", "overwrite", "add_new")
DEFAULT_MODE = "keep"
RECHECK_DAYS = 7           # default update.logo_check_days: a checked logo is not downloaded again before that


def mode_of(cfg):
    m = str(((cfg.get("update") or {}).get("existing_logo")) or DEFAULT_MODE)
    return m if m in MODES else DEFAULT_MODE


def _paths(cfg):
    p = cfg["paths"]
    work = os.path.dirname(p.get("image") or "") or "work"
    return (p.get("logo_pending") or os.path.join(work, "logo_pending"),
            p.get("logo_sources") or os.path.join(work, "logo_sources.json"))


def pixel_md5(data):
    """md5 of the picture's RGBA pixels (+ size); fully transparent pixels count as equal."""
    try:
        with Image.open(io.BytesIO(data) if isinstance(data, bytes) else data) as im:
            im = im.convert("RGBA")
            px = bytearray(im.tobytes())
            for i in range(0, len(px), 4):
                if px[i + 3] == 0:
                    px[i:i + 3] = b"\0\0\0"
            return hashlib.md5(f"{im.size}".encode() + bytes(px)).hexdigest()
    except Exception:  # noqa: BLE001 - unreadable = never equal
        return None


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save_json(path, obj):
    import config
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    config.atomic_write(path, json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True))


class Pending:
    """Candidates waiting for a decision: index.json + ECC/<id>.PNG under one directory."""

    def __init__(self, root):
        self.root = root
        self.index_path = os.path.join(root, "index.json")

    def load(self):
        items = _load_json(self.index_path, {})
        # candidates saved before the exact DB rows were recorded (v0.10.0 grouped by PI, which
        # mixes stations that share a PI): dropped, the next update finds them again
        return {k: v for k, v in items.items() if v.get("rows")}

    def save(self, items):
        _save_json(self.index_path, items)

    def png_path(self, iid):
        ecc = iid.split("-", 1)[0]
        return os.path.join(self.root, ecc, f"{iid}.PNG")

    def put(self, items, item, png):
        p = self.png_path(item["id"])
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(png)
        items[item["id"]] = item

    def drop(self, items, iid):
        items.pop(iid, None)
        try:
            os.remove(self.png_path(iid))
        except OSError:
            pass


def _find(dirpath, name):
    """Real path of NAME in dirpath, case-insensitive (None if absent)."""
    try:
        for f in os.listdir(dirpath):
            if f.upper() == name.upper():
                return os.path.join(dirpath, f)
    except OSError:
        pass
    return None


def _image_reader(img):
    if not img or not os.path.isfile(img):
        return None
    try:
        from qnx6fs import QNX6Reader
        return QNX6Reader(img)
    except Exception as e:  # noqa: BLE001
        logger.warning("Cannot open %s: %s", img, e)
        return None


def _base_hashes(ecc, fname, logo_dir, img_index, reader):
    """Pixel hashes of every base version of ECC/FNAME.PNG (logos_sync5 and the loaded image)."""
    out = set()
    sp = _find(os.path.join(logo_dir, ecc), f"{fname}.PNG")
    if sp:
        with open(sp, "rb") as f:
            out.add(pixel_md5(f.read()))
    ino = img_index.get(ecc, {}).get(f"{fname.upper()}.PNG")
    if ino is not None and reader is not None:
        try:
            out.add(pixel_md5(reader.read_inode_data(ino)))
        except Exception as e:  # noqa: BLE001
            logger.debug("read %s/%s from image: %s", ecc, fname, e)
    out.discard(None)
    return out


TABLES = (("FM", "db_fm", "fm_station_logo"), ("DAB", "db_dab", "dab_station_logo"))


def _db_refs(cfg):
    """{(ECC, NAME): {(kind, PI, FREQUENCY), ...}} = the DB rows showing each file (NAME upper)."""
    p = cfg["paths"]
    refs = {}
    for kind, key, table in TABLES:
        if not os.path.exists(p[key]):
            continue
        conn = sqlite3.connect(p[key])
        for ecc, sid, freq, logo in conn.execute(f"SELECT ECC, STATION_ID, FREQUENCY, LOGO_FILENAME FROM {table}"):
            if logo:
                refs.setdefault(((ecc or "").upper(), logo.upper()), set()).add(
                    (kind, (sid or "").upper(), str(freq or "")))
        conn.close()
    return refs


def _row_label(row):
    kind, pi, freq = row
    if kind == "DAB" or not freq.strip("0"):
        return f"{pi} DAB" if kind == "DAB" else pi
    try:
        return f"{pi} {int(freq) / 1000:.1f}"
    except ValueError:
        return f"{pi} {freq}"


def _style_kind(meta_files, key, choices):
    if choices.get(key) != "styled":
        return None
    preset = str((meta_files.get(key) or {}).get("preset") or "")
    return "ai" if "+ai:" in preset else "local"


def item_id(ecc, name, url):
    return f"{ecc}-{name}-{hashlib.md5(url.encode('utf-8')).hexdigest()[:6].upper()}"


def recheck_days(cfg):
    v = (cfg.get("update") or {}).get("logo_check_days", RECHECK_DAYS)
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return RECHECK_DAYS


def detect(cfg, existing, fetch_png, mode, cancelled=lambda: False, progress=None, names=None, phase=None):
    """Download and compare the source logos of stations that already have a logo.

    existing: {(ECC, "FM"|"DAB", PI, FREQUENCY, NAME): url} - one entry per DB row that shows a
    file. Rows that show the same file and get the same URL form one candidate (one decision,
    same picture); the candidate keeps exactly those rows.
    names: {(ECC, URL): station name}.
    fetch_png(url) -> 160x120 PNG bytes or None. Returns the number of NEW pending candidates.
    """
    import usb_package
    p = cfg["paths"]
    logo_dir = p["logo_dir"]
    pend_dir, rec_path = _paths(cfg)
    store, recs = Pending(pend_dir), _load_json(rec_path, {})
    items = store.load()
    now = time.time()
    max_age = recheck_days(cfg) * 86400
    img_index = usb_package_index(p.get("image"))
    reader = None
    refs = _db_refs(cfg)
    choices = usb_package.load_choices(p["logo_choices"]) if p.get("logo_choices") else {}
    meta_files = {}
    if p.get("styled_dir"):
        import logo_style
        meta_files = logo_style.Store(p["styled_dir"]).load()["files"]

    groups = {}
    for (ecc, kind, pi, freq, name), url in existing.items():
        groups.setdefault((ecc, name, url), set()).add((kind, pi, freq))
    todo = []
    for (ecc, name, url), rows in sorted(groups.items()):
        rid, iid = f"{ecc}/{name}|{url}", item_id(ecc, name, url)
        r = recs.get(rid) or {}
        if iid in items:
            continue                                         # already waiting for a decision
        if r.get("state") in ("same", "keep", "applied") and now - r.get("time", 0) < max_age:
            continue                                         # checked recently
        todo.append((ecc, name, url, sorted(rows), rid, iid, r))

    got, new = {}, 0
    if phase:
        phase("logo_check", len(todo))
    for i, (ecc, name, url, rows, rid, iid, r) in enumerate(todo):
        if cancelled():
            break
        if progress:
            progress(i, len(todo), url.rsplit("/", 1)[-1])
        if url not in got:
            got[url] = fetch_png(url)
        png = got[url]
        if not png:
            continue
        h = pixel_md5(png)
        if reader is None:
            reader = _image_reader(p.get("image")) or False
        bases = _base_hashes(ecc, name, logo_dir, img_index, reader or None)
        if h in bases:
            recs[rid] = {"url": url, "md5": h, "state": "same", "time": now}
            continue
        if r.get("state") == "keep" and r.get("md5") == h:
            recs[rid] = dict(r, time=now)                    # the user kept the old one for this picture
            continue
        key = f"{ecc}/{name}.PNG"
        others = sorted(refs.get((ecc, name), set()) - set(rows))
        pis = sorted({pi for _, pi, _ in rows})
        style = _style_kind(meta_files, key, choices)
        manual_image = choices.get(key) == "image"
        default = mode
        if default == "overwrite" and others:
            default = "add_new"
        elif default == "overwrite" and manual_image:
            default = "keep"
        item = {"id": iid, "ecc": ecc, "pis": pis, "rows": [list(x) for x in rows], "file": name, "url": url,
                "md5": h, "others": [_row_label(x) for x in others[:20]], "shared": bool(others), "style": style,
                "manual_image": manual_image, "default": default,
                "names": [n for n in [(names or {}).get((ecc, url), "")] if n], "time": now}
        store.put(items, item, png)
        recs[rid] = {"url": url, "md5": h, "state": "pending", "time": now}
        new += 1
    if reader:
        reader.close()
    store.save(items)
    _save_json(rec_path, recs)
    logger.info("Logo changes: %d checked, %d new candidate(s), %d waiting in total.",
                len(todo), new, len(items))
    return new


def usb_package_index(img):
    import ford_db
    return ford_db.image_logo_names(img)


def list_pending(cfg):
    pend_dir, _ = _paths(cfg)
    return sorted(Pending(pend_dir).load().values(), key=lambda it: (it["ecc"], it["file"], it["pis"]))


def pending_png(cfg, iid):
    pend_dir, _ = _paths(cfg)
    store = Pending(pend_dir)
    if iid not in store.load():
        return None
    try:
        with open(store.png_path(iid), "rb") as f:
            return f.read()
    except OSError:
        return None


def _new_name(ecc, url, h, logo_dir, img_index):
    """File name for add_new: md5(URL), unless that name already holds another picture."""
    import ford_db
    for cand in (ford_db.logo_name_for_url(url), ford_db.logo_name_for_url(f"{url}#{h}")):
        sp = _find(os.path.join(logo_dir, ecc), f"{cand}.PNG")
        in_img = f"{cand}.PNG" in img_index.get(ecc, ())
        if not sp and not in_img:
            return cand, True
        if sp and not in_img:
            with open(sp, "rb") as f:
                if pixel_md5(f.read()) == h:
                    return cand, False                       # same picture already there
    return ford_db.logo_name_for_url(f"{url}#{h}#{time.time()}"), True


def apply(cfg, decisions):
    """Apply {item_id: "keep"|"overwrite"|"add_new"} to the pending candidates.

    Backups: replaced logos_sync5 / styled files -> ``<logo_dir>.bak-update-<stamp>/``, the DBs,
    logo_choices and the style metadata -> ``*.bak-<stamp>`` (only what is actually changed).
    Returns a report.
    """
    import logo_style
    import usb_package
    p = cfg["paths"]
    logo_dir = p["logo_dir"]
    pend_dir, rec_path = _paths(cfg)
    pend, recs = Pending(pend_dir), _load_json(rec_path, {})
    items = pend.load()
    img_index = usb_package_index(p.get("image"))
    refs = _db_refs(cfg)
    choices_path = p.get("logo_choices") or ""
    choices = usb_package.load_choices(choices_path) if choices_path else {}
    store = logo_style.Store(p["styled_dir"]) if p.get("styled_dir") else None
    meta = store.load() if store else {"files": {}, "presets": {}}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bak_dir = f"{logo_dir.rstrip('/' + os.sep)}.bak-update-{stamp}"
    rep = {"keep": 0, "overwrite": 0, "add_new": 0, "restyled": 0, "style_dropped": 0,
           "files": [],          # [{"decision", "file", "new_file", "rows", "url"}] what changed, per candidate
           "rows": 0, "skipped": [], "backup": None}
    ch_changes, repoint, backed = {}, [], {"db": False, "choices": False, "meta": False}
    now = time.time()

    def backup_file(path, sub):
        d = os.path.join(bak_dir, sub)
        os.makedirs(d, exist_ok=True)
        shutil.copy2(path, os.path.join(d, os.path.basename(path)))
        rep["backup"] = bak_dir

    def restyle(src_png_path, new_key, old_entry):
        png = logo_style.render(src_png_path, old_entry.get("params"), [])
        store.write(new_key, png, meta, "sync5", old_entry.get("preset") or "",
                    old_entry.get("params"), base_md5=_file_md5(src_png_path))

    for iid, dec in decisions.items():
        it = items.get(iid)
        if not it or dec not in MODES:
            rep["skipped"].append(iid)
            continue
        ecc, rows, name, url, h = it["ecc"], {tuple(x) for x in it["rows"]}, it["file"], it["url"], it["md5"]
        rid, key = f"{ecc}/{name}|{url}", f"{ecc}/{name}.PNG"
        if dec == "overwrite" and (refs.get((ecc, name), set()) - rows):
            dec = "add_new"                                  # never change other stations' logo
        png = pending_png(cfg, iid)
        if dec != "keep" and not png:
            rep["skipped"].append(iid)
            continue
        old_style = (meta["files"].get(key) or {}) if choices.get(key) == "styled" else None
        if dec == "keep":
            recs[rid] = {"url": url, "md5": h, "state": "keep", "time": now}
        elif dec == "overwrite":
            d = os.path.join(logo_dir, ecc)
            os.makedirs(d, exist_ok=True)
            dst = _find(d, f"{name}.PNG") or os.path.join(d, f"{name}.PNG")
            if os.path.exists(dst):
                backup_file(dst, ecc)
            with open(dst, "wb") as f:
                f.write(png)
            in_img = f"{name}.PNG" in img_index.get(ecc, ())
            if old_style is not None and "+ai:" not in str(old_style.get("preset") or ""):
                if not backed["meta"] and os.path.exists(store.meta_path):
                    shutil.copy2(store.meta_path, f"{store.meta_path}.bak-{stamp}"); backed["meta"] = True
                if store.exists(key):
                    backup_file(store.path(key), os.path.join("_styled", ecc))
                restyle(dst, key, old_style)
                rep["restyled"] += 1                         # pick stays "styled"
            else:
                if old_style is not None:                    # AI style: dropped
                    if not backed["meta"] and os.path.exists(store.meta_path):
                        shutil.copy2(store.meta_path, f"{store.meta_path}.bak-{stamp}"); backed["meta"] = True
                    if store.exists(key):
                        backup_file(store.path(key), os.path.join("_styled", ecc))
                        os.remove(store.path(key))
                    meta["files"].pop(key, None)
                    rep["style_dropped"] += 1
                ch_changes[key] = "sync5" if in_img else None
            recs[rid] = {"url": url, "md5": h, "state": "applied", "time": now}
            rep["files"].append({"decision": "overwrite", "file": key, "new_file": key, "rows": sorted(rows), "url": url})
        else:                                                # add_new
            new, write = _new_name(ecc, url, h, logo_dir, img_index)
            d = os.path.join(logo_dir, ecc)
            os.makedirs(d, exist_ok=True)
            dst = os.path.join(d, f"{new}.PNG")
            if write:
                with open(dst, "wb") as f:
                    f.write(png)
            new_key = f"{ecc}/{new}.PNG"
            if old_style is not None and "+ai:" not in str(old_style.get("preset") or ""):
                if not backed["meta"] and os.path.exists(store.meta_path):
                    shutil.copy2(store.meta_path, f"{store.meta_path}.bak-{stamp}"); backed["meta"] = True
                restyle(dst, new_key, old_style)
                ch_changes[new_key] = "styled"
                rep["restyled"] += 1
            repoint += [(new, ecc, row, name) for row in sorted(rows)]
            recs[f"{ecc}/{new.upper()}|{url}"] = {"url": url, "md5": h, "state": "same", "time": now}
            recs[rid] = {"url": url, "md5": h, "state": "applied", "time": now}
            rep["files"].append({"decision": "add_new", "file": key, "new_file": new_key, "rows": sorted(rows),
                                 "url": url})
        rep[dec] += 1
        pend.drop(items, iid)

    if repoint:
        for kind, key, table in TABLES:
            db_f = p[key]
            todo = [(new, ecc, row, old) for new, ecc, row, old in repoint if row[0] == kind]
            if not todo or not os.path.exists(db_f):
                continue
            conn = sqlite3.connect(db_f)
            bak = sqlite3.connect(f"{db_f}.bak-{stamp}")
            conn.backup(bak)
            bak.close()
            for new, ecc, (_, pi, freq), old in todo:
                cur = conn.execute(f"UPDATE {table} SET LOGO_FILENAME=? WHERE upper(ECC)=? AND upper(STATION_ID)=? "
                                   f"AND FREQUENCY=? AND upper(LOGO_FILENAME)=?", (new, ecc, pi, freq, old))
                rep["rows"] += cur.rowcount
            conn.commit()
            conn.close()
    if ch_changes and choices_path:
        if os.path.exists(choices_path):
            shutil.copy2(choices_path, f"{choices_path}.bak-{stamp}")
        usb_package.save_choices(choices_path, ch_changes)
    if store and (backed["meta"] or rep["style_dropped"] or rep["restyled"]):
        store.save(meta)
    pend.save(items)
    _save_json(rec_path, recs)
    rep["left"] = len(items)
    logger.info("Logo changes applied: %s", {k: v for k, v in rep.items() if k not in ("skipped", "files")})
    return rep


def _file_md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()
