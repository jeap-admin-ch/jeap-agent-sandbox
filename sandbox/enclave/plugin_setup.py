"""Stage host plugin assets for native Enclave configuration overlays."""
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit
import shutil
import tempfile

from config_io import read_config
from copilot_setup import import_plugins as import_copilot_plugins


def copy_tree(source, target, exclude=()):
    """Copy plugin assets, keeping internal links portable and rejecting escapes."""
    source = source.resolve()
    target.mkdir(parents=True, exist_ok=True)
    for item in source.rglob('*'):
        relative = item.relative_to(source)
        if any(part in ('.git', '__pycache__', *exclude) for part in relative.parts):
            continue
        out = target / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        if item.is_symlink():
            try:
                linked = item.resolve(strict=True).relative_to(source)
            except (ValueError, OSError) as error:
                raise ValueError(f'Plugin symlink leaves imported tree: {item}') from error
            out.symlink_to(os.path.relpath(target / linked, out.parent))
        elif item.is_dir():
            out.mkdir(exist_ok=True)
        elif item.is_file():
            shutil.copy2(item, out)
        else:
            raise ValueError(f'Unsupported plugin asset: {item}')


def import_plugins(root, home, agent, project):
    if agent == 'copilot':
        return import_copilot_plugins(root, home)
    if agent not in ('codex', 'claude', 'opencode'):
        raise ValueError(f'Unsupported agent: {agent}')
    override = root / 'tools' / agent
    override.mkdir(parents=True, exist_ok=True)
    # Rebuild only our generated directory: deleted host plugins disappear on next start.
    with tempfile.TemporaryDirectory(prefix='.jeap-plugins-', dir=override) as temporary:
        stage = Path(temporary)
        if agent == 'codex':
            prepare_codex(home, stage)
        elif agent == 'claude':
            prepare_claude(home, project, stage)
        else:
            prepare_opencode(home, stage)
        destination = override / 'jeap-plugins'
        if destination.exists():
            shutil.rmtree(destination)
        os.replace(stage, destination)


def prepare_codex(home, stage):
    source = Path(os.environ.get('CODEX_HOME', home / '.codex')).expanduser()
    payload = stage / 'payload'
    payload.mkdir()
    for relative in ('plugins/cache', '.tmp/marketplaces'):
        path = source / relative
        if path.exists():
            copy_tree(path, payload / relative)
    # Local marketplaces are not necessarily present in the native checkout cache.
    config = source / 'config.toml'
    replacements = {}
    if config.exists():
        marketplaces = read_config(config, toml=True).get('marketplaces', {})
        if not isinstance(marketplaces, dict):
            raise ValueError(f'Codex marketplaces must be a table: {config}')
        for name, record in marketplaces.items():
            if not isinstance(record, dict) or record.get('source_type') != 'local':
                continue
            if not isinstance(record.get('source'), str) or not record['source']:
                raise ValueError(f'Codex local marketplace {name} has no source path: {config}')
            path = Path(record['source']).expanduser()
            if not path.is_absolute():
                path = source / path
            relative = 'jeap-local-marketplaces/' + hashlib.sha256(name.encode()).hexdigest()[:16]
            copy_tree(path, payload / relative)
            replacements[record['source']] = relative
    (stage / 'registry.json').write_text(json.dumps({'path_replacements': replacements}))


def prepare_claude(home, project, stage):
    source = Path(os.environ.get('CLAUDE_CONFIG_DIR', home / '.claude')).expanduser()
    plugins = Path(os.environ.get('CLAUDE_CODE_PLUGIN_CACHE_DIR', source / 'plugins')).expanduser()
    installed = plugins / 'installed_plugins.json'
    data = read_config(installed) if installed.exists() else {'version': 2, 'plugins': {}}
    if data.get('version') != 2:
        raise ValueError('Unsupported Claude installed_plugins.json version (expected 2)')
    selected = {}
    payload = stage / 'payload'
    payload.mkdir()
    # Native Enclave imports settings.json, including commands that reference
    # $HOME/.claude/hooks. Carry their scripts along without disabling hooks.
    if (source / 'hooks').is_dir():
        try:
            copy_tree(source / 'hooks', payload / 'hooks')
        except ValueError as error:
            raise ValueError(
                f"Claude hooks import failed ({source / 'hooks'}): {error}. "
                'Replace external or dangling symlinks with copies, or move their '
                'targets into the hooks directory and update the links. '
                'Remove unsupported entries; only files, directories and valid '
                'internal symlinks can be imported.'
            ) from error
    plugins = data.get('plugins', {})
    if not isinstance(plugins, dict) or not all(isinstance(records, list) for records in plugins.values()):
        raise ValueError(f'Unsupported Claude plugin registry layout: {installed}')
    for name, records in plugins.items():
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get('installPath'), str):
                raise ValueError(f'Claude plugin {name} has no installPath: {installed}')
            scope = record.get('scope', 'user')
            if scope in ('project', 'local') and Path(record.get('projectPath', '')).resolve() != project.resolve():
                continue
            path = Path(record['installPath']).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise ValueError(f'Missing installed Claude plugin: {name}')
            key = hashlib.sha256(str(path).encode()).hexdigest()[:24]
            relative = 'plugins/jeap-imported/' + key
            if not (payload / relative).exists():
                copy_tree(path, payload / relative)
            entry = dict(record, installPath=relative)
            if scope in ('project', 'local'):
                entry['projectPath'] = '__JEAP_WORKSPACE__'
            selected.setdefault(name, []).append(entry)
    (stage / 'registry.json').write_text(json.dumps({'version': 2, 'plugins': selected}))


def prepare_opencode(home, stage):
    """Keep native npm specifications; copy local plugins without host runtime state."""
    config_base = Path(os.environ.get('XDG_CONFIG_HOME', home / '.config'))
    source = Path(os.environ.get('OPENCODE_CONFIG_DIR', config_base / 'opencode')).expanduser()
    payload = stage / 'payload'
    payload.mkdir()
    for relative in ('plugins', 'plugin', 'skills', 'skill', 'agents', 'agent',
                     'commands', 'command', 'tools', 'tool', 'themes'):
        if (source / relative).is_dir():
            copy_tree(source / relative, payload / relative, exclude=('node_modules', '.npmrc'))
    # Dependency manifests let OpenCode install for the container's platform.
    # Never copy host node_modules, npm credentials, auth.json or session databases.
    for name in ('package.json', 'package-lock.json', 'bun.lock', 'bun.lockb', 'AGENTS.md'):
        path = source / name
        if path.is_file():
            shutil.copy2(path, payload / name)
    files, replacements, settings = {}, {}, {}
    configs = [(source / name, name) for name in
               ('config.json', 'opencode.json', 'opencode.jsonc', 'cli.json', 'cli.jsonc', 'tui.json', 'tui.jsonc')]
    if os.environ.get('OPENCODE_CONFIG'):
        configs.append((Path(os.environ['OPENCODE_CONFIG']).expanduser(), 'opencode.json'))
    for path, name in configs:
        if not path.is_file():
            continue
        data = read_config(path)
        if 'plugin' in data:
            raise ValueError(f'OpenCode V1 plugin configuration in {path}; use V2 plugins instead')
        settings.setdefault(name, {}).update(data)
        if 'plugins' not in data:
            continue
        entries = data['plugins']
        if not isinstance(entries, list):
            raise ValueError(f'OpenCode plugins must be an array: {path}')
        files[name] = entries
        for entry in entries:
            spec = entry.get('package') if isinstance(entry, dict) else entry
            if not isinstance(spec, str) or not spec.startswith(('/', './', '../', '~/', 'file://')):
                continue
            if spec.startswith('file://'):
                url = urlsplit(spec)
                if url.netloc not in ('', 'localhost'):
                    raise ValueError('OpenCode file plugin must refer to a local directory')
                local = Path(unquote(url.path))
            else:
                local = Path(spec).expanduser()
            if not local.is_absolute():
                local = path.parent / local
            if not local.is_dir():
                raise ValueError(f'Missing local OpenCode plugin directory: {local}')
            # Paths are scoped by config file, because ./foo can mean different trees.
            relative = 'jeap-local-plugins/' + hashlib.sha256(str(local.resolve()).encode()).hexdigest()[:24]
            if not (payload / relative).exists():
                copy_tree(local, payload / relative, exclude=('node_modules', '.npmrc'))
            replacements.setdefault(name, {})[spec] = relative
    # Carry registry routing, never npm credentials, into the sandbox.
    registries = {}
    npmrc = Path(os.environ.get('NPM_CONFIG_USERCONFIG',
                 os.environ.get('npm_config_userconfig', home / '.npmrc'))).expanduser()
    for path in dict.fromkeys((npmrc, source / '.npmrc')):
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            key, separator, value = line.partition('=')
            key, value = key.strip(), value.strip()
            if not separator or not (key == 'registry' or (key.startswith('@') and key.endswith(':registry'))):
                continue
            url = urlsplit(value)
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment or '${' in value:
                raise ValueError(f'Npm registry must be an HTTP(S) URL without credentials or variables: {path} ({key})')
            registries[key] = value
    (stage / 'registry.json').write_text(json.dumps({
        'configs': files, 'settings': settings, 'path_replacements': replacements,
        'npm_registries': registries}))
