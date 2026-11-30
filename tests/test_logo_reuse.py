"""Logo file reuse: dedupe_logos merges identical files in logos_sync5/ (with backups).
The download side (one file per URL, image logos not re-downloaded) is in test_update_pipeline.
Run: python3 -m unittest tests.test_logo_reuse
"""
import json
import os
import sqlite3
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import ford_db  # noqa: E402
import usb_package  # noqa: E402
from qnx6fs import QNX6Writer, BOOTBLOCK_SIZE  # noqa: E402

SCHEMA = "CREATE TABLE {t} (ECC TEXT, STATION_ID TEXT, RECEIVER_TYPE TEXT, FREQUENCY TEXT, LOGO_FILENAME TEXT)"


def write(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


def make_image(path, files):
    """A small QNX6 image holding {relpath: bytes}."""
    src = path + '.src'
    for rel, data in files.items():
        write(os.path.join(src, rel), data)
    tmpl = path + '.tmpl'
    sb = bytearray(512)
    struct.pack_into('<I', sb, 0x30, 1024)
    struct.pack_into('<I', sb, 0x44, 1)
    write(tmpl, bytes(BOOTBLOCK_SIZE) + bytes(sb))
    QNX6Writer(src, template_img=tmpl, image_size=2 << 20).write(path)
    usb_package._IDX_CACHE.clear()


class Dedupe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        P = {k: b'\x89PNG' + k.encode() * 50 for k in ('red', 'green', 'blue', 'ford', 'mine')}
        self.P = P
        L = 'logos'
        for name, pic in [('A', 'red'), ('B', 'red'), ('C', 'red'),     # B is used most -> kept
                          ('U', 'red'),                                  # unused -> untouched
                          ('S1', 'green'), ('S2', 'green'),              # same style -> merged
                          ('T1', 'blue'), ('T2', 'blue'),                # styled vs not -> both stay
                          ('COPY', 'ford'),                              # = image's ORIG -> removed
                          ('MINE', 'mine')]:                             # image has the name -> stays
            write(f'{L}/E2/{name}.PNG', P[pic])
        write('styled/E2/S1.PNG', b'styled-green')
        write('styled/E2/S2.PNG', b'styled-green')
        write('styled/E2/T1.PNG', b'styled-blue')
        write('styled/_meta.json', json.dumps({'files': {f'E2/{n}.PNG': {'base': 'sync5'} for n in ('S1', 'S2', 'T1')},
                                               'presets': {}}).encode())
        write('choices.json', json.dumps({'E2/S1.PNG': 'styled', 'E2/S2.PNG': 'styled',
                                          'E2/T1.PNG': 'styled'}).encode())
        make_image('car.img', {'E2/ORIG.PNG': P['ford'], 'E2/MINE.PNG': b'ford version'})
        rows = [('A', 1), ('B', 3), ('C', 1), ('S1', 1), ('S2', 1), ('T1', 1), ('T2', 1), ('COPY', 2),
                ('MINE', 1), ('ORIG', 1)]
        for f, t, ty in (('fm.db', 'fm_station_logo', '1'), ('dab.db', 'dab_station_logo', '2')):
            c = sqlite3.connect(f)
            c.execute(SCHEMA.format(t=t))
            if ty == '1':
                n = 0
                for logo, k in rows:
                    for _ in range(k):
                        n += 1
                        c.execute(f"INSERT INTO {t} VALUES ('E2', ?, '1', '0985{n:02d}', ?)", (f'3D{n:02d}', logo))
            else:
                c.execute(f"INSERT INTO {t} VALUES ('e2', '3DA1', '2', '0', 'a')")     # case-insensitive
            c.commit()
            c.close()
        self.cfg = {'paths': {'db_fm': 'fm.db', 'db_dab': 'dab.db', 'logo_dir': 'logos', 'image': 'car.img',
                              'logo_choices': 'choices.json', 'styled_dir': 'styled'}}

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def logos(self):
        return sorted(os.listdir('logos/E2'))

    def db_logos(self):
        out = {}
        for f, t in (('fm.db', 'fm_station_logo'), ('dab.db', 'dab_station_logo')):
            c = sqlite3.connect(f)
            for sid, logo in c.execute(f'SELECT STATION_ID, LOGO_FILENAME FROM {t}'):
                out[sid] = logo
            c.close()
        return out

    def test_report_only_changes_nothing(self):
        before = (self.logos(), self.db_logos())
        rep = ford_db.dedupe_logos(self.cfg)
        self.assertEqual(rep['files_removed'], 4)          # A, C, S2, COPY
        self.assertEqual(rep['rows_repointed'], 1 + 1 + 1 + 2 + 1)   # A(+dab 'a'), C, S2, COPY x2
        self.assertEqual(rep['skipped'], {'unused': 1, 'image_has_name': 1})
        self.assertIsNone(rep['backup'])
        self.assertEqual((self.logos(), self.db_logos()), before)
        self.assertEqual(os.listdir('.').count('fm.db.bak'), 0)

    def test_apply_merges_with_backups(self):
        before = self.db_logos()
        rep = ford_db.dedupe_logos(self.cfg, apply=True)
        self.assertEqual(self.logos(), ['B.PNG', 'MINE.PNG', 'S1.PNG', 'T1.PNG', 'T2.PNG', 'U.PNG'])
        after = self.db_logos()
        # every row still shows the same picture (a file in logos/, else the image's ORIG)
        def pic(name, *dirs):
            for d in dirs:
                p = os.path.join(d, 'E2', f'{name.upper()}.PNG')
                if os.path.exists(p):
                    with open(p, 'rb') as f:
                        return f.read()
            return {'ORIG': self.P['ford']}.get(name.upper())
        for sid in before:
            self.assertEqual(pic(after[sid], 'logos'), pic(before[sid], 'logos', rep['backup']['logos']), sid)
        self.assertEqual(after['3DA1'], 'B')
        self.assertEqual({after[s] for s in after if before[s] == 'COPY'}, {'ORIG'})
        self.assertEqual({after[s] for s in after if before[s] in ('S1', 'S2')}, {'S1'})
        self.assertEqual({after[s] for s in after if before[s] == 'MINE'}, {'MINE'})
        # backups: DBs, choices, styled meta; removed files (and their styled versions) moved
        sfx = rep['backup']['suffix']
        for f in ('fm.db', 'dab.db', 'choices.json', os.path.join('styled', '_meta.json')):
            self.assertTrue(os.path.exists(f + sfx), f)
        c = sqlite3.connect('fm.db' + sfx)
        self.assertEqual(c.execute("SELECT count(*) FROM fm_station_logo WHERE LOGO_FILENAME='A'").fetchone()[0], 1)
        c.close()
        bak = rep['backup']['logos']
        self.assertEqual(sorted(os.listdir(os.path.join(bak, 'E2'))), ['A.PNG', 'C.PNG', 'COPY.PNG', 'S2.PNG'])
        self.assertTrue(os.path.exists(os.path.join(bak, '_styled', 'E2', 'S2.PNG')))
        self.assertFalse(os.path.exists('styled/E2/S2.PNG'))
        self.assertEqual(usb_package.load_choices('choices.json'), {'E2/S1.PNG': 'styled', 'E2/T1.PNG': 'styled'})
        with open('styled/_meta.json', encoding='utf-8') as f:
            meta = json.load(f)
        self.assertEqual(sorted(meta['files']), ['E2/S1.PNG', 'E2/T1.PNG'])
        # second run: nothing left to merge
        self.assertEqual(ford_db.dedupe_logos(self.cfg, apply=True)['files_removed'], 0)


if __name__ == '__main__':
    unittest.main()
