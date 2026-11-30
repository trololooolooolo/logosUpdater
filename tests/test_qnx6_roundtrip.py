"""QNX6 round trip on a small synthetic image: build -> read -> extract -> merge -> build -> read.

Same path as the app's "Build image" (build_logo_img.merge + QNX6Writer with the loaded image as
template), so it also guards the pure-Python file system code on Windows/macOS in CI.
Run: python3 -m unittest tests.test_qnx6_roundtrip
"""
import hashlib
import os
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qnx6fs import QNX6Reader, QNX6Writer, BOOTBLOCK_SIZE, crc32_be  # noqa: E402
import build_logo_img  # noqa: E402


def tree_digest(root):
    """{'E2/ABC.PNG': md5} for every file under root (forward slashes on every OS)."""
    out = {}
    for d, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            with open(p, 'rb') as fh:
                out[os.path.relpath(p, root).replace(os.sep, '/')] = hashlib.md5(fh.read()).hexdigest()
    return out


def image_digest(img):
    r = QNX6Reader(img)
    try:
        ok = r.checksum_ok
        files = {path.lstrip('/'): hashlib.md5(r.read_inode_data(ino)).hexdigest()
                 for path, ino, kind in r.walk() if kind == 'file'}
    finally:
        r.close()
    return ok, files


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def p(self, *a):
        return os.path.join(self.d, *a)

    def test_build_extract_merge_build(self):
        # 1) a "car" image: one dir with many entries (multi-block directory), a file bigger
        #    than 16 blocks (indirect pointers), bytes that would break in text mode (\r\n, \x1a)
        src = self.p('src')
        for i in range(150):
            write(os.path.join(src, 'E2', f'S{i:03d}.PNG'), os.urandom(200 + i))
        write(os.path.join(src, 'E0', 'BIG.PNG'), os.urandom(40 * 1024))
        write(os.path.join(src, 'E0', 'CRLF.PNG'), b'\x89PNG\r\n\x1a\n' + b'\r\n' * 300)
        write(os.path.join(src, 'Version.inf'), b'Version Number = TEST-1\r\n')
        write(os.path.join(src, 'E0', 'A_LONG_FILE_NAME_OVER_27_BYTES.PNG'), os.urandom(700))   # longfile tree
        tmpl = self.p('tmpl.img')
        sb = bytearray(512)
        struct.pack_into('<I', sb, 0x30, 1024)
        struct.pack_into('<I', sb, 0x44, 1)
        write(tmpl, bytes(BOOTBLOCK_SIZE) + bytes(sb))
        car = self.p('car.img')
        QNX6Writer(src, template_img=tmpl, image_size=2 << 20).write(car)

        ok, files = image_digest(car)
        self.assertTrue(ok, 'superblock checksum')
        # fs-qnx6 looks for superblock #2 in the device's last 0x1000 bytes (with bs=1024 an older formula put it elsewhere)
        with open(car, 'rb') as f:
            f.seek(-0x1000, 2)
            sb2 = f.read(512)
        self.assertEqual(struct.unpack_from('<I', sb2, 0)[0], 0x68191122)
        self.assertEqual(struct.unpack_from('<I', sb2, 4)[0], crc32_be(sb2[8:512]))
        self.assertEqual(files, tree_digest(src))

        # 2) extract, merge new + replaced logos the way the app does, rebuild on the car image
        work = self.p('work')
        r = QNX6Reader(car)
        self.assertEqual(r.extract_to(work), len(files))
        r.close()
        self.assertEqual(tree_digest(work), files)
        sync = self.p('sync5')
        write(os.path.join(sync, 'E2', 'NEW.PNG'), os.urandom(500))
        write(os.path.join(sync, 'E2', 'S001.PNG'), os.urandom(300))   # differs from the image
        added, updated, _ = build_logo_img.merge(sync, work, overwrite=True)
        self.assertEqual((added, updated), (1, 1))
        out = self.p('new.img')
        QNX6Writer(work, template_img=car).write(out)

        ok, got = image_digest(out)
        self.assertTrue(ok)
        self.assertEqual(got, tree_digest(work))
        self.assertEqual(os.path.getsize(out), os.path.getsize(car), 'size taken from the template')
        with open(out, 'rb') as f:
            f.seek(BOOTBLOCK_SIZE)
            sb = f.read(512)
        self.assertEqual(struct.unpack_from('<I', sb, 4)[0], crc32_be(sb[8:512]))

    def test_non_4k_aligned_bs1024_sb2_and_dir_nlink(self):
        """Regression: 160,000,000-byte bs=1024 images (size % 4096 == 2048) place SB2 at
        (size & ~0xFFF) - 0x1000 == 0x3000 + num_blocks*bs (NOT size - 0x1000), and adding a new
        ECC directory must update root's di_nlink and keep .boot at inode #2."""
        src = self.p('src1024')
        os.makedirs(os.path.join(src, '.boot'), exist_ok=True)
        write(os.path.join(src, 'E0', 'A.PNG'), os.urandom(300))
        write(os.path.join(src, 'E2', 'b.png'), os.urandom(300))
        write(os.path.join(src, 'Version.inf'), b'Version Number = TEST-3.4\n')

        tmpl = self.p('tmpl1024.img')
        bb = bytearray(BOOTBLOCK_SIZE)
        bb[0] = 0xEB
        struct.pack_into('<I', bb, 8, 8)     # 8 * 1024 = 0x2000
        sb = bytearray(512)
        struct.pack_into('<I', sb, 0x30, 1024)
        struct.pack_into('<I', sb, 0x44, 4)
        write(tmpl, bytes(bb) + bytes(sb))

        # Non-4K-aligned size (mod 4096 == 2048, same alignment as 160,000,000 B = 0x9896800)
        size = (2 << 20) + 2048
        expected_sb2 = (size & ~0xFFF) - 0x1000
        car = self.p('car1024.img')
        QNX6Writer(src, template_img=tmpl, image_size=size).write(car)
        self.assertEqual(os.path.getsize(car), size)

        with QNX6Reader(car) as r:
            self.assertTrue(r.sb1_ok and r.sb2_ok)
            self.assertEqual(r.sb2_offset, expected_sb2)
            self.assertEqual(0x3000 + r.num_blocks * r.blocksize, expected_sb2)
            root = r.get_inode(1)
            self.assertEqual(root.ext_mode, 2 + 3)   # .boot, E0, E2
            ents = dict(r.read_dir(root, '/'))
            self.assertEqual(ents['.boot'], 2)

        # Bootblock SB2 pointer updated to match aligned offset
        with open(car, 'rb') as f:
            bb_out = f.read(16)
            f.seek(expected_sb2)
            sb2 = f.read(512)
        self.assertEqual(struct.unpack_from('<I', bb_out, 12)[0] * 1024, expected_sb2)
        self.assertEqual(struct.unpack_from('<I', sb2, 0)[0], 0x68191122)
        self.assertEqual(struct.unpack_from('<I', sb2, 4)[0], crc32_be(sb2[8:512]))

        # Corrupt SB1 and verify QNX6Reader still recovers from SB2 at the aligned offset
        corrupt = self.p('corrupt_sb1.img')
        with open(car, 'rb') as f:
            raw = bytearray(f.read())
        raw[BOOTBLOCK_SIZE + 0x10] ^= 0xFF
        write(corrupt, bytes(raw))
        with QNX6Reader(corrupt) as r:
            self.assertFalse(r.sb1_ok)
            self.assertTrue(r.sb2_ok and r.checksum_ok)
            self.assertEqual(r.sb2_offset, expected_sb2)

        # Round-trip rebuild adding a new ECC folder (F0), a case-variant replacement, and OS junk
        work = self.p('work1024')
        with QNX6Reader(car) as r:
            r.extract_to(work)
        sync = self.p('sync1024')
        write(os.path.join(sync, 'F0', 'NEW1.PNG'), os.urandom(400))
        write(os.path.join(sync, 'E2', 'B.PNG'), os.urandom(350))     # differs in case from E2/b.png
        write(os.path.join(sync, 'E2', '.DS_Store'), b'junk')
        write(os.path.join(sync, 'E2', 'Thumbs.db'), b'junk')
        added, updated, _ = build_logo_img.merge(sync, work, overwrite=True)
        self.assertEqual((added, updated), (1, 1))
        self.assertEqual(len(os.listdir(os.path.join(work, 'E2'))), 1)
        # Even if a dotfile sorts before .boot in root, .boot must remain inode #2
        write(os.path.join(work, '.AAA'), b'x')

        out = self.p('out1024.img')
        QNX6Writer(work, template_img=car).write(out)
        with QNX6Reader(out) as r:
            self.assertTrue(r.sb1_ok and r.sb2_ok and r.checksum_ok)
            self.assertEqual(r.sb2_offset, expected_sb2)
            self.assertEqual(0x3000 + r.num_blocks * r.blocksize, expected_sb2)
            root = r.get_inode(1)
            self.assertEqual(root.ext_mode, 2 + 4)   # .boot, E0, E2, F0 (updated from 5 -> 6!)
            ents = dict(r.read_dir(root, '/'))
            self.assertEqual(ents['.boot'], 2)
            self.assertEqual(r.get_inode(ents['F0']).ext_mode, 2)


if __name__ == '__main__':
    unittest.main()
