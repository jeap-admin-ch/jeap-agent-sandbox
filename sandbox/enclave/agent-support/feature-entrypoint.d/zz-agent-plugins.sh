# Native plugin assets are staged by the host starter; register container-local paths.
# shellcheck disable=SC2317 # exit is reached only when the fragment is executed, not sourced.
case "${TOOL:-}" in
    codex|claude|opencode) ;;
    *) return 0 2>/dev/null || exit 0 ;;
esac
# Keep terminal-native selection unless the user explicitly chooses mouse input.
if [ "${TOOL:-}" = claude ]; then
    export CLAUDE_CODE_DISABLE_MOUSE="${CLAUDE_CODE_DISABLE_MOUSE-1}"
fi
python3 - <<'PY'
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import tempfile

agent = os.environ['TOOL']
home = Path.home() / ('.config/opencode' if agent == 'opencode' else '.' + agent)
stage = home / 'jeap-plugins'
if not (stage / 'registry.json').exists():
    raise SystemExit(0)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
        json.dump(data, output, indent=2)
    os.replace(output.name, path)


def allowed(name):
    path = PurePosixPath(name)
    prefixes = ('plugins/cache/', '.tmp/marketplaces/', 'jeap-local-marketplaces/') if agent == 'codex' else ('plugins/jeap-imported/',)
    if agent == 'claude':
        prefixes += ('hooks/',)
    if agent == 'opencode':
        prefixes = ('plugins/', 'plugin/', 'jeap-local-plugins/', 'skills/', 'skill/',
                    'agents/', 'agent/', 'commands/', 'command/', 'tools/', 'tool/', 'themes/')
        if name in ('package.json', 'package-lock.json', 'bun.lock', 'bun.lockb', 'AGENTS.md'):
            return True
    return not path.is_absolute() and '..' not in path.parts and name.startswith(prefixes)


registry = json.loads((stage / 'registry.json').read_text())
index = home / '.jeap-plugin-import.json'
previous = json.loads(index.read_text()) if index.exists() else {}
payload = stage / 'payload'
# Validate all destinations, then retire stale files before creating replacements.
# In particular a previous a/b must disappear before a becomes a regular file.
assets = [(source, source.relative_to(payload).as_posix()) for source in payload.rglob('*')
          if source.is_file() or source.is_symlink()]
files = [relative for _, relative in assets]
for relative in files:
    if not allowed(relative):
        raise ValueError('Unexpected plugin destination: ' + relative)


def remove_path(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


for relative in sorted(set(previous.get('files', [])) - set(files), key=lambda value: len(PurePosixPath(value).parts), reverse=True):
    if allowed(relative):
        target = home / relative
        # Never follow a parent symlink into a different configuration tree.
        if any(parent.is_symlink() for parent in target.parents if parent != home and home in parent.parents):
            continue
        try:
            target.unlink(missing_ok=True)
        except (NotADirectoryError, IsADirectoryError):
            pass  # A previous import or user edit already changed this path's type.

for source, relative in assets:
    target = home / relative
    parent = home
    for part in PurePosixPath(relative).parts[:-1]:
        parent = parent / part
        if parent.is_symlink() or parent.is_file():
            parent.unlink()
        parent.mkdir(exist_ok=True)
    # Replace objects, not the contents of a config-store symlink.
    remove_path(target)
    if source.is_symlink():
        target.symlink_to(os.readlink(source))
    else:
        shutil.copy2(source, target)

if agent == 'claude':
    path = home / 'plugins/installed_plugins.json'
    current = json.loads(path.read_text()) if path.exists() else {'version': 2, 'plugins': {}}
    if current.get('version') != 2:
        raise ValueError('Unsupported container Claude plugin registry version')
    # Remove only previous imported records, preserving container-installed plugins.
    for name, records in list(current['plugins'].items()):
        retained = [r for r in records if not str(r.get('installPath', '')).startswith(str(home / 'plugins/jeap-imported') + '/')]
        if retained:
            current['plugins'][name] = retained
        else:
            del current['plugins'][name]
    for name, records in registry['plugins'].items():
        imported = []
        for record in records:
            record['installPath'] = str(home / record['installPath'])
            if record.get('projectPath') == '__JEAP_WORKSPACE__':
                record['projectPath'] = os.environ.get('PROJECT_DIR') or os.getcwd()
            imported.append(record)
        # Host records supersede same-scope records while preserving other scopes.
        scopes = {(r.get('scope'), r.get('projectPath')) for r in imported}
        existing = current['plugins'].get(name, [])
        current['plugins'][name] = [r for r in existing if (r.get('scope'), r.get('projectPath')) not in scopes] + imported
    write_json(path, current)
elif agent == 'opencode':
    npmrc = Path.home() / '.npmrc'
    lines = npmrc.read_text().splitlines() if npmrc.exists() else []
    retained = []
    keys = set()
    for line in lines:
        key, separator, value = line.partition('=')
        key, value = key.strip(), value.strip()
        retained.append(line)
        if separator:
            keys.add(key)
    imported_registries = {k: v for k, v in registry.get('npm_registries', {}).items() if k not in keys}
    retained.extend(k + '=' + v for k, v in imported_registries.items())
    # ~/.npmrc is a native bind mount and cannot be atomically replaced.
    # Keep it intact and build a private effective configuration beside the import.
    with tempfile.NamedTemporaryFile(mode='w', dir=home, delete=False) as output:
        output.write('\n'.join(retained) + '\n')
    os.replace(output.name, home / 'jeap-npmrc')

    def apply_defaults(data, defaults, old):
        # Refresh only values previously supplied by this importer. Native
        # assembly/explicit overrides take precedence over host defaults.
        for key, value in old.items():
            if key not in data:
                continue
            if isinstance(value, dict) and isinstance(data[key], dict):
                apply_defaults(data[key], {}, value)
                if not data[key]:
                    del data[key]
            elif data[key] == value:
                del data[key]
        inserted = {}
        for key, value in defaults.items():
            if key not in data:
                data[key] = value
                inserted[key] = value
            elif isinstance(value, dict) and isinstance(data[key], dict):
                nested = apply_defaults(data[key], value, {})
                if nested:
                    inserted[key] = nested
        return inserted

    imported_configs = {}
    imported_settings = {}
    old_configs = previous.get('opencode_configs', {})
    old_settings = previous.get('opencode_settings', {})
    settings = registry.get('settings', {})
    for name in sorted(set(registry['configs']) | set(old_configs) | set(settings) | set(old_settings)):
        if name not in ('config.json', 'opencode.json', 'opencode.jsonc', 'cli.json', 'cli.jsonc', 'tui.json', 'tui.jsonc'):
            continue
        entries = registry['configs'].get(name, [])
        path = home / name
        if path.exists():
            text = path.read_text()
            text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/',
                          lambda m: m[0] if m[0].startswith('"') else ' ', text)
            text = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',
                          lambda m: m[0] if m[0].startswith('"') else '', text)
            data = json.loads(text)
        else:
            data = {}
        defaults = {k: v for k, v in settings.get(name, {}).items() if k != 'plugins'}
        imported_settings[name] = apply_defaults(data, defaults, old_settings.get(name, {}))
        # Clear obsolete imported lists without touching unrelated container entries.
        if name not in registry['configs']:
            if 'plugins' in data:
                data['plugins'] = [p for p in data['plugins'] if p not in old_configs.get(name, [])]
            write_json(path, data)
            continue
        # Explicit Enclave overrides win, including an empty plugins list.
        if old_configs.get(name) and data.get('plugins') == old_configs[name]:
            data['plugins'] = entries
        plugins = data.setdefault('plugins', entries)
        replacements = registry['path_replacements'].get(name, {})
        expected = json.loads(json.dumps(entries))
        for collection in (plugins, expected):
            for i, entry in enumerate(collection):
                spec = entry.get('package') if isinstance(entry, dict) else entry
                if isinstance(spec, str) and spec in replacements:
                    replacement = str(home / replacements[spec])
                    if isinstance(entry, dict):
                        entry['package'] = replacement
                    else:
                        collection[i] = replacement
        imported_configs[name] = [p for p in plugins if p in expected]
        write_json(path, data)
else:
    # Only rewrite the declared local marketplace source, never other host paths.
    config = home / 'config.toml'
    if config.exists() and registry['path_replacements']:
        text = config.read_text()
        for source, relative in registry['path_replacements'].items():
            target = str(home / relative)
            text = text.replace(json.dumps(source), json.dumps(target)).replace("'" + source + "'", json.dumps(target))
        with tempfile.NamedTemporaryFile(mode='w', dir=home, delete=False) as output:
            output.write(text)
        os.replace(output.name, config)
state = {'files': files}
if agent == 'opencode':
    state['opencode_configs'] = imported_configs
    state['opencode_settings'] = imported_settings
    state['npm_registries'] = imported_registries
write_json(index, state)
PY
if [ "${TOOL:-}" = opencode ] && [ -f "$HOME/.config/opencode/jeap-plugins/registry.json" ]; then
    export NPM_CONFIG_USERCONFIG="$HOME/.config/opencode/jeap-npmrc"
    export npm_config_userconfig="$NPM_CONFIG_USERCONFIG"
fi
