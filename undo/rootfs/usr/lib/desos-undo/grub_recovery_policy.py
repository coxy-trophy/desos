"""Preserve native kernel selection across later GRUB updates on a restored root."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import re
import secrets
import stat

FILES = ('99-desos-kernels.cfg', 'select-upstream-kernel', 'grub-mkconfig_lib')
PRIVATE = 'usr/lib/desos-undo/recovered-grub'
DROPIN = 'etc/default/grub.d/99-zz-desos-recovery-kernels.cfg'
LIMIT = 65536
MANAGED = '# Managed by DesOS recovery (kernel policy 1).\n'
SNAPSHOT_DROPIN = 'etc/default/grub.d/99-zz-desos-recovery-snapshots.cfg'
GENERATOR = 'etc/grub.d/43_desos-recovery-snapshots'
MODERN_UNDO = 'usr/lib/desos-undo/grub_recovery_policy.py'


def bundled():
    here = Path(__file__).resolve().parent
    resources = here / 'grub-policy'
    if here.parts[-5:] == ('undo', 'rootfs', 'usr', 'lib', 'desos-undo'):
        resources = here.parents[4] / 'image/grub-policy'
    return {name: (resources / name).read_bytes() for name in FILES}


@contextmanager
def parent(root, path, create=False):
    """Walk pinned directory descriptors; no component can redirect a write."""
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as handles:
        fd = os.open(root, flags)
        handles.callback(os.close, fd)
        for part in Path(path).parts[:-1]:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            fd = os.open(part, flags, dir_fd=fd)
            handles.callback(os.close, fd)
        yield fd


def contents(root, path):
    try:
        with parent(root, path) as directory:
            fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb') as source:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                    raise ValueError('unexpected GRUB policy file: ' + path)
                data = source.read(LIMIT + 1)
                if len(data) > LIMIT:
                    raise ValueError('oversized GRUB policy file: ' + path)
                return data, stat.S_IMODE(info.st_mode)
    except FileNotFoundError:
        return b'', 0


def publish(root, path, data, mode):
    if contents(root, path) == (data, mode):
        return
    with parent(root, path, create=True) as directory:
        stage = '.desos-policy-' + secrets.token_hex(12)
        fd = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
                os.fchmod(fd, mode)
                handle.flush()
                os.fsync(fd)
            os.replace(stage, Path(path).name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(stage, dir_fd=directory)
            except FileNotFoundError:
                pass


def ensure_snapshots(root, fragment):
    if not fragment or contents(root, MODERN_UNDO)[0]:
        return
    # Retain the legacy generator on disk, including any local edits. The stock
    # parent generator uses this predicate to choose scripts in /etc/grub.d.
    # All other scripts keep GRUB's real predicate in an isolated subshell.
    option = MANAGED + '''if [ -n "${grub_mkconfig_dir:-}" ] && [ ! -s /usr/lib/desos-undo/grub_recovery_policy.py ]; then
    export DESOS_RECOVERED_SNAPSHOTS=1
    grub_file_is_not_garbage() (
        [ "$1" != "$grub_mkconfig_dir/42_desos-undo" ] || exit 1
        . /usr/share/grub/grub-mkconfig_lib
        grub_file_is_not_garbage "$@"
    )
fi
'''
    generator = '#!/bin/sh\n' + MANAGED + '''if [ "${DESOS_RECOVERED_SNAPSHOTS:-}" = 1 ]; then
    cat /usr/lib/desos-undo/recovered-grub/native-fragment.cfg
fi
'''
    path = PRIVATE + '/native-fragment.cfg'
    items = [(path, MANAGED + fragment, 0o644), (GENERATOR, generator, 0o755),
             (SNAPSHOT_DROPIN, option, 0o644)]
    for name, data, _ in items:
        old = contents(root, name)[0]
        if old and MANAGED.encode() not in old.splitlines(keepends=True)[:2]:
            raise ValueError('unrecognized file at ' + name)
    for name, data, mode in items:
        publish(root, name, data.encode(), mode)


def ensure(root, *, fragment=''):
    ensure_snapshots(root, fragment)
    resources = bundled()
    config, selector, shim = FILES
    normal = contents(root, 'etc/default/grub.d/' + config)[0]
    if normal:
        installed_selector, mode = contents(root, 'usr/lib/desos/' + selector)
        installed_shim = contents(root, 'usr/lib/desos/grub/' + shim)[0]
        newer = re.search(rb'^# DesOS native kernel policy [1-9][0-9]*$', normal, re.M)
        if installed_selector and mode & 0o111 and installed_shim and (
            newer or (normal, installed_selector, installed_shim) ==
            (resources[config], resources[selector], resources[shim])
        ):
            return
    # A newly installed native package runs first and sets these during
    # grub-mkconfig. The migration then stays dormant after a package upgrade.
    guard = '''if ! { [ -n "${DESOS_GRUB_RELEASES:-}" ] && [ "${pkgdatadir:-}" = /usr/lib/desos/grub ]; } &&
   ! { [ -x /usr/lib/desos/select-upstream-kernel ] && [ -s /usr/lib/desos/grub/grub-mkconfig_lib ] &&
       grep -Eq '^# DesOS native kernel policy [1-9][0-9]*$' /etc/default/grub.d/99-desos-kernels.cfg 2>/dev/null; }; then
'''
    policy = resources[config].decode().replace('/usr/lib/desos/grub', '/' + PRIVATE)
    policy = policy.replace('/usr/lib/desos/' + selector, '/' + PRIVATE + '/' + selector)
    fallback = (MANAGED + guard + policy + '\nfi\n').encode()
    previous = contents(root, DROPIN)[0]
    if previous and not previous.startswith(MANAGED.encode()):
        raise ValueError('unrecognized file at ' + DROPIN)
    for name in (selector, shim):
        existing = contents(root, PRIVATE + '/' + name)[0]
        if existing and existing != resources[name] and not previous:
            raise ValueError('unrecognized file in ' + PRIVATE)
    # Publish the activation point last. An interrupted recovery can be retried.
    for name, mode in ((selector, 0o755), (shim, 0o644)):
        publish(root, PRIVATE + '/' + name, resources[name], mode)
    publish(root, DROPIN, fallback, 0o644)
