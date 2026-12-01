"""Record every HTTP answer of one real update and replay it later without the network.

The full-data tests (tests/test_fulldata.py) run the real RadioPolska plugin over a recorded
run: all station pages and logos, the real PI collisions (one PI, several stations), the real
frequency texts - repeatable and offline. Recordings hold the source's content, so they stay on
your disk (default ``inputs/_fulldata/http``, gitignored) and are never published.

Record (one polite real run, ~10 min):
    python3 -m tests.replay record inputs/_fulldata/http --load inputs/03_fw3.4_FMDAB-v1.0-2025
Everything after the directory is passed to auto_update.py (--existing-logo add_new is added so
the source logos of stations that already have one are fetched too).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import fetcher  # noqa: E402


def _body_name(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()[:32] + '.bin'


@contextmanager
def recording(out_dir):
    """Every Fetcher._send answer is stored in out_dir (index.json + bodies/)."""
    os.makedirs(os.path.join(out_dir, 'bodies'), exist_ok=True)
    index_p = os.path.join(out_dir, 'index.json')
    index = json.load(open(index_p, encoding='utf-8')) if os.path.exists(index_p) else {}
    real = fetcher.Fetcher._send

    def send(self, url, extra_headers, limit, timeout, kind):
        status, headers, body = real(self, url, extra_headers, limit, timeout, kind)
        if status != 304:
            name = _body_name(url)
            with open(os.path.join(out_dir, 'bodies', name), 'wb') as f:
                f.write(body or b'')
            index[url] = {'status': status, 'headers': dict(headers or {}), 'body': name, 'kind': kind}
        return status, headers, body
    with mock.patch.object(fetcher.Fetcher, '_send', send):
        try:
            yield index
        finally:
            with open(index_p, 'w', encoding='utf-8') as f:
                json.dump(index, f, indent=0, ensure_ascii=False, sort_keys=True)


class Replay:
    """Answers from a recording; an unknown URL is a 404 and is listed in `misses`."""

    def __init__(self, rec_dir, overrides=None):
        self.dir = os.path.abspath(rec_dir)        # the run changes into the data directory
        with open(os.path.join(rec_dir, 'index.json'), encoding='utf-8') as f:
            self.index = json.load(f)
        self.overrides = dict(overrides or {})   # url -> (status, headers, body): a changed source
        self.misses, self.served = [], 0

    def send(self, _fetcher, url, extra_headers, limit, timeout, kind):
        self.served += 1
        if url in self.overrides:
            return self.overrides[url]
        e = self.index.get(url)
        if e is None:
            self.misses.append(url)
            return 404, fetcher.Headers({}), b''
        with open(os.path.join(self.dir, 'bodies', e['body']), 'rb') as f:
            body = f.read()
        return e['status'], fetcher.Headers(e['headers']), body

    @contextmanager
    def active(self):
        """No network and no waiting between requests (the recording was made politely)."""
        replay = self
        real_acquire = fetcher._Host.acquire

        def send(self, url, extra_headers, limit, timeout, kind):
            return replay.send(self, url, extra_headers, limit, timeout, kind)

        def acquire(self, parallel, interval):
            return real_acquire(self, parallel, 0)
        with mock.patch.object(fetcher.Fetcher, '_send', send), \
                mock.patch.object(fetcher._Host, 'acquire', acquire), \
                mock.patch.object(fetcher, 'HARD_MIN_INTERVAL', 0.0):
            yield self


def main(argv):
    if len(argv) < 2 or argv[0] != 'record':
        sys.exit(__doc__)
    out = os.path.abspath(argv[1])
    rest = argv[2:]
    if '--existing-logo' not in rest:
        rest += ['--existing-logo', 'add_new']
    rest = [os.path.abspath(a) if i and rest[i - 1] == '--load' else a for i, a in enumerate(rest)]
    data = tempfile.mkdtemp(prefix='lu-record-')
    with open(os.path.join(data, 'config.yaml'), 'w', encoding='utf-8') as f:
        f.write('language: en\ndata_source: radiopolska\n')
    os.environ['LOGOSUPDATER_DATA'] = data
    import auto_update
    with recording(out) as index:
        code = auto_update.main(rest + ['--no-style'])
    print(f"Recorded {len(index)} answers into {out} (data dir {data}); auto_update exit {code}")
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
