"""Confirm an exact disk plan and keep its device open across all install jobs."""
import json
import subprocess
import sys

import libcalamares

sys.path.insert(0, "/usr/lib/desos/calamares/modules/desosdisk")
import apply  # noqa: E402 (the folder above, as installed)
import plan  # noqa: E402
import probe  # noqa: E402
import target  # noqa: E402


CHOICE = "/run/desos-installer/choice.json"


def choice():
    """What the disk page chose (desosdisk.qml writes it; QML cannot write
    Calamares's global storage in 3.3.14)."""
    try:
        with open(CHOICE) as handle:
            picked = json.load(handle)
    except (OSError, ValueError):
        return {}
    return picked if isinstance(picked, dict) else {}


def pretty_name():
    picked = choice()
    if not picked.get("disk"):
        return "Prepare the disk"
    return f"Erase {picked['disk']} and set it up for DesOS"


def confirm(disk, parts):
    """The final confirmation names the exact immutable plan this job will use."""
    layout = ", ".join(f"{p.mount_point or p.role} ({p.filesystem or 'BIOS boot'}, {p.size / 1e9:.2f} GB)"
                       for p in parts)
    name = disk["model"] or "Disk"
    message = (f"Erase {name} ({disk['path']}, {disk['size'] / 1e9:.1f} GB) and install DesOS?\n\n"
               f"This will remove every existing partition on that disk.\n\nNew layout: {layout}")
    result = subprocess.run(["/usr/bin/zenity", "--question", "--no-markup", "--default-cancel",
                             "--title=Install DesOS", "--ok-label=Erase disk and install",
                             "--cancel-label=Cancel installation", "--text", message])
    if result.returncode:
        raise plan.PlanError("Disk erasure was not confirmed. Installation stopped before writing.")


def runner(argv, stdin):
    libcalamares.utils.debug("desosdisk: " + " ".join(argv))
    subprocess.run(argv, input=stdin, text=True, check=True, capture_output=True)


def uuid_of(device):
    uuid = subprocess.run(["blkid", "-p", "-s", "UUID", "-o", "value", device],
                          capture_output=True, text=True, check=True).stdout.strip()
    if not uuid:
        raise plan.PlanError(f"The formatted filesystem on {device} has no UUID.")
    return uuid


def run():
    try:
        picked = choice()
        if picked.get("mode", "erase") != "erase":
            return ("Not supported yet", "Only erasing a whole disk is set up automatically in this preview.")
        gs = libcalamares.globalstorage
        lsblk = json.loads(subprocess.run(probe.LSBLK, capture_output=True, text=True, check=True).stdout)
        disk = apply.refuse_unsafe(picked.get("disk", ""), picked.get("sequence", ""), probe.disks(lsblk))
        firmware = probe.firmware()
        with open("/proc/meminfo") as meminfo:
            memory = probe.memory_bytes(meminfo.read())
        gs.insert("firmwareType", firmware)
        choices = plan.Choices(filesystem=picked.get("filesystem", "btrfs"), swap=picked.get("swap", "none"),
                               home_bytes=int(picked.get("homeBytes", 0)))
        parts = plan.plan(disk["size"], memory, firmware, choices, disk["sector"])
        confirm(disk, parts)
        script = plan.sfdisk_script(parts, disk["sector"])
        libcalamares.utils.debug("desosdisk plan:\n" + script)
        with target.claim(disk) as disk_fd:
            with target.mapping(disk_fd, disk["sector"]) as (mapped, mapped_fd):
                steps = apply.commands(mapped, parts, script)
                for done, (argv, stdin) in enumerate(steps, start=1):
                    target.check_attachment(disk_fd, disk["sequence"])
                    runner(argv, stdin)
                    libcalamares.job.setprogress(done / len(steps))
                described = apply.global_partitions(mapped, parts, uuid_of)
                target.check_attachment(disk_fd, disk["sequence"])
                target.rescan(disk_fd)
                runner(["udevadm", "settle"], None)
                fixed = "/dev/disk/by-diskseq/" + disk["sequence"]
                physical = [uuid_of(f"{fixed}-part{i}") for i, part in enumerate(parts, 1) if part.filesystem]
                if [p["uuid"] for p in described] != physical:
                    raise plan.PlanError("The physical partitions do not match the filesystems just created. Installation stopped.")
                # Updates after reboot need the physical disk or ESP, while the
                # current install must use the open mapping for every write.
                hardware_id = target.hardware_id(disk_fd, disk["sequence"])
                esp = next((p["uuid"] for p in described if p["mountPoint"] == "/boot/efi"), "")
                gs.insert("desosGrubDevices", {"disk": hardware_id, "esp": "/dev/disk/by-uuid/" + esp if esp else ""})
                # Mount, unpack, and the BIOS raw bootloader write must all use
                # the same pinned disk as the initial filesystem operations.
                gs.insert("desosDiskLease", target.keep(disk_fd, mapped_fd))
        gs.insert("partitions", described)
        gs.insert("bootLoader", apply.boot_loader(mapped, firmware))
        gs.insert("efiSystemPartition", "/boot/efi")
    except plan.PlanError as error:
        return ("The disk could not be set up", str(error))
    except subprocess.CalledProcessError as error:
        libcalamares.utils.warning(f"desosdisk: {error.cmd} failed: {error.stderr}")
        return ("The disk could not be set up",
                f"{error.cmd[0]} failed on {error.cmd[-1]}. Nothing else was changed after it. "
                "See the installer log for details.")
    except Exception as error:
        libcalamares.utils.warning(f"desosdisk failed: {error}")
        return ("The disk could not be set up", "See the installer log for details.")
    return None
