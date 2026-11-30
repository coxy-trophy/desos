#!/usr/bin/env python3
"""Check both DesOS settings sequences against an extracted Calamares module tree."""
import argparse
from pathlib import Path
import sys

import jsonschema
import yaml


def verify_sequence(source, settings_path, modules, upstream, *, automatic):
    settings = yaml.safe_load(settings_path.read_text())
    instances = {(entry['module'], entry['id']): entry['config']
                 for entry in settings.get('instances', [])}
    steps = [name for phase in settings['sequence'] for names in phase.values() for name in names]
    jobs = [name for phase in settings['sequence'] for name in phase.get('exec', [])]
    if settings['dont-chroot'] or settings['prompt-install'] != (not automatic):
        raise ValueError(f'{settings_path}: wrong target chroot or confirmation settings')
    if automatic:
        if not jobs or jobs[0] != 'desosdisk' or 'partition' in steps or jobs[-1] != 'desosdiskrelease':
            raise ValueError(f'{settings_path}: expected the confirming disk job first and disk release last')
    elif not jobs or jobs[0] != 'partition' or 'partition' not in [
            name for phase in settings['sequence'] for name in phase.get('show', [])]:
        raise ValueError(f'{settings_path}: expected Calamares manual partitioning with its final prompt')

    schema_count = 0
    for step in sorted(set(steps)):
        name, separator, instance = step.partition('@')
        config_name = instances[name, instance] if separator else f'{name}.conf'
        directory = source / 'modules' / name
        if not (directory / 'module.desc').is_file():
            directory = modules / name
        desc = yaml.safe_load((directory / 'module.desc').read_text())
        if desc['name'] != name:
            raise ValueError(f'Module name mismatch: {step}')
        if desc['interface'] == 'python' and not (directory / desc['script']).is_file():
            raise ValueError(f'Python module has no script: {step}')
        if desc['interface'] == 'qtplugin' and not (directory / desc['load']).is_file():
            raise ValueError(f'Qt module has no plugin: {step}')
        config_file = source / 'calamares/modules' / config_name
        if separator and not config_file.is_file():
            raise ValueError(f'Missing configuration for {step}: {config_name}')
        if config_file.is_file():
            config = yaml.safe_load(config_file.read_text())
            schema_module = 'bootloader' if name == 'desosbootloader' else name
            schema_name = f'{schema_module}.schema.yaml'
            candidates = [directory / schema_name, modules / schema_module / schema_name]
            if upstream:
                candidates.insert(0, upstream / schema_module / schema_name)
            schema = next((path for path in candidates if path.is_file()), None)
            if schema is not None:
                jsonschema.validate(config, yaml.safe_load(schema.read_text()))
                schema_count += 1
    return len(set(steps)), schema_count


def verify(modules, upstream=None):
    source = Path(__file__).resolve().parent
    for label, location, automatic in (
        ('automatic', 'calamares/settings.conf', True),
        ('manual', 'calamares-manual/calamares/settings.conf', False),
    ):
        count, schemas = verify_sequence(source, source / location, modules, upstream, automatic=automatic)
        print(f'Verified {label} installation: {count} available modules and {schemas} module schemas')
    branding = source / 'branding/desos'
    desc = yaml.safe_load((branding / 'branding.desc').read_text())
    for filename in [*desc['images'].values(), desc['slideshow']]:
        if not (branding / filename).is_file():
            raise ValueError(f'Branding asset is missing: {filename}')
    print('Verified all branding assets')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--modules-directory', required=True, type=Path)
    parser.add_argument('--upstream-directory', type=Path, help='Optional v3.3.14 src/modules tree, including Qt module schemas')
    args = parser.parse_args()
    verify(args.modules_directory, args.upstream_directory)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, jsonschema.ValidationError) as error:
        print(f'Calamares configuration verification failed: {error}', file=sys.stderr)
        sys.exit(1)
