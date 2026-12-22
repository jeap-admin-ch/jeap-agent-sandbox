# Claude Code runs its awsAuthRefresh command itself. An `aws sso login` there uses a
# browser callback to 127.0.0.1 inside the container, which the host browser cannot
# reach. Add --use-device-code to that command; any other command stays unchanged.
# shellcheck disable=SC2317 # exit is reached only when the fragment is executed, not sourced.
[ "${TOOL:-}" = claude ] || { return 0 2>/dev/null || exit 0; }
python3 - <<'PY' || true
import json
import os
from pathlib import Path
import re
import shlex
import tempfile

settings = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'settings.json'
try:
    data = json.loads(settings.read_text()) if settings.is_file() and not settings.is_symlink() else None
except (OSError, ValueError):
    data = None
command = data.get('awsAuthRefresh') if isinstance(data, dict) else None
# Rewrite only one plain command without shell operators or expansions.
if isinstance(command, str) and not re.search(r'[;&|<>`$\n\\]', command):
    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    if words[:3] == ['aws', 'sso', 'login'] and '--use-device-code' not in words:
        data['awsAuthRefresh'] = command.rstrip() + ' --use-device-code'
        with tempfile.NamedTemporaryFile('w', dir=settings.parent, delete=False) as output:
            json.dump(data, output, indent=2)
            output.write('\n')
        os.chmod(output.name, settings.stat().st_mode & 0o777)
        os.replace(output.name, settings)
PY
