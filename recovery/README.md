# DesOS recovery media

The amd64 recovery ISO starts from its own DesOS kernel and initramfs. The installed root, network, package server and desktop can all be unavailable. Its kernel and storage modules come from the same package in the signed DesOS repository.

## Boot and recover

Use the firmware boot menu to start the ISO from removable media. Choose **DesOS recovery** for the keyboard and screen or **DesOS recovery on the serial console** for a serial terminal. At the prompt, run:

```sh
desos-rescue devices
desos-rescue inspect /dev/vda2
```

Use the root filesystem shown for your installation in place of the example device. Inspection uses a read-only mount with journal replay disabled. Match its UUID, size and filesystem before starting a repair. A write requires typing the complete filesystem UUID.

- **Btrfs** — inspection lists the snapshot numbers and bootable DesOS kernels. `desos-rescue restore /dev/vda2 1` restores snapshot 1 into the installed root, keeps the previous root as an undo point if available and leaves the separate home subvolume in place.
- **ext4 or Btrfs** — `desos-rescue repair-kernel /dev/vda2` reinstalls the medium's DesOS kernel when the matching version of the modules and initrd are already installed. This path supports the installer’s layout with the kernel stored on the root filesystem.

After a successful repair, remove the medium and run `reboot -f`. Firmware must still be able to start the disk's bootloader. Kernel repair cannot recreate missing files from a different release, a missing initrd, a damaged ESP or lost personal data. DesOS snapshots require Btrfs.

## Build on DesOS

Use an amd64 DesOS build machine with its signed component repository, Python 3.11 or later, a matching versioned DesOS kernel package, GnuPG, dpkg, kmod, initramfs-tools' busybox, btrfs-progs, util-linux, e2fsprogs, cpio, GRUB BIOS and amd64 EFI tools, xorriso and mtools. The output directory must exist and the output filename must be new. From the repository root run:

```sh
/usr/bin/python3 recovery/build.py DesOS-Recovery-amd64.iso
sha256sum DesOS-Recovery-amd64.iso
```

The builder uses the running DesOS kernel release by default. Use `--release` to choose another signed DesOS version. The public repository, archive key and expected fingerprint have separate inputs. The printed SHA-256 covers the finished ISO. Building the image and checking its BIOS and EFI boot catalogs requires no privileges.
