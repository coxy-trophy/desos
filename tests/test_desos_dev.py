"""desos-dev and its root helper: versions, the channel's source and pruning."""
import datetime
import importlib.machinery
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TREE = Path(__file__).resolve().parents[1] / 'system/rootfs'


def load(relative, name):
    loader = importlib.machinery.SourceFileLoader(name, str(TREE / relative))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


dev = load('usr/bin/desos-dev', 'desos_dev')
channel = load('usr/sbin/desos-dev-channel', 'desos_dev_channel')
HAS_DPKG = shutil.which('dpkg') is not None


def newer(a, b):
    return subprocess.run(['dpkg', '--compare-versions', a, 'gt', b]).returncode == 0


class DevVersionTests(unittest.TestCase):
    def test_grouped_checkout_discovery(self):
        with tempfile.TemporaryDirectory() as base, patch.dict('os.environ', {}, clear=True):
            home = Path(base)
            self.assertEqual(dev.desktop_source(home), home / 'des-ui')
            grouped = home / 'Locker/desui-projects/desui'
            (grouped / '.git').mkdir(parents=True)
            self.assertEqual(dev.desktop_source(home), grouped)
            (home / 'des-ui/.git').mkdir(parents=True)
            self.assertEqual(dev.desktop_source(home), home / 'des-ui')

    def test_version_names_the_time_and_commit(self):
        stamp = datetime.datetime(2026, 11, 14, 9, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(dev.dev_version('0.2.0', stamp, 'abcdef1234567890'), '0.2.0+dev20261114093000000000.gabcdef123')

    @unittest.skipUnless(HAS_DPKG, 'dpkg not installed')
    def test_dev_builds_sort_above_the_release_and_below_the_next(self):
        early = dev.dev_version('0.2.0', datetime.datetime(2026, 11, 14, 9, 30), 'a' * 40)
        later = dev.dev_version('0.2.0', datetime.datetime(2026, 11, 14, 9, 31), '0' * 40)
        self.assertTrue(newer(early, '0.2.0'))
        self.assertTrue(newer(later, early), 'the time decides, not the commit')
        self.assertTrue(newer('0.2.1', later))

    def test_builds_of_the_same_revision_in_one_minute_have_distinct_versions(self):
        early = datetime.datetime(2026, 11, 14, 9, 30, 1, 12)
        later = early + datetime.timedelta(microseconds=1)
        commit = 'a' * 40
        self.assertNotEqual(dev.dev_version('0.2.0', early, commit), dev.dev_version('0.2.0', later, commit))

    def test_unconfigured_rustup_proxy_does_not_abort_setup(self):
        with patch.object(dev.shutil, 'which', return_value='/usr/bin/cargo'), \
                patch.object(dev.subprocess, 'run', return_value=SimpleNamespace(returncode=1)), \
                patch.object(dev, 'run') as run:
            dev.ensure_toolchain()
        run.assert_called_once_with(['rustup', 'default', 'stable'])

    def test_cargo_version_is_read_from_the_shell_crate(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'shell').mkdir()
            (Path(directory) / 'shell/Cargo.toml').write_text('[package]\nname = "des-ui"\nversion = "0.2.0"\n')
            self.assertEqual(dev.cargo_version(Path(directory)), '0.2.0')


class ChannelTests(unittest.TestCase):
    def test_source_is_the_local_flat_repository_signed_by_its_own_key(self):
        text = channel.source_text()
        self.assertIn('URIs: file:/var/lib/desos-dev/channel/\n', text)
        self.assertIn('Suites: ./\n', text)
        self.assertIn('Signed-By: /usr/share/keyrings/desos-dev.gpg\n', text)

    def test_channel_is_pinned_like_the_shipped_repository(self):
        # The shipped repo pins DEs-UI at 990; a channel at the default 500 was
        # never chosen, so the first dev update on real hardware installed nothing.
        import re
        shipped = (Path(__file__).resolve().parents[1] / 'image/configure.py').read_text()
        priority = re.search(r'Pin: release o=DesOS\nPin-Priority: (\d+)', shipped).group(1)
        self.assertEqual(str(channel.PIN), '/etc/apt/preferences.d/desos-dev')
        self.assertIn('Package: des-ui des-ui-*\n', channel.PIN_TEXT)
        self.assertIn('Pin-Priority: %s\n' % priority, channel.PIN_TEXT)
        # The origin the pin names is the one the channel's Release file carries.
        origin = re.search(r'Pin: release o=(.+)\n', channel.PIN_TEXT).group(1)
        source = (TREE / 'usr/sbin/desos-dev-channel').read_text()
        self.assertEqual(source.count("Release::Origin=%s'" % origin), 2)
        self.assertIn('write(PIN, PIN_TEXT.encode(), 0o644)', source)

    def test_only_des_ui_packages_are_accepted(self):
        for good in ('des-ui_0.2.0+dev202611140930.gabc_amd64.deb', 'des-ui-music_0.2.0_amd64.deb'):
            self.assertTrue(channel.PACKAGE.match(good), good)
        for bad in ('linux-image_1_amd64.deb', 'des-ui_0.2.0_amd64.deb.sig', '../des-ui_0.2.0_amd64.deb', 'sudo_1_amd64.deb'):
            self.assertFalse(channel.PACKAGE.match(bad), bad)

    def test_release_assets_get_names_github_keeps(self):
        self.assertEqual(channel.asset_name('des-ui_0.2.0+dev202611140930.gabc_amd64.deb'),
                         'des-ui_0.2.0_dev202611140930.gabc_amd64.deb')
        self.assertEqual(channel.asset_name('des-ui_1:0.2~rc1_amd64.deb'), 'des-ui_1_0.2_rc1_amd64.deb')
        self.assertEqual(channel.flat_filenames(b'Package: des-ui\nFilename: ./des-ui_0.2.0_amd64.deb\nSize: 1\n'),
                         b'Package: des-ui\nFilename: des-ui_0.2.0_amd64.deb\nSize: 1\n')

    def test_publishing_prunes_only_old_developer_package_assets(self):
        stale = 'des-ui_0.2.0_dev202611140930.gabcdef123_amd64.deb'
        unrelated = 'DesOS-Installer.iso'
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if 'export' in command:
                (Path(command[-1]) / 'InRelease').touch()
            listing = f'InRelease\n{stale}\n{unrelated}\n' if '--jq' in command else ''
            return SimpleNamespace(returncode=0, stdout=listing)

        with patch.object(dev, 'run', side_effect=run):
            dev.publish('fixture/desos', 'updates')
        self.assertEqual([command[4] for command in calls if 'delete-asset' in command], [stale])

    def test_signing_failure_preserves_active_channel_and_success_migrates_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / 'channel'
            live.mkdir()
            old_metadata = {'Packages': b'old index', 'Release': b'old release', 'InRelease': b'old signature'}
            for name, contents in old_metadata.items():
                (live / name).write_bytes(contents)
            input_dir = root / 'input'
            input_dir.mkdir()
            deb = input_dir / 'des-ui_0.2.0_amd64.deb'
            deb.write_bytes(b'first build')
            fields = 'Package: des-ui\nVersion: 0.2.0\nArchitecture: amd64\n'

            def run(arguments, **kwargs):
                if arguments[0] == 'dpkg-deb':
                    return SimpleNamespace(stdout=fields)
                return SimpleNamespace(stdout=b'new index' if 'packages' in arguments else b'new release')

            with patch.multiple(channel, BASE=root, CHANNEL=live), \
                    patch.object(channel, 'fingerprint', return_value='fixture'), \
                    patch.object(channel, 'run', side_effect=run), patch.object(channel, 'gpg') as sign:
                sign.side_effect = subprocess.CalledProcessError(1, 'gpg')
                with self.assertRaises(subprocess.CalledProcessError):
                    channel.add([deb])
                self.assertEqual({name: (live / name).read_bytes() for name in old_metadata}, old_metadata)
                self.assertFalse((live / deb.name).exists())
                self.assertFalse(list(root.glob('.channel-generation-*')))
                sign.side_effect = None
                sign.return_value = SimpleNamespace(stdout=b'new signature')
                channel.add([deb])
                self.assertTrue(live.is_symlink())
                self.assertEqual((live / 'InRelease').read_bytes(), b'new signature')
                self.assertEqual((live / deb.name).read_bytes(), b'first build')
                deb.write_bytes(b'new payload at the same version')
                with self.assertRaisesRegex(SystemExit, 'different bytes'):
                    channel.add([deb])
                self.assertEqual((live / deb.name).read_bytes(), b'first build')
                self.assertEqual((live / 'Packages').read_bytes(), b'new index')

    def test_follow_defaults_to_the_desos_updates_release(self):
        self.assertEqual((dev.RELEASES, dev.TAG), ('coxy-trophy/desos', 'updates'))

    @unittest.skipUnless(HAS_DPKG, 'dpkg not installed')
    def test_prune_keeps_the_newest_three_builds_of_each_package(self):
        names = [f'des-ui_0.2.0+dev20261114093{i}.gabc_amd64.deb' for i in range(5)] + ['des-ui-music_0.2.0_amd64.deb']
        self.assertEqual(channel.prune(names), names[:2])


if __name__ == '__main__':
    unittest.main()
