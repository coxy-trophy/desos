"""The DesOS disk plan (installer/modules/desosdisk/plan.py)."""
import ctypes
import importlib
import json
import os
import stat
from copy import deepcopy
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path
import sys
import unittest

# The modules import each other by name, as Calamares runs them from their folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer/modules/desosdisk"))
plan = importlib.import_module("plan")
probe = importlib.import_module("probe")
apply = importlib.import_module("apply")
target = importlib.import_module("target")
GiB, MiB = plan.GiB, plan.MiB

# The first real install: a 238.5 GiB SATA SSD, 12 GiB of RAM, UEFI.
LAPTOP = 256060514304
RAM = 12 * GiB - 517 * MiB


def roles(parts):
    return [part.role for part in parts]


class PlanTests(unittest.TestCase):
    def check_contiguous(self, parts, disk):
        first, end = plan.usable(disk)
        self.assertEqual(parts[0].start, first)
        for a, b in zip(parts, parts[1:]):
            self.assertEqual(a.start + a.size, b.start)
        self.assertLessEqual(parts[-1].start + parts[-1].size, end)
        self.assertEqual(parts[-1].start + parts[-1].size, end)  # nothing wasted
        for part in parts:
            self.assertEqual(part.start % MiB, 0)
            self.assertEqual(part.size % MiB, 0)

    def test_default_is_efi_and_one_btrfs_root(self):
        parts = plan.plan(LAPTOP, RAM, "efi", plan.Choices())
        self.assertEqual(roles(parts), ["efi", "root"])
        efi, root = parts
        self.assertEqual((efi.size, efi.filesystem, efi.mount_point), (512 * MiB, "fat32", "/boot/efi"))
        self.assertEqual((root.filesystem, root.mount_point), ("btrfs", "/"))
        self.check_contiguous(parts, LAPTOP)

    def test_bios_gets_a_bios_boot_partition_instead_of_efi(self):
        parts = plan.plan(LAPTOP, RAM, "bios", plan.Choices(filesystem="ext4"))
        self.assertEqual(roles(parts), ["bios", "root"])
        self.assertEqual((parts[0].size, parts[0].filesystem, parts[0].mount_point), (MiB, "", ""))
        self.check_contiguous(parts, LAPTOP)

    def test_swap_sizes(self):
        self.assertEqual(plan.swap_size("none", RAM), 0)
        self.assertEqual(plan.swap_size("small", RAM), 4 * GiB)
        self.assertEqual(plan.swap_size("small", 2 * GiB), 2 * GiB)
        # Hibernation: RAM, rounded up to whole GiB.
        self.assertEqual(plan.swap_size("suspend", RAM), 12 * GiB)
        parts = plan.plan(LAPTOP, RAM, "efi", plan.Choices(swap="suspend"))
        self.assertEqual(roles(parts), ["efi", "swap", "root"])
        self.assertEqual((parts[1].size, parts[1].filesystem, parts[1].mount_point), (12 * GiB, "linuxswap", ""))
        self.check_contiguous(parts, LAPTOP)

    def test_separate_home_takes_the_chosen_size_at_the_end(self):
        parts = plan.plan(LAPTOP, RAM, "efi", plan.Choices(filesystem="ext4", swap="small", home_bytes=140 * GiB))
        self.assertEqual(roles(parts), ["efi", "swap", "root", "home"])
        home = parts[-1]
        self.assertEqual((home.size, home.filesystem, home.mount_point), (140 * GiB, "ext4", "/home"))
        self.check_contiguous(parts, LAPTOP)

    def test_the_slider_maximum_leaves_desos_its_minimum(self):
        biggest = plan.largest_home(LAPTOP, RAM, "efi", "suspend")
        parts = plan.plan(LAPTOP, RAM, "efi", plan.Choices(swap="suspend", home_bytes=biggest))
        self.assertGreaterEqual(parts[2].size, plan.MIN_ROOT)
        with self.assertRaises(plan.PlanError):
            plan.plan(LAPTOP, RAM, "efi", plan.Choices(swap="suspend", home_bytes=biggest + 2 * GiB))

    def test_too_small_disks_and_homes_are_refused_with_a_reason(self):
        with self.assertRaisesRegex(plan.PlanError, "at least"):
            plan.plan(12 * GiB, RAM, "efi", plan.Choices())
        with self.assertRaisesRegex(plan.PlanError, "/home needs at least 20 GB"):
            plan.plan(LAPTOP, RAM, "efi", plan.Choices(home_bytes=10 * GiB))
        # 16 GiB of root plus EFI fits a 20 GiB disk; with RAM-sized swap it no longer does.
        plan.plan(20 * GiB, RAM, "efi", plan.Choices())
        with self.assertRaises(plan.PlanError):
            plan.plan(20 * GiB, RAM, "efi", plan.Choices(swap="suspend"))

    def test_unknown_choices_are_refused(self):
        for bad in (plan.Choices(filesystem="xfs"), plan.Choices(swap="file"), plan.Choices(home_bytes=GiB + 1)):
            with self.assertRaises(plan.PlanError):
                plan.plan(LAPTOP, RAM, "efi", bad)
        with self.assertRaises(plan.PlanError):
            plan.plan(LAPTOP, RAM, "uboot", plan.Choices())

    def test_sfdisk_script_is_a_new_gpt_in_sectors(self):
        parts = plan.plan(LAPTOP, RAM, "efi", plan.Choices(swap="small"))
        script = plan.sfdisk_script(parts)
        lines = script.splitlines()
        self.assertEqual(lines[:2], ["label: gpt", "unit: sectors"])
        self.assertEqual(lines[3], 'start=2048, size=1048576, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="EFI"')
        self.assertIn('type=0657FD6D-A4AB-43C4-84E5-0933C84B4F4F, name="swap"', lines[4])
        self.assertIn('type=4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709, name="DesOS"', lines[5])
        # 4096-byte sectors: same layout, counted in bigger sectors.
        big = plan.sfdisk_script(plan.plan(LAPTOP, RAM, "efi", plan.Choices(), sector=4096), sector=4096)
        self.assertIn("start=256, size=131072,", big)


def part(name, size, fstype="", label="", mounts=()):
    return {"name": name, "path": "/dev/" + name, "type": "part", "size": size, "ro": False, "rm": False,
            "fstype": fstype or None, "label": label or None, "mountpoints": list(mounts) or [None]}


# The laptop as Kali left it (msdos table, 3 partitions), the DesOS USB stick, zram.
LSBLK = {"blockdevices": [
    {"name": "sda", "path": "/dev/sda", "type": "disk", "size": LAPTOP, "ro": False, "rm": False,
     "disk-seq": 91, "tran": "sata", "model": "HFS256G39TND-N210A", "log-sec": 512, "pttype": "dos", "mountpoints": [None],
     "children": [part("sda1", 73873596416, "ext4"), part("sda5", 2898264064, "swap"),
                  part("sda6", 179307872256, "ext4")]},
    {"name": "sdb", "path": "/dev/sdb", "type": "disk", "size": 125 * 10 ** 9, "ro": False, "rm": True,
     "tran": "usb", "model": "ProductCode", "log-sec": 512, "pttype": "gpt", "mountpoints": [None],
     "children": [part("sdb1", 2960074752, "iso9660", "DesOS 0.1", ["/cdrom"])]},
    {"name": "zram0", "path": "/dev/zram0", "type": "disk", "size": 4 * GiB, "ro": False, "rm": False,
     "mountpoints": ["[SWAP]"]},
    {"name": "sdc", "path": "/dev/sdc", "type": "disk", "size": 8 * GiB, "ro": False, "rm": True,
     "tran": "usb", "model": "Cruzer", "log-sec": 512, "pttype": None, "mountpoints": [None]},
]}
OS_PROBER = "/dev/sda1:Kali GNU/Linux Rolling:Kali:linux\n"


class ProbeTests(unittest.TestCase):
    def test_disks_are_offered_with_what_is_on_them(self):
        found = probe.disks(LSBLK, probe.systems(OS_PROBER))
        self.assertEqual([d["path"] for d in found], ["/dev/sda", "/dev/sdb", "/dev/sdc"])
        laptop, stick, small = found
        self.assertTrue(laptop["usable"])
        self.assertEqual(laptop["sequence"], "91")
        self.assertEqual(laptop["systems"], ["Kali GNU/Linux Rolling"])
        self.assertEqual([p["path"] for p in laptop["partitions"]], ["/dev/sda1", "/dev/sda5", "/dev/sda6"])
        self.assertEqual(probe.describe(laptop), "sda · 256.1 GB · HFS256G39TND-N210A · Kali GNU/Linux Rolling found")
        # The stick the live system runs from is shown, never offered.
        self.assertFalse(stick["usable"])
        self.assertEqual(stick["why_not"], "the DesOS USB, in use")
        self.assertFalse(small["usable"])
        self.assertIn("smaller than", probe.describe(small))
        self.assertTrue(small["empty"])

    def test_active_mounts_swap_stacked_devices_and_incomplete_inventory_are_ineligible(self):
        for change in ({"mountpoints": ["/mnt/data"]}, {"mountpoints": ["[SWAP]"]},
                       {"type": "crypt"}, {"type": "raid1"}, {"type": "lvm"}):
            with self.subTest(change=change):
                raw = deepcopy(LSBLK)
                raw["blockdevices"][0]["children"][0].update(change)
                disk = next(d for d in probe.disks(raw) if d["path"] == "/dev/sda")
                self.assertFalse(disk["usable"])
        raw = deepcopy(LSBLK)
        del raw["blockdevices"][0]["mountpoints"]
        self.assertFalse(next(d for d in probe.disks(raw) if d["path"] == "/dev/sda")["usable"])

    def test_os_prober_lines_and_efi_entries(self):
        found = probe.systems("/dev/nvme0n1p1@/EFI/Microsoft/Boot/bootmgfw.efi:Windows Boot Manager:Windows:efi\n"
                              "garbage\n/dev/sda2::Debian:linux\n")
        self.assertEqual(found, {"/dev/nvme0n1p1": "Windows Boot Manager", "/dev/sda2": "Debian"})

    def test_memory_from_meminfo(self):
        self.assertEqual(probe.memory_bytes("MemFree: 1 kB\nMemTotal:  11829508 kB\n"), 11829508 * 1024)
        with self.assertRaises(ValueError):
            probe.memory_bytes("MemFree: 1 kB\n")


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.probed = probe.disks(LSBLK, probe.systems(OS_PROBER))
        self.parts = plan.plan(LAPTOP, RAM, "efi", plan.Choices(filesystem="ext4", swap="small", home_bytes=100 * GiB))

    def test_partition_names_follow_the_kernel(self):
        self.assertEqual(apply.partition_path("/dev/sda", 3), "/dev/sda3")
        self.assertEqual(apply.partition_path("/dev/nvme0n1", 1), "/dev/nvme0n1p1")
        self.assertEqual(apply.partition_path("/dev/mmcblk0", 2), "/dev/mmcblk0p2")

    def test_only_a_usable_probed_disk_is_written(self):
        self.assertEqual(apply.refuse_unsafe("/dev/sda", "91", self.probed)["path"], "/dev/sda")
        with self.assertRaisesRegex(plan.PlanError, "DesOS USB"):
            apply.refuse_unsafe("/dev/sdb", "", self.probed)
        with self.assertRaisesRegex(plan.PlanError, "not a disk this installer found"):
            apply.refuse_unsafe("/dev/sdz", "", self.probed)

    def test_changed_or_missing_disk_generation_is_refused(self):
        for sequence in ("", "90", 91, None):
            with self.subTest(sequence=sequence), self.assertRaises(plan.PlanError):
                apply.refuse_unsafe("/dev/sda", sequence, self.probed)
        changed = deepcopy(LSBLK)
        changed["blockdevices"][0]["disk-seq"] = 92  # same disk node, model and size
        with self.assertRaisesRegex(plan.PlanError, "changed"):
            apply.refuse_unsafe("/dev/sda", "91", probe.disks(changed))
        del changed["blockdevices"][0]["disk-seq"]
        self.assertFalse(next(d for d in probe.disks(changed) if d["path"] == "/dev/sda")["usable"])

    def test_commands_format_only_the_private_mapping(self):
        script = plan.sfdisk_script(self.parts)
        steps = apply.commands("/dev/loop7", self.parts, script)
        self.assertEqual(steps[0], (["sfdisk", "--wipe", "always", "--wipe-partitions", "always", "/dev/loop7"], script))
        self.assertEqual([cmd[-1] for cmd, _ in steps if cmd[0].startswith(("mkfs", "mkswap"))],
                         ["/dev/loop7p1", "/dev/loop7p2", "/dev/loop7p3", "/dev/loop7p4"])
        self.assertNotIn("swapoff", {cmd[0] for cmd, _ in steps})
        self.assertNotIn("umount", {cmd[0] for cmd, _ in steps})

    def test_calamares_is_told_what_its_partition_module_would_say(self):
        described = apply.global_partitions("/dev/loop17", self.parts, lambda device: "UUID-" + device[-1])
        self.assertEqual([(d["device"], d["fs"], d["mountPoint"]) for d in described], [
            ("/dev/loop17p1", "fat32", "/boot/efi"), ("/dev/loop17p2", "linuxswap", ""),
            ("/dev/loop17p3", "ext4", "/"), ("/dev/loop17p4", "ext4", "/home")])
        for d in described:
            self.assertTrue(d["claimed"])  # fstab lists it; grubcfg takes swap for resume=
            self.assertEqual(d["fsName"], d["fs"])
            self.assertEqual(d["uuid"], "UUID-" + d["device"][-1])
        bios = plan.plan(LAPTOP, RAM, "bios", plan.Choices())
        self.assertEqual([d["device"] for d in apply.global_partitions("/dev/loop17", bios, str)], ["/dev/loop17p2"])
        self.assertEqual(apply.boot_loader("/dev/sda", "bios"), {"installPath": "/dev/sda"})
        self.assertEqual(apply.boot_loader("/dev/sda", "efi"), {"installPath": None})


class ClaimTests(unittest.TestCase):
    def test_checks_the_open_handle_and_releases_it_if_the_path_was_reused(self):
        disk = probe.disks(LSBLK)[0]
        with patch.object(target.os, "open", return_value=99) as opened, \
             patch.object(target.os, "close") as closed, \
             patch.object(target.os, "fstat", return_value=SimpleNamespace(st_mode=stat.S_IFBLK)), \
             patch.object(target, "number", return_value=92) as queried:
            with self.assertRaisesRegex(plan.PlanError, "changed"), target.claim(disk):
                self.fail("replaced device claimed")
            self.assertTrue(opened.call_args.args[1] & os.O_EXCL)
            queried.assert_called_once_with(99, target.BLKGETDISKSEQ, "Q")
            closed.assert_called_once_with(99)

    def test_busy_or_different_geometry_never_yields_a_writable_target(self):
        disk = probe.disks(LSBLK)[0]
        with patch.object(target.os, "open", side_effect=OSError(16, "busy")):
            with self.assertRaisesRegex(plan.PlanError, "busy"), target.claim(disk):
                self.fail("busy disk claimed")
        with patch.object(target.os, "open", return_value=99), patch.object(target.os, "close"), \
             patch.object(target.os, "fstat", return_value=SimpleNamespace(st_mode=stat.S_IFBLK)), \
             patch.object(target, "number", side_effect=[91, 1024]):
            with self.assertRaisesRegex(plan.PlanError, "geometry"), target.claim(disk):
                self.fail("changed geometry accepted")

    def test_mapping_binds_verified_file_descriptor_and_autoclears(self):
        bound = []
        def ioctl(fd, request, data=None):
            if request == target.LOOP_CTL_GET_FREE:
                return 27
            self.assertEqual((fd, request), (51, target.LOOP_CONFIGURE))
            bound.append(target.LoopConfig.from_buffer_copy(data))
        with patch.object(target.os, "open", side_effect=[50, 51]) as opened, \
             patch.object(target.os, "close") as closed, patch.object(target.os, "fsync"), \
             patch.object(target.fcntl, "ioctl", side_effect=ioctl):
            with target.mapping(19, 4096) as binding:
                self.assertEqual(binding, ("/dev/loop27", 51))
            self.assertEqual([call.args[0] for call in opened.call_args_list], ["/dev/loop-control", "/dev/loop27"])
            self.assertEqual((bound[0].fd, bound[0].block_size), (19, 4096))
            self.assertEqual(bound[0].info.flags, target.LO_FLAGS_AUTOCLEAR | target.LO_FLAGS_PARTSCAN)
            self.assertEqual(ctypes.sizeof(bound[0]), 304)
            self.assertEqual([call.args[0] for call in closed.call_args_list], [51, 50])

    def test_update_disk_id_checks_the_alias_opened_and_handles_disks_without_serial(self):
        directory = Mock()
        alias = Path("/dev/disk/by-id/virtio-disk-one")
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_rdev=12)), \
             patch.object(target.os, "fstat", return_value=SimpleNamespace(st_rdev=12)), \
             patch.object(target.os, "open", return_value=31), patch.object(target.os, "close") as close, \
             patch.object(target, "number", side_effect=[100, 101]):
            directory.iterdir.return_value = [alias]
            self.assertEqual(target.hardware_id(20, "100", directory), str(alias))
            self.assertEqual(target.hardware_id(20, "100", directory), "")
            self.assertEqual(close.call_count, 2)
            directory.iterdir.side_effect = FileNotFoundError()
            self.assertEqual(target.hardware_id(20, "100", directory), "")

    def test_lease_release_rescans_physical_disk_and_closes_both_handles_on_failure(self):
        events = []
        def close(fd):
            events.append(("close", fd))
        def rescan(fd):
            events.append(("rescan", fd))
            raise OSError("detached")
        with patch.object(target.os, "fsync", side_effect=lambda fd: events.append(("sync", fd))), \
             patch.object(target.os, "close", side_effect=close), patch.object(target, "rescan", side_effect=rescan):
            with self.assertRaisesRegex(OSError, "detached"):
                target.release({"disk": 17, "loop": 23})
        self.assertEqual(events, [("sync", 23), ("close", 23), ("rescan", 17), ("close", 17)])


class InstallerJobTests(unittest.TestCase):
    def setUp(self):
        self.cal = SimpleNamespace(globalstorage=Mock(), job=Mock(), utils=Mock())
        spec = importlib.util.spec_from_file_location("desos_disk_job", Path(probe.__file__).with_name("main.py"))
        self.job = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, libcalamares=self.cal), patch.object(sys, "path", sys.path.copy()):
            spec.loader.exec_module(self.job)
        self.raw = deepcopy(LSBLK)
        self.picked = {"mode": "erase", "disk": "/dev/sda", "sequence": "91", "filesystem": "ext4"}
        self.confirm = self.enterContext(patch.object(self.job, "confirm"))
        self.runner = self.enterContext(patch.object(self.job, "runner"))
        self.enterContext(patch.object(self.job, "choice", return_value=self.picked))
        self.enterContext(patch.object(self.job.subprocess, "run", side_effect=lambda *a, **kw:
                                      SimpleNamespace(stdout=json.dumps(self.raw))))
        self.enterContext(patch.object(self.job.probe, "firmware", return_value="efi"))
        self.claim = self.enterContext(patch.object(target, "claim", side_effect=lambda d: nullcontext(99)))
        self.enterContext(patch.object(target, "mapping", side_effect=lambda *a: nullcontext(("/dev/loop47", 101))))
        self.check = self.enterContext(patch.object(target, "check_attachment"))
        self.keep = self.enterContext(patch.object(target, "keep", return_value={"disk": 75, "loop": 76}))
        self.enterContext(patch.object(target, "hardware_id", return_value="/dev/disk/by-id/wwn-test"))
        self.rescan = self.enterContext(patch.object(target, "rescan"))
        self.uuid = self.enterContext(patch.object(self.job, "uuid_of", side_effect=lambda d: "UUID-" + d[-1]))

    def test_changed_device_and_new_mount_prevent_all_writes(self):
        self.raw["blockdevices"][0]["disk-seq"] = 92
        self.assertIn("changed", self.job.run()[1])
        self.raw["blockdevices"][0]["disk-seq"] = 91
        self.raw["blockdevices"][0]["children"][0]["mountpoints"] = ["[SWAP]"]
        self.assertIn("in use", self.job.run()[1])
        self.claim.assert_not_called()
        self.runner.assert_not_called()

    def test_last_confirmation_cannot_authorize_a_different_saved_choice(self):
        # A fresh disk-page write may arrive while the final dialog is open.
        # The dialog and subsequent claim use the same captured target.
        def changed_on_disk(disk, parts):
            self.assertEqual((disk["path"], disk["sequence"]), ("/dev/sda", "91"))
            self.picked.update(disk="/dev/sdb", sequence="92", filesystem="btrfs")
        self.confirm.side_effect = changed_on_disk
        self.assertIsNone(self.job.run())
        self.assertEqual(self.claim.call_args.args[0]["sequence"], "91")

    def test_cancelled_final_confirmation_never_claims_or_writes(self):
        self.confirm.side_effect = plan.PlanError("Disk erasure was not confirmed")
        self.assertIn("not confirmed", self.job.run()[1])
        self.runner.assert_not_called()
        self.claim.assert_not_called()

    def test_live_claim_rejection_or_command_error_stops_the_job(self):
        self.claim.side_effect = plan.PlanError("busy")
        self.assertIn("busy", self.job.run()[1])
        self.runner.assert_not_called()
        self.claim.side_effect = lambda d: nullcontext(99)
        self.runner.side_effect = OSError("simulated write error")
        self.assertIsNotNone(self.job.run())
        self.runner.assert_called_once()
        self.rescan.assert_not_called()

    def test_media_generation_change_between_formatters_stops_the_next_write(self):
        self.check.side_effect = [None, None, plan.PlanError("media changed")]
        self.assertIn("media changed", self.job.run()[1])
        self.assertEqual([call.args[0][0] for call in self.runner.call_args_list], ["sfdisk", "udevadm"])
        self.rescan.assert_not_called()

    def test_mismatched_physical_partition_does_not_reach_the_mount_job(self):
        self.uuid.side_effect = lambda device: "old" if "/by-diskseq/" in device else "new"
        self.assertIn("do not match", self.job.run()[1])
        self.assertNotIn("partitions", [call.args[0] for call in self.cal.globalstorage.insert.call_args_list])

    def test_confirmed_job_keeps_mount_and_bootloader_on_the_held_disk(self):
        self.assertIsNone(self.job.run())
        self.rescan.assert_called_once_with(99)
        values = {call.args[0]: call.args[1] for call in self.cal.globalstorage.insert.call_args_list}
        self.assertEqual([p["device"] for p in values["partitions"]],
                         ["/dev/loop47p1", "/dev/loop47p2"])
        self.keep.assert_called_once_with(99, 101)
        self.assertEqual(values["desosDiskLease"], {"disk": 75, "loop": 76})
        self.assertEqual(values["desosGrubDevices"], {"disk": "/dev/disk/by-id/wwn-test", "esp": "/dev/disk/by-uuid/UUID-1"})
        self.assertEqual(values["bootLoader"]["installPath"], None)
        self.assertEqual([p["uuid"] for p in values["partitions"]], ["UUID-1", "UUID-2"])
        for call in self.runner.call_args_list:
            argv, _ = call.args
            if argv[0] != "udevadm":
                self.assertTrue(argv[-1].startswith("/dev/loop47"))

    def test_bios_current_install_uses_mapping_and_subsequent_updates_use_persistent_id(self):
        with patch.object(self.job.probe, "firmware", return_value="bios"):
            self.assertIsNone(self.job.run())
        values = dict(call.args for call in self.cal.globalstorage.insert.call_args_list)
        self.assertEqual(values["bootLoader"], {"installPath": "/dev/loop47"})
        self.assertEqual(values["desosGrubDevices"], {"disk": "/dev/disk/by-id/wwn-test", "esp": ""})


if __name__ == "__main__":
    unittest.main()
