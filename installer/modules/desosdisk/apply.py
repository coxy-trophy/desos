"""Writing a plan to a disk, and what the later Calamares jobs are told about it.

The commands are built as lists first (commands()), so the disk job can run
them against its exclusive mapping and report progress. Nothing here decides the layout: that is plan.py.
"""
from plan import PlanError

# Calamares' file system names (plan.py) to the tool that makes each.
MAKE = {
    "fat32": lambda dev, label: ["mkfs.fat", "-F", "32", "-n", label[:11].upper(), dev],
    "btrfs": lambda dev, label: ["mkfs.btrfs", "-f", "-L", label, dev],
    "ext4": lambda dev, label: ["mkfs.ext4", "-F", "-q", "-L", label, dev],
    "linuxswap": lambda dev, label: ["mkswap", "-L", label, dev],
}


def partition_path(disk, number):
    """/dev/sda + 1 -> /dev/sda1; /dev/nvme0n1 + 1 -> /dev/nvme0n1p1 (the kernel's names)."""
    return f"{disk}{'p' if disk[-1].isdigit() else ''}{number}"


def refuse_unsafe(disk, sequence, probed):
    """The disk must be one the probe offered as usable: never the live USB,
    never a read-only or too-small disk, never a name typed elsewhere."""
    match = [d for d in probed if d["path"] == disk]
    if not match:
        raise PlanError(f"{disk} is not a disk this installer found")
    if not match[0]["usable"]:
        raise PlanError(f"{disk} cannot be used: {match[0]['why_not']}")
    if not sequence or match[0]["sequence"] != sequence:
        raise PlanError("The selected disk was disconnected or changed. Restart the installer and select it again.")
    return match[0]


def commands(disk, parts, script):
    """Partition and format the job's private mapping of the confirmed disk.

    sfdisk checks for a busy device and wipes colliding disk/partition
    signatures as part of writing the new GPT. Every command must succeed.
    """
    steps = [(["sfdisk", "--wipe", "always", "--wipe-partitions", "always", disk], script),
             (["udevadm", "settle"], None)]
    for number, part in enumerate(parts, start=1):
        if part.filesystem:
            steps.append((MAKE[part.filesystem](partition_path(disk, number), part.label), None))
    steps.append((["udevadm", "settle"], None))
    return steps


def global_partitions(disk, parts, uuid_of):
    """The partitions as Calamares' partition module would describe them, for
    the mount, fstab, bootloader and grubcfg jobs. `uuid_of(device)` reads a
    file system UUID (blkid)."""
    described = []
    for number, part in enumerate(parts, start=1):
        if not part.filesystem:
            continue  # the BIOS boot partition has nothing to mount
        device = partition_path(disk, number)
        described.append({
            "device": device,
            "fs": part.filesystem,
            "fsName": part.filesystem,
            "mountPoint": part.mount_point,
            "uuid": uuid_of(device),
            "partlabel": part.label,
            "parttype": part.type_guid,
            "claimed": True,     # ours: fstab lists it, grubcfg uses swap for resume=
            "features": {},
        })
    return described


def boot_loader(disk, firmware):
    """Calamares' bootLoader entry: where GRUB goes on a BIOS machine.
    On UEFI the bootloader job installs to efiSystemPartition instead."""
    return {"installPath": disk if firmware == "bios" else None}
