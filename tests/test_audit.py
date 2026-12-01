"""audit.py: every rule on small hand-made snapshots, and auto_update refusing to pack on a problem.

Run: python3 -m unittest tests.test_audit
"""
import io
import json
import os
import sqlite3
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import audit  # noqa: E402
from tests import test_auto_update as tau  # noqa: E402

SRC = {('E2', '3002', '104900'), ('E2', '3002', '088100'), ('E2', '3A01', None)}


def snap(fm=None, dab=None):
    return {'FM': dict(fm or {}), 'DAB': dict(dab or {})}


KATO = ('E2', '3002', 'F', '089300', 'KATO')       # Ford row: PR Katowice, PI 3002, not in the source
BONTON = ('E2', '3002', '1', '104900', 'OLD')      # our row: Bon Ton, same PI, in the source


class Rules(unittest.TestCase):
    def rules(self, before, after, src=SRC):
        return sorted(p['rule'] for p in audit.check_rows(before, after, src))

    def test_clean_change(self):
        b = snap({1: KATO, 2: BONTON})
        a = snap({1: KATO, 2: BONTON[:4] + ('NEW1',), 3: ('E2', '3002', '1', '088100', 'PLOCK')})
        self.assertEqual(self.rules(b, a), [])

    def test_other_station_on_the_same_pi(self):
        """The 0.10.0 bug: PR Katowice's row re-pointed because Bon Ton shares its PI."""
        b = snap({1: KATO, 2: BONTON})
        a = snap({1: KATO[:4] + ('NEW1',), 2: BONTON[:4] + ('NEW1',)})
        self.assertEqual(self.rules(b, a), ['logo_not_in_source'])

    def test_frequency_formats(self):
        b = snap({2: ('E2', '3002', '1', '104900', 'OLD'), 3: ('E2', '3002', 'F', '88100', 'X')})
        a = snap({2: ('E2', '3002', '1', '104900', 'NEW'), 3: ('E2', '3002', 'F', '88100', 'Y')})
        self.assertEqual(self.rules(b, a), [], "'88100' and '088100' are the same frequency")

    def test_dab_by_pi(self):
        b = snap(dab={1: ('E2', '3A01', 'D', '000000', 'A'), 2: ('E2', '3A02', 'D', '000000', 'B')})
        a = snap(dab={1: ('E2', '3A01', 'D', '000000', 'A2'), 2: ('E2', '3A02', 'D', '000000', 'B2')})
        self.assertEqual(self.rules(b, a), ['logo_not_in_source'])

    def test_deleted_modified_added(self):
        b = snap({1: KATO, 2: BONTON})
        a = snap({2: ('E2', '3002', '1', '104800', 'OLD'),
                  5: ('E2', '3003', '1', '099100', ''), 6: ('E2', '3002', 'F', '104900', ''),
                  7: ('E2', '3002', '1', '088100', '../X')})
        self.assertEqual(self.rules(b, a), ['added_not_in_source', 'bad_logo_name', 'ford_row_added',
                                            'row_deleted', 'row_modified'])

    def test_image_gaps(self):
        b = snap({1: KATO, 2: ('E2', '3003', 'F', '099000', 'GAP')})             # GAP: the car's own gap
        a = snap({1: KATO, 2: b['FM'][2], 3: ('E2', '3002', '1', '104900', 'NEW1'),
                  4: ('E2', '3002', '1', '088100', 'NEW2')})
        loaded = {'E2': {'KATO.PNG'}}
        built = {'E2': {'KATO.PNG', 'NEW1.PNG'}}
        self.assertEqual(audit.check_image(b, a, loaded, built),
                         [{'rule': 'logo_missing_in_image', 'file': 'E2/NEW2.PNG'}])
        self.assertTrue(audit.summary(audit.check_image(b, a, loaded, built))[0].startswith('logo_missing_in_image: 1'))


class VirtualRadio(unittest.TestCase):
    """The radio's own FM lookup: FREQUENCY = '0%d' / '%d', STATION_ID = '%X', no ECC, one row only."""

    def test_query_text(self):
        self.assertEqual(audit.car_query('089300', '3002'), ('089300', '3002'))
        self.assertEqual(audit.car_query('89300', '3002'), ('089300', '3002'))
        self.assertEqual(audit.car_query('101300', '3002'), ('101300', '3002'))
        self.assertEqual(audit.car_query('095300', '0088'), ('095300', '88'))
        self.assertIsNone(audit.car_query('', '3002'))

    def test_new_problems_only(self):
        old_dup = {1: ('E2', 'FFFF', 'F', '106900', 'A'), 2: ('E3', 'FFFF', 'F', '106900', 'B')}   # Ford's own
        b = snap({**old_dup, 3: KATO})
        a = snap({**old_dup, 3: KATO,
                                  4: ('E3', '3002', '1', '089300', 'X'),      # same text in another ECC
                                  5: ('E2', '0088', '1', '095300', 'Y'),      # '%X' never asks for '0088'
                                  6: ('E2', 'abcd', '1', '095400', 'Z'),      # lower case: never found
                                  7: ('E2', '3003', '1', '98500', 'W'),       # 5 digits: never found
                                  8: ('E2', '3004', '1', '099100', '')})      # no logo: nothing to show
        got = sorted((p['rule'], p['row'][1]) for p in audit.check_car(b, a))
        self.assertEqual(got, [('car_not_unique', '3002'), ('car_not_unique', '3002'),
                               ('car_unreachable', '0088'), ('car_unreachable', '3003'),
                               ('car_unreachable', 'abcd')])

    def test_dab(self):
        b = snap(dab={1: ('E2', '3A01', 'D', '0', 'A')})
        a = snap(dab={1: ('E2', '3A01', 'D', '0', 'A'), 2: ('E2', '3A01', '2', '0', 'B')})
        self.assertEqual([p['rule'] for p in audit.check_car(b, a)], ['car_dab_ambiguous'])


class CliRefuses(tau.AutoUpdate):
    """auto_update.py makes no package when a DB change is not explained by the source."""

    def test_unexplained_change_stops_the_run(self):
        import server

        def bad_style(countries=None):            # something re-points a Ford row behind our back
            c = sqlite3.connect(server.DB_FM)
            c.execute("UPDATE fm_station_logo SET LOGO_FILENAME='EVIL' WHERE STATION_ID='3001'")
            c.commit(); c.close()
            return {'status': 'ok', 'applied': 0, 'restyled': 0, 'warned': [], 'failed': [], 'stale_ai': [],
                    'countries': ['E2-3']}
        with mock.patch.object(server, 'style_profile_apply', bad_style):
            code, rep, out = self.run_cli()
        self.assertEqual(code, 1, out)
        self.assertEqual([p['rule'] for p in rep['audit']], ['logo_not_in_source'])
        self.assertIsNone(rep['package'])
        self.assertFalse(os.path.exists(os.path.join(self.data, 'usb_package')))

    def test_image_gap_stops_the_package(self):
        import usb_package
        os.makedirs(os.path.join(self.data, 'logos_styled'))
        real = usb_package.image_index

        def no_new(img):                          # the built image "lost" a logo
            idx = real(img)
            if img.endswith('station_logos_new.img'):
                idx = {e: {n for n in v if n != 'ABC.PNG'} for e, v in idx.items()}
            return idx
        with mock.patch.object(usb_package, 'image_index', no_new):
            code, rep, out = self.run_cli('--force')
        self.assertEqual(code, 1, out)
        self.assertEqual(rep['audit'], [{'rule': 'logo_missing_in_image', 'file': 'E2/ABC.PNG'}])
        self.assertIsNone(rep['package'])

    # the inherited AutoUpdate tests run here too; keep them to the base class
    test_saved_style_goes_onto_new_logos_and_package = None
    test_nothing_changed_no_package = None
    test_bad_load_dir = None


if __name__ == '__main__':
    unittest.main()
