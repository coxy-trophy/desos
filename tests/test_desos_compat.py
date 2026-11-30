import datetime
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / 'system/rootfs/usr/bin/desos-compat'


def load():
    loader = importlib.machinery.SourceFileLoader('desos_compat', str(TOOL))
    spec = importlib.util.spec_from_loader('desos_compat', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def userns_works():
    if not shutil.which('unshare'):
        return False
    return subprocess.run(['unshare', '-Ur', 'true'], capture_output=True).returncode == 0


class DesosCompatTests(unittest.TestCase):
    mod = load()

    def test_the_preview_names_what_an_installer_will_change(self):
        script = '''#!/bin/sh
# apt install in a comment is ignored
. /etc/os-release
wget -O /etc/apt/keyrings/winehq.key https://dl.winehq.org/wine-builds/winehq.key
sudo wget -NP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/ubuntu/dists/resolute/winehq-resolute.sources
sudo apt update
sudo apt install --install-recommends winehq-stable
curl -fsSL https://example.invalid/setup | sudo bash
echo something | sudo tee -a /etc/environment
echo done
'''
        kinds = [kind for kind, _ in self.mod.preview(script)]
        self.assertIn('changes package sources', kinds)
        self.assertIn('changes signing keys', kinds)
        self.assertIn('installs packages', kinds)
        self.assertIn('runs a downloaded program', kinds)
        self.assertIn('changes system files', kinds)
        lines = [line for _, line in self.mod.preview(script)]
        self.assertFalse(any('comment' in line for line in lines))
        self.assertFalse(any(line == 'echo done' for line in lines))
        self.assertEqual(self.mod.preview('#!/bin/sh\necho hello\n'), [])

    def test_programs_are_not_read_as_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = pathlib.Path(tmp) / 'installer'
            binary.write_bytes(b'\x7fELF\x02\x01\0\0' + b'\0' * 64)
            self.assertIsNone(self.mod.script_text(binary))
            text = pathlib.Path(tmp) / 'install.sh'
            text.write_text('apt install x\n')
            self.assertEqual(self.mod.script_text(text), 'apt install x\n')

    def test_the_report_lists_new_sources_keys_and_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / 'etc/apt/sources.list.d').mkdir(parents=True)
            (root / 'etc/apt/keyrings').mkdir(parents=True)
            (root / 'var/log').mkdir(parents=True)
            (root / 'etc/apt/sources.list.d/ubuntu.sources').write_text('Types: deb\n')
            before = self.mod.snapshot(root)
            start = datetime.datetime(2026, 11, 23, 12, 0, 0)
            (root / 'etc/apt/sources.list.d/winehq-resolute.sources').write_text('Types: deb\n')
            (root / 'etc/apt/keyrings/winehq-archive.key').write_text('key\n')
            (root / 'var/log/dpkg.log').write_text(
                '2026-11-23 11:59:59 status installed old:amd64 1.0\n'
                '2026-11-23 12:00:05 status unpacked winehq-stable:amd64 10.0\n'
                '2026-11-23 12:00:09 status installed winehq-stable:amd64 10.0\n'
                '2026-11-23 12:00:09 status installed winehq-stable:amd64 10.0\n'
                'garbage line\n')
            lines = self.mod.report(before, start, root)
            text = '\n'.join(lines)
            self.assertIn('etc/apt/sources.list.d/winehq-resolute.sources', text)
            self.assertIn('etc/apt/keyrings/winehq-archive.key', text)
            self.assertIn('winehq-stable 10.0', text)
            self.assertNotIn('old 1.0', text)
            self.assertEqual(text.count('winehq-stable 10.0'), 1)
            self.assertEqual(self.mod.report(self.mod.snapshot(root), start + datetime.timedelta(hours=1), root),
                             ['It changed no package sources, keys or packages.'])

    def test_report_detects_changed_bytes_with_an_unchanged_size_and_mtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source = root / 'etc/apt/sources.list'
            source.parent.mkdir(parents=True)
            source.write_text('first\n')
            old = source.stat()
            before = self.mod.snapshot(root)
            source.write_text('other\n')
            os.utime(source, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertEqual(self.mod.changes(before, self.mod.snapshot(root)),
                             ([], ['etc/apt/sources.list'], []))

    def test_only_the_commands_own_view_says_ubuntu(self):
        if not all(original.is_file() for original, _ in self.mod.ORIGINALS):
            self.skipTest('this system keeps no Ubuntu originals')
        if not userns_works():
            self.skipTest('unprivileged user namespaces are not available')
        inside = subprocess.run(['unshare', '-Ur', 'python3', '-I', str(TOOL), '--yes', '--as-root', '--',
                                 'sh', '-c', 'grep -E "^ID=" /etc/os-release; grep DISTRIB_ID /etc/lsb-release'],
                                capture_output=True, text=True)
        self.assertEqual(inside.returncode, 0, inside.stderr)
        self.assertIn('ID=ubuntu', inside.stdout)
        self.assertIn('DISTRIB_ID=Ubuntu', inside.stdout)
        self.assertIn('What changed:', inside.stdout)
        outside = pathlib.Path('/etc/os-release').read_text()
        self.assertEqual(outside, pathlib.Path('/usr/lib/os-release').read_text())
        self.assertNotIn('\nID=ubuntu', '\n' + outside, 'the view must end with the command')

    def test_without_a_terminal_it_does_not_run_unasked(self):
        result = subprocess.run(['python3', '-I', str(TOOL), 'true'], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if os.geteuid() == 0:
            self.skipTest('runs as root')
        self.assertEqual(result.returncode, 1)
        self.assertIn('--yes', result.stderr)
        self.assertIn('is a program', result.stdout)

    def test_unknown_commands_are_refused_before_anything_runs(self):
        result = subprocess.run(['python3', '-I', str(TOOL), '--yes', 'no-such-installer-xyz'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('command not found', result.stderr)


if __name__ == '__main__':
    unittest.main()
