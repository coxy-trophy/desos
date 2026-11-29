"""Critical recovery boundaries exercised against disposable roots."""
from unittest import TestCase, mock

from test_undo_support import Grub, Machine, desos_undo as undo


class Recovery(TestCase):
    def setUp(self):
        self.m = Machine()
        self.addCleanup(self.m.close)
        self.m.install_grub_cfg()
        self.m.write('etc/fixture', 'known good')
        self.assertEqual(self.m.json('boot-good')[0], 0)
        self.m.write('etc/fixture', 'current')
        self.state = self.m.top / '@snapshots/.desos-undo'
        self.cfg = undo.load_config(self.m.host)
        self.found = undo.probe(self.m.host, self.cfg)

    def test_replay_after_exchange_or_publish_never_exchanges_back(self):
        real = undo.write_json
        def interrupt(path, value, *args):
            if path.name == 'rollback.json':
                raise OSError('lost power after exchange')
            return real(path, value, *args)

        with mock.patch.object(undo, 'write_json', interrupt):
            self.assertEqual(self.m.json('rollback', '1')[0], 1)
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'known good')
        self.assertEqual((self.m.top / '@.desos-undo-old-2/etc/fixture').read_text(), 'current')
        self.assertTrue((self.state / 'switch.json').exists())
        self.assertEqual(undo.read_json(self.state / 'good.json')['id'], 1)
        self.assertEqual(self.m.json('boot-start')[1]['data']['action'], 'none')
        self.assertFalse((self.state / 'switch.json').exists())
        self.assertEqual(self.m.json('rollback', '1')[1]['data']['rollback']['undo'], 2)
        self.assertEqual(self.m.snapshot_ids(), [1, 2])

    def test_precommit_durability_failure_leaves_original_and_can_retry(self):
        self.m.fail.add('btrfs filesystem sync')
        self.assertEqual(self.m.json('rollback', '1')[0], 1)
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'current')
        self.assertEqual(undo.read_json(self.state / 'good.json')['id'], 1)
        self.m.fail.clear()
        # If the operator reboots instead of retrying, boot-start forgets
        # only an unapplied candidate and leaves the original root installed.
        self.assertEqual(self.m.json('boot-start')[1]['data']['action'], 'none')
        self.assertFalse((self.state / 'switch.json').exists())
        self.assertFalse((self.m.top / '@.desos-undo-old-2').exists())
        # In the rescue medium findmnt / describes rescue itself. The target's
        # generated snapshot menu must continue to use the target FS UUID.
        self.m.mounts['/']['uuid'] = '1111-2222'
        record = undo.rollback(self.m.host, self.cfg, self.found, 1, 'rescue', mounted_top=self.m.top)
        self.assertEqual(record['undo'], 3)
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'known good')
        self.assertNotIn('1111-2222', (self.state / 'grub/native-snapshots.cfg').read_text())
        self.assertIn(self.found.uuid, (self.state / 'grub/native-snapshots.cfg').read_text())

    def test_failed_good_menu_publish_preserves_previous_known_good(self):
        self.m.json('snapshot', '--reason', 'changed')
        before = (self.state / 'grub/native-snapshots.cfg').read_text()
        with mock.patch.object(undo, 'refresh_grub', return_value=False):
            self.assertEqual(self.m.json('boot-good')[1]['code'], 'menu-write-failed')
        self.assertEqual(undo.read_json(self.state / 'good.json')['id'], 1)
        self.assertEqual(undo.read_env(self.m.esp / 'desos-undo/env')['undo_good'], '1')
        self.assertEqual((self.state / 'grub/native-snapshots.cfg').read_text(), before)

    def test_retry_after_failed_postcommit_sync(self):
        real = self.m.runner
        count = 0
        def fail_second_sync(argv, input_text=None):
            nonlocal count
            if argv[:3] == ['btrfs', 'filesystem', 'sync']:
                count += 1
                if count == 2:
                    return undo.Completed(1, '', 'I/O error')
            return real(argv, input_text)
        with mock.patch.object(self.m, 'runner', fail_second_sync):
            self.assertEqual(self.m.json('rollback', '1')[0], 1)
        self.assertEqual(self.m.json('rollback', '1')[1]['data']['rollback']['undo'], 2)
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'known good')
        self.assertEqual(self.m.snapshot_ids(), [1, 2])

    def test_module_copy_failure_does_not_switch(self):
        with mock.patch.object(undo, 'sync_grub_modules', side_effect=OSError('no space')):
            self.assertEqual(self.m.json('rollback', '1')[0], 1)
        self.assertFalse((self.state / 'rollback.json').exists())
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'current')
        self.assertEqual(undo.read_json(self.state / 'good.json')['id'], 1)

    def test_unrecognized_recovery_policy_is_a_structured_failure_and_keeps_root(self):
        with mock.patch.object(undo.grub_recovery_policy, 'ensure', side_effect=ValueError('unrecognized recovery file')):
            code, result = self.m.json('rollback', '1')
        self.assertEqual((code, result['code']), (1, 'invalid-boot-layout'))
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'current')

    def test_rescue_restores_missing_root_and_retries_without_a_second_copy(self):
        rescue = self.m.base / 'rescue'
        rescue.mkdir()
        (rescue / '.snapshots').symlink_to(self.m.top / '@snapshots')
        host = self.m.new_host()
        host.root = rescue
        self.m.root.rename(self.m.base / 'offline')
        real = undo.write_json

        def interrupt(path, value, *args):
            if path.name == 'rollback.json':
                raise OSError('interruption')
            return real(path, value, *args)

        with mock.patch.object(undo, 'write_json', interrupt), self.assertRaises(OSError):
            undo.rollback(host, self.cfg, self.found, 1, 'user rescue', mounted_top=self.m.top)
        record = undo.rollback(host, self.cfg, self.found, 1, 'user rescue', mounted_top=self.m.top)
        self.assertIsNone(record['undo'])
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'known good')
        self.assertFalse((self.state / 'switch.json').exists())
        self.assertEqual(self.m.snapshot_ids(), [1])

    def test_legacy_interrupted_two_rename_switch_restores_displaced_root(self):
        rescue = self.m.base / 'rescue'
        rescue.mkdir()
        (rescue / '.snapshots').symlink_to(self.m.top / '@snapshots')
        host = self.m.new_host()
        host.root = rescue
        saved = undo.create_snapshot(self.m.host, self.cfg, 'rollback', 'legacy staged rollback', rolled_back_to=1)
        self.m.root.rename(self.m.top / ('@.desos-undo-old-%d' % saved['id']))
        with mock.patch.object(undo, 'exchange', return_value=False), self.assertRaises(undo.UndoError):
            undo.rollback(host, self.cfg, self.found, 1, 'rescue', mounted_top=self.m.top)
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'current')
        done = undo.rollback(host, self.cfg, self.found, 1, 'rescue', mounted_top=self.m.top)
        self.assertEqual(done['undo'], 3)
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'known good')

    def test_invalid_recovery_flag_and_corrupt_switch_metadata(self):
        self.m.json('snapshot', '--reason', 'manual')
        self.m.boot_from('/@snapshots/2/snapshot', 'desos.undo.heal=1')
        self.assertEqual(self.m.json('boot-start')[1]['code'], 'invalid-heal-target')
        self.assertFalse(any('reboot' in command for command in self.m.calls))
        self.m.boot_from('/@')
        undo.write_json(self.state / 'switch.json', {'target': 1})
        self.assertEqual(self.m.json('rollback', '1')[1]['code'], 'switch-unverified')
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'current')
        self.assertEqual(undo.read_json(self.state / 'good.json')['id'], 1)

    def test_retains_both_roots_if_identity_is_unknown(self):
        with mock.patch.object(undo, 'exchange', return_value=False):
            self.assertEqual(self.m.json('rollback', '1')[0], 1)
        other = self.m.top / '@retained'
        (self.m.top / '@.desos-undo-old-2').rename(other)
        (self.m.top / '@.desos-undo-old-2').mkdir()
        self.assertEqual(self.m.json('rollback', '1')[1]['code'], 'switch-unverified')
        self.assertEqual((self.m.root / 'etc/fixture').read_text(), 'current')
        self.assertTrue((self.state / 'switch.json').exists())
        self.assertTrue((other / 'etc/fixture').exists())

    def test_legacy_mixed_metadata_and_only_foreign_or_external_kernel(self):
        tree = self.m.top / '@snapshots/1/snapshot'
        undo.update_info(self.m.host, 1, kernel='7.0.0-12-generic',
                         boot={'kernels': ['7.0.0-12-generic', '6.18.62-desos', '9.0.0-desos']})
        menu = undo.grub_snapshots(self.m.host, self.cfg, self.found.uuid)
        self.assertIn('vmlinuz-6.18.62-desos', menu)
        self.assertNotIn('vmlinuz-7.0.0-12-generic', menu)
        self.assertNotIn('9.0.0-desos', menu)
        actual = tree / 'boot/vmlinuz-6.18.62-desos'
        actual.unlink()
        actual.symlink_to(self.m.root / 'boot/vmlinuz-6.18.62-desos')
        self.assertEqual(self.m.json('rollback', '1')[1]['code'], 'no-desos-kernel')
        self.assertEqual(self.m.snapshot_ids(), [1])
        self.assertEqual(self.m.json('grub-refresh')[0], 0)
        self.assertNotIn('menuentry ', (self.state / 'grub/native-snapshots.cfg').read_text())
        undo.write_env(self.m.esp / 'desos-undo/env', {'undo_tries': '3', 'undo_good': '1'})
        script = (self.m.root / 'boot/grub/grub.cfg').read_text()
        env = Grub(self.m).boot(script, 'saved-entry')
        self.assertEqual((env['desos_undo_action'], env['timeout']), ('menu', '-1'))
        self.assertEqual(env['default'], 'saved-entry')

    def test_unsafe_or_different_snapshot_home_is_never_restored(self):
        tree = self.m.top / '@snapshots/1/snapshot'
        self.m.write('etc/keep-current', 'current')
        (tree / 'home').mkdir(exist_ok=True)
        file = tree / 'home/personal'
        file.write_text('older file')
        self.assertEqual(self.m.json('rollback', '1')[1]['code'], 'layout-unsupported')
        self.assertNotIn('desos-undo-heal', undo.grub_snapshots(self.m.host, self.cfg, self.found.uuid))
        file.unlink()
        (tree / 'etc/fstab').write_text(f'UUID={self.found.uuid} /home btrfs defaults,subvol=/@alt-home 0 0\n')
        self.assertEqual(self.m.json('rollback', '1')[1]['code'], 'layout-unsupported')
        self.assertEqual((self.m.root / 'etc/keep-current').read_text(), 'current')

    def test_real_graphical_session_required_even_for_now_or_old_config(self):
        self.m.write('etc/desos-undo.conf', '[boot]\nrequire_session=no\n')
        for key, bad in [('system', 'starting'), ('greetd-enabled', 'disabled'),
                         ('default', 'rescue.target'), ('default', ''), ('sessions', '')]:
            with self.subTest(key=key), mock.patch.dict(self.m.systemd, {key: bad}):
                self.assertEqual(self.m.json('boot-good', '--now')[1]['code'], 'not-ready')
        props = 'Active=yes\nRemote=no\nSeat=seat0\nService=greetd\nScope=session-1.scope'
        for old, bad in [('yes', 'no'), ('Remote=no', 'Remote=yes'), ('greetd', 'login'), ('seat0', 'seat1')]:
            with self.subTest(old=old), mock.patch.dict(self.m.systemd, {'session-properties': props.replace(old, bad)}):
                self.assertEqual(self.m.json('boot-good')[1]['code'], 'not-ready')
        exe = self.m.root / 'proc/711/exe'
        exe.unlink()
        exe.symlink_to('/usr/bin/agreety')
        self.assertEqual(self.m.json('boot-good')[1]['code'], 'not-ready')
        exe.unlink()
        exe.symlink_to('/usr/lib/des-ui/previous/des-ui')
        self.assertEqual(self.m.json('boot-good')[1]['code'], 'not-ready')
        exe.unlink()
        exe.symlink_to('/usr/bin/des-ui')
        self.m.write('proc/710/cmdline', 'des-comp\0--backend\0winit\0')
        self.assertEqual(self.m.json('boot-good')[1]['code'], 'not-ready')
        self.assertEqual(undo.read_json(self.state / 'good.json')['id'], 1)

    def test_unrelated_failed_unit_does_not_count_a_healthy_desktop_as_broken(self):
        script = self.m.install_grub_cfg()
        grub = Grub(self.m)
        with mock.patch.dict(self.m.systemd, {'system': 'degraded'}):
            for _ in range(4):
                self.assertEqual(grub.boot(script)['desos_undo_action'], 'count')
                self.assertTrue(self.m.json('boot-good')[1]['ok'])
            with mock.patch.dict(self.m.systemd, {'active': 'failed'}):
                self.assertEqual(self.m.json('boot-good')[1]['code'], 'not-ready')

    def test_greeter_shell_exiting_between_samples_and_foreign_boot(self):
        def replace_shell(seconds):
            self.m.clock += seconds
            (self.m.root / 'proc/711').rename(self.m.root / 'proc/712')
            self.m.write('sys/fs/cgroup/user.slice/user-110.slice/session-1.scope/cgroup.procs', '710\n712\n')
        with mock.patch.object(self.m, 'sleep', replace_shell):
            self.assertEqual(self.m.json('boot-good')[1]['code'], 'not-ready')
        self.assertEqual(self.m.json('boot-good')[0], 0)
        host = self.m.new_host()
        host.release = '7.0.0-12-generic'
        with mock.patch.object(self.m, 'new_host', return_value=host):
            self.assertEqual(self.m.json('boot-good', '--now')[1]['code'], 'no-desos-kernel')
        self.m.boot_from('/@', 'systemd.unit=rescue.target')
        self.assertEqual(self.m.json('boot-good', '--now')[1]['code'], 'not-ready')


class InstalledBootMenu(TestCase):
    def setUp(self):
        self.m = Machine()
        self.addCleanup(self.m.close)
        self.uuid = self.m.mounts['/']['uuid']
        self.release = self.m.host.release
        self.menu = self.m.root / 'boot/grub/grub.cfg'
        self.m.write('boot/vmlinuz-6.18.41-desos', 'second native')
        self.m.write('boot/initrd.img-6.18.41-desos', 'older initrd')

    def check_grub_syntax(self):
        import shutil
        import subprocess
        checker = shutil.which('grub-script-check')
        if checker:
            subprocess.run([checker, self.menu], check=True, capture_output=True)

    def test_staged_root_replaces_foreign_normal_default_preserving_previous_root(self):
        legacy = self.m.install_grub_cfg() + '\nmenuentry ubuntu {\n linux /@/boot/vmlinuz-7.0.0-12-generic\n}\n'
        self.menu.write_text(legacy)
        self.assertEqual(self.m.json('snapshot', '--reason', 'legacy')[0], 0)
        result = self.m.json('rollback', '1')[1]['data']['rollback']
        text = self.menu.read_text()
        self.assertIn('set default="desos-system-' + self.release + '"', text)
        self.assertNotIn('generic', text)
        self.assertIn('linux /@/boot/vmlinuz-%s root=UUID=%s ro rootflags=subvol=@' % (self.release, self.uuid), text)
        self.assertIn('initrd /@/boot/initrd.img-6.18.41-desos', text)
        self.assertIn('mode=grub-counted', text)
        self.assertIn('source "${desos_undo_state}/native-snapshots.cfg"', text)
        self.assertEqual(result['undo'], 2)
        self.assertEqual((self.m.top / '@snapshots/1/snapshot/boot/grub/grub.cfg').read_text(), legacy)
        self.assertEqual((self.m.top / '@snapshots/2/snapshot/boot/grub/grub.cfg').read_text(), legacy)
        self.check_grub_syntax()
        self.assertFalse(undo.ensure_desos_boot_menu(self.m.root, self.uuid, subvolume='@')['changed'])

    def test_ext4_menu_has_native_pair_and_uuid_and_is_idempotent(self):
        self.menu.unlink(missing_ok=True)
        result = undo.ensure_desos_boot_menu(self.m.root, self.uuid)
        self.assertEqual(result, {'changed': True, 'kernels': [self.release, '6.18.41-desos']})
        self.check_grub_syntax()
        text = self.menu.read_text()
        self.assertIn('insmod ext2', text)
        self.assertIn('linux /boot/vmlinuz-%s root=UUID=%s ro' % (self.release, self.uuid), text)
        self.assertNotIn('rootflags=', text)
        self.assertNotIn('generic', text)
        self.assertFalse(undo.ensure_desos_boot_menu(self.m.root, self.uuid)['changed'])
        self.m.write('boot/initrd.img-' + self.release, '')
        self.assertEqual(undo.ensure_desos_boot_menu(self.m.root, self.uuid)['kernels'], ['6.18.41-desos'])

    def test_legacy_hook_cannot_replace_the_restored_bootloaders_snapshot_source(self):
        self.m.install_grub_cfg()
        self.m.json('boot-good')
        self.m.json('rollback', '1')
        shared = self.m.top / '@snapshots/.desos-undo/grub'
        legacy = shared / 'snapshots.cfg'
        native = shared / 'native-snapshots.cfg'
        self.assertEqual(native.read_bytes(), legacy.read_bytes())
        legacy.write_text("menuentry 'Obsolete' {\n linux /boot/vmlinuz-9.0-generic\n}\n")
        grub = Grub(self.m)
        grub.boot(self.menu.read_text())
        self.assertEqual(grub.sourced, [native])
        self.assertIn('vmlinuz-' + self.release, native.read_text())
        self.assertNotIn('generic', native.read_text())

    def test_healthy_stock_native_menu_is_left_byte_for_byte(self):
        text = ('set default="gnulinux-simple-%s"\n### BEGIN /etc/grub.d/10_linux ###\n' % self.uuid)
        for release, ident in [(self.release, 'gnulinux-simple-' + self.uuid), ('6.18.41-desos', 'old-native')]:
            text += ("menuentry 'DesOS native' $menuentry_id_option '%s' {\n" % ident
                     + '  linux /boot/vmlinuz-%s root=UUID=%s ro\n' % (release, self.uuid)
                     + '  initrd /boot/initrd.img-%s\n}\n' % release)
        text += "menuentry 'Firmware settings' { fwsetup }\n"
        self.menu.write_text(text)
        self.assertFalse(undo.ensure_desos_boot_menu(self.m.root, self.uuid)['changed'])
        self.assertEqual(self.menu.read_text(), text)
        self.menu.write_text(text.replace('root=UUID=' + self.uuid, 'root=UUID=bad'))
        self.assertTrue(undo.ensure_desos_boot_menu(self.m.root, self.uuid)['changed'])

    def test_refuses_invalid_layout_or_inputs_before_writing(self):
        self.menu.write_text('old')
        for args in [(self.uuid, '../other'), ('not-a-uuid', None)]:
            with self.assertRaises(undo.UndoError):
                undo.ensure_desos_boot_menu(self.m.root, args[0], subvolume=args[1])
        self.assertEqual(self.menu.read_text(), 'old')
        external = self.m.base / 'not-grub'
        external.write_text('untouched')
        self.menu.unlink()
        self.menu.symlink_to(external)
        with self.assertRaises(undo.UndoError):
            undo.ensure_desos_boot_menu(self.m.root, self.uuid)
        self.assertEqual(external.read_text(), 'untouched')
