"""logo_style: 3D frame along the canvas edge, gradient strips, emboss on solid tiles.
Synthetic pictures only (no real station logos). Run: python3 -m unittest tests.test_logo_style
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image, ImageDraw  # noqa: E402

import logo_style as ls  # noqa: E402

W, H = 160, 120
BG = (200, 116, 24)
STRIP = (8, 32, 151, 87)          # x0, y0, x1, y1 (inclusive)
KEEP = {'mode': 'keep', 'plate': 'off', 'margin': 0, 'tolerance': 40}


def framed(strip=True):
    """Flat background in a 4 px lit/shaded frame + a strip whose gradient passes through BG."""
    im = Image.new('RGBA', (W, H), BG + (255,))
    d = ImageDraw.Draw(im)
    lit = [(226, 130, 27), (226, 130, 28), (208, 121, 27), (196, 113, 23)]
    dark = [(126, 73, 15), (118, 68, 15), (180, 103, 21), (212, 123, 26)]
    for i in range(4):
        d.line([(i, i), (W - 1 - i, i)], fill=lit[i])
        d.line([(i, i), (i, H - 1 - i)], fill=lit[i])
        d.line([(W - 1 - i, i), (W - 1 - i, H - 1 - i)], fill=dark[i])
        d.line([(i, H - 1 - i), (W - 1 - i, H - 1 - i)], fill=dark[i])
    if strip:
        x0, y0, x1, y1 = STRIP
        for y in range(y0, y1 + 1):
            t = (y - y0) / (y1 - y0)
            d.line([(x0, y), (x1, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip((255, 190, 110), (140, 80, 16))))
        d.rectangle((30, 50, 60, 70), fill=(255, 255, 255))
    return im


def opaque(im, pts):
    a = im.getchannel('A').load()
    return sum(1 for q in pts if a[q] > 128)


class Frame(unittest.TestCase):
    def test_frame_gone_strip_whole(self):
        for extra in ({}, {'bevel': 1, 'shadow': 1}):
            with self.subTest(extra=extra):
                out = ls.apply(framed(), {**KEEP, **extra})
                x0, y0, x1, y1 = STRIP
                edge = [(x, y) for x in range(W) for y in range(H) if not (x0 - 3 <= x <= x1 + 3 and y0 - 3 <= y <= y1 + 3)]
                self.assertEqual(opaque(out, edge), 0, 'nothing left of the frame and the background')
                strip = [(x, y) for x in range(x0 + 1, x1) for y in range(y0 + 1, y1)]
                self.assertGreater(opaque(out, strip), 0.98 * len(strip), 'the strip is not cut')

    def test_frame_gone_in_white(self):
        out = ls.apply(framed(), {'mode': 'white', 'margin': 0})
        self.assertEqual(opaque(out, [(x, y) for x in range(W) for y in (*range(6), *range(H - 6, H))]), 0)
        self.assertEqual(opaque(out, [(x, y) for y in range(H) for x in (*range(6), *range(W - 6, W))]), 0)

    def test_one_colour_border_is_not_a_3d_frame(self):
        im = Image.new('RGBA', (W, H), (255, 255, 255, 255))
        ImageDraw.Draw(im).rectangle((0, 0, W - 1, H - 1), outline=(200, 0, 0), width=3)
        self.assertIsNone(ls._bevel_frame(im.convert('RGB'), im.getchannel('A')))

    def test_plain_background_still_removed(self):
        im = Image.new('RGBA', (W, H), (255, 255, 255, 255))
        ImageDraw.Draw(im).ellipse((40, 30, 120, 90), fill=(200, 0, 0))
        out = ls.apply(im, KEEP)
        a = out.getchannel('A').load()
        self.assertEqual((a[2, 2], a[80, 60]), (0, 255))

    def test_background_that_is_a_gradient_stays_whole(self):
        im = Image.new('RGBA', (W, H))
        d = ImageDraw.Draw(im)
        for y in range(H):
            d.line([(0, y), (W, y)], fill=(20, 60 + y, 130 + y, 255))
        d.rectangle((60, 40, 100, 80), fill=(255, 255, 255))
        out = ls.apply(im, KEEP)
        self.assertEqual(out.getchannel('A').getextrema(), (255, 255), 'all or nothing, never half of it')


class Bevel(unittest.TestCase):
    P = {'mode': 'keep', 'plate': 'off', 'margin': 0, 'bevel': 1, 'shadow': 0}

    def test_no_line_on_a_solid_tile(self):
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle((20, 0, 139, H - 1), fill=(15, 30, 72, 255))
        d.rectangle((50, 50, 100, 70), fill=(255, 255, 255, 255))
        out = ls.apply(im, self.P)
        self.assertEqual(out.getpixel((20, 60)), (15, 30, 72, 255))
        self.assertEqual(out.tobytes(), ls.apply(im, {**self.P, 'bevel': 0}).tobytes())

    def test_other_shapes_are_still_embossed(self):
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(im).ellipse((40, 20, 120, 100), fill=(15, 30, 72, 255))
        self.assertNotEqual(ls.apply(im, self.P).tobytes(), ls.apply(im, {**self.P, 'bevel': 0}).tobytes())


if __name__ == '__main__':
    unittest.main()
