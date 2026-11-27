"""Exercise recovery policy adoption and filesystem boundaries in disposable roots."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'undo/rootfs/usr/lib/desos-undo'))
import grub_recovery_policy as policy


class PolicyTests(unittest.TestCase):
    def test_directory_and_file_symlinks_cannot_redirect_the_migration(self):
        for path in ('etc', 'usr/lib', policy.PRIVATE, policy.PRIVATE + '/select-upstream-kernel',
                     policy.DROPIN, policy.GENERATOR):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'snapshot'
                outside = Path(directory) / 'other'
                outside.mkdir()
                sentinel = outside / 'keep'
                sentinel.write_text('untouched')
                link = root / path
                link.parent.mkdir(parents=True)
                link.symlink_to(outside if path in ('etc', 'usr/lib', policy.PRIVATE) else sentinel)
                with self.assertRaises(OSError):
                    policy.ensure(root, fragment='# trusted fragment\n')
                self.assertEqual(list(outside.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_text(), 'untouched')
                self.assertTrue(link.is_symlink())

    def test_keeps_newer_complete_native_policy_and_existing_local_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, value, mode in [
                    ('etc/default/grub.d/99-desos-kernels.cfg', '# DesOS native kernel policy 2\n', 0o644),
                    ('usr/lib/desos/select-upstream-kernel', 'future selector\n', 0o755),
                    ('usr/lib/desos/grub/grub-mkconfig_lib', 'future generator\n', 0o644)]:
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(value)
                target.chmod(mode)
            policy.ensure(root)
            self.assertFalse((root / policy.PRIVATE).exists())
            self.assertFalse((root / policy.DROPIN).exists())
            (root / 'etc/default/grub.d/99-desos-kernels.cfg').unlink()
            occupied = root / policy.DROPIN
            occupied.write_text('# locally maintained\n')
            with self.assertRaisesRegex(ValueError, 'unrecognized'):
                policy.ensure(root)
            self.assertEqual(occupied.read_text(), '# locally maintained\n')

    def test_replacing_an_existing_managed_hardlink_leaves_the_other_name_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'snapshot'
            root.mkdir()
            policy.ensure(root)
            saved = Path(directory) / 'previous'
            path = root / policy.DROPIN
            os.link(path, saved)
            saved.write_text(policy.MANAGED + '# previous revision\n')
            policy.ensure(root)
            self.assertEqual(saved.read_text(), policy.MANAGED + '# previous revision\n')
            self.assertNotEqual(saved.stat().st_ino, path.stat().st_ino)
