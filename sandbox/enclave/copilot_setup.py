"""Import installed Copilot plugins without copying host login or session data."""
import json
import os
from pathlib import Path
import shutil
import tempfile

from config_io import read_config


def import_plugins(root, home):
    from plugin_setup import copy_tree
    source = home / '.copilot'
    config = source / 'config.json'
    data = read_config(config) if config.exists() else {}
    override = root / 'tools/copilot'
    override.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.jeap-plugins-', dir=override) as temporary:
        stage = Path(temporary)
        records = []
        plugins = data.get('installedPlugins', [])
        if not isinstance(plugins, list):
            raise ValueError(f'installedPlugins in {config} must be a list')
        for index, plugin in enumerate(plugins):
            if not isinstance(plugin, dict) or not isinstance(plugin.get('cache_path', ''), str):
                raise ValueError(f'Invalid installedPlugins entry {index} in {config}; reinstall the plugin with Copilot')
            cache = Path(plugin.get('cache_path', '')).expanduser()
            if not cache.is_absolute() or not cache.is_dir():
                raise ValueError('Missing installed Copilot plugin: ' + plugin.get('name', '?'))
            installed = (source / 'installed-plugins').resolve()
            try:
                relative = cache.resolve().relative_to(installed)
            except ValueError:
                raise ValueError(f"Copilot plugin {plugin.get('name', '?')} is cached outside {installed}: "
                                 f"{cache}; reinstall it with Copilot") from None
            target = stage / relative
            if not target.exists():
                copy_tree(cache, target)
            records.append(dict(plugin, cache_path=relative.as_posix()))
        atomic_json(stage / 'registry.json', records)
        destination = override / 'jeap-plugins'
        if destination.exists():
            shutil.rmtree(destination)
        os.replace(stage, destination)


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
        json.dump(data, output, indent=2)
        output.write('\n')
    os.replace(output.name, path)
