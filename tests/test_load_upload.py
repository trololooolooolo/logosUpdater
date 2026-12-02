"""Guided workflow backend: upload of the three car files, session state, review of changes.

Runs a real server on a free port against a tiny QNX6 image built from a synthetic
template (no Ford files needed). Run: python3 -m unittest discover -s tests
"""
import http.server
import json
import os
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config  # noqa: E402
import i18n  # noqa: E402
import server  # noqa: E402
from qnx6fs import QNX6Writer, BOOTBLOCK_SIZE  # noqa: E402
from PIL import Image  # noqa: E402

SCHEMA = "CREATE TABLE {t} (ECC TEXT, STATION_ID TEXT, RECEIVER_TYPE TEXT, FREQUENCY TEXT, LOGO_FILENAME TEXT)"


def make_image(tree, out):
    os.makedirs(os.path.join(tree, 'E2'), exist_ok=True)
    Image.new('RGBA', (160, 120), (255, 0, 0, 255)).save(os.path.join(tree, 'E2', 'ABC.PNG'))
    with open(os.path.join(tree, 'Version.inf'), 'w') as f:
        f.write('Version Number = TEST-1\n')
    tmpl = out + '.tmpl'
    sb = bytearray(512)
    struct.pack_into('<I', sb, 0x30, 1024)
    struct.pack_into('<I', sb, 0x44, 1)
    with open(tmpl, 'wb') as f:
        f.write(bytes(BOOTBLOCK_SIZE) + bytes(sb))
    QNX6Writer(tree, template_img=tmpl, image_size=1 << 20).write(out)
    os.remove(tmpl)


def make_db(path, table, rows):
    c = sqlite3.connect(path)
    c.execute(SCHEMA.format(t=table))
    c.executemany(f"INSERT INTO {table} VALUES (?,?,?,?,?)", rows)
    c.commit()
    c.close()


def read(p):
    with open(p, 'rb') as f:
        return f.read()


def multipart(files):
    b = uuid.uuid4().hex
    body = b''
    for field, (fname, data) in files.items():
        body += (f'--{b}\r\nContent-Disposition: form-data; name="{field}"; filename="{fname}"\r\n'
                 f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + b'\r\n'
    return body + f'--{b}--\r\n'.encode(), f'multipart/form-data; boundary={b}'


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        i18n.load('en')
        server.T = i18n.catalog()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.src = os.path.join(d, 'car')
        os.makedirs(self.src)
        make_image(os.path.join(d, 'tree'), os.path.join(self.src, 'station_logos.img'))
        make_db(os.path.join(self.src, 'fm_station_logo.db'), 'fm_station_logo',
                [('E2', '3001', 'F', '098500', 'ABC'), ('E2', '3002', 'F', '101300', 'ABC')])
        make_db(os.path.join(self.src, 'dab_station_logo.db'), 'dab_station_logo',
                [('E2', '3A01', 'D', '000000', 'ABC')])
        w = os.path.join(d, 'work')
        os.makedirs(w)
        p = {'image': f'{w}/station_logos.img', 'image_out': f'{w}/new.img', 'db_fm': f'{w}/fm_station_logo.db',
             'db_dab': f'{w}/dab_station_logo.db', 'db_ocr': f'{w}/ocr.db', 'logo_dir': f'{d}/sync5',
             'mount_dir': f'{d}/mnt', 'work_dir': f'{d}/merged', 'inputs_dir': f'{d}/inputs',
             'usb_dir': f'{d}/usb', 'logo_choices': f'{d}/choices.json', 'styled_dir': f'{d}/styled',
             'station_names': f'{d}/names.json', 'logo_pending': f'{d}/pending',
             'logo_sources': f'{d}/logo_sources.json'}
        self.cfg = config.deep_merge(config.DEFAULTS, {'paths': p})
        s = server
        s.CFG, s.SOURCE = self.cfg, None
        s.IMG_ORIG, s.IMG_OUT, s.DB_FM, s.DB_DAB = p['image'], p['image_out'], p['db_fm'], p['db_dab']
        s.LOGO_DIR, s.LOGO_DIR_NAME, s.MOUNT_DIR, s.WORK_DIR = p['logo_dir'], p['logo_dir'], p['mount_dir'], p['work_dir']
        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), s.StationViewerHandler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, path, body=None, ctype='application/json'):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=body, headers={'Content-Type': ctype} if body else {})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')

    def files(self, **over):
        f = {k: (n, read(os.path.join(self.src, n))) for k, n in server.UPLOAD_FIELDS.items()}
        f.update(over)
        return multipart(f)

    def test_logo_changes_api(self):
        """🔁 list -> picture -> decisions (validated; applied under the lock)."""
        import logo_updates
        self.req('/api/load_upload', *self.files())
        url = 'https://example.org/abc.png'
        iid = logo_updates.item_id('E2', 'ABC', url)
        store = logo_updates.Pending(self.cfg['paths']['logo_pending'])
        items = {}
        store.put(items, {'id': iid, 'ecc': 'E2', 'pis': ['3001', '3002'], 'rows': [['FM', '3001', '098500']],
                          'file': 'ABC', 'url': url, 'md5': 'x',
                          'others': ['3A01'], 'shared': True, 'style': None, 'manual_image': False,
                          'default': 'add_new', 'names': []}, read(os.path.join(self.tmp.name, 'tree', 'E2', 'ABC.PNG')))
        store.save(items)
        code, d = self.req('/api/logo_changes')
        self.assertEqual((code, len(d['items']), d['mode']), (200, 1, 'keep'))
        self.assertEqual(d['items'][0]['new_url'], f'/api/logo_changes/img/{iid}.PNG')
        with urllib.request.urlopen(self.base + d['items'][0]['new_url']) as r:
            self.assertEqual(r.headers['Content-Type'], 'image/png')
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base + '/api/logo_changes/img/E2-..%2F..-AAAAAA.PNG')
        self.assertEqual(self.req('/api/logo_changes', {'decisions': {iid: 'delete'}})[0], 400)
        code, d = self.req('/api/logo_changes', {'decisions': {iid: 'keep'}})
        self.assertEqual((code, d['keep'], d['left']), (200, 1, 0), d)
        self.assertEqual(self.req('/api/logo_changes')[1]['items'], [])

    def test_stale_style_warning(self):
        """🎨 flags a style whose base picture changed; 'restyle' re-renders it from the new one."""
        self.req('/api/load_upload', *self.files())
        d = os.path.join(server.LOGO_DIR, 'E2'); os.makedirs(d, exist_ok=True)
        sync5 = os.path.join(d, 'ABC.PNG')
        im = Image.new('RGBA', (160, 120), (0, 0, 0, 0)); im.paste((200, 0, 0, 255), (40, 30, 120, 90)); im.save(sync5)
        self.assertEqual(self.req('/api/logo_versions', {'choices': {'E2/ABC.PNG': 'sync5'}})[0], 200)
        code, r = self.req('/api/style_apply', {'keys': ['E2/ABC.PNG'], 'preset': 'white', 'params': {}})
        self.assertEqual((code, r['applied']), (200, 1), r)

        def item():
            return next(i for i in self.req('/api/logo_versions')[1]['items'] if i['key'] == 'E2/ABC.PNG')
        self.assertEqual((item()['style_stale'], item()['style_ai']), (False, False))
        styled = os.path.join(self.cfg['paths']['styled_dir'], 'E2', 'ABC.PNG')
        before = read(styled)
        im.paste((0, 0, 200, 255), (10, 10, 60, 60)); im.save(sync5)        # base replaced by hand
        self.assertTrue(item()['style_stale'])
        code, r = self.req('/api/style_apply', {'action': 'restyle', 'keys': ['E2/ABC.PNG']})
        self.assertEqual((code, r['restyled'], r['ai']), (200, 1, []), r)
        self.assertFalse(item()['style_stale'])
        self.assertNotEqual(read(styled), before)
        # an AI style is never redrawn by restyle (paid call): reported instead
        meta = os.path.join(self.cfg['paths']['styled_dir'], '_meta.json')
        m = json.loads(read(meta)); m['files']['E2/ABC.PNG']['preset'] = 'white+ai:gemini'
        with open(meta, 'w') as f: json.dump(m, f)
        im.paste((0, 200, 0, 255), (100, 60, 150, 110)); im.save(sync5)
        self.assertEqual((item()['style_stale'], item()['style_ai']), (True, True))
        code, r = self.req('/api/style_apply', {'action': 'restyle', 'keys': ['E2/ABC.PNG']})
        self.assertEqual((r['restyled'], r['ai']), (0, ['E2/ABC.PNG']), r)

    def test_country_style_profile(self):
        """💾 a style saved for a country goes onto new logo files of it; ⚠ ones stay unstyled."""
        self.req('/api/load_upload', *self.files())
        code, r = self.req('/api/style_apply', {'country': 'E2-3', 'preset': 'white', 'params': {}, 'profile': True})
        self.assertEqual((code, r['applied'], r['profile']), (200, 1, True), r)
        _, d = self.req('/api/style_profile', {})
        self.assertEqual([(p['country'], p['preset'], p['new']) for p in d['profiles']], [('E2-3', 'white', 0)])
        # an update brings two new files: a real logo and a plain blob (⚠)
        d5 = os.path.join(server.LOGO_DIR, 'E2'); os.makedirs(d5, exist_ok=True)
        im = Image.new('RGBA', (160, 120), (255, 255, 255, 255))
        for x in range(20, 140, 12):
            im.paste((200, 0, 0, 255), (x, 30, x + 6, 90))
        im.save(os.path.join(d5, 'NEW1.PNG'))
        Image.new('RGBA', (160, 120), (0, 0, 0, 0)).save(os.path.join(d5, 'BLOB.PNG'))
        c = sqlite3.connect(server.DB_FM)
        c.execute("INSERT INTO fm_station_logo VALUES ('E2','3003','1','099100','NEW1')")
        c.execute("INSERT INTO fm_station_logo VALUES ('E2','3004','1','099500','BLOB')")
        c.execute("INSERT INTO fm_station_logo VALUES ('E3','4001','1','099500','NEW1')")   # other country, no profile
        c.commit(); c.close()
        _, d = self.req('/api/style_profile', {})
        self.assertEqual(d['profiles'][0]['new'], 2)
        code, r = self.req('/api/style_profile', {'action': 'apply'})
        self.assertEqual((code, r['applied'], r['warned']), (200, 1, ['E2/BLOB.PNG']), r)
        self.assertEqual(json.loads(read(self.cfg['paths']['logo_choices']))['E2/NEW1.PNG'], 'styled')
        self.assertTrue(os.path.isfile(os.path.join(self.cfg['paths']['styled_dir'], 'E2', 'NEW1.PNG')))
        # a second run changes nothing new; the blob is reported again (still needs a look) but no longer counts as new
        self.assertEqual([(p['new'], p['warned']) for p in self.req('/api/style_profile', {})[1]['profiles']], [(0, 1)])
        r = self.req('/api/style_profile', {'action': 'apply'})[1]
        self.assertEqual((r['applied'], r['warned']), (0, ['E2/BLOB.PNG']))
        # another picture under the same name: tried again
        im.save(os.path.join(d5, 'BLOB.PNG'))
        self.assertEqual(self.req('/api/style_profile', {})[1]['profiles'][0]['new'], 1)
        r = self.req('/api/style_profile', {'action': 'apply'})[1]
        self.assertEqual((r['applied'], r['warned']), (1, []))
        # a file excluded with a click while saving stays out (even after its style is removed)
        c = sqlite3.connect(server.DB_FM)
        c.execute("INSERT INTO fm_station_logo VALUES ('E2','3005','1','100500','NEW2')"); c.commit(); c.close()
        im.save(os.path.join(d5, 'NEW2.PNG'))
        self.req('/api/style_apply', {'country': 'E2-3', 'preset': 'white', 'params': {}, 'profile': True,
                                      'exclude': ['E2/NEW2.PNG']})
        self.assertEqual(self.req('/api/style_profile', {})[1]['profiles'][0]['new'], 0)
        self.assertEqual(self.req('/api/style_profile', {'action': 'delete', 'country': 'E2-3'})[1]['deleted'], True)
        self.assertEqual(self.req('/api/style_profile', {})[1]['profiles'], [])

    def test_gallery_logo_goes_to_exactly_one_station(self):
        """“Set this logo” / gallery: one PI may be two stations; never every row of the PI."""
        self.req('/api/load_upload', *self.files())
        c = sqlite3.connect(server.DB_FM)
        c.execute("INSERT INTO fm_station_logo VALUES ('E2','3002','1','104900','OTHER')")
        bonton = c.execute("SELECT rowid FROM fm_station_logo WHERE FREQUENCY='104900'").fetchone()[0]
        c.commit(); c.close()

        def logos():
            c = sqlite3.connect(server.DB_FM)
            out = dict(c.execute("SELECT FREQUENCY, LOGO_FILENAME FROM fm_station_logo WHERE STATION_ID='3002'"))
            c.close()
            return out
        st = {'station_id': '3002', 'type': 'FM', 'ecc': 'E2'}
        # the row the user clicked (rowid)
        code, d = self.req('/api/copy_logo', {'filename': 'ABC.PNG', 'stations': [dict(st, freq='104900', rowid=str(bonton))]})
        self.assertEqual((code, d['updated']), (200, 1), d)
        self.assertEqual(logos(), {'101300': 'ABC', '104900': 'ABC'})
        # no rowid, frequency of no row: nothing changes (0.11.0 and older changed every row of PI 3002)
        c = sqlite3.connect(server.DB_FM)
        c.execute("UPDATE fm_station_logo SET LOGO_FILENAME='OTHER' WHERE FREQUENCY='104900'"); c.commit(); c.close()
        code, d = self.req('/api/copy_logo', {'filename': 'ABC.PNG', 'stations': [dict(st, freq='095000')]})
        self.assertEqual(d['updated'], 0)
        self.assertEqual(logos(), {'101300': 'ABC', '104900': 'OTHER'})
        # a stale rowid of another station is refused (ECC + PI must still match)
        code, d = self.req('/api/copy_logo', {'filename': 'ABC.PNG', 'stations': [dict(st, station_id='3001', freq='104900', rowid=str(bonton))]})
        self.assertEqual(d['updated'], 0)

    def test_nothing_loaded(self):
        code, s = self.req('/api/session')
        self.assertEqual((code, s['has_data'], s['step']), (200, False, 1))
        self.assertEqual(len(s['missing']), 3)

    def test_upload_then_review(self):
        code, d = self.req('/api/load_upload', *self.files())
        self.assertEqual((code, d['status']), (200, 'ok'), d)
        _, s = self.req('/api/session')
        self.assertEqual((s['has_data'], s['step'], s['firmware'], s['rows']), (True, 2, 'TEST-1', {'fm': 2, 'dab': 1}))
        self.assertEqual(s['loaded']['kind'], 'upload')
        self.assertFalse([n for n in os.listdir(os.path.dirname(server.IMG_ORIG)) if n.startswith('upload-')],
                         'upload dir is removed after loading')
        _, ch = self.req('/api/changes')
        self.assertTrue(ch['identical'], ch)
        # change one logo, add one row, delete one row
        c = sqlite3.connect(server.DB_FM)
        c.execute("UPDATE fm_station_logo SET LOGO_FILENAME='NEW1' WHERE STATION_ID='3001'")
        c.execute("DELETE FROM fm_station_logo WHERE STATION_ID='3002'")
        c.execute("INSERT INTO fm_station_logo VALUES ('E2','3003','1','099100','')")
        c.commit()
        c.close()
        os.makedirs(os.path.join(server.LOGO_DIR, 'E2'))
        Image.new('RGBA', (160, 120), (0, 255, 0, 255)).save(os.path.join(server.LOGO_DIR, 'E2', 'NEW1.PNG'))
        _, ch = self.req('/api/changes')
        self.assertFalse(ch['identical'])
        r = ch['rows']
        self.assertEqual((r['added']['count'], r['deleted']['count'], r['logo']['count']), (1, 1, 1))
        self.assertEqual(r['logo']['items'][0]['old_logo'], 'ABC')
        self.assertEqual(r['added']['items'][0]['freq'], '99.1')
        self.assertEqual(ch['logos']['added']['count'], 1)
        self.assertEqual(ch['logos']['added']['items'][0]['country'], 'E2-3')

    def test_review_problems_and_fix(self):
        """③ lists what the radio gets wrong (also from the car's files) and fixes it on request."""
        self.assertEqual(self.req('/api/load_upload', *self.files())[0], 200)
        c = sqlite3.connect(server.DB_FM)
        c.executemany("INSERT INTO fm_station_logo VALUES (?,?,?,?,?)",
                      [('E2', '3001', '1', '098500', 'ABC'),     # ours, same frequency + PI as Ford's row
                       ('E2', '0301', '1', '099000', ''),        # ours, PI the radio never asks for
                       ('E2', '3009', 'F', '090000', 'NOPE')])   # a logo file nobody has
        c.commit()
        c.close()
        _, ch = self.req('/api/changes')
        pr = ch['problems']
        self.assertEqual((len(pr['ambiguous']), len(pr['unreachable']), pr['missing_count'], pr['count']), (1, 1, 1, 3), pr)
        g = pr['ambiguous'][0]
        self.assertEqual(g['rows'][0]['freq_mhz'], '98.5')
        ford = next(x['rowid'] for x in g['rows'] if not x['own'])
        self.assertEqual(self.req('/api/fix_problems', {'keep': {g['id']: 12345}})[0], 409)
        self.assertEqual(self.req('/api/fix_problems', {'keep': [1]})[0], 400)
        code, d = self.req('/api/fix_problems', {'keep': {g['id']: ford}, 'unreachable': True})
        self.assertEqual((code, d['deleted']), (200, 2), d)
        self.assertTrue(os.path.exists(f"{server.DB_FM}.bak-{d['backup']}"))
        self.assertTrue(os.path.exists(f"{server.DB_DAB}.bak-{d['backup']}"))
        c = sqlite3.connect(server.DB_FM)
        left = sorted(r[0] for r in c.execute("SELECT ECC || STATION_ID FROM fm_station_logo"))
        c.close()
        self.assertEqual(left, ['E23001', 'E23002', 'E23009'])
        _, ch = self.req('/api/changes')
        self.assertEqual(ch['problems']['count'], 1, 'only the missing logo file is left (set a logo in the table)')

    def test_basic_usb_package_builds_fresh_image(self):
        import hashlib
        import zipfile
        self.assertEqual(self.req('/api/load_upload', *self.files())[0], 200)
        os.makedirs(os.path.join(server.LOGO_DIR, 'E2'))
        Image.new('RGBA', (160, 120), (0, 0, 255, 255)).save(os.path.join(server.LOGO_DIR, 'E2', 'NEW2.PNG'))
        code, d = self.req('/api/usb_package', {'target': ''})          # no "image": basic mode
        self.assertEqual((code, d['status'], d['kind']), (200, 'ok', 'built'), d)
        self.assertEqual(d['build']['added'], 1)
        zp = os.path.join(self.cfg['paths']['usb_dir'], d['zip'])
        with zipfile.ZipFile(zp) as z:
            img = z.read('SyncMyMod/files/other/station_logos.img')
        self.assertEqual(hashlib.md5(img).hexdigest(), hashlib.md5(read(server.IMG_OUT)).hexdigest())

    def test_restore_package_is_the_loaded_files(self):
        import zipfile
        self.assertEqual(self.req('/api/load_upload', *self.files())[0], 200)
        # edits after loading: a DB row and a new logo
        c = sqlite3.connect(server.DB_FM)
        c.execute("UPDATE fm_station_logo SET LOGO_FILENAME='NEW1' WHERE STATION_ID='3001'")
        c.commit()
        c.close()
        os.makedirs(os.path.join(server.LOGO_DIR, 'E2'))
        Image.new('RGBA', (160, 120), (0, 0, 255, 255)).save(os.path.join(server.LOGO_DIR, 'E2', 'NEW1.PNG'))
        code, d = self.req('/api/usb_package', {'image': 'restore', 'target': ''})
        self.assertEqual((code, d['status'], d['kind'], d['build']), (200, 'ok', 'restore', None), d)
        with zipfile.ZipFile(os.path.join(self.cfg['paths']['usb_dir'], d['zip'])) as z:
            for name in server.UPLOAD_FIELDS.values():
                self.assertEqual(z.read('SyncMyMod/files/other/' + name), read(os.path.join(self.src, name)), name)

    def test_restore_needs_the_loaded_snapshot(self):
        self.assertEqual(self.req('/api/load_upload', *self.files())[0], 200)
        import shutil
        shutil.rmtree(os.path.join(os.path.dirname(server.IMG_ORIG), '.orig'))
        code, d = self.req('/api/usb_package', {'image': 'restore', 'target': ''})
        self.assertEqual(code, 400, d)

    def test_second_load_replaces_everything(self):
        """Regression: loading set B after set A used to crash half way (origin shadowed)."""
        import json
        import zipfile
        b = os.path.join(self.tmp.name, 'setB')
        os.makedirs(b)
        make_image(os.path.join(self.tmp.name, 'treeB'), os.path.join(b, 'station_logos.img'))
        make_db(os.path.join(b, 'fm_station_logo.db'), 'fm_station_logo', [('E0', 'D001', 'F', '090000', 'ABC')])
        make_db(os.path.join(b, 'dab_station_logo.db'), 'dab_station_logo', [('E0', 'D0A1', 'D', '000000', 'ABC')])
        config.load_inputs(self.cfg, self.src, origin=('usb', 'A'))
        config.load_inputs(self.cfg, b, origin=('usb', 'B'))
        work = os.path.dirname(server.IMG_ORIG)
        with open(os.path.join(work, '.loaded_from.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['label'], 'B')
        self.assertEqual(read(os.path.join(work, '.orig', 'fm_station_logo.db')), read(os.path.join(b, 'fm_station_logo.db')))
        code, d = self.req('/api/usb_package', {'image': 'restore', 'target': ''})
        self.assertEqual(code, 200, d)
        with zipfile.ZipFile(os.path.join(self.cfg['paths']['usb_dir'], d['zip'])) as z:
            for name in server.UPLOAD_FIELDS.values():
                self.assertEqual(z.read('SyncMyMod/files/other/' + name), read(os.path.join(b, name)), name)

    def test_partial_or_damaged_set_refused(self):
        """A folder with only the image (or a cut image) must not be mixed into the working set."""
        config.load_inputs(self.cfg, self.src, origin=('usb', 'A'))
        before = {p: read(p) for p in (server.IMG_ORIG, server.DB_FM, server.DB_DAB)}
        only_img = os.path.join(self.tmp.name, 'onlyimg')
        os.makedirs(only_img)
        with open(os.path.join(only_img, 'station_logos.img'), 'wb') as f:
            f.write(read(os.path.join(self.src, 'station_logos.img')))
        with self.assertRaises(config.InputError) as cm:
            config.load_inputs(self.cfg, only_img, origin=('usb', 'B'))
        self.assertEqual(cm.exception.code, 'missing')
        cut = os.path.join(self.tmp.name, 'cut')
        os.makedirs(cut)
        for n in server.UPLOAD_FIELDS.values():
            data = read(os.path.join(self.src, n))
            with open(os.path.join(cut, n), 'wb') as f:
                f.write(data[:len(data) // 2] if n.endswith('.img') else data)
        with self.assertRaises(config.InputError) as cm:
            config.load_inputs(self.cfg, cut, origin=('usb', 'C'))
        self.assertEqual(cm.exception.code, 'bad_img')
        self.assertEqual({p: read(p) for p in before}, before, 'working set untouched')
        self.assertFalse([n for n in os.listdir(os.path.dirname(server.IMG_ORIG)) if n.endswith('.new')])

    def test_wrong_db_refused_and_nothing_changes(self):
        bad = os.path.join(self.tmp.name, 'bad.db')
        make_db(bad, 'something_else', [])
        code, d = self.req('/api/load_upload', *self.files(dab=('dab_station_logo.db', read(bad))))
        self.assertEqual(code, 400)
        self.assertIn('dab_station_logo.db', d['error'])
        self.assertFalse(os.path.exists(server.IMG_ORIG), 'working set untouched')

    def test_not_an_image_refused(self):
        code, d = self.req('/api/load_upload', *self.files(image=('station_logos.img', b'x' * 5000)))
        self.assertEqual(code, 400)
        self.assertIn('station_logos.img', d['error'])

    def test_usb_path_must_be_detected(self):
        code, d = self.req('/api/load_inputs', {'usb': self.src})
        self.assertEqual(code, 400)

    def test_settings_switch_source_live(self):
        p = os.path.join(self.tmp.name, 'cfg.yaml')
        with open(p, 'w') as f:
            f.write('port: 9001\n')
        server.CONFIG_PATH = p
        try:
            code, d = self.req('/api/settings', {'data_source': 'csv_file', 'language': 'pl',
                                                 'sources': {'csv_file': {'path': 'x.csv', 'default_ecc': 'e0'}}})
            self.assertEqual((code, d['status']), (200, 'ok'), d)
            self.assertEqual((server.SOURCE.id, server.T['step.1']), ('csv_file', 'Wczytaj z auta'))
            cfg = config.load_config(p)
            self.assertEqual((cfg['port'], cfg['data_source'], cfg['sources']['csv_file']['default_ecc']), (9001, 'csv_file', 'E0'))
            self.assertEqual(self.req('/api/settings', {'data_source': 'nope'})[0], 400)
        finally:
            server.CONFIG_PATH = 'config.yaml'
            i18n.load('en')
            server.T = i18n.catalog()

    def test_save_partial_keeps_other_keys(self):
        p = os.path.join(self.tmp.name, 'c.yaml')
        with open(p, 'w') as f:
            f.write('# comment\nport: 9001\nsources:\n  radiopolska:\n    base_url: x\n')
        config.save_partial(p, {'data_source': 'csv_file', 'sources': {'csv_file': {'path': 'a.csv'}}})
        cfg = config.load_config(p)
        self.assertEqual((cfg['port'], cfg['data_source'], cfg['sources']['csv_file']['path'],
                          cfg['sources']['radiopolska']['base_url']), (9001, 'csv_file', 'a.csv', 'x'))
        self.assertTrue(os.path.exists(p + '.bak'))


if __name__ == '__main__':
    unittest.main()
