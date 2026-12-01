"""QNX6Patcher: the image the app builds is the loaded image patched in place, not rebuilt.

Why: on the Sync 3.4 emulator an image rebuilt from scratch (QNX6Writer) with identical files showed
every other station logo blank; Ford's own image showed all of them. So the build keeps the loaded
image's layout and only adds / replaces / removes what differs. These tests check that the result is
a consistent file system (every block in one place only, bitmap and superblock counts agree), that
it holds exactly the source tree, and that everything unchanged keeps its inode and blocks.
Run: python3 -m unittest tests.test_qnx6_patch
"""
import hashlib
import os
import random
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qnx6fs import (QNX6Reader, QNX6Writer, QNX6Patcher, QNX6Error, QNX6Full, BOOTBLOCK_SIZE,  # noqa: E402
                    PTR_NONE, ROOT_INO, validate_image, rebuilt_by_writer, _sb2_candidates, _sb_valid)
from tests.test_qnx6_roundtrip import tree_digest  # noqa: E402

FORD = os.path.join(ROOT, 'inputs', '03_fw3.4_FMDAB-v1.0-2025', 'station_logos.img')


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


def blob(n, seed):
    return random.Random(seed).randbytes(n)


def make_writer_image(tree, out, size=4 << 20):
    tmpl = out + '.tmpl'
    sb = bytearray(512)
    struct.pack_into('<I', sb, 0x30, 1024)
    struct.pack_into('<I', sb, 0x44, 1)
    with open(tmpl, 'wb') as f:
        f.write(bytes(BOOTBLOCK_SIZE) + bytes(sb))
    QNX6Writer(tree, template_img=tmpl, image_size=size).write(out)
    os.remove(tmpl)


def layout(img):
    """{path: (ino, data blocks)} of every file and directory."""
    out = {}
    with QNX6Reader(img) as r:
        def walk(dino, prefix):
            for name, child in r.read_dir(r.get_inode(dino)):
                node = r.get_inode(child)
                p = f'{prefix}/{name}'
                out[p] = (child, tuple(r.inode_blocks(node)))
                if node.is_dir():
                    walk(child, p)
        walk(ROOT_INO, '')
    return out


def fs_check(test, img):
    """Every block is used by one structure only, every used block is marked in the bitmap, and the
    superblock's free block / free inode counts match the bitmap / inode table; both superblocks valid."""
    with QNX6Reader(img) as r:
        test.assertTrue(r.checksum_ok and r.sb1_ok and r.sb2_ok)
        owner = {}

        def tree(ptrs, levels, size, what):
            need = (size + r.blocksize - 1) // r.blocksize
            got = []

            def take(b):
                test.assertNotIn(b, owner, f"block {b} used by {what} and {owner.get(b)}")
                owner[b] = what

            def descend(p, lv):
                take(p)
                if lv == 0:
                    got.append(p)
                    return
                for q in struct.unpack('<%dI' % (r.blocksize // 4), r.read_block(p)):
                    if len(got) >= need:
                        return
                    if q != PTR_NONE:
                        descend(q, lv - 1)
            for p in ptrs:
                if len(got) >= need:
                    break
                if p != PTR_NONE:
                    descend(p, levels)
            test.assertEqual(len(got), need, what)

        for name, rn in (('inode table', r.root_inode), ('bitmap', r.root_bitmap), ('longfile', r.root_longfile)):
            if rn.size:
                tree(rn.ptr, rn.levels, rn.size, name)
        tree(r.get_inode(ROOT_INO).block_ptr, r.get_inode(ROOT_INO).filelevels, r.get_inode(ROOT_INO).size, '/')
        used_inodes = 1
        for path, node, kind in r.walk():
            tree(node.block_ptr, node.filelevels, node.size, path)
            used_inodes += 1
        rb = r.root_bitmap
        bm = r._read_tree_data(rb.ptr, rb.levels, rb.size)
        used = [b for b in range(r.num_blocks) if bm[b >> 3] & (1 << (b & 7))]
        for b in owner:
            test.assertTrue(bm[b >> 3] & (1 << (b & 7)), f"block {b} ({owner[b]}) is free in the bitmap")
        test.assertEqual(r.num_blocks - r.free_blocks, len(used), "superblock free blocks vs bitmap")
        free_inos = sum(1 for i in range(1, r._inode_count + 1) if r.get_inode(i).mode == 0)
        test.assertEqual(r.free_inodes, free_inos, "superblock free inodes vs inode table")
        return set(used) - set(owner)          # marked used, owned by nothing (older snapshot in Ford's)


class Patch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        src = self.p('src')
        for i in range(40):                                    # E2: 42 entries -> 2 dir blocks, free slots
            write(os.path.join(src, 'E2', f'A{i:03d}.PNG'), blob(300 + i * 97, i))
        write(os.path.join(src, 'E2', 'BIG.PNG'), blob(20000, 'big'))       # > 16 blocks: indirect
        for i in range(30):                                    # E0: 32 entries = one full dir block
            write(os.path.join(src, 'E0', f'B{i:03d}.PNG'), blob(200, f'b{i}'))
        for i in range(510):                                   # E1: 512 entries = 16 full dir blocks
            write(os.path.join(src, 'E1', f'C{i:03d}.PNG'), blob(40, f'c{i}'))
        write(os.path.join(src, 'Version.inf'), b'Version Number = TEST-2\n')
        self.base = self.p('base.img')
        make_writer_image(src, self.base)
        with QNX6Reader(self.base) as r:
            self.tree = self.p('tree')
            r.extract_to(self.tree)

    def tearDown(self):
        self.tmp.cleanup()

    def p(self, *a):
        return os.path.join(self.d, *a)

    def test_nothing_changed_is_the_same_image(self):
        info = QNX6Patcher(self.tree, self.base).write(self.p('out.img'))
        self.assertEqual((info['added'], info['replaced'], info['removed']), (0, 0, 0))
        with open(self.base, 'rb') as a, open(self.p('out.img'), 'rb') as b:
            self.assertEqual(a.read(), b.read())

    def test_add_replace_remove(self):
        t = self.tree
        write(os.path.join(t, 'E2', 'NEW1.PNG'), blob(5000, 'n1'))           # free slot in E2
        write(os.path.join(t, 'E2', 'NEWBIG.PNG'), blob(30000, 'n2'))        # new file with indirect block
        for i in range(5):                                                   # E0 full: dir grows a block
            write(os.path.join(t, 'E0', f'D{i}.PNG'), blob(1500, f'd{i}'))
        write(os.path.join(t, 'E1', 'X.PNG'), blob(100, 'x'))               # E1: 16 -> 17 blocks (indirect)
        write(os.path.join(t, 'F1', 'NEWDIR.PNG'), blob(2500, 'nd'))        # new directory
        write(os.path.join(t, 'E2', 'A001.PNG'), blob(25000, 'grow'))       # replaced: small -> indirect
        write(os.path.join(t, 'E2', 'BIG.PNG'), blob(700, 'shrink'))        # replaced: indirect -> small
        os.remove(os.path.join(t, 'E2', 'A002.PNG'))                         # removed
        before = layout(self.base)
        info = QNX6Patcher(t, self.base).write(self.p('out.img'))
        self.assertEqual((info['added'], info['replaced'], info['removed'], info['dirs_added']), (9, 2, 1, 1))
        out = self.p('out.img')
        validate_image(out)
        fs_check(self, out)
        with QNX6Reader(out) as r:
            got = {p.lstrip('/'): hashlib.md5(r.read_inode_data(n)).hexdigest()
                   for p, n, k in r.walk() if k == 'file'}
            e1 = r.get_inode(dict(r.read_dir(r.get_inode(ROOT_INO)))['E1'])
            self.assertEqual((e1.filelevels, e1.size), (1, 17 * 1024))
            self.assertEqual(r.get_inode(ROOT_INO).ext_mode, 2 + 4, "root: '.', its entry, 4 subdirectories")
        self.assertEqual(got, tree_digest(t))
        after = layout(out)
        touched = {'/E2/A001.PNG', '/E2/BIG.PNG', '/E2/A002.PNG', '/E0', '/E1', '/E2'}
        for p, (ino, blocks) in before.items():
            if p not in touched:
                self.assertEqual(after[p], (ino, blocks), f"{p} moved")
        self.assertEqual(after['/E2/A001.PNG'][0], before['/E2/A001.PNG'][0], "a replaced file keeps its inode")
        self.assertNotIn('/E2/A002.PNG', after)
        # indirect blocks away from the data (as in Ford's images): an indirect block right after a file's
        # data made the radio show every second logo blank in the emulator
        with QNX6Reader(out) as r:
            for name in ('NEWBIG.PNG', 'A001.PNG'):
                nd = r.get_inode(dict(r.read_dir(r.get_inode(dict(r.read_dir(r.get_inode(ROOT_INO)))['E2'])))[name])
                data = r.inode_blocks(nd)
                self.assertEqual(nd.filelevels, 1)
                self.assertGreater(nd.block_ptr[0], max(data) + 1, f"{name}: indirect block next to its data")
                self.assertEqual(data, list(range(data[0], data[0] + len(data))), f"{name}: data not contiguous")

    def test_patch_twice_and_back(self):
        """Patching a patched image keeps it consistent; going back to the original files works too."""
        orig = tree_digest(self.tree)
        write(os.path.join(self.tree, 'E2', 'NEW1.PNG'), blob(5000, 'n1'))
        write(os.path.join(self.tree, 'E2', 'A001.PNG'), blob(25000, 'grow'))
        QNX6Patcher(self.tree, self.base).write(self.p('one.img'))
        os.remove(os.path.join(self.tree, 'E2', 'NEW1.PNG'))
        write(os.path.join(self.tree, 'E2', 'A001.PNG'), blob(300 + 1 * 97, 1))
        QNX6Patcher(self.tree, self.p('one.img')).write(self.p('two.img'))
        fs_check(self, self.p('two.img'))
        with QNX6Reader(self.p('two.img')) as r:
            got = {p.lstrip('/'): hashlib.md5(r.read_inode_data(n)).hexdigest()
                   for p, n, k in r.walk() if k == 'file'}
        self.assertEqual(got, orig)

    def test_too_big_writes_nothing(self):
        with QNX6Reader(self.base) as r:
            free = r.free_blocks * r.blocksize
        write(os.path.join(self.tree, 'E2', 'HUGE.PNG'), blob(free + 4096, 'h'))
        with self.assertRaises(QNX6Full) as cm:
            QNX6Patcher(self.tree, self.base).write(self.p('out.img'))
        self.assertGreater(cm.exception.missing_bytes, 0)
        self.assertFalse(os.path.exists(self.p('out.img')))
        self.assertFalse(os.path.exists(self.p('out.img.tmp')))

    def test_long_name_refused(self):
        write(os.path.join(self.tree, 'E2', 'X' * 40 + '.PNG'), b'png')
        with self.assertRaises(QNX6Error):
            QNX6Patcher(self.tree, self.base).write(self.p('out.img'))

    def test_case_of_existing_name_kept(self):
        """merge() writes into the image's spelling; a different case in the tree is the same file."""
        os.rename(os.path.join(self.tree, 'E2', 'A003.PNG'), os.path.join(self.tree, 'E2', 'a003.png'))
        write(os.path.join(self.tree, 'E2', 'a003.png'), blob(999, 'case'))
        info = QNX6Patcher(self.tree, self.base).write(self.p('out.img'))
        self.assertEqual((info['added'], info['replaced'], info['removed']), (0, 1, 0))
        self.assertIn('/E2/A003.PNG', layout(self.p('out.img')))

    def test_rebuilt_by_writer(self):
        self.assertFalse(rebuilt_by_writer(self.base), "a test/demo image (no Ford firmware version)")
        write(os.path.join(self.tree, 'Version.inf'), b'Version Number = SYNCGen3.0_3.4.25093\r\n')
        make_writer_image(self.tree, self.p('car.img'))
        self.assertTrue(rebuilt_by_writer(self.p('car.img')), "a car image rebuilt by LogosUpdater 0.9-0.11")
        QNX6Patcher(self.tree, self.p('car.img')).write(self.p('car2.img'))
        self.assertTrue(rebuilt_by_writer(self.p('car2.img')), "patching keeps that layout")


@unittest.skipUnless(os.path.isfile(FORD), "local only: needs inputs/03_* (Ford's image)")
class FordImage(unittest.TestCase):
    """The real case: Ford's image (a mounted, 'lived-in' file system: holes in the inode table, data
    blocks spread out, the older superblock on older trees)."""

    def test_patch_ford_image(self):
        self.assertFalse(rebuilt_by_writer(FORD))
        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, 'tree')
            with QNX6Reader(FORD) as r:
                r.extract_to(tree)
            lost_before = fs_check(self, FORD)
            names = sorted(os.listdir(os.path.join(tree, 'E2')))
            for i in range(80):                                   # more than E2's free slots (52)
                write(os.path.join(tree, 'E2', f'N{i:07d}.PNG'), blob(3000 + 211 * i, i))
            for n in names[:30]:
                write(os.path.join(tree, 'E2', n), blob(18000, n))
            out = os.path.join(d, 'out.img')
            before = layout(FORD)
            info = QNX6Patcher(tree, FORD).write(out)
            self.assertEqual((info['added'], info['replaced']), (80, 30))
            lost_after = fs_check(self, out)
            self.assertLessEqual(lost_after, lost_before, "no block leaked")
            after = layout(out)
            moved = [p for p in before if p not in ('/E2',) and not p.startswith(tuple(f'/E2/{n}' for n in names[:30]))
                     and after.get(p) != before[p]]
            self.assertEqual(moved, [])
            with QNX6Reader(out) as r:
                got = {p.lstrip('/'): hashlib.md5(r.read_inode_data(n)).hexdigest()
                       for p, n, k in r.walk() if k == 'file'}
            self.assertEqual(got, tree_digest(tree))
            # the superblocks: the active one keeps its serial, the other is its copy
            with open(FORD, 'rb') as f:
                f.seek(BOOTBLOCK_SIZE)
                serial = struct.unpack('<Q', f.read(512)[8:16])[0]
            with open(out, 'rb') as f:
                data = f.read()
            sb1 = data[BOOTBLOCK_SIZE:BOOTBLOCK_SIZE + 512]
            off = _sb2_candidates(len(data), sb1)[0]
            sb2 = data[off:off + 512]
            self.assertTrue(_sb_valid(sb1) and _sb_valid(sb2))
            self.assertEqual(struct.unpack('<Q', sb1[8:16])[0], serial)
            self.assertEqual(struct.unpack('<Q', sb2[8:16])[0], serial - 1)
            self.assertEqual(sb1[0x10:], sb2[0x10:])
            with open(FORD, 'rb') as f:
                self.assertEqual(data[:BOOTBLOCK_SIZE], f.read(BOOTBLOCK_SIZE))


if __name__ == '__main__':
    unittest.main()
