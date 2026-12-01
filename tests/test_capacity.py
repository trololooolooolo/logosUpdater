"""The image is full: building must stop cleanly, never leave a broken or half-built image.

A Sync 3.4 station_logos.img is 160 MB with only a few MB free, so many new or styled logos can
outgrow it. Run: python3 -m unittest tests.test_capacity
"""
import io
import json
import os
import random
import sys
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import server  # noqa: E402
import usb_package  # noqa: E402
from PIL import Image  # noqa: E402
from qnx6fs import QNX6Reader  # noqa: E402
from tests import test_load_upload as tl  # noqa: E402


def noise_png(path, seed, size=(160, 120)):
    """A PNG that does not compress (~57 KB): fills the 1 MB test image quickly."""
    rnd = random.Random(seed)
    im = Image.frombytes('RGBA', size, bytes(rnd.getrandbits(8) for _ in range(size[0] * size[1] * 4)))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.save(path)


class Capacity(unittest.TestCase):
    setUpClass = tl.Workflow.setUpClass
    setUp_wf, tearDown = tl.Workflow.setUp, tl.Workflow.tearDown
    req, files = tl.Workflow.req, tl.Workflow.files

    def setUp(self):
        self.setUp_wf()
        code, d = self.req('/api/load_upload', *self.files())     # a 1 MB image with one logo
        self.assertEqual(code, 200, d)

    def add_logos(self, n, make):
        d = os.path.join(server.LOGO_DIR, 'E2')
        rows = []
        for i in range(n):
            name = f'N{i:04d}'
            make(os.path.join(d, name + '.PNG'), i)
            rows.append(('E2', '3001', '1', f'{88000 + i * 100:06d}', name))
        import sqlite3
        c = sqlite3.connect(server.DB_FM)
        c.executemany("INSERT INTO fm_station_logo VALUES (?,?,?,?,?)", rows)
        c.commit()
        c.close()

    def build(self):
        return self.req('/api/rebuild_image', {'overwrite': False})

    def test_fits_then_too_big(self):
        self.add_logos(3, lambda p, i: noise_png(p, i))
        code, d = self.build()
        self.assertEqual((code, d.get('status')), (200, 'ok'), d)
        good = tl.read(server.IMG_OUT)
        self.assertTrue(usb_package.built_matches(server.CFG))

        self.add_logos(40, lambda p, i: noise_png(p, 100 + i))        # ~2.3 MB of logos into 1 MB
        code, d = self.build()
        self.assertNotEqual(d.get('status'), 'ok', d)
        msg = json.dumps(d)
        self.assertIn('MB', msg, 'the user is told how much is missing: ' + msg)
        self.assertNotIn('image_size', msg, 'no developer wording: ' + msg)
        # nothing half-built is offered: no output image, no "built from" marker, no temp file
        self.assertFalse(os.path.exists(server.IMG_OUT))
        self.assertFalse(os.path.exists(server.IMG_OUT + '.src'))
        self.assertFalse(os.path.exists(server.IMG_OUT + '.tmp'))
        self.assertFalse(usb_package.built_matches(server.CFG))
        # the previous good build is kept as a backup
        baks = [f for f in os.listdir(os.path.dirname(server.IMG_OUT)) if f.startswith('new.img.bak-')]
        self.assertEqual(len(baks), 1, baks)
        self.assertEqual(tl.read(os.path.join(os.path.dirname(server.IMG_OUT), baks[0])), good)
        # a USB package never takes a missing/failed build: "build" fails the same way, "auto" = loaded image
        code, d = self.req('/api/usb_package', {'image': 'build'})
        self.assertNotEqual(d.get('status'), 'ok')
        self.assertFalse(os.path.isdir(server.CFG['paths']['usb_dir']) and os.listdir(server.CFG['paths']['usb_dir']))
        kind, img = usb_package.pick_image(server.CFG, 'auto')
        self.assertEqual(kind, 'loaded')
        with QNX6Reader(img) as r:
            self.assertTrue(r.checksum_ok)

    def test_too_many_files(self):
        """Many tiny logos: the limit may be inodes, not bytes."""
        def tiny(p, i):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Image.new('RGBA', (2, 2), (i % 256, 0, 0, 255)).save(p)
        self.add_logos(600, tiny)
        code, d = self.build()
        if d.get('status') == 'ok':
            with QNX6Reader(server.IMG_OUT) as r:      # it fitted: then it must be complete and valid
                self.assertTrue(r.checksum_ok and r.sb1_ok and r.sb2_ok)
                names = {p.rsplit('/', 1)[-1] for p, _, k in r.walk() if k == 'file'}
            self.assertTrue(all(f'N{i:04d}.PNG' in names for i in range(600)))
        else:
            self.assertFalse(os.path.exists(server.IMG_OUT))
            self.assertNotIn('image_size', json.dumps(d))


if __name__ == '__main__':
    unittest.main()
