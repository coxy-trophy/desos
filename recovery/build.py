#!/usr/bin/python3
"""Build a standalone amd64 DesOS recovery ISO without mounting a disk or using root."""
import argparse
import gzip
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'image'))
import component_repo
import iso_recipe
import publish_channel

ARCHIVE_KEY = '/usr/share/keyrings/desos-archive-keyring.asc'
ARCHIVE_FINGERPRINT = 'CDBC1835BA4F06D5F0BD4A9000B6AE1830FF9F59'
DRIVERS = ('btrfs', 'ext4', 'virtio_pci', 'virtio_blk', 'virtio_scsi', 'ata_piix',
           'ahci', 'nvme', 'vmd', 'sd_mod', 'sr_mod', 'usb_storage', 'uas',
           'xhci_pci', 'ehci_pci', 'ohci_pci', 'uhci_hcd', 'usbhid', 'hid_generic',
           'i8042', 'atkbd', 'mmc_block', 'sdhci_pci')


def run(*args, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


def copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def runtime(root):
    """Copy the declared rescue programs from the build system, never its configuration."""
    def binary(source, path):
        copy(source, root / path.lstrip('/'))
        libraries(source)

    def libraries(source):
        output = run('ldd', source, capture_output=True, text=True).stdout
        if 'not found' in output:
            raise ValueError(f'missing shared library for {source}')
        for name in re.findall(r'(?:=>\s+|^\s*)(/\S+)\s+\(', output, re.M):
            dest = root / name.lstrip('/')
            if not dest.exists():
                copy(name, dest)

    busy = '/usr/lib/initramfs-tools/bin/busybox'
    binary(busy, '/bin/busybox')
    for app in run(busy, '--list', capture_output=True, text=True).stdout.splitlines():
        if app != 'busybox':
            (root / 'bin' / app).symlink_to('busybox')
    for name in ('btrfs', 'blkid', 'lsblk', 'findmnt', 'modprobe', 'mount', 'umount', 'e2fsck'):
        path = shutil.which(name)
        if not path:
            raise ValueError(f'missing rescue program {name}')
        binary(path, '/sbin/' + name)
    executable = Path(sys.executable).resolve()
    binary(executable, '/usr/bin/' + executable.name)
    if executable.name != 'python3':
        (root / 'usr/bin/python3').symlink_to(executable.name)
    stdlib = Path(sysconfig.get_path('stdlib'))
    dest = root / 'usr/lib' / stdlib.name
    shutil.copytree(stdlib, dest, ignore=shutil.ignore_patterns(
        '__pycache__', 'site-packages', 'dist-packages', 'test', 'tests', 'idlelib',
        'tkinter', 'ensurepip', '_tkinter.*'))
    for ext in (dest / 'lib-dynload').glob('*.so'):
        libraries(ext)
    copy(HERE / 'init', root / 'init')
    copy(HERE / 'desos-rescue', root / 'sbin/desos-rescue')
    undo = HERE.parent / 'undo/rootfs/usr/lib/desos-undo'
    for name in ('desos_undo.py', 'grub_recovery_policy.py'):
        copy(undo / name, root / 'sbin' / name)
    for name in ('99-desos-kernels.cfg', 'select-upstream-kernel', 'grub-mkconfig_lib'):
        copy(HERE.parent / 'image/grub-policy' / name, root / 'sbin/grub-policy' / name)
    for dirname in ('dev', 'proc', 'sys', 'run', 'tmp'):
        (root / dirname).mkdir(exist_ok=True)


def kernel_payload(temp, root, stage, args):
    home = temp / 'keyring'
    home.mkdir(mode=0o700)
    component_repo.gpg_run(home, ['--import', str(args.key.resolve())])
    _, packages = publish_channel.verify_repository(args.repository, home, args.fingerprint.upper())
    matches = [archive for (name, version, arch), archive, entry in packages
               if name == 'linux-image-' + args.release and arch == 'amd64']
    if len(matches) != 1:
        raise ValueError('select a release with exactly one signed amd64 image package')
    extracted = temp / 'kernel'
    run('dpkg-deb', '-x', matches[0], extracted)
    kernel = extracted / 'boot' / ('vmlinuz-' + args.release)
    copy(kernel, stage / 'boot/vmlinuz')
    copy(kernel, root / 'rescue' / kernel.name)
    (root / 'rescue/release').write_text(args.release + '\n')
    modules = Path('lib/modules') / args.release
    run('depmod', '-b', extracted, args.release)
    selected = []
    for driver in DRIVERS:
        dep = subprocess.run(['modprobe', '-C', '/dev/null', '-d', str(extracted), '-S',
                              args.release, '--show-depends', driver], capture_output=True, text=True)
        if dep.returncode:
            if driver in ('btrfs', 'ext4'):
                raise ValueError('kernel lacks recovery support for ' + driver)
            continue
        selected.append(driver)
        for line in dep.stdout.splitlines():
            if line.startswith('insmod '):
                source = Path(line.split()[1])
                copy(source, root / modules / source.relative_to((extracted / modules).resolve()))
    for name in ('modules.builtin', 'modules.builtin.modinfo', 'modules.order'):
        source = extracted / modules / name
        if source.is_file():
            copy(source, root / modules / name)
    run('depmod', '-b', root, args.release)
    (root / 'rescue/drivers').write_text('\n'.join(selected) + '\n')


def build(args):
    if not re.fullmatch(r'[0-9][0-9A-Za-z.+_-]*-desos', args.release):
        raise ValueError('a versioned DesOS kernel is required')
    if not re.fullmatch(r'[A-Fa-f0-9]{40}', args.fingerprint):
        raise ValueError('an archive signing fingerprint is required')
    output = args.output.absolute()
    if os.path.lexists(output):
        raise ValueError('output already exists')
    with tempfile.TemporaryDirectory(prefix='.desos-rescue-', dir=output.parent) as tmp:
        temp = Path(tmp)
        root, stage = temp / 'initrd', temp / 'iso'
        runtime(root)
        kernel_payload(temp, root, stage, args)
        with tempfile.TemporaryFile() as archive:
            names = sorted(os.fsencode(p.relative_to(root)) for p in root.rglob('*'))
            run('cpio', '--null', '-o', '-H', 'newc', '--owner=0:0', '--quiet',
                cwd=root, input=b'\0'.join(names) + b'\0', stdout=archive)
            archive.seek(0)
            with gzip.GzipFile(filename=str(stage / 'boot/initrd.gz'), mode='wb', compresslevel=3, mtime=0) as compressed:
                shutil.copyfileobj(archive, compressed)
        copy(HERE / 'grub.cfg', stage / 'boot/grub/grub.cfg')
        iso = temp / 'rescue.iso'
        run('grub-mkrescue', '-o', iso, stage, '--mbr-force-bootable', '--', '-volid', 'DESOS_RESCUE')
        report = run('xorriso', '-indev', iso, '-report_el_torito', 'plain', '-report_system_area', 'plain',
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        iso_recipe.check_boot_report(report.stdout)
        with iso.open('rb') as f:
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
        os.link(iso, output)
        print(digest, output.name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', default=os.uname().release)
    parser.add_argument('--repository', type=Path, default=Path('/usr/share/desos/repository'))
    parser.add_argument('--key', type=Path, default=Path(ARCHIVE_KEY))
    parser.add_argument('--fingerprint', default=ARCHIVE_FINGERPRINT)
    parser.add_argument('output', type=Path)
    try:
        build(parser.parse_args())
    except (ValueError, OSError, subprocess.CalledProcessError, component_repo.RepoError) as error:
        sys.exit(f'DesOS recovery build failed: {error}')
