"""Read-only runtime instructions layered over a disposable workspace."""
import csv
import io
from pathlib import Path

HERE = Path(__file__).resolve().parent


def prepare(workspace, control):
    """Leave existing project files untouched; create empty mount points if absent.

    Call before recording the snapshot baseline so mount points do not leak into
    the changes patch. Generated content lives outside the agent-writable tree.
    """
    directory = control / 'instructions'
    directory.mkdir()
    runtime = (HERE / 'instructions/AGENTS.md').read_text()
    # Creating AGENTS.md would otherwise hide OpenCode's CLAUDE.md fallback.
    fallback = ''
    if not (workspace / 'AGENTS.md').exists() and (workspace / 'CLAUDE.md').is_file():
        fallback = (workspace / 'CLAUDE.md').read_text()
    names = ['AGENTS.md', 'CLAUDE.md']
    if (workspace / 'AGENTS.override.md').exists():
        names.append('AGENTS.override.md')
    for name in names:
        original = workspace / name
        if original.is_symlink() or (original.exists() and not original.is_file()):
            raise ValueError('Instruction file must be a regular file: ' + name)
        project = original.read_text() if original.exists() else ''
        if name == 'AGENTS.md' and not original.exists():
            project = fallback
        elif name == 'CLAUDE.md' and fallback:
            project = ''  # Already reachable through the @AGENTS.md import.
        if name == 'CLAUDE.md':
            prefix = (HERE / 'instructions/CLAUDE.md').read_text()
        else:
            prefix = runtime
        content = prefix + ('\n\n# Existing project instructions\n\n' + project if project else '')
        target = directory / name
        target.write_text(content)
        target.chmod(0o444)
        original.touch(exist_ok=True)
    return directory


def add_mounts(args, workspace, directory):
    from nested_setup import is_session
    if not workspace or not directory or not args or args[0] not in ('run', 'create') or not is_session(args):
        return args
    destination = None
    for index, arg in enumerate(args):
        value = None
        if arg == '--mount' and index + 1 < len(args):
            value = args[index + 1]
        elif arg.startswith('--mount='):
            value = arg.partition('=')[2]
        if value is not None:
            fields = dict(field.split('=', 1) for field in next(csv.reader([value])) if '=' in field)
            source = fields.get('src', fields.get('source', ''))
            target = fields.get('dst', fields.get('target', fields.get('destination')))
        elif arg in ('-v', '--volume') and index + 1 < len(args):
            fields = args[index + 1].split(':')
            source, target = fields[:2] if len(fields) >= 2 else ('', None)
        else:
            continue
        if source and Path(source).resolve() == Path(workspace).resolve():
            destination = target
            break
    if not destination or not destination.startswith('/'):
        raise ValueError('Cannot locate the workspace mount for runtime instructions')
    mounts = []
    for name in ('AGENTS.md', 'CLAUDE.md', 'AGENTS.override.md'):
        source = Path(directory) / name
        if not source.is_file():
            continue
        encoded = io.StringIO()
        csv.writer(encoded, lineterminator='').writerow([
            'type=bind', 'src=' + str(source), 'dst=' + str(Path(destination) / name), 'readonly'])
        mounts += ['--mount', encoded.getvalue()]
    return [args[0], *mounts, *args[1:]]
