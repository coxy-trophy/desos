"""Render an installed menu with unmodified GRUB in an isolated filesystem."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from image.configure import GRUB_RESOURCES, kernel_menu_files

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'undo/rootfs/usr/lib/desos-undo'))
import desos_undo as undo
import grub_recovery_policy as recovery_policy


@unittest.skipUnless(shutil.which('bwrap') and Path('/etc/grub.d/10_linux').is_file()
                     and shutil.which('grub-mkconfig') and shutil.which('grub-editenv'),
                     'requires bubblewrap and the installed GRUB generators')
class InstalledKernelMenuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        boot = self.root / 'boot'
        (boot / 'grub').mkdir(parents=True)
        self.boot = boot
        etc = self.root / 'etc'
        generators = etc / 'grub.d'
        generators.mkdir(parents=True)
        for name in ('00_header', '10_linux', '20_linux_xen'):
            stock = Path('/etc/grub.d') / name
            if stock.is_file():
                shutil.copy2(stock, generators / name)
        for name, (contents, mode) in kernel_menu_files().items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents)
            path.chmod(mode)
        (etc / 'default/grub').write_text('GRUB_DISTRIBUTOR=DesOS\nGRUB_DISABLE_RECOVERY=false\n'
            'GRUB_DEFAULT=saved\nGRUB_FORCE_PARTUUID=obsolete-cloud-device\n')
        # Supply just disk topology. The menu generator, OS title logic, Linux
        # candidate loop, sort order, initrd discovery and syntax check are real.
        probe = self.root / 'probe'
        probe.write_text('''#!/bin/sh
case " $* " in
*--target=device*) echo /dev/native ;;
*--target=fs_uuid*|*--target=fs\\_uuid*|*" -t fs_uuid "*) echo NATIVE-UUID ;;
*--target=partuuid*) echo PART ;;
*--target=partmap*) echo gpt ;;
*--target=fs*|*" -t fs "*) echo ext2 ;;
esac
''')
        relative = self.root / 'relpath'
        relative.write_text('#!/bin/sh\nprintf "%s\\n" "$1"\n')
        # grub-editenv requires a physical boot device even for a named file.
        # Model only that storage backend in the private tmpfs namespace.
        editenv = self.root / 'editenv'
        editenv.write_text("""#!/bin/sh
file=$1
[ "$file" != - ] || file=/boot/grub/grubenv
case "$2" in
create) : > "$file" ;;
list) cat "$file" ;;
set) printf '%s\\n' "$3" > "$file" ;;
unset) : ;;
*) exit 2 ;;
esac
""")
        for script in (probe, relative, editenv):
            script.chmod(0o755)
        for lib in Path('/usr/lib').iterdir():
            if lib.name != 'desos':
                (self.root / 'usr/lib' / lib.name).symlink_to(Path('/stock-lib') / lib.name)
        self.ns = ['bwrap', '--unshare-user', '--uid', '0', '--gid', '0', '--unshare-pid', '--unshare-net',
                   '--die-with-parent', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/sbin', '/sbin',
                   '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
                   '--ro-bind', '/usr/lib', '/stock-lib', '--ro-bind', str(self.root / 'usr/lib'), '/usr/lib',
                   '--ro-bind', str(etc), '/etc', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--dir', '/run',
                   '--bind', str(boot), '/boot', '--ro-bind', str(probe), '/usr/sbin/grub-probe',
                   '--ro-bind', str(relative), '/usr/bin/grub-mkrelpath', '--ro-bind', str(editenv), '/usr/bin/grub-editenv', '--chdir', '/']
        available = self.run_in('true')
        if available.returncode:
            if 'permitted' in available.stderr or 'namespace' in available.stderr:
                self.skipTest('private user/mount namespaces unavailable: ' + available.stderr.strip())
            self.fail(available.stderr)
        result = self.run_in('grub-editenv', '/boot/grub/grubenv', 'create')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_in('grub-editenv', '/boot/grub/grubenv', 'set', 'saved_entry=foreign').returncode, 0)

    def run_in(self, *args):
        return subprocess.run(self.ns + list(args), text=True, capture_output=True, timeout=20,
                              env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'})

    def pair(self, version):
        for prefix in ('vmlinuz-', 'initrd.img-'):
            (self.boot / (prefix + version)).write_bytes(b'image')

    def test_legacy_restoration_persists_through_later_update_grub_and_kernel_package(self):
        # Replace the fixture's current package with an older installation.
        for name in kernel_menu_files():
            (self.root / name).unlink()
        legacy = self.root / 'usr/lib/desos/select-upstream-kernel'
        legacy.write_text('#!/bin/sh\nexit 41\n')
        legacy.chmod(0o755)
        old_undo = self.root / 'usr/lib/desos-undo'
        if old_undo.is_symlink():
            old_undo.unlink()  # Isolate the recovered files from the read-only host library view.
        for version in ('6.18.9-desos', '9.0-generic'):
            self.pair(version)
        (self.boot / 'vmlinuz-8.0-desos').write_bytes(b'no initrd')
        config = self.boot / 'grub/grub.cfg'
        config.write_text('legacy menu')
        old_emitter = self.root / 'etc/grub.d/42_desos-undo'
        original = '#!/bin/sh\necho "source legacy-snapshots.cfg"\n'
        old_emitter.write_text(original)
        old_emitter.chmod(0o755)
        uuid = '12345678-1111-2222-3333-444455556666'
        undo.ensure_desos_boot_menu(self.root, uuid, subvolume='@')
        dropin = self.root / recovery_policy.DROPIN
        self.assertTrue(dropin.is_file())
        first = dropin.stat().st_ino
        undo.ensure_desos_boot_menu(self.root, uuid, subvolume='@')
        self.assertEqual(dropin.stat().st_ino, first)
        self.assertIn('exit 41', legacy.read_text())
        self.pair('6.18.12-desos')
        run = self.run_in('update-grub')
        self.assertEqual(run.returncode, 0, run.stderr)
        menu = config.read_text()
        for version in ('9.0-generic', '8.0-desos'):
            self.assertNotIn(version, menu)
        self.assertIn('set default="gnulinux-simple-NATIVE-UUID"', menu)
        self.assertIn('/boot/vmlinuz-6.18.12-desos', menu)
        self.assertIn('source "${desos_undo_state}/native-snapshots.cfg"', menu)
        self.assertNotIn('source legacy-snapshots.cfg', menu)
        self.assertEqual(old_emitter.read_text(), original)
        # The normal kernel package supersedes recovery, even if the old
        # recovery helper can no longer run. The late drop-in is dormant.
        for name, (contents, mode) in kernel_menu_files().items():
            path = self.root / name
            path.write_text(contents)
            path.chmod(mode)
        (self.root / recovery_policy.PRIVATE / 'select-upstream-kernel').unlink()
        recovery_policy.ensure(self.root)
        self.assertFalse((self.root / recovery_policy.PRIVATE / 'select-upstream-kernel').exists())
        regenerated = self.run_in('update-grub')
        self.assertEqual(regenerated.returncode, 0, regenerated.stderr)
        self.assertIn('/boot/vmlinuz-6.18.12-desos', config.read_text())
        self.assertNotIn('9.0-generic', config.read_text())
        self.assertIn('source "${desos_undo_state}/native-snapshots.cfg"', config.read_text())
        (self.root / recovery_policy.MODERN_UNDO).write_text('# installed native rollback runtime\n')
        old_emitter.write_text('#!/bin/sh\necho "# installed native rollback menu"\n')
        result = self.run_in('update-grub')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('# installed native rollback menu', config.read_text())
        self.assertNotIn('source "${desos_undo_state}/native-snapshots.cfg"', config.read_text())

    def test_stock_menus_and_package_upgrade_ignore_a_foreign_saved_default(self):
        for version in ('6.18.9-desos', '6.18.12-desos', '9.0-generic'):
            self.pair(version)
        (self.boot / 'vmlinuz-8.0-desos').write_bytes(b'missing companion initrd')
        (self.boot / 'initrd.img-8.1-desos').write_bytes(b'no kernel')
        (self.boot / 'vmlinuz-9.1-desos').symlink_to('vmlinuz-9.0-generic')
        (self.boot / 'initrd.img-9.1-desos').write_bytes(b'initrd')
        (self.boot / 'vmlinuz-10.0-desos').touch()
        (self.boot / 'initrd.img-10.0-desos').write_bytes(b'initrd')
        config = self.boot / 'grub/grub.cfg'
        config.write_text('old menu\n')
        # This is the same entry point dpkg runs on an already configured PC.
        target = self.root / 'usr/lib/desos/package-postinst-fixture'
        shutil.copyfile(GRUB_RESOURCES / 'postinst', target)
        result = self.run_in('sh', '/usr/lib/desos/package-postinst-fixture', 'configure')
        self.assertEqual(result.returncode, 0, result.stderr)
        menu = config.read_text()
        self.assertIn('set default="gnulinux-simple-NATIVE-UUID"', menu)
        self.assertNotIn('set default="${saved_entry}"', menu)
        for version in ('6.18.9-desos', '6.18.12-desos'):
            for kind in ('advanced', 'recovery'):
                self.assertIn('gnulinux-%s-%s-NATIVE-UUID' % (version, kind), menu)
            self.assertIn('/boot/initrd.img-' + version, menu)
        for excluded in ('9.0-generic', '8.0-desos', '8.1-desos', '9.1-desos', '10.0-desos', 'initrdless boot failed'):
            self.assertNotIn(excluded, menu)
        self.assertEqual(self.run_in('grub-editenv', '/boot/grub/grubenv', 'list').stdout.strip(),
                         'saved_entry=gnulinux-simple-NATIVE-UUID')
        # The alternative no-submenu shape has no simple ID. Verify the fixed
        # default names an actual entry even with an unrelated saved value.
        defaults = self.root / 'etc/default/grub'
        with defaults.open('a') as handle:
            handle.write('GRUB_DISABLE_SUBMENU=y\n')
        result = self.run_in('update-grub')
        self.assertEqual(result.returncode, 0, result.stderr)
        menu = config.read_text()
        selected = 'gnulinux-6.18.12-desos-advanced-NATIVE-UUID'
        self.assertIn('set default="' + selected + '"', menu)
        self.assertIn("$menuentry_id_option '" + selected + "'", menu)
        for version in ('6.18.9-desos', '6.18.12-desos'):
            (self.boot / ('initrd.img-' + version)).unlink()
        result = self.run_in('update-grub')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('No complete DesOS', result.stderr)
        self.assertEqual(config.read_text(), menu)
