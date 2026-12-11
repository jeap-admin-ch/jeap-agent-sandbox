"""Read agent JSON/TOML and serialize TOML configuration."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

IGNORED = shutil.ignore_patterns("target", "__pycache__")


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
