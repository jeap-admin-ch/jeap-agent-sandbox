"""Read agent JSON/TOML and serialize TOML configuration."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

INSTALL_INCOMPLETE = '.install-incomplete'
IGNORED = shutil.ignore_patterns("target", "__pycache__")


def enclave_options(args):
    """Yield option and command indices, skipping operands and agent arguments."""
    # Option arities from the pinned Enclave run and inspection commands.
    values = (
        '--add-dir', '--add-readonly-dir', '--add-readonly-sensitive-dir', '--add-sensitive-dir',
        '--allow-domain', '--auth-name', '--auth-scope', '--backend', '--base-image', '--bridge-port',
        '--build-gid', '--build-uid', '--buildx-cache-dir', '--buildx-cache-from', '--buildx-cache-to',
        '--cache-from', '--features', '--host-config', '--image-name', '--name', '--network-log', '--p',
        '--pass-env', '--progress', '--project-mount', '--secrets-scope', '--skills-validation', '--tool',
        '--view', '--worktree-metadata', '-p',
    )
    index = 0
    while index < len(args) and args[index] != '--':
        yield index
        index += 2 if args[index] in values else 1


def rebuild_options(args):
    # The updated runtime and features may require a new image.
    remove = {i for i in enclave_options(args) if args[i].partition('=')[0] == '--no-rebuild'}
    options = [arg for i, arg in enumerate(args) if i not in remove]
    os.environ.pop('ENCLAVE_NO_REBUILD', None)
    return options


def enclave_command(args):
    command = ''
    help_requested = False
    for index in enclave_options(args):
        key, equals, value = args[index].partition('=')
        if key in ('--help', '-h'):
            help_requested = not equals or value.lower() in ('1', 't', 'true')
        elif key in ('--version', '-v') or not key.startswith('-'):
            command = command or args[index]
    if help_requested:
        return 'help' if command else '--help'
    return command


def require_complete(root):
    if (root.parent / INSTALL_INCOMPLETE).exists():
        raise ValueError('Sandbox installation incomplete. Rerun the installer before starting a session.')


def install_root():
    """Single per-user installation root for the launcher and the private toolchain."""
    return Path.home() / ".local/lib/jeap-agent-sandbox"


def replace_tree(source, target, ignore=IGNORED, populate=None):
    """Replace a release-owned directory, so files removed upstream cannot remain active.

    The new tree is staged next to the target and swapped in by rename.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="." + target.name + "-", dir=target.parent))
    try:
        if source is not None:
            shutil.copytree(source, staging / "new", ignore=ignore)
        else:
            (staging / "new").mkdir()
        if populate:
            populate(staging / "new")
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            os.rename(target, staging / "old")
        os.rename(staging / "new", target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def state_root():
    """Private per-user state for sessions and staged files (not world-readable /tmp)."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    root = base / "jeap-agent-sandbox"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def enclave_state_root(env):
    """Linux Enclave's native store root, distinct from launcher session state.

    Match the pinned runtime's config/host_roots.go: relative XDG paths are
    ignored. Use the environment passed to Enclave, without creating directories
    here; credential writes must open them with no-follow semantics.
    """
    home = Path(env.get('HOME') or Path.home())
    selected = env.get('XDG_STATE_HOME', '')
    base = Path(selected) if selected and Path(selected).is_absolute() else home / '.local/state'
    return base / 'enclave'


def read_config(path, toml=False):
    try:
        text = path.read_text()
        if toml:
            try:
                import tomllib
            except ImportError:
                try:
                    import tomli as tomllib
                except ImportError:
                    raise ValueError('Codex setup requires Python 3.11+ or the tomli package') from None
            result = tomllib.loads(text)
        else:
            # JSONC: keep quoted strings intact when removing comments/trailing commas.
            text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/',
                          lambda m: m[0] if m[0].startswith('"') else ' ', text)
            text = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',
                          lambda m: m[0] if m[0].startswith('"') else '', text)
            result = json.loads(text)
    except (ValueError, OSError) as error:
        if isinstance(error, ValueError) and str(error).startswith('Codex setup requires'):
            raise
        raise ValueError('Cannot parse agent configuration: ' + str(path)) from None
    if not isinstance(result, dict):
        raise ValueError('Agent configuration must be an object: ' + str(path))
    return result



def filter_root_toml_lines(text, remove):
    """Filter matching root assignments without touching strings, arrays or tables.

    Callers validate TOML before using this source-preserving lexical scan.
    """
    kept = []
    quote = None
    depth = 0
    table = False
    for line in text.splitlines(keepends=True):
        if quote is None and depth == 0:
            if line.lstrip().startswith('['):
                table = True
            if not table and remove.fullmatch(line.rstrip('\r\n')):
                continue
        kept.append(line)
        i = 0
        while i < len(line):
            if quote:
                if quote[0] == '"' and line[i] == '\\':
                    i += 2
                elif line.startswith(quote, i):
                    if len(quote) == 3:
                        char = quote[0]
                        while i < len(line) and line[i] == char:
                            i += 1
                    else:
                        i += 1
                    quote = None
                else:
                    i += 1
                continue
            char = line[i]
            if char == '#':
                break
            if char in ('"', "'"):
                quote = char * 3 if line.startswith(char * 3, i) else char
                i += len(quote)
            else:
                if char in '[{':
                    depth += 1
                elif char in ']}':
                    depth -= 1
                i += 1
    return ''.join(kept)


def open_session_lock(path):
    """Restrict existing locks in place so all launchers lock the same inode."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(fd, 'a')
    os.fchmod(fd, 0o600)
    return lock
