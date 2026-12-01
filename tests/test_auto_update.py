"""auto_update.py (CLI): load -> saved country style -> build -> USB zip, without the network.

Run: python3 -m unittest tests.test_auto_update
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import auto_update  # noqa: E402
import i18n  # noqa: E402
from PIL import Image  # noqa: E402
from tests.test_load_upload import make_db, make_image  # noqa: E402


def stripes(path):
    im = Image.new('RGBA', (160, 120), (255, 255, 255, 255))
    for x in range(20, 140, 12):
        im.paste((200, 0, 0, 255), (x, 30, x + 6, 90))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.save(path)


class AutoUpdate(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self.tmp.name, 'data')
        self.car = os.path.join(self.tmp.name, 'car')
        os.makedirs(self.data)
        os.makedirs(self.car)
        make_image(os.path.join(self.tmp.name, 'tree'), os.path.join(self.car, 'station_logos.img'))
        make_db(os.path.join(self.car, 'fm_station_logo.db'), 'fm_station_logo',
                [('E2', '3001', 'F', '098500', 'ABC'), ('E2', '3002', '1', '101300', 'NEW1')])
        make_db(os.path.join(self.car, 'dab_station_logo.db'), 'dab_station_logo', [])
        with open(os.path.join(self.data, 'config.yaml'), 'w') as f:
            f.write('language: en\n')
        self.env = mock.patch.dict(os.environ, {'LOGOSUPDATER_DATA': self.data})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.chdir(self.cwd)
        i18n.load('en')
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = auto_update.main(['--no-database', '--no-logos', '--load', self.car,
                                     '--report', os.path.join(self.tmp.name, 'r.json'), *args])
        with open(os.path.join(self.tmp.name, 'r.json'), encoding='utf-8') as f:
            return code, json.load(f), out.getvalue()

    def test_saved_style_goes_onto_new_logos_and_package(self):
        stripes(os.path.join(self.data, 'logos_sync5', 'E2', 'NEW1.PNG'))      # downloaded earlier, not in the image
        os.makedirs(os.path.join(self.data, 'logos_styled'))
        with open(os.path.join(self.data, 'logos_styled', '_meta.json'), 'w') as f:
            json.dump({'files': {}, 'presets': {}, 'profiles': {
                'E2-3': {'preset': 'white', 'params': {}, 'exclude': [], 'time': ''}}}, f)
        code, rep, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(rep['style']['applied'], 1, rep['style'])
        self.assertEqual(rep['style']['warned'], ['E2/ABC.PNG'], 'the plain red image logo would be a blob')
        with open(os.path.join(self.data, 'logo_choices.json')) as f:
            self.assertEqual(json.load(f), {'E2/NEW1.PNG': 'styled'})
        self.assertEqual(rep['build']['added'], 1)
        z = rep['package']['zip_path']
        self.assertTrue(os.path.isfile(os.path.join(self.data, z)))
        with zipfile.ZipFile(os.path.join(self.data, z)) as zf:
            names = zf.namelist()
        self.assertTrue(any(n.endswith('station_logos.img') for n in names), names)
        self.assertIn('USB package ready', out)
        # the page for the car: only the station whose screen changes (NEW1 styled; ABC unchanged, ⚠)
        self.assertEqual(rep['checklist']['stations'], 1)
        with open(rep['checklist']['path'], encoding='utf-8') as f:
            page = f.read()
        self.assertIn('101.3 MHz', page)
        self.assertNotIn('98.5 MHz', page)

    def test_nothing_changed_no_package(self):
        code, rep, out = self.run_cli()
        self.assertEqual((code, rep['package'], rep['style']['countries']), (0, None, []), out)
        self.assertIn('Nothing changed', rep['result'])

    def test_bad_load_dir(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = auto_update.main(['--no-database', '--no-logos', '--load', os.path.join(self.tmp.name, 'nope')])
        self.assertEqual(code, 2, out.getvalue())


if __name__ == '__main__':
    unittest.main()
