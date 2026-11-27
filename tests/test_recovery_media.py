"""Checks for the independent media builder and offline repair entry point."""
import argparse
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO / 'undo/rootfs/usr/lib/desos-undo'))
sys.path.insert(0, str(REPO / 'recovery'))
import build as media

loader = importlib.machinery.SourceFileLoader('rescue_tool', str(REPO / 'recovery/desos-rescue'))
spec = importlib.util.spec_from_loader(loader.name, loader)
rescue = importlib.util.module_from_spec(spec)
loader.exec_module(rescue)


class RecoveryMediaTests(unittest.TestCase):
    def test_foreign_release_refused_before_creating_anything(self):
        with tempfile.TemporaryDirectory() as name:
            dest = Path(name) / 'out.iso'
            with self.assertRaisesRegex(ValueError, 'DesOS kernel'):
                media.build(argparse.Namespace(release='7.0-lowlatency', output=dest))
            self.assertFalse(dest.exists())

    def test_never_replace_existing_iso_or_dangling_link(self):
        with tempfile.TemporaryDirectory() as name:
            dest = Path(name) / 'recovery.iso'
            dest.symlink_to('missing')
            with self.assertRaisesRegex(ValueError, 'exists'):
                media.build(argparse.Namespace(release='6.18-desos', output=dest, fingerprint='a' * 40))
            self.assertEqual(os.readlink(dest), 'missing')

    def test_root_identity_requires_desos_and_rejects_redirected_release(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            release = root / 'usr/lib/os-release'
            release.parent.mkdir(parents=True)
            release.write_text('ID=ubuntu\nID_LIKE=desos\n')
            self.assertFalse(rescue.identity(root))
            release.write_text('ID="desos"\n')
            self.assertTrue(rescue.identity(root))
            release.rename(root / 'redirect')
            release.symlink_to(root / 'redirect')
            with self.assertRaisesRegex(ValueError, 'symbolic link'):
                rescue.identity(root)

    def test_kernel_repair_rewrites_equal_bytes_to_fresh_inode(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / 'system'
            medium = Path(name) / 'recovery'
            medium.mkdir()
            release = '6.18-desos'
            (medium / 'release').write_text(release)
            (root / 'usr/lib/modules' / release).mkdir(parents=True)
            (root / 'etc').mkdir()
            (root / 'etc/fstab').write_text('')
            (root / 'boot').mkdir()
            (root / 'boot' / ('initrd.img-' + release)).write_bytes(b'ramdisk')
            kernel = root / 'boot' / ('vmlinuz-' + release)
            kernel.write_bytes(b'kernel bytes')
            (medium / kernel.name).write_bytes(kernel.read_bytes())
            previous = kernel.stat().st_ino
            rescue.repair(root, medium)
            self.assertNotEqual(kernel.stat().st_ino, previous)
            self.assertEqual(kernel.read_bytes(), b'kernel bytes')

    def test_no_mount_on_wrong_confirmation(self):
        target = mock.MagicMock()
        target.resolve.return_value = target
        target.is_relative_to.return_value = True
        import stat
        target.stat.return_value.st_mode = stat.S_IFBLK
        args = argparse.Namespace(command='restore', device=target, snapshot=1)
        with mock.patch.object(rescue, 'field', side_effect=['btrfs', 'a1234']), \
             mock.patch.object(rescue.subprocess, 'run', return_value=argparse.Namespace(returncode=1)), \
             mock.patch('builtins.input', return_value='different'), mock.patch('builtins.print'), \
             mock.patch.object(rescue, 'mounted') as mount:
            with self.assertRaisesRegex(ValueError, 'confirmation'):
                rescue.recover(args, Path('/unused'))
            mount.assert_not_called()
