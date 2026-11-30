"""Logos that changed at the source (update.existing_logo): detection + per-station decisions.

Every cell of the case matrix in docs/LOGO_UPDATE_FLOW.md §4.3, against the fake station site
of test_update_pipeline. Run: python3 -m unittest tests.test_logo_changes
"""
import io
import json
import os
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import build_logo_img  # noqa: E402
import ford_db  # noqa: E402
import logo_style  # noqa: E402
import logo_updates  # noqa: E402
import usb_package  # noqa: E402
from PIL import Image  # noqa: E402
from tests import test_update_pipeline as tp  # noqa: E402

RED, NEW, NEWER = (255, 0, 0, 255), (10, 200, 30, 255), (200, 10, 200, 255)


def pix(path_or_bytes):
    if not isinstance(path_or_bytes, bytes):
        with open(path_or_bytes, 'rb') as f:
            path_or_bytes = f.read()
    return logo_updates.pixel_md5(path_or_bytes)


class LogoChanges(unittest.TestCase):
    setUp_site = tp.Pipeline.setUp
    tearDown_site = tp.Pipeline.tearDown
    source = tp.Pipeline.source
    hits = tp.Pipeline.hits

    def setUp(self):
        self.saved = dict(tp.LOGOS)
        self.setUp_site()
        self.cfg['paths'].update({'logo_choices': 'choices.json', 'styled_dir': 'styled',
                                  'logo_pending': 'pending', 'logo_sources': 'sources.json',
                                  'station_names': 'names.json'})
        self.cfg['fetch']['max_age_days'] = {'page': 0, 'image': 0}
        self.cfg['update'] = {'logo_check_days': 0}
        st = self.update('keep')                           # first run: every station gets its logo
        self.assertIsNone(st['error'], st)
        self.f1 = ford_db.logo_name_for_url(self.base + '/logo/1.png')    # Alpha + Alpha 2
        self.f2 = ford_db.logo_name_for_url(self.base + '/logo/2.png')    # Beta (2 frequencies)

    def tearDown(self):
        self.tearDown_site()
        tp.LOGOS.clear()
        tp.LOGOS.update(self.saved)

    # ---- helpers
    def update(self, mode):
        return ford_db.run_update(self.cfg, self.source(), True, True, ford_db.UpdateProgress(), existing=mode)

    def change(self, n, color):
        """A new picture for logo n: a coloured box on transparency (a style sees a shape)."""
        im = Image.new('RGBA', (160, 120), (0, 0, 0, 0))
        im.paste(Image.new('RGBA', (90, 50), color), (30 + sum(color) % 20, 30))
        b = io.BytesIO()
        im.save(b, 'PNG')
        tp.LOGOS[n] = b.getvalue()

    def pending(self):
        return logo_updates.list_pending(self.cfg)

    def one(self, file, pi=None):
        items = [it for it in self.pending() if it['file'] == file and (pi is None or pi in it['pis'])]
        self.assertEqual(len(items), 1, self.pending())
        return items[0]

    def rows(self, pi):
        out = []
        for db, t in (('fm.db', 'fm_station_logo'), ('dab.db', 'dab_station_logo')):
            c = sqlite3.connect(db)
            out += [r[0] for r in c.execute(f"SELECT LOGO_FILENAME FROM {t} WHERE STATION_ID=?", (pi,))]
            c.close()
        return out

    def choices(self):
        return usb_package.load_choices('choices.json')

    def style(self, key, preset):
        store = logo_style.Store('styled')
        meta = store.load()
        src = os.path.join('logos', *key.split('/'))
        store.write(key, logo_style.render(src, {'mode': 'mono'}, []), meta, 'sync5', preset, {'mode': 'mono'})
        store.save(meta)
        usb_package.save_choices('choices.json', {key: 'styled'})
        return pix(store.path(key))

    # ---- keep (default)
    def test_keep_mode_does_not_even_check(self):
        self.change('2', NEW)
        n = len(self.hits('/logo/'))
        st = self.update('keep')
        self.assertEqual(st['logo_changes'], 0)
        self.assertEqual(len(self.hits('/logo/')), n, 'no download for stations that have a logo')
        self.assertEqual(self.pending(), [])
        self.assertEqual(logo_updates.mode_of({}), 'keep', 'keep is the default')

    def test_unchanged_logo_is_no_candidate(self):
        st = self.update('overwrite')
        self.assertEqual(st['logo_changes'], 0)
        self.assertEqual(self.pending(), [])
        with open('sources.json') as f:
            recs = json.load(f)
        self.assertTrue(recs and all(r['state'] == 'same' for r in recs.values()), recs)

    # ---- overwrite
    def test_overwrite_plain_file(self):
        old = pix(f'logos/E2/{self.f2}.PNG')
        self.change('2', NEW)
        st = self.update('overwrite')
        self.assertEqual(st['logo_changes'], 1)
        it = self.one(self.f2)
        self.assertEqual((it['pis'], it['shared'], it['default']), (['3D02'], False, 'overwrite'))
        rep = logo_updates.apply(self.cfg, {it['id']: 'overwrite'})
        self.assertEqual(rep['overwrite'], 1)
        self.assertEqual(pix(f'logos/E2/{self.f2}.PNG'), pix(tp.LOGOS['2']))
        self.assertEqual(set(self.rows('3D02')), {self.f2}, 'rows unchanged')
        self.assertEqual(pix(os.path.join(rep['backup'], 'E2', f'{self.f2}.PNG')), old, 'old one backed up')
        self.assertEqual(self.pending(), [])

    def test_stations_sharing_the_url_are_one_candidate(self):
        self.change('1', NEW)
        self.update('overwrite')
        it = self.one(self.f1)
        self.assertEqual(it['pis'], ['3D01', '3D04'])
        self.assertFalse(it['shared'], 'both stations get the same new picture')
        logo_updates.apply(self.cfg, {it['id']: 'overwrite'})
        self.assertEqual(set(self.rows('3D01') + self.rows('3D04')), {self.f1})

    def test_file_of_another_station_is_never_overwritten(self):
        c = sqlite3.connect('dab.db')                       # Gamma (DAB) shows Beta's file too
        c.execute("UPDATE dab_station_logo SET LOGO_FILENAME=? WHERE STATION_ID='3DA1'", (self.f2,))
        c.commit(); c.close()
        old = pix(f'logos/E2/{self.f2}.PNG')
        self.change('2', NEW)
        self.update('overwrite')
        it = self.one(self.f2, '3D02')
        self.assertTrue(it['shared'])
        self.assertEqual(it['others'], ['3DA1 DAB'])
        self.assertEqual(it['default'], 'add_new')
        rep = logo_updates.apply(self.cfg, {it['id']: 'overwrite'})       # asked anyway
        self.assertEqual((rep['overwrite'], rep['add_new']), (0, 1))
        self.assertEqual(pix(f'logos/E2/{self.f2}.PNG'), old, 'Gamma keeps its picture')
        self.assertEqual(self.rows('3DA1'), [self.f2])
        new = set(self.rows('3D02'))
        self.assertEqual(len(new), 1)
        self.assertNotIn(self.f2, new)
        self.assertEqual(pix(f'logos/E2/{new.pop()}.PNG'), pix(tp.LOGOS['2']))

    def _ford_station_on_same_pi(self):
        """A Ford row of ANOTHER station with Beta's PI (Polish PIs repeat by region: PI 3002 is
        PR Katowice on 89.3 and Bon Ton Radio on 104.9) showing its own logo from the image."""
        os.makedirs('logos/E2', exist_ok=True)
        Image.new('RGBA', (160, 120), (0, 0, 255, 255)).save('logos/E2/KATO.PNG')
        c = sqlite3.connect('fm.db')
        c.execute("INSERT INTO fm_station_logo VALUES ('E2','3D02','F','089300','KATO')")
        c.commit(); c.close()

    def test_same_pi_other_station_is_not_touched(self):
        self._ford_station_on_same_pi()
        self.change('2', NEW)
        self.update('add_new')
        it = self.one(self.f2)
        self.assertEqual(sorted(it['rows']), [['FM', '3D02', '088700'], ['FM', '3D02', '101300']])
        self.assertFalse(it['shared'])
        logo_updates.apply(self.cfg, {it['id']: 'add_new'})
        c = sqlite3.connect('fm.db')
        got = dict(c.execute("SELECT FREQUENCY, LOGO_FILENAME FROM fm_station_logo WHERE STATION_ID='3D02'"))
        c.close()
        self.assertEqual(got['089300'], 'KATO', 'the other station on the same PI keeps its logo')
        self.assertNotIn(self.f2, (got['088700'], got['101300']))

    def test_row_without_logo_reuses_only_the_same_source_station(self):
        self._ford_station_on_same_pi()
        c = sqlite3.connect('fm.db')
        c.execute("UPDATE fm_station_logo SET LOGO_FILENAME='' WHERE STATION_ID='3D02' AND FREQUENCY!='089300'")
        c.commit(); c.close()
        self.update('keep')
        self.assertEqual(sorted(set(self.rows('3D02'))), sorted({'KATO', self.f2}))
        c = sqlite3.connect('fm.db')
        self.assertEqual(c.execute("SELECT LOGO_FILENAME FROM fm_station_logo WHERE FREQUENCY='088700'").fetchone()[0],
                         self.f2, "Beta gets Beta's file, not KATO of the other station on its PI")
        c.close()

    def test_overwrite_rerenders_local_style(self):
        key = f'E2/{self.f2}.PNG'
        before = self.style(key, 'white')
        self.change('2', NEW)
        self.update('overwrite')
        it = self.one(self.f2)
        self.assertEqual(it['style'], 'local')
        rep = logo_updates.apply(self.cfg, {it['id']: 'overwrite'})
        self.assertEqual(rep['restyled'], 1)
        self.assertEqual(self.choices()[key], 'styled', 'still styled')
        store = logo_style.Store('styled')
        self.assertNotEqual(pix(store.path(key)), before, 'style made from the new picture')
        expect = logo_style.render(f'logos/E2/{self.f2}.PNG', {'mode': 'mono'}, [])
        self.assertEqual(pix(store.path(key)), pix(expect))
        m = store.load()['files'][key]
        self.assertEqual((m['base'], m['preset']), ('sync5', 'white'))
        self.assertTrue(m.get('base_md5'))

    def test_overwrite_drops_ai_style(self):
        key = f'E2/{self.f2}.PNG'
        self.style(key, 'white+ai:gemini')
        self.change('2', NEW)
        self.update('overwrite')
        it = self.one(self.f2)
        self.assertEqual(it['style'], 'ai')
        rep = logo_updates.apply(self.cfg, {it['id']: 'overwrite'})
        self.assertEqual(rep['style_dropped'], 1)
        self.assertNotIn(key, self.choices())
        self.assertFalse(logo_style.Store('styled').exists(key))
        self.assertNotIn(key, logo_style.Store('styled').load()['files'])
        self.assertTrue(os.path.isfile(os.path.join(rep['backup'], '_styled', 'E2', f'{self.f2}.PNG')))

    # ---- add_new
    def test_add_new_inherits_local_style_and_keeps_old(self):
        key = f'E2/{self.f2}.PNG'
        before = self.style(key, 'white')
        old = pix(f'logos/E2/{self.f2}.PNG')
        self.change('2', NEW)
        self.update('add_new')
        it = self.one(self.f2)
        self.assertEqual(it['default'], 'add_new')
        rep = logo_updates.apply(self.cfg, {it['id']: 'add_new'})
        self.assertEqual(rep['rows'], 2, 'both Beta frequencies')
        new = set(self.rows('3D02'))
        self.assertEqual(len(new), 1)
        new = new.pop()
        self.assertNotEqual(new, self.f2)
        self.assertEqual(pix(f'logos/E2/{self.f2}.PNG'), old, 'old file stays')
        store = logo_style.Store('styled')
        self.assertEqual(pix(store.path(key)), before, 'old style stays')
        self.assertEqual(self.choices()[f'E2/{new}.PNG'], 'styled')
        self.assertEqual(store.load()['files'][f'E2/{new}.PNG']['preset'], 'white')
        self.assertTrue(any(f.startswith('fm.db.bak-') for f in os.listdir('.')), 'DB backup')

    def test_add_new_with_ai_style_is_unstyled(self):
        key = f'E2/{self.f2}.PNG'
        self.style(key, 'white+ai:kie')
        self.change('2', NEW)
        self.update('add_new')
        it = self.one(self.f2)
        logo_updates.apply(self.cfg, {it['id']: 'add_new'})
        new = self.rows('3D02')[0]
        self.assertNotIn(f'E2/{new}.PNG', self.choices())
        self.assertEqual(self.choices()[key], 'styled', 'old file keeps its AI style')

    def test_add_new_when_url_name_already_holds_the_old_picture(self):
        """Same URL, new picture: md5(URL) is the OLD file's name - the new file gets another one."""
        self.change('2', NEW)
        self.update('add_new')
        it = self.one(self.f2)
        logo_updates.apply(self.cfg, {it['id']: 'add_new'})
        new = self.rows('3D02')[0]
        self.assertNotEqual(new, self.f2)
        self.assertEqual(pix(f'logos/E2/{new}.PNG'), pix(tp.LOGOS['2']))

    # ---- keep as a decision
    def test_kept_picture_is_not_offered_again_until_it_changes(self):
        self.change('2', NEW)
        self.update('overwrite')
        it = self.one(self.f2)
        logo_updates.apply(self.cfg, {it['id']: 'keep'})
        self.assertEqual(self.pending(), [])
        self.update('overwrite')
        self.assertEqual(self.pending(), [], 'same picture: not again')
        self.change('2', NEWER)
        self.update('overwrite')
        self.assertEqual(self.one(self.f2)['md5'], pix(tp.LOGOS['2']), 'a newer picture is offered')

    # ---- files from the loaded image (Ford)
    def _ford(self):
        from tests.test_logo_reuse import make_image
        os.makedirs('work', exist_ok=True)
        make_image(self.cfg['paths']['image'], {'E2/FORD2.PNG': tp.png((9, 9, 9, 255))})
        c = sqlite3.connect('fm.db')
        c.execute("UPDATE fm_station_logo SET LOGO_FILENAME='FORD2' WHERE STATION_ID='3D02'")
        c.commit(); c.close()

    def test_overwrite_image_file_picks_logos_sync5(self):
        self._ford()
        self.update('overwrite')
        it = self.one('FORD2')
        rep = logo_updates.apply(self.cfg, {it['id']: 'overwrite'})
        self.assertEqual(rep['overwrite'], 1)
        self.assertEqual(pix('logos/E2/FORD2.PNG'), pix(tp.LOGOS['2']))
        self.assertEqual(self.choices()['E2/FORD2.PNG'], 'sync5', 'the build must take the new one')
        os.makedirs('tree/E2')
        with open('tree/E2/FORD2.PNG', 'wb') as f:
            f.write(tp.png((9, 9, 9, 255)))
        build_logo_img.merge('logos', 'tree', False, self.choices(), 'styled')
        self.assertEqual(pix('tree/E2/FORD2.PNG'), pix(tp.LOGOS['2']), 'built image gets the new picture')

    def test_manual_image_pick_defaults_to_keep(self):
        self._ford()
        usb_package.save_choices('choices.json', {'E2/FORD2.PNG': 'image'})
        self.update('overwrite')
        it = self.one('FORD2')
        self.assertTrue(it['manual_image'])
        self.assertEqual(it['default'], 'keep')
        logo_updates.apply(self.cfg, {it['id']: 'overwrite'})       # the user overrides it explicitly
        self.assertEqual(self.choices()['E2/FORD2.PNG'], 'sync5')

    def test_add_new_leaves_image_file_alone(self):
        self._ford()
        self.update('add_new')
        it = self.one('FORD2')
        logo_updates.apply(self.cfg, {it['id']: 'add_new'})
        self.assertFalse(os.path.exists('logos/E2/FORD2.PNG'))
        self.assertNotIn('E2/FORD2.PNG', self.choices())
        self.assertNotIn('FORD2', self.rows('3D02'))

    def test_pixel_md5_ignores_encoding(self):
        b = io.BytesIO()
        Image.new('RGBA', (160, 120), RED).save(b, 'PNG', optimize=True, compress_level=1)
        self.assertEqual(pix(b.getvalue()), pix(tp.png(RED)))
        self.assertNotEqual(pix(tp.png(NEW)), pix(tp.png(RED)))


if __name__ == '__main__':
    unittest.main()
