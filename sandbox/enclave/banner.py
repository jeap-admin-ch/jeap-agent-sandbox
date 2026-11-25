"""Startup artwork for interactive agent sessions."""
import sys


ROWS = (
    ' jEAP Agent Sandbox',
    None,
    '                                              \\ | /',
    '     _   _____    _    ____                  -- O --',
    '    (_) | ____|  / \\  |  _ \\                  / | \\',
    '    | | |  _|   / _ \\ | |_) |               _',
    '    | | | |___ / ___ \\|  __/               | |',
    '   _/ | |_____/_/   \\_\\_|               _  | |  _         _',
    '  |__/                                 | | | | | |     _ | | _',
    '                                       | |_| |_| |    | || || |',
    '  A G E N T   S A N D B O X            \\___   ___/    \\__   __/',
    '                                           | |           | |',
    '          ▄▄▄                              |_|           |_|',
    '░░░░▒▒▄▄▄▓▓▓▓▓▓▄▄▒▒░░░░░░▒▒▄▄▄▒▒░░░░░░▒▓▒░░░░▒▒░░░░░▒▓▒░░░░░░░░░░░',
)


def render():
    width = 66
    border = '+' + '-' * width + '+'
    return '\n'.join([border, *(border if row is None else '|' + row.ljust(width) + '|'
                               for row in ROWS), border])


def show(arguments):
    """Keep inspection, background and non-terminal output free of artwork."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return
    quiet = {'config', 'features', 'tools', 'version', 'help', 'info', 'ps',
             'network', 'auth', 'commands', 'completion', 'cleanup', 'stop',
             'update', 'self-update', 'validate-extensions', 'exec',
             '--help', '-h', '--version', '--background', '--no-banner',
             '--prompt', '-p'}
    if any(arg.split('=', 1)[0] in quiet for arg in arguments):
        return
    print(render(), flush=True)
