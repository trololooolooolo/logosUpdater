"""autoinstall.sh on a fake car: payload checks (size + POSIX cksum baked in at package time),
atomic replacement (<file>.new, verify, rename), restore from SyncMyMod/backup on failure,
the FMods Tools version check, and the Python cksum against GNU cksum.
Harness: tests/test_usb_backup.FakeCar (LU_ROOT / LU_NO_WAIT, stubs in fake /fs/rwdata/dev).
Run: python3 -m unittest tests.test_car_install
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import usb_package  # noqa: E402
from test_usb_backup import FakeCar, FILES, CAR, read, write  # noqa: E402

CP = shutil.which('cp') or '/bin/cp'
SH = shutil.which(os.environ.get('LU_TEST_SH', 'sh')) or '/bin/sh'     # e.g. LU_TEST_SH=mksh (QNX sh is a ksh)
# what the script needs from the system (sleep, umount, ... are stubbed); cksum deliberately absent
TOOLS = ('ls', 'awk', 'grep', 'head', 'cp', 'mv', 'rm', 'mkdir', 'date', 'cat', 'sync', 'basename')
SCRIPT = 'fs/usb0/SyncMyMod/autoinstall.sh'
IMG = 'station_logos.img'


@unittest.skipUnless(shutil.which('sh') and os.name == 'posix', 'needs a POSIX sh')
class CarInstall(FakeCar, unittest.TestCase):
    def run_car(self, path=None):
        env = dict(os.environ, LU_ROOT=self.r, LU_NO_WAIT='1')
        if path is not None:
            env['PATH'] = path
        res = subprocess.run([SH, self.p(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
        status = res.stdout
        log = read(self.p('log')).decode() if os.path.exists(self.p('log')) else ''
        return res, status, log

    def no_cksum_path(self):
        b = self.p('bin')
        os.makedirs(b, exist_ok=True)
        for t in TOOLS:
            os.symlink(shutil.which(t), os.path.join(b, t))
        return b

    def payload(self, f):
        return self.p('fs/usb0/SyncMyMod/files/other', f)

    def leftovers(self):
        return [os.path.join(d, f) for d, _, fs in os.walk(self.p('fs')) for f in fs if f.endswith('.new')]

    def cp_stub(self, case):
        """cp stub: `case` = shell case arms on "$1"/"$2", everything else goes to the real cp."""
        self.stub('cp', f'case "$1|$2" in {case} *) exec {CP} "$@" ;; esac')

    # --- success --------------------------------------------------------------------------
    def test_success(self):
        res, status, log = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)
        self.assertEqual(self.car(), self.new)
        self.assertEqual(self.backup(), self.old)
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(log.rstrip().endswith('RO'), log)

    def test_manual_undo_from_backup(self):
        """README_USB.txt way (b): copy backup/ into files/other/ and install again -> car back to the originals."""
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)
        for f in FILES:
            shutil.copyfile(self.p('fs/usb0/SyncMyMod/backup', f), self.payload(f))
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)
        self.assertEqual(self.car(), self.old)
        self.assertEqual(self.backup(), self.old, 'backup untouched')

    def test_neither_payload_nor_backup_refused(self):
        self.run_car()                                     # creates the backup
        write(self.payload('fm_station_logo.db'), b'something else entirely')
        res, status, _ = self.run_car()
        self.assertIn('damaged or incomplete', status, res.stderr)
        self.assertEqual(self.car(), self.new, 'nothing changed by the refused run')

    def test_script_is_posix_ascii_lf(self):
        raw = read(self.p(SCRIPT))
        raw.decode('ascii')
        self.assertNotIn(b'\r', raw)
        self.assertNotIn(b'__', raw.replace(b'__MIN', b''), 'every placeholder filled')
        shells = [['sh', '-n']] + ([['busybox', 'sh', '-n']] if shutil.which('busybox') else []) \
            + ([['dash', '-n']] if shutil.which('dash') else [])
        for sh in shells:
            res = subprocess.run(sh + [self.p(SCRIPT)], capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 0, (sh, res.stderr))
        crc, size = usb_package.posix_cksum(path=self.payload(IMG))
        self.assertIn(f'station_logos.img) echo "{size} {crc}"', raw.decode())

    # --- payload on the stick ---------------------------------------------------------------
    def test_truncated_payload_changes_nothing(self):
        write(self.payload(IMG), read(self.payload(IMG))[:100])      # stick pulled early on the PC
        res, status, log = self.run_car()
        self.assertIn('station_logos.img on USB is damaged or incomplete', status, res.stderr)
        self.assertIn('Nothing was changed', status)
        self.assertEqual(self.car(), self.old)
        self.assertFalse(os.path.exists(self.p('fs/usb0/SyncMyMod/backup')))
        self.assertNotIn('RW', log)

    def flip_byte(self, f):
        data = bytearray(read(self.payload(f)))
        data[10] ^= 0x01                                   # same size, other content
        write(self.payload(f), bytes(data))

    def test_corrupt_payload_caught_by_cksum(self):
        self.assertIsNotNone(shutil.which('cksum'))
        self.flip_byte('fm_station_logo.db')
        res, status, log = self.run_car()
        self.assertIn('fm_station_logo.db on USB is damaged', status, res.stderr)
        self.assertEqual(self.car(), self.old)
        self.assertNotIn('RW', log)

    def test_without_cksum_sizes_only(self):
        path = self.no_cksum_path()
        res, status, _ = self.run_car(path)
        self.assertIn('Installation completed', status, res.stderr)
        self.assertEqual(self.car(), self.new)
        # sizes only: a same-size corruption is not noticed, a short file still is
        for f in FILES:
            write(self.p(CAR[f], f), self.old[f])
        write(self.payload(IMG), read(self.payload(IMG))[:-1])
        res, status, _ = self.run_car(path)
        self.assertIn('damaged or incomplete', status, res.stderr)
        self.assertEqual(self.car(), self.old)
        write(self.payload(IMG), self.new[IMG])
        self.flip_byte('fm_station_logo.db')
        res, status, _ = self.run_car(path)
        self.assertIn('Installation completed', status, res.stderr)

    def test_broken_cksum_falls_back_to_sizes(self):
        self.stub('cksum', 'echo 123 4')                     # not the POSIX CRC: self-test fails
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)
        self.assertEqual(self.car(), self.new)

    # --- failures while replacing car files --------------------------------------------------
    def test_image_copy_partial(self):
        # cp writes only part of the image to station_logos.img.new and still says "ok"
        self.cp_stub(f'*"|"*/fs/images/{IMG}.new) head -c 100 "$1" > "$2"; exit 0 ;;')
        res, status, log = self.run_car()
        self.assertIn('Install failed (copying station_logos.img)', status, res.stderr)
        self.assertIn('car files were not changed', status)
        self.assertEqual(self.car(), self.old)
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(log.rstrip().endswith('RO'), log)

    def test_image_copy_fails(self):
        self.cp_stub(f'*"|"*/fs/images/{IMG}.new) head -c 100 "$1" > "$2"; exit 1 ;;')
        res, status, _ = self.run_car()
        self.assertIn('Install failed (copying station_logos.img)', status, res.stderr)
        self.assertEqual(self.car(), self.old)
        self.assertEqual(self.leftovers(), [])

    def test_db_failure_restores_image(self):
        self.cp_stub('*/files/other/dab_station_logo.db"|"*) exit 1 ;;')
        res, status, log = self.run_car()
        self.assertIn('Install failed (copying dab_station_logo.db)', status, res.stderr)
        self.assertIn('original files were restored from SyncMyMod/backup', status)
        self.assertEqual(self.car(), self.old, 'image and fm db restored from the backup')
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(log.rstrip().endswith('RO'), log)

    def test_restore_failure_says_so(self):
        self.cp_stub('*/files/other/fm_station_logo.db"|"*) exit 1 ;; '
                     '*/SyncMyMod/backup/*"|"*.new) exit 1 ;;')
        res, status, _ = self.run_car()
        self.assertIn('Restoring the original files also failed', status, res.stderr)
        self.assertIn('README_USB.txt', status)
        self.assertEqual(read(self.p(CAR[IMG], IMG)), self.new[IMG], 'never left without an image')

    # --- free space (df -k is stubbed; the payload needs 2050 KB with the margin) -------------
    def df(self, images=10 ** 6, usb=10 ** 6):
        self.stub('df', 'case "$2" in */fs/images) f=%d ;; *) f=%d ;; esac\n'
                        'echo "/dev/hd0t180  9000000  1  $f  9%% $2/"' % (images, usb))

    def test_stick_without_room_for_backup(self):
        self.df(usb=100)
        res, status, log = self.run_car()
        self.assertIn('Not enough space on the stick', status, res.stderr)
        self.assertNotIn('Checking station_logos.img', status, 'told at once, before any checksum')
        self.assertEqual(self.car(), self.old)
        self.assertFalse(os.path.exists(self.p('fs/usb0/SyncMyMod/backup')))
        self.assertNotIn('RW', log)

    def test_car_without_any_room(self):
        self.df(images=10)
        res, status, log = self.run_car()
        self.assertIn('Not enough memory in the car', status, res.stderr)
        self.assertNotIn('Checking station_logos.img', status)
        self.assertEqual(self.car(), self.old)
        self.assertNotIn('RW', log)

    LOW = 2049        # too little for a second image, enough once the old one is gone

    def test_low_space_overwrites_in_place(self):
        self.df(images=self.LOW)
        self.cp_stub(f'*"|"*{IMG}.new) exit 1 ;;')         # a second image would not fit
        res, status, _ = self.run_car()
        self.assertIn('Do NOT pull the stick', status, res.stderr)
        self.assertIn('Installation completed', status)
        self.assertEqual(self.car(), self.new)
        self.assertEqual(self.backup(), self.old)

    def test_low_space_copy_fails_restores(self):
        self.df(images=self.LOW)
        self.cp_stub(f'*/files/other/{IMG}"|"*) head -c 100 "$1" > "$2"; exit 1 ;; *"|"*{IMG}.new) exit 1 ;;')
        res, status, log = self.run_car()
        self.assertIn('Install failed (copying station_logos.img)', status, res.stderr)
        self.assertIn('original files were restored', status)
        self.assertEqual(self.car(), self.old)
        self.assertTrue(log.rstrip().endswith('RO'), log)

    def test_low_space_db_fails_restores_image_too(self):
        self.df(images=self.LOW)
        self.cp_stub(f'*/files/other/dab_station_logo.db"|"*) exit 1 ;; *"|"*{IMG}.new) exit 1 ;;')
        res, status, _ = self.run_car()
        self.assertIn('original files were restored', status, res.stderr)
        self.assertEqual(self.car(), self.old)

    def test_low_space_needs_a_good_backup(self):
        self.df()
        self.run_car()                                                  # makes the backup
        self.df(images=self.LOW)
        backup = self.p('fs/usb0/SyncMyMod/backup', IMG)
        good = read(backup)
        write(backup, b'X' + good[1:])                                  # same size, damaged
        write(self.p(CAR[IMG], IMG), b'IN THE CAR')
        res, status, _ = self.run_car()
        self.assertIn('cannot be verified', status, res.stderr)
        self.assertEqual(read(self.p(CAR[IMG], IMG)), b'IN THE CAR')
        # a backup of 0.12.2 has no CHECKSUMS.txt: accepted only while it equals the car's image
        write(backup, good)
        os.remove(self.p('fs/usb0/SyncMyMod/backup/CHECKSUMS.txt'))
        res, status, _ = self.run_car()
        self.assertIn('cannot be verified', status, res.stderr)
        self.assertEqual(read(self.p(CAR[IMG], IMG)), b'IN THE CAR')
        write(self.p(CAR[IMG], IMG), good)
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)

    def test_interrupted_low_space_install_starts_over(self):
        self.df()
        self.run_car()
        for state in (None, b'', b'half an image'):                      # power lost while overwriting
            with self.subTest(state=state):
                if state is None:
                    os.remove(self.p(CAR[IMG], IMG))
                else:
                    write(self.p(CAR[IMG], IMG), state)
                res, status, _ = self.run_car()
                self.assertIn('Installation completed', status, res.stderr)
                self.assertEqual(self.car(), self.new)
                self.assertEqual(self.backup(), self.old)

    def test_no_image_in_car_and_no_backup(self):
        os.remove(self.p(CAR[IMG], IMG))
        res, status, log = self.run_car()
        self.assertIn('No station_logos.img in the car', status, res.stderr)
        self.assertNotIn('RW', log)

    def test_unknown_free_space_installs(self):
        self.stub('df', 'exit 1')
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)

    # --- what the screen shows, and how often the image is read -------------------------------
    def test_smile_only_on_success(self):
        res, status, _ = self.run_car()                    # instutility draws ":)" at 100%
        self.assertIn('PROGRESS 100', status, res.stderr)
        self.cp_stub('*/files/other/dab_station_logo.db"|"*) exit 1 ;;')
        res, status, _ = self.run_car()
        self.assertIn('Install failed', status, res.stderr)
        self.assertNotIn('PROGRESS 100', status)

    def run_waiting(self):
        """Like on the car: no LU_NO_WAIT, the script waits for the stick to be pulled, then reboots."""
        self.stub('sleep', 'echo "SLEEP $1"')
        env = {k: v for k, v in os.environ.items() if k != 'LU_NO_WAIT'}
        res = subprocess.run([SH, self.p(SCRIPT)], env=dict(env, LU_ROOT=self.r),
                             capture_output=True, text=True, timeout=60)
        return res, res.stdout.split('\n')

    def shown(self, lines, text):
        """Seconds the first message containing `text` stays on the screen."""
        n = next((i for i, ln in enumerate(lines) if text in ln), None)
        self.assertIsNotNone(n, (text, lines[-20:]))
        sec = 0
        for ln in lines[n + 1:]:
            if not ln.startswith('SLEEP '):
                break
            sec += int(ln.split()[1])
        return sec

    def test_stick_pulled_during_copy_says_what_to_do(self):
        self.df(images=self.LOW)
        self.cp_stub(f'*/files/other/{IMG}"|"*) mv "$LU_ROOT/fs/usb0" "$LU_ROOT/pulled"; exit 1 ;;')
        res, lines = self.run_waiting()
        for text in ('Install failed (', 'also failed. Keep', 'Plug the stick in again'):
            self.assertGreaterEqual(self.shown(lines, text), 4, (text, res.stderr))
        self.assertEqual([ln for ln in lines if ln and not ln.startswith('SLEEP')][-1], 'REBOOT')

    def test_success_reboots_when_the_stick_is_pulled(self):
        self.stub('remount_ro.sh', 'mv "$LU_ROOT/fs/usb0" "$LU_ROOT/pulled"')
        res, lines = self.run_waiting()
        self.assertGreaterEqual(self.shown(lines, 'Installation completed'), 4, res.stderr)
        self.assertIn('REBOOT', lines)

    def test_messages_rotate_until_the_stick_is_pulled(self):
        self.cp_stub(f'*/files/other/{IMG}"|"*) exit 1 ;;')
        self.stub('remount_ro.sh', 'echo 0 > "$LU_ROOT/n"')
        sleep = 'echo "SLEEP $1"; [ -f "$LU_ROOT/n" ] || exit 0; read n < "$LU_ROOT/n"; n=$((n + 1)); ' \
                'echo $n > "$LU_ROOT/n"; [ $n -ne 20 ] || mv "$LU_ROOT/fs/usb0" "$LU_ROOT/pulled"'
        real, self.stub = self.stub, lambda name, body: real(name, sleep if name == 'sleep' else body)
        res, lines = self.run_waiting()
        self.assertGreaterEqual(sum('The car files were not changed.' in ln for ln in lines), 2, res.stderr)
        self.assertIn('REBOOT', lines)

    def test_messages_fit_the_screen(self):
        import re
        text = read(self.p(SCRIPT)).decode().replace('\\\n', ' ')
        found = [m for ln in text.split('\n') if re.search(r'\b(output|waitForUsbRemoval) "', ln) or '|| waitFor' in ln
                 for m in re.findall(r'"((?:[^"$]|\$\{\w+\}|\$\(\(.*?\)\))*)"', ln)]
        self.assertGreater(len(found), 25)
        for m in found:
            m = re.sub(r'\$\(\(.*?\)\)', '205', m).replace('${1}', 'copying dab_station_logo.db').replace('${f}', 'dab_station_logo.db')
            self.assertLessEqual(len(m), 85, m)

    def reads(self):
        """Full reads of an image (car, stick or backup) in one run."""
        real = shutil.which('dd')
        self.stub('dd', f'case "$1" in if=*{IMG}*) echo READ >> "$LU_ROOT/reads" ;; esac; exec {real} "$@"')
        write(self.p('reads'), b'')
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)
        return read(self.p('reads')).count(b'READ')

    def test_image_read_as_few_times_as_possible(self):
        self.assertEqual(self.reads(), 4, 'first install: stick, car, backup, new file')
        self.assertEqual(self.reads(), 2, 'again: stick, new file')
        for f in FILES:
            shutil.copyfile(self.p('fs/usb0/SyncMyMod/backup', f), self.payload(f))
        self.assertEqual(self.reads(), 2, 'undo: stick, new file')
        self.assertEqual(self.car(), self.old)

    def test_without_dd(self):
        self.stub('dd', 'exit 1')
        res, status, _ = self.run_car()
        self.assertIn('Installation completed', status, res.stderr)
        self.flip_byte('fm_station_logo.db')
        self.assertIn('fm_station_logo.db on USB is damaged', self.run_car()[1])

    # --- FMods Tools version ----------------------------------------------------------------
    def test_tools_version(self):
        for ver, ok in (('2.10', True), ('2.9', True), ('2.8', False), ('3.0', True), ('1.12', False),
                        ('garbage', False)):
            with self.subTest(ver=ver):
                for f in FILES:
                    write(self.p(CAR[f], f), self.old[f])
                write(self.p('fs/rwdata/dev/mods_tools.txt'), f'FMODS_TOOLS_{ver}\n'.encode())
                if os.path.exists(self.p('log')):
                    os.remove(self.p('log'))
                env = dict(os.environ, LU_ROOT=self.r, LU_NO_WAIT='1')
                subprocess.run([SH, self.p(SCRIPT)], env=env, capture_output=True, timeout=60)
                log = read(self.p('log')).decode() if os.path.exists(self.p('log')) else ''
                self.assertEqual(self.car() == self.new, ok, log)
                self.assertEqual('or higher is required' in log, not ok, log)


class PosixCksum(unittest.TestCase):
    def test_known_values(self):
        self.assertEqual(usb_package.posix_cksum(b''), (4294967295, 0))
        self.assertEqual(usb_package.posix_cksum(b'123456789'), (930766865, 9))   # CRC-32/CKSUM check

    @unittest.skipUnless(shutil.which('cksum'), 'needs cksum')
    def test_matches_gnu_cksum(self):
        with tempfile.TemporaryDirectory() as d:
            samples = [b'', b'a', b'LogosUpdater\n', bytes(range(256)) * 999, os.urandom(3 << 20 | 17)]
            for i, data in enumerate(samples):
                p = os.path.join(d, f'f{i}')
                write(p, data)
                try:
                    out = subprocess.run(['cksum', p], capture_output=True, text=True, check=True).stdout.split()
                except OSError as e:     # e.g. a sandbox that cannot start Git Bash's cksum.exe (WinError 623)
                    self.skipTest(f'cannot run cksum here: {e}')
                self.assertEqual(usb_package.posix_cksum(path=p), (int(out[0]), int(out[1])))
                self.assertEqual(usb_package.posix_cksum(data), (int(out[0]), int(out[1])))


if __name__ == '__main__':
    unittest.main()
