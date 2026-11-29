#!/usr/bin/env python3
"""Build the versioned DesOS rollback package from undo/rootfs using dpkg-deb."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

try:
    from . import debpackage
except ImportError:
    import debpackage

PACKAGE = 'desos-undo'
VERSION = '1.1'
EPOCH = 1795737600
SOURCE = Path(__file__).resolve().parents[1] / 'undo'
TREE = SOURCE / 'rootfs'


def build(output, tree=TREE):
    payload = debpackage.collect_tree(tree, 'usr/sbin/desos-undo')
    resources = SOURCE.parent / 'image/grub-policy'
    for name in ('99-desos-kernels.cfg', 'select-upstream-kernel', 'grub-mkconfig_lib'):
        payload['usr/lib/desos-undo/grub-policy/' + name] = ((resources / name).read_bytes(), 0o644)
    scripts = {name: (SOURCE / 'debian' / name).read_bytes() for name in ('preinst', 'postinst', 'postrm', 'prerm')}
    scripts['conffiles'] = ''.join('/' + name + '\n' for name in sorted(payload) if name.startswith('etc/')).encode()
    fields = [
        ('Package', PACKAGE), ('Version', VERSION), ('Architecture', 'all'),
        ('Section', 'admin'), ('Priority', 'optional'), ('Maintainer', debpackage.MAINTAINER),
        ('Depends', 'python3, btrfs-progs, grub-common, util-linux, init-system-helpers'),
        ('Description', 'DesOS Btrfs snapshot, rollback and boot recovery tools\n'
                        ' Records package changes, prepares atomic system rollback and maintains boot recovery.'),
    ]
    data = debpackage.build_deb(fields, payload, EPOCH, control_files=scripts)
    stem = '%s_%s_all' % (PACKAGE, VERSION)
    record = {
        'schema': 1, 'package': PACKAGE, 'version': VERSION, 'architecture': 'all',
        'filename': stem + '.deb', 'sha256': debpackage.sha256(data), 'size_bytes': len(data),
        'source_date_epoch': EPOCH, 'source': 'image/undo_package.py, image/grub-policy/, undo/rootfs/ and undo/debian/',
        'payload': debpackage.payload_record(payload),
    }
    output = debpackage.write_artifacts(output, [
        (stem + '.deb', data), (stem + '.json', (json.dumps(record, indent=2, sort_keys=True) + '\n').encode())])
    return {'package_path': str(output / (stem + '.deb')), 'record_path': str(output / (stem + '.json')),
            'sha256': record['sha256']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    command = commands.add_parser('build', help='build the package and its public JSON record')
    command.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build(args.output), sort_keys=True))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print('desos-undo package build: %s' % error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
