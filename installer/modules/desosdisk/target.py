"""Keep partition tools on the disk the user actually selected, even over hotplug."""
import array
from contextlib import contextmanager, ExitStack
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import stat

from plan import PlanError

# Linux UAPI, linux/fs.h and linux/loop.h, on the supported amd64 platform.
BLKGETDISKSEQ = 0x80081280
BLKGETSIZE64 = 0x80081272
BLKSSZGET = 0x1268
BLKRRPART = 0x125f
LOOP_CTL_GET_FREE = 0x4c82
LOOP_CONFIGURE = 0x4c0a
LO_FLAGS_AUTOCLEAR = 4
LO_FLAGS_PARTSCAN = 8


class LoopInfo(ctypes.Structure):
    _fields_ = [
        ("device", ctypes.c_uint64), ("inode", ctypes.c_uint64), ("rdevice", ctypes.c_uint64),
        ("offset", ctypes.c_uint64), ("size_limit", ctypes.c_uint64),
        ("number", ctypes.c_uint32), ("encrypt_type", ctypes.c_uint32), ("key_size", ctypes.c_uint32),
        ("flags", ctypes.c_uint32), ("file_name", ctypes.c_char * 64), ("crypt_name", ctypes.c_char * 64),
        ("key", ctypes.c_char * 32), ("init", ctypes.c_uint64 * 2),
    ]


class LoopConfig(ctypes.Structure):
    _fields_ = [("fd", ctypes.c_uint32), ("block_size", ctypes.c_uint32),
                ("info", LoopInfo), ("reserved", ctypes.c_uint64 * 8)]


def number(fd, request, typecode):
    value = array.array(typecode, [0])
    fcntl.ioctl(fd, request, value)
    return value[0]


def check_attachment(fd, sequence):
    if str(number(fd, BLKGETDISKSEQ, "Q")) != sequence:
        raise PlanError("The selected disk attachment changed. Restart the installer and select it again.")


@contextmanager
def claim(disk):
    """Kernel exclusivity rejects mounted partitions, swap and other holders."""
    try:
        fd = os.open(disk["path"], os.O_RDWR | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        raise PlanError(f"Cannot claim {disk['path']}: {error.strerror}. Check the disk and its mounts.") from error
    try:
        if not stat.S_ISBLK(os.fstat(fd).st_mode):
            raise PlanError("The selected path is no longer a block device.")
        check_attachment(fd, disk["sequence"])
        if number(fd, BLKGETSIZE64, "Q") != disk["size"] or number(fd, BLKSSZGET, "I") != disk["sector"]:
            raise PlanError("The disk geometry changed. Select it again.")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def mapping(disk_fd, sector):
    """Bind a loop disk to the already-open file, never re-open /dev/sdX.

    The parent holds the loop open during the whole job. Its partitions are
    real Linux block devices, so existing filesystem tools need no changes.
    AUTOCLEAR releases the mapping even if the installer process dies.
    """
    config = LoopConfig(fd=disk_fd, block_size=sector)
    config.info.flags = LO_FLAGS_AUTOCLEAR | LO_FLAGS_PARTSCAN
    with ExitStack() as handles:
        control = os.open("/dev/loop-control", os.O_RDWR | os.O_CLOEXEC)
        handles.callback(os.close, control)
        for _ in range(16):
            path = f"/dev/loop{fcntl.ioctl(control, LOOP_CTL_GET_FREE)}"
            fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
            try:
                fcntl.ioctl(fd, LOOP_CONFIGURE, bytes(config))
            except OSError as error:
                os.close(fd)
                if error.errno == errno.EBUSY:
                    continue
                raise
            handles.callback(os.close, fd)
            yield path, fd
            os.fsync(fd)
            return
    raise PlanError("Could not allocate a private mapping for the selected disk.")


def rescan(disk_fd):
    os.fsync(disk_fd)
    fcntl.ioctl(disk_fd, BLKRRPART)


def hardware_id(disk_fd, sequence, directory=Path("/dev/disk/by-id")):
    """Find a persistent BIOS update target belonging to this open attachment."""
    try:
        aliases = sorted(directory.iterdir())
    except FileNotFoundError:
        return ""
    dev = os.fstat(disk_fd).st_rdev
    for alias in aliases:
        try:
            if alias.stat().st_rdev != dev:
                continue
            fd = os.open(alias, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except FileNotFoundError:
            continue
        try:
            if os.fstat(fd).st_rdev == dev and str(number(fd, BLKGETDISKSEQ, "Q")) == sequence:
                return str(alias)
        finally:
            os.close(fd)
    return ""


def keep(disk_fd, loop_fd):
    """Transfer references to the embedded installer process, across Python jobs.

    Non-inheritable duplicates keep the kernel mapping and exclusive original
    alive until the final unmount. Process exit also releases both after errors.
    """
    disk = os.dup(disk_fd)
    try:
        loop = os.dup(loop_fd)
    except OSError:
        os.close(disk)
        raise
    return {"disk": disk, "loop": loop}


def release(lease):
    disk, loop = lease["disk"], lease["loop"]
    try:
        try:
            os.fsync(loop)
        finally:
            os.close(loop)
        rescan(disk)
    finally:
        os.close(disk)
