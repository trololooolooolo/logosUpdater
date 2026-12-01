"""What to look at in the car: the stations whose logo on the radio screen changes.

For every DB row the radio can look up (audit.car_lookup), the picture it showed before (the
loaded car image) is compared with the picture it will show (the built image), pixel by pixel.
Rows whose picture changes go into a small HTML page: frequency, PI, station name, before / after
on a dark background like the radio's screen, and why. auto_update.py writes it next to the zip.
"""
from __future__ import annotations

import base64
import html
import io
import os
import time

import audit


def _pixels(png):
    from PIL import Image
    try:
        with Image.open(io.BytesIO(png)) as im:
            im = im.convert("RGBA")
            return im.size, im.tobytes()
    except Exception:  # noqa: BLE001 - an unreadable file simply counts as "no picture"
        return None


class _Img:
    """PNG bytes of ECC/NAME.PNG in a QNX6 image (index from usb_package.image_index)."""

    def __init__(self, path, index):
        from qnx6fs import QNX6Reader
        self.r, self.idx = QNX6Reader(path), index

    def get(self, ecc, name):
        ino = self.idx.get(ecc, {}).get(f"{name}.PNG") if name else None
        return self.r.read_inode_data(ino) if ino is not None else None

    def close(self):
        self.r.close()


def build(before, after, loaded_img, built_img, names=None):
    """[{table, ecc, pi, freq, name, before, after (PNG bytes | None), why}] for rows whose picture
    on the radio changes. names: {(ECC, PI, freq_db | None): station name}."""
    import usb_package
    look, _ = audit.car_lookup(after)
    old_i = _Img(loaded_img, usb_package.image_index(loaded_img))
    new_i = _Img(built_img, usb_package.image_index(built_img))
    out = []
    try:
        for kind in ("FM", "DAB"):
            seen = set()
            for rowid, row in sorted(after.get(kind, {}).items(), key=lambda x: (x[1][3], x[1][1])):
                ecc, pi, typ, freq, logo = row
                if kind == "FM" and look.get(rowid) != "ok":
                    continue                         # the radio never finds this row (Ford's own data)
                key = (ecc, pi, freq if kind == "FM" else "")
                if key in seen:
                    continue
                seen.add(key)
                prev = before.get(kind, {}).get(rowid)
                b_png = old_i.get(ecc, prev[4]) if prev else None
                a_png = new_i.get(ecc, logo)
                if (_pixels(b_png) if b_png else None) == (_pixels(a_png) if a_png else None):
                    continue
                why = ("new station row" if prev is None else
                       "another logo file" if prev[4] != logo else "new picture in the same file (style / update)")
                f = audit._freq_key(freq)
                out.append({"table": kind, "ecc": ecc, "pi": pi,
                            "freq": f"{f / 1000:.1f} MHz" if kind == "FM" and f else "DAB",
                            "name": (names or {}).get((ecc, pi.upper(), f"{f:06d}" if kind == "FM" and f else None), ""),
                            "before": b_png, "after": a_png, "why": why})
    finally:
        old_i.close()
        new_i.close()
    return out


def station_names(source, csv_path=None):
    """{(ECC, PI, freq_db | None): name} from output.csv (a PI alone may be several stations)."""
    import csv
    import ford_db
    out = {}
    path = csv_path or ford_db.CSV_FILE
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        rdr = csv.reader(f)
        next(rdr, None)
        for r in rdr:
            if len(r) < 3:
                continue
            st = ford_db._station_from_csv(r, source.default_ecc)
            is_dab, fq = source.classify_freq(r[2])
            out.setdefault((st["ecc"], r[0].strip().upper(), None if is_dab else fq), r[1].strip())
    return out


def write_html(items, path, title="LogosUpdater — check in the car"):
    def img(png):
        if not png:
            return '<span class="none">no logo</span>'
        return f'<img src="data:image/png;base64,{base64.b64encode(png).decode()}" alt="">'
    rows = "\n".join(
        f"<tr><td>{html.escape(i['freq'])}</td><td>{html.escape(i['pi'])}</td><td>{html.escape(i['ecc'])}</td>"
        f"<td>{html.escape(i['name'])}</td><td class='l'>{img(i['before'])}</td><td class='l'>{img(i['after'])}</td>"
        f"<td>{html.escape(i['why'])}</td><td class='ck'>☐</td></tr>" for i in items)
    doc = f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font:14px system-ui,sans-serif;margin:16px;background:#fff;color:#111}}
table{{border-collapse:collapse}}td,th{{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left}}
td.l{{background:#141824;text-align:center}}td.l img{{width:120px;height:90px;object-fit:contain}}
.none{{color:#999;font-size:12px}}td.ck{{font-size:20px}}</style></head><body>
<h1>{html.escape(title)}</h1>
<p>{len(items)} station(s) whose logo on the radio screen changes, sorted by frequency. Tune each one and tick it
when the radio shows the <b>after</b> picture. Made {time.strftime('%Y-%m-%d %H:%M')}.</p>
<table><tr><th>Frequency</th><th>PI</th><th>ECC</th><th>Station</th><th>Before</th><th>After</th><th>Why</th><th>OK</th></tr>
{rows}
</table></body></html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path
