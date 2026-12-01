"""Full data, offline: a real car set + a recorded real RadioPolska run (tests/replay.py).

Every mode of auto_update.py over ~1200 real source stations (38 PI codes shared by several
stations, real frequency texts) against 31 000 real DB rows. Checks invariants, not examples:
audit.py rules, "overwrite never changes a file other rows show", a second run changes nothing.

Local only: the recording holds the source's content and the set is a car's data, so both live
under inputs/ (gitignored). Skipped when they are missing. Set up once:
    python3 -m tests.replay record inputs/_fulldata/http --load inputs/03_fw3.4_FMDAB-v1.0-2025
Run: python3 -m unittest tests.test_fulldata        (a few minutes)
Paths: LU_FULLDATA (recording dir), LU_FULLSET (car set dir).
"""
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

REC = os.environ.get('LU_FULLDATA') or os.path.join(ROOT, 'inputs', '_fulldata', 'http')
SET = os.environ.get('LU_FULLSET') or os.path.join(ROOT, 'inputs', '03_fw3.4_FMDAB-v1.0-2025')
HAVE = os.path.exists(os.path.join(REC, 'index.json')) and os.path.exists(os.path.join(SET, 'station_logos.img'))


@unittest.skipUnless(HAVE, f"no full-data fixture ({REC}, {SET}); see the module docstring")
class FullData(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix='lu-full-')
        with open(os.path.join(self.tmp, 'config.yaml'), 'w') as f:
            f.write('language: en\ndata_source: radiopolska\n')
        self.env = mock.patch.dict(os.environ, {'LOGOSUPDATER_DATA': self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.chdir(self.cwd)
        import i18n
        import sources
        for f in list(sources._HTTP.values()):
            f.close()
        sources._HTTP.clear()
        i18n.load('en')
        shutil.rmtree(self.tmp, ignore_errors=True)

    def profile(self):
        os.makedirs(os.path.join(self.tmp, 'logos_styled'), exist_ok=True)
        with open(os.path.join(self.tmp, 'logos_styled', '_meta.json'), 'w') as f:
            json.dump({'files': {}, 'presets': {}, 'profiles': {
                'E2-3': {'preset': 'white', 'params': {}, 'exclude': [], 'time': ''}}}, f)

    def cli(self, *args, load=True, overrides=None):
        import auto_update
        from tests.replay import Replay
        rep_p = os.path.join(self.tmp, 'report.json')
        out = io.StringIO()
        with Replay(REC, overrides).active() as rp, redirect_stdout(out):
            code = auto_update.main((['--load', SET] if load else []) + ['--report', rep_p, *args])
        with open(rep_p, encoding='utf-8') as f:
            rep = json.load(f)
        self.assertEqual([m for m in rp.misses if '/99999' not in m], [], 'the recording must cover every request')
        return code, rep, out.getvalue()

    def db(self, sql, *a):
        c = sqlite3.connect(os.path.join(self.tmp, 'work', 'fm_station_logo.db'))
        try:
            return c.execute(sql, a).fetchall()
        finally:
            c.close()

    def assertClean(self, code, rep, out):
        self.assertEqual(code, 0, out)
        self.assertEqual(rep['audit'], [], out)
        self.assertTrue(rep['package'] and os.path.isfile(os.path.join(self.tmp, rep['package']['zip_path'])), out)

    # ---- the modes
    def test_keep(self):
        code, rep, out = self.cli('--existing-logo', 'keep')
        self.assertClean(code, rep, out)
        self.assertIsNone(rep['logo_changes'])

    def test_add_new_with_country_style(self):
        self.profile()
        code, rep, out = self.cli('--existing-logo', 'add_new')
        self.assertClean(code, rep, out)
        lc = rep['logo_changes']
        self.assertGreater(lc['add_new'], 0, 'the recording has logos that differ from the car image')
        self.assertEqual((lc['overwrite'], lc['left']), (0, 0))
        # the known collision: PI 3002 = PR Katowice (Ford rows) and Bon Ton / Radio Plock (source)
        kato = {r[0] for r in self.db("SELECT LOGO_FILENAME FROM fm_station_logo WHERE ECC='E2' "
                                      "AND STATION_ID='3002' AND RECEIVER_TYPE='F'")}
        self.assertEqual(kato, {'01D97163'}, 'the Ford station on the shared PI keeps its logo')
        # every file of the country is styled, left out because of ⚠, or picked by hand
        st = rep['style']
        self.assertEqual(st['countries'], ['E2-3'])
        self.assertGreater(rep['checklist']['stations'], 100, 'a page with the stations to check in the car')
        self.assertTrue(os.path.isfile(rep['checklist']['path']))
        self.assertGreater(st['applied'], 100)
        # a second run: nothing new to decide or style, the DBs do not change
        before = self.db("SELECT rowid, LOGO_FILENAME FROM fm_station_logo")
        code, rep2, out2 = self.cli('--existing-logo', 'add_new', load=False)
        self.assertEqual(code, 0, out2)
        self.assertEqual(rep2['audit'], [])
        self.assertEqual(self.db("SELECT rowid, LOGO_FILENAME FROM fm_station_logo"), before)
        self.assertEqual(rep2['style']['applied'], 0, 'already styled')
        self.assertEqual(sorted(rep2['style']['warned']), sorted(st['warned']), 'the same ⚠ files are reported')
        self.assertIn(rep2['logo_changes'], (None, {'waiting': 0}))

    def test_overwrite_never_changes_a_shared_file(self):
        import logo_updates
        refs_before = logo_updates._db_refs(self._cfg_after_load())
        code, rep, out = self.cli('--existing-logo', 'overwrite', load=False)
        self.assertClean(code, rep, out)
        lc = rep['logo_changes']
        self.assertGreater(lc['overwrite'], 0, 'the check below must have something to check')
        self.assertGreater(lc['add_new'], 0, 'shared files were turned into add-as-new')
        print(f"\n  overwrite: {lc['overwrite']} overwritten, {lc['add_new']} shared -> add as new", file=sys.stderr)
        overwritten = {tuple(f['file'][:-4].split('/')) for f in lc['files'] if f['decision'] == 'overwrite'}
        self.assertEqual(len(overwritten), lc['overwrite'])
        # an overwritten file must have been shown only by rows the source gives that same new picture
        import ford_db
        import sources
        import config
        cfg = config.load_config(os.path.join(self.tmp, 'config.yaml'), {})
        url_map, _ = ford_db.source_logo_map(sources.get_active(cfg), os.path.join(self.tmp, 'output.csv'))
        for ecc, name in overwritten:
            urls = set()
            for kind, pi, freq in refs_before.get((ecc, name), ()):
                u = [x[2] for x in url_map.get((ecc, pi), []) if x[0] == (kind == 'DAB')
                     and (kind == 'DAB' or (x[1] and int(x[1]) == int(freq or 0)))]
                self.assertTrue(u, f"{ecc}/{name}: overwritten, but row {kind} {pi} {freq} has no source logo")
                urls.add(u[0])
            self.assertEqual(len(urls), 1, f"{ecc}/{name}: overwritten although its rows get {len(urls)} pictures")
        self.assertTrue(overwritten, 'backups of the overwritten files exist')

    def test_hostile_source(self):
        """Broken rows in the real station list and broken pictures instead of real logos: the run
        finishes, nothing bad reaches the DBs (audit.py, incl. the radio's own lookup) or the image."""
        import fetcher
        from PIL import Image
        with open(os.path.join(REC, 'index.json'), encoding='utf-8') as f:
            idx = json.load(f)
        list_url = next(u for u, e in idx.items() if e['kind'] == 'list' and u.endswith('/bazapi'))
        with open(os.path.join(REC, 'bodies', idx[list_url]['body']), 'rb') as f:
            html = f.read().decode('utf-8')
        first_row = html[html.index('<tr', html.index('</tr>')):]
        first_row = first_row[:first_row.index('</tr>') + 5]
        bad = ("<tr><td>3a99</td><td><a href='/wykaz/program/99999'>Lower PI</a></td><td>98,1</td></tr>"
               "<tr><td>ZZ12</td><td><a href='/wykaz/program/99999'>Bad PI</a></td><td>98,2</td></tr>"
               "<tr><td>3A98</td><td><a href='/wykaz/program/99999'>Bad freq</a></td><td>abc</td></tr>"
               "<tr><td>3A97</td><td><a href='/wykaz/program/99999'>Out of band</a></td><td>120,5</td></tr>"
               "<tr><td>0088</td><td><a href='/wykaz/program/99999'>Leading zero</a></td><td>98,3</td></tr>"
               "<tr><td></td><td></td><td></td></tr><tr><td>3A96</td></tr>" + first_row + first_row)
        i = html.rindex('</table>')
        lists = {list_url: (200, fetcher.Headers(idx[list_url]['headers']), (html[:i] + bad + html[i:]).encode())}

        def png(im, fmt='PNG', **kw):
            b = io.BytesIO(); im.save(b, fmt, **kw); return b.getvalue()
        frames = [Image.new('P', (40, 30), c) for c in (1, 2, 3)]
        gif = io.BytesIO(); frames[0].save(gif, 'GIF', save_all=True, append_images=frames[1:]); gif = gif.getvalue()
        junk = [b'<html><body>Not found</body></html>', b'', png(Image.new('RGBA', (160, 120), 'red'))[:200],
                png(Image.new('RGB', (6000, 6000), 'blue')), png(Image.new('CMYK', (200, 100), (0, 255, 0, 0)), 'JPEG'),
                gif]
        imgs = [u for u, e in sorted(idx.items()) if e['kind'] == 'image'][:len(junk)]
        over = dict(lists)
        for u, body in zip(imgs, junk):
            over[u] = (200, fetcher.Headers({'content-type': 'image/png'}), body)
        code, rep, out = self.cli('--existing-logo', 'add_new', overrides=over)
        self.assertClean(code, rep, out)
        rows = self.db("SELECT ECC, STATION_ID, FREQUENCY FROM fm_station_logo WHERE RECEIVER_TYPE='1'")
        pis = {r[1] for r in rows}
        self.assertFalse({'ZZ12', '0088', '3A98', '3A97'} & pis, 'invalid rows never reach the DB')
        self.assertFalse({p for p in pis if p != p.upper()}, 'no lower-case PI (the radio asks in upper case)')
        skipped = rep['update']['skipped']
        self.assertTrue(skipped, out)

    def test_ctrl_c_then_run_again(self):
        """Ctrl+C half way through the logo downloads: no package, DBs intact; the next run finishes."""
        from tests.replay import Replay
        real = Replay.send
        n = {'img': 0}

        def send(self_, f, url, *a):
            if '/files/thumb/' in url:
                n['img'] += 1
                if n['img'] == 60:
                    raise KeyboardInterrupt
            return real(self_, f, url, *a)
        with mock.patch.object(Replay, 'send', send):
            code, rep, out = self.cli('--existing-logo', 'add_new')
        self.assertEqual(code, 3, out)
        self.assertIsNone(rep['package'])
        for db in ('fm_station_logo.db', 'dab_station_logo.db'):
            c = sqlite3.connect(os.path.join(self.tmp, 'work', db))
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            c.close()
        code, rep, out = self.cli('--existing-logo', 'add_new', load=False)
        self.assertClean(code, rep, out)

    def _cfg_after_load(self):
        """Load the set (no update) and return the config: the state the overwrite run starts from."""
        code, rep, out = self.cli('--no-database', '--no-logos', '--no-style')
        self.assertEqual(code, 0, out)
        import config
        os.chdir(self.tmp)
        return config.load_config('config.yaml', {})


if __name__ == '__main__':
    unittest.main()
