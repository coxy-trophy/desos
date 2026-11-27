"""Build the upgrade artifact and execute the dpkg hooks against a disposable root."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from image import components, undo_package


@unittest.skipUnless(shutil.which('dpkg-deb') and shutil.which('deb-systemd-helper'), 'Debian packaging tools required')
class UndoPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.directory = Path(directory.name)
        cls.result = undo_package.build(cls.directory / 'packages')
        cls.deb = cls.result['package_path']
        cls.scripts = cls.directory / 'control'
        subprocess.run(['dpkg-deb', '-e', cls.deb, cls.scripts], check=True)

    def test_reproducible_archive_configuration_and_image_manifest(self):
        self.assertEqual(self.result['sha256'], undo_package.build(self.directory / 'rebuilt')['sha256'])
        component = components.load_manifest(undo_package.SOURCE, 'undo')
        self.assertEqual((component.package, components.source_entries(component)), ('desos-undo', ([], [])))
        expected = sorted('/' + f.relative_to(undo_package.TREE).as_posix()
                          for f in (undo_package.TREE / 'etc').rglob('*') if f.is_file())
        self.assertEqual((self.scripts / 'conffiles').read_text().splitlines(), expected)
        record = json.loads(Path(self.result['record_path']).read_text())
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['dpkg-deb', '-x', self.deb, directory], check=True)
            library = Path(directory) / 'usr/lib/desos-undo'
            self.assertTrue((library / 'grub_recovery_policy.py').is_file())
            for name in ('99-desos-kernels.cfg', 'select-upstream-kernel', 'grub-mkconfig_lib'):
                bundled = (library / 'grub-policy' / name).read_bytes()
                self.assertEqual(bundled, (undo_package.SOURCE.parent / 'image/grub-policy' / name).read_bytes())
        self.assertEqual(record['version'], undo_package.VERSION)
        self.assertEqual(subprocess.check_output(['dpkg-deb', '-f', self.deb, 'Version'], text=True).strip(),
                         undo_package.VERSION)
        ledger = json.loads((undo_package.SOURCE.parent / 'image/package-ledger.json').read_text())
        for entry in ledger['packages']:
            if (entry['package'], entry['version']) == (undo_package.PACKAGE, undo_package.VERSION):
                self.assertEqual(entry['sha256'], self.result['sha256'])

    def test_clean_install_and_migration_preserve_disabled_units_and_snapshot_data(self):
        for migrate in (False, True):
            with self.subTest(migrate=migrate), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                env = dict(os.environ, DPKG_ROOT=directory, DPKG_MAINTSCRIPT_PACKAGE='desos-undo')
                def hook(name, action):
                    subprocess.run([self.scripts / name, action], env=env, check=True,
                                   capture_output=True, text=True)
                marker = root / '.snapshots/7/user-data'
                marker.parent.mkdir(parents=True)
                marker.write_text('keep')
                early = root / 'etc/systemd/system/sysinit.target.wants/desos-undo-boot-start.service'
                late = root / 'etc/systemd/system/multi-user.target.wants/desos-undo-boot-good.service'
                if migrate:
                    # Legacy image: boot-start enabled and boot-good intentionally disabled.
                    shutil.copytree(undo_package.TREE, root, dirs_exist_ok=True)
                    early.parent.mkdir(parents=True)
                    early.symlink_to('/usr/lib/systemd/system/desos-undo-boot-start.service')
                hook('preinst', 'install')
                subprocess.run(['dpkg-deb', '-x', self.deb, root], check=True)
                hook('postinst', 'configure')
                self.assertTrue(early.is_symlink())
                self.assertEqual(late.is_symlink(), not migrate)
                self.assertTrue(os.access(root / 'usr/sbin/desos-undo', os.X_OK))
                self.assertTrue(os.access(root / 'etc/grub.d/42_desos-undo', os.X_OK))
                hook('preinst', 'upgrade')
                hook('postinst', 'configure')
                self.assertEqual(late.is_symlink(), not migrate)
                hook('prerm', 'remove')
                hook('postrm', 'remove')
                hook('postrm', 'purge')
                self.assertFalse(early.is_symlink())
                self.assertEqual(marker.read_text(), 'keep')
