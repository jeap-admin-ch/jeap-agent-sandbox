# Register explicitly imported plugins using container-local paths.
if [ -f "$HOME/.copilot/jeap-plugins/registry.json" ]; then
    python3 - <<'PY'
import json, os, tempfile
from pathlib import Path
home = Path.home() / '.copilot'
path = home / 'config.json'
# Copilot writes JSON with leading line comments.
data = json.loads('\n'.join(line for line in path.read_text().splitlines()
                            if not line.lstrip().startswith('//'))) if path.exists() else {}
# Let the host terminal own selection and normal text copy/paste. Copilot's
# mouse selection otherwise tries to use the container's desktop clipboard.
# Preserve an explicit choice to use Copilot's mouse-controlled timeline.
data.setdefault('mouse', False)
plugins = json.loads((home / 'jeap-plugins/registry.json').read_text())
for plugin in plugins:
    plugin['cache_path'] = str(home / 'jeap-plugins' / plugin['cache_path'])
keys = {(p.get('marketplace'), p['name']) for p in plugins}
data['installedPlugins'] = [p for p in data.get('installedPlugins', [])
                            if (p.get('marketplace'), p['name']) not in keys
                            and not str(p.get('cache_path', '')).startswith(str(home / 'jeap-plugins') + '/')] + plugins
# Keep concurrent sessions from truncating the shared auth file. Enclave's
# corrected exit reconciliation persists this local atomic replacement.
with tempfile.NamedTemporaryFile(mode='w', dir=home, delete=False) as output:
    json.dump(data, output, indent=2)
os.replace(output.name, path)
PY
fi
