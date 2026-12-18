"""Local feature bundles and delegation of pinned Git features to Enclave."""
from pathlib import Path
import re
import shutil
import json
import os
import subprocess

from config_io import replace_tree
from git_presets import GIT_PROTOCOLS, git_source, resolve_source

IGNORE_LOCAL = shutil.ignore_patterns('__pycache__', 'target', '.git')
RESERVED = {'agent-support', 'dev-tools', 'nested-podman', 'clipboard'}


def resolve_extensions(value, base, saved_features=None):
    if not isinstance(value, dict):
        raise ValueError('extensions must map feature names to local directories')
    result = {}
    for name, path in value.items():
        if not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9-]*', name) or name in RESERVED:
            raise ValueError(f'Invalid or reserved extension name: {name}')
        if isinstance(path, dict):
            source = git_source(path)
            saved = (saved_features or {}).get(name)
            if (saved and saved.get('tag') == source['ref']
                    and saved.get('git') == source['git'] and saved.get('path') == source['path']):
                result[name] = git_source(saved)
            else:
                result[name] = resolve_source(source)
            continue
        if base is None:
            raise ValueError('Remote presets cannot install local extensions; use a pinned Git source')
        if not isinstance(path, str) or not path:
            raise ValueError(f'Extension {name} requires a directory path')
        source = Path(path).expanduser()
        source = (base / source).resolve()
        if not source.is_dir() or not (source / 'spec.yaml').is_file():
            raise ValueError(f'Extension {name} needs a directory with spec.yaml: {source}')
        if any(item.is_symlink() for item in source.rglob('*')):
            raise ValueError(f'Extension {name} must not contain symlinks')
        # Feature identity must match the directory Enclave will load.
        if not re.search(r'^name:\s*[\"\']?' + re.escape(name) + r'[\"\']?\s*$',
                         (source / 'spec.yaml').read_text(), re.M):
            raise ValueError(f'Extension name does not match spec.yaml: {name}')
        result[name] = str(source)
    return result


def validate_extensions(root, extensions, runtime=None, *, git_checked=False):
    env = dict(os.environ, XDG_CONFIG_HOME=str(root.parent), GIT_ALLOW_PROTOCOL=GIT_PROTOCOLS)
    # Validate ALL Git selections without touching the installed configuration.
    # --path and --name are mutually exclusive in Enclave, so check the result
    # name and commit explicitly before allowing the installation.
    for name, source in extensions.items():
        if not isinstance(source, dict):
            target = root / 'extensions/features' / name
            if (target / '.enclave-source.json').exists():
                raise ValueError(f'{name} is managed by Enclave; remove it with enclave features remove before using a local copy')
            if target.resolve() == Path(source) or target.resolve() in Path(source).parents:
                raise ValueError('Extension source must be outside its installation directory')
            if target.is_symlink():
                raise ValueError(f'Extension destination must not be a symlink: {target}')
            continue
        if git_checked:
            continue
        if runtime is None or not Path(runtime).is_file():
            raise ValueError('A verified Enclave runtime is required to install Git features')
        command = [str(runtime), 'features', 'add', source['git'],
                   '--ref', source['ref'], '--path', source['path'], '--yes']
        result = subprocess.run([*command, '--dry-run', '--json'], env=env,
                                capture_output=True, text=True, timeout=180)
        try:
            report = json.loads(result.stdout)
            entries = report['results']
            if not isinstance(report, dict) or not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
                raise ValueError('Unsupported Enclave result envelope')
        except (ValueError, KeyError, TypeError) as error:
            detail = ' '.join((result.stderr or '').strip().splitlines()[-3:])
            raise ValueError(f'Enclave feature preflight failed for {name}; check runtime support and Git access'
                             + (': ' + detail if detail else '')) from error
        if result.returncode:
            reason = '; '.join(item.get('error', 'installation rejected') for item in entries)
            raise ValueError(f'Enclave rejected feature {name}: {reason}')
        if (report.get('schemaVersion') != '1' or report.get('kind') != 'feature'
                or len(entries) != 1 or entries[0].get('name') != name
                or entries[0].get('commit') != source['ref']
                or entries[0].get('action') not in ('skipped', 'unchanged', 'installed', 'updated')):
            raise ValueError(f'Enclave selection does not match feature {name} and its pinned commit')
    return env


def stage_local_extensions(extensions, directory):
    staged = dict(extensions)
    for name, source in extensions.items():
        if isinstance(source, dict):
            continue
        target = directory / name
        if Path(source) in target.resolve().parents:
            raise ValueError('Local extension includes the staging directory')
        shutil.copytree(source, target, symlinks=True, ignore=IGNORE_LOCAL)
        staged.update(resolve_extensions({name: str(target)}, directory))
    return staged


def install_extensions(root, extensions, runtime=None, *, git_checked=False):
    env = validate_extensions(root, extensions, runtime, git_checked=git_checked)
    for name, source in extensions.items():
        if isinstance(source, dict):
            # Preserve Enclave's capability summary and local-edit protection.
            # No --force: migration from unmanaged copies is an explicit action.
            subprocess.run([str(runtime), 'features', 'add', source['git'],
                            '--ref', source['ref'], '--path', source['path'], '--yes'],
                           env=env, check=True, timeout=180)
            provenance = root / 'extensions/features' / name / '.enclave-source.json'
            installed = json.loads(provenance.read_text())
            if installed.get('commit') != source['ref']:
                raise ValueError(f'Enclave installed an unexpected commit for {name}')
            continue
        target = root / 'extensions/features' / name
        replace_tree(source, target, ignore=IGNORE_LOCAL)
