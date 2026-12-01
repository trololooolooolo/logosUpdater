"""Upgrade: a data directory used by an OLDER release, then auto_update.py of this one.

The old release's own code (git tag of the public repository) loads the real car set, updates from
the recorded RadioPolska run (tests/replay.py) and styles logos, exactly as a user of that version
would have. Then the current code takes over the same directory: it must run cleanly (audit.py),
re-detect candidates saved in the old format and keep the user's styles.

Local only (needs the full-data fixture of tests/test_fulldata.py and the public repository with its
tags: LU_PUBLIC_REPO, default ~/logosUpdater-public). Run: python3 -m unittest tests.test_upgrade
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.test_fulldata import HAVE, REC, SET  # noqa: E402

PUB = os.environ.get('LU_PUBLIC_REPO') or os.path.expanduser('~/logosUpdater-public')

# Runs inside the OLD release (its modules first on sys.path); the recording replaces the network.
OLD_RUN = r'''
import json, os, sys
old, rec, setdir, data, mode = sys.argv[1:6]
sys.path.insert(0, old)
os.chdir(data)
import fetcher
idx = json.load(open(os.path.join(rec, 'index.json'), encoding='utf-8'))
def send(self, url, extra, limit, timeout, kind):
    e = idx.get(url)
    if e is None:
        return 404, fetcher.Headers({}), b''
    return e['status'], fetcher.Headers(e['headers']), open(os.path.join(rec, 'bodies', e['body']), 'rb').read()
fetcher.Fetcher._send = send
real_acquire = fetcher._Host.acquire
fetcher._Host.acquire = lambda self, parallel, interval: real_acquire(self, parallel, 0)
fetcher.HARD_MIN_INTERVAL = 0.0
import config, i18n, sources, ford_db, logo_style, usb_package
cfg = config.load_config('config.yaml', {})
config.load_inputs(cfg, setdir, origin=('cli', None))
i18n.load('en')
src = sources.get_active(cfg)
kw = {'existing': mode} if mode != '-' else {}
st = ford_db.run_update(cfg, src, True, True, ford_db.UpdateProgress(), **kw)
assert not st.get('error'), st
# the user styled some Polish logos in 🖌 (white): files the image has
store = logo_style.Store(cfg['paths']['styled_dir']); meta = store.load()
from qnx6fs import QNX6Reader
os.makedirs('img', exist_ok=True)
QNX6Reader(cfg['paths']['image']).extract_to('img')
ch = {}
for n in sorted(os.listdir('img/E2'))[:25]:
    png = logo_style.render(os.path.join('img/E2', n), logo_style.PRESETS['white'], [])
    store.write('E2/' + n.upper(), png, meta, 'image', 'white', logo_style.PRESETS['white'])
    ch['E2/' + n.upper()] = 'styled'
store.save(meta)
usb_package.save_choices(cfg['paths']['logo_choices'], ch)
shutil = __import__('shutil'); shutil.rmtree('img')
pend = os.path.join(cfg['paths'].get('logo_pending') or '', 'index.json')
print(json.dumps({'update': {k: st.get(k) for k in ('added', 'updated', 'downloaded', 'logo_changes')},
                  'pending_old': len(json.load(open(pend))) if os.path.exists(pend) else 0,
                  'styled': len(ch)}))
'''


def old_tree(tag, dst):
    """The release's files (git archive of the tag) in dst; False if the tag is not there."""
    r = subprocess.run(['git', '-C', PUB, 'archive', tag], capture_output=True)
    if r.returncode:
        return False
    subprocess.run(['tar', '-x', '-C', dst], input=r.stdout, check=True)
    return True


@unittest.skipUnless(HAVE and os.path.isdir(os.path.join(PUB, '.git')), "no full-data fixture / public repo")
class Upgrade(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix='lu-upgrade-')
        self.data = os.path.join(self.tmp, 'data')
        os.makedirs(self.data)
        with open(os.path.join(self.data, 'config.yaml'), 'w') as f:
            f.write('language: en\ndata_source: radiopolska\n')

    def tearDown(self):
        os.chdir(self.cwd)
        import sources
        for f in list(sources._HTTP.values()):
            f.close()
        sources._HTTP.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_old(self, tag, mode):
        old = os.path.join(self.tmp, tag)
        os.makedirs(old)
        if not old_tree(tag, old):
            self.skipTest(f'tag {tag} not in {PUB}')
        r = subprocess.run([sys.executable, '-c', OLD_RUN, old, os.path.abspath(REC), SET, self.data, mode],
                           capture_output=True, text=True, timeout=1200)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def run_new(self, *args):
        import auto_update
        from tests.replay import Replay
        rep_p = os.path.join(self.tmp, 'report.json')
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'LOGOSUPDATER_DATA': self.data}), Replay(REC).active() as rp, \
                redirect_stdout(out):
            code = auto_update.main(['--report', rep_p, *args])
        self.assertEqual(rp.misses, [])
        with open(rep_p, encoding='utf-8') as f:
            return code, json.load(f), out.getvalue()

    def check_styles_kept(self):
        import usb_package
        ch = usb_package.load_choices(os.path.join(self.data, 'logo_choices.json'))
        self.assertGreaterEqual(sum(1 for v in ch.values() if v == 'styled'), 25, 'the old styles stay picked')

    def test_from_0_10_0_with_waiting_candidates(self):
        old = self.run_old('v0.10.0', 'overwrite')
        self.assertGreater(old['pending_old'], 0, old)            # candidates saved in the old (per-PI) format
        code, rep, out = self.run_new('--existing-logo', 'add_new')
        self.assertEqual(code, 0, out)
        self.assertEqual(rep['audit'], [], out)
        lc = rep['logo_changes']
        self.assertGreater(lc['add_new'], 0, 'old candidates were found again in the new format')
        self.assertEqual(lc['left'], 0)
        self.assertTrue(all(f['rows'] for f in lc['files']))
        self.check_styles_kept()

    def test_from_0_9_1(self):
        old = self.run_old('v0.9.1', '-')
        self.assertGreater(old['update']['downloaded'], 0, old)
        code, rep, out = self.run_new('--existing-logo', 'add_new')
        self.assertEqual(code, 0, out)
        self.assertEqual(rep['audit'], [], out)
        self.check_styles_kept()
        # styles of 0.9.1 have no base_md5: unknown, never reported as outdated
        import server
        meta = server._style_store().load()
        st = server.style_state('E2/' + sorted(k for k in meta['files'])[0].split('/')[1], meta,
                                server._index_dir(server.LOGO_DIR))
        self.assertIn(st['style_stale'], (None, False))


if __name__ == '__main__':
    unittest.main()
