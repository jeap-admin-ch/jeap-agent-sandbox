"""Guided host preparation for a user-local sandbox installation."""
import pwd
import importlib
import shlex
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from setup_host import allocation


def ask(question, default=''):
    """Read the controlling terminal, including when the installer is piped."""
    try:
        with open('/dev/tty', 'w') as output, open('/dev/tty', 'r') as terminal:
            output.write(question)
            output.flush()
            answer = terminal.readline()
            if not answer:
                raise ValueError('Input ended; installation cancelled')
            return answer.strip() or default
    except OSError as error:
        raise ValueError('Interactive setup needs a terminal. Use --yes and explicit preset options for unattended setup.') from error


def confirm(question, yes=False):
    if not yes and ask(question + ' [y/N] ').lower() not in ('y', 'yes'):
        raise ValueError('Setup was not approved. No further installation steps were performed.')


def require_platform():
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        raise ValueError('This sandbox requires x86-64 Linux with AppArmor and rootless container support.')
    if os.geteuid() == 0:
        raise ValueError('Run the installer as your ordinary user, without sudo. It requests sudo only for host setup.')


def tomli_missing():
    if sys.version_info >= (3, 11):
        return False
    importlib.invalidate_caches()
    try:
        importlib.import_module('tomli')
    except ImportError:
        return True
    return False


def uses_distribution_python():
    return (sys.prefix == sys.base_prefix
            and Path(sys.executable).resolve() == Path('/usr/bin/python3').resolve())


def require_toml():
    if tomli_missing():
        interpreter = shlex.quote(sys.executable)
        raise ValueError(f'tomli is not importable by {sys.executable} in isolated mode. '
                         'User-site packages are disabled. '
                         f'For a virtual/custom Python, install it with {interpreter} -m pip install tomli, '
                         'or rerun using a Python 3.11+ interpreter. '
                         'The system python3-tomli package may only serve /usr/bin/python3.')


def missing_packages():
    commands = {'git': 'git', 'newuidmap': 'uidmap', 'newgidmap': 'uidmap',
                'slirp4netns': 'slirp4netns', 'iptables': 'iptables',
                'aa-exec': 'apparmor', 'apparmor_parser': 'apparmor'}
    missing = {package for command, package in commands.items()
               if not shutil.which(command) and not (Path('/usr/sbin') / command).is_file()}
    if not Path('/etc/ssl/certs/ca-certificates.crt').is_file():
        missing.add('ca-certificates')
    if tomli_missing():
        if not uses_distribution_python():
            require_toml()
        missing.add('python3-tomli')
    return sorted(missing)


def needs_host_setup(source):
    try:
        extra = allocation([Path('/etc/subuid'), Path('/etc/subgid')], pwd.getpwuid(os.getuid()).pw_name, os.getuid())
        installed = Path('/etc/apparmor.d/jeap-agent-engine')
        if extra or installed.read_bytes() != (source / 'nested-podman/apparmor.profile').read_bytes():
            return True
        return subprocess.run(['aa-exec', '-p', 'jeap-agent-engine', '--', 'true'],
                              capture_output=True, timeout=5).returncode != 0
    except (OSError, subprocess.SubprocessError):
        return True


def run_host_change(command, lock):
    if lock is None:
        return subprocess.run(command, check=True)
    # sudo closes inherited descriptors. A waiting process holds the same flock
    # even if the installer is terminated during the privileged command.
    supervisor = ('import subprocess, sys; '
                  'sys.exit(subprocess.call(sys.argv[1:]))')
    return subprocess.run([sys.executable, '-I', '-c', supervisor, *command],
                          check=True, pass_fds=(lock.fileno(),))


def prepare_host(source, yes=False, skip=False, before_changes=None, lock=None):
    require_platform()
    if skip:
        require_toml()
        print('Host changes skipped; final diagnostics will still check readiness.')
        return
    missing = missing_packages()
    configure = needs_host_setup(source)
    if not missing and not configure:
        return
    if not shutil.which('sudo'):
        raise ValueError('sudo is required for host preparation. Ask your administrator to prepare this host, then use --skip-host-setup.')
    if missing and not shutil.which('apt-get'):
        raise ValueError('Install the equivalent system packages with your package manager: ' + ', '.join(missing)
                         + '. Then rerun the installer. Automatic package installation supports Debian/Ubuntu.')
    print('Host preparation requires administrator access:')
    if missing:
        print('  Install system packages: ' + ', '.join(missing))
    if configure:
        print('  Install/load the sandbox AppArmor profile and allocate subordinate UID/GID ranges if needed.')
    confirm('Apply these host changes?', yes)
    subprocess.run(['sudo', '-v'], check=True)
    if before_changes is not None:
        before_changes()
    if missing:
        run_host_change(['sudo', 'apt-get', 'update'], lock)
        run_host_change(['sudo', 'apt-get', 'install', '-y', *missing], lock)
        require_toml()  # Verify the interpreter used by setup, not only apt's exit status.
    if configure:
        run_host_change(['sudo', sys.executable, str(source / 'setup_host.py'),
                        '--user', pwd.getpwuid(os.getuid()).pw_name, '--apply'], lock)


def choose_preset(args, root):
    if args.preset or args.preset_git or args.yes or (root / 'preset-state.json').exists():
        return
    print('Choose your sandbox configuration:\n  1) Default public configuration\n  2) External preset file or HTTPS URL\n  3) External preset from a Git release')
    choice = ask('Configuration [1]: ', '1')
    if choice == '1':
        args.preset = ['DEFAULT']
    elif choice == '2':
        value = ask('Preset path or HTTPS URL: ')
        if not value:
            raise ValueError('An external preset path or URL is required')
        args.preset = ['DEFAULT', value]
    elif choice == '3':
        remote = ask('Git repository URL: ')
        version = ask('Release tag or full commit: ')
        path = ask('Preset path inside the repository: ')
        args.preset = ['DEFAULT']
        args.preset_git = [[remote, version, path]]
    else:
        raise ValueError('Choose 1, 2 or 3')


def configure_path(yes=False):
    bindir = str(Path.home() / '.local/bin')
    if bindir in os.environ.get('PATH', '').split(os.pathsep):
        return
    shell = Path(os.environ.get('SHELL', '')).name
    filename = {'bash': '.bashrc', 'zsh': '.zshrc'}.get(shell, '.profile')
    target = Path.home() / filename
    line = 'export PATH="$HOME/.local/bin:$PATH"'
    text = target.read_text() if target.exists() else ''
    if line not in text:
        print(f'Your shell needs ~/.local/bin on PATH. Proposed addition to {target}:\n  {line}')
        if yes or ask('Add this line? [y/N] ').lower() in ('y', 'yes'):
            with target.open('a') as output:
                output.write('\n# jEAP Agent Sandbox\n' + line + '\n')
    print('For this terminal, run: ' + line)


def diagnose(runtime, *, require_fuse=True, local=False):
    from runtime import validate_runtime
    from nested_setup import check_host, fuse_available
    try:
        require_toml()
        validate_runtime(runtime)
        podman = check_host(local=local)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print('Host is not ready: ' + str(error), file=sys.stderr)
        return False
    print('Podman: ' + podman)
    print('Host checks passed: Enclave binary, rootless Podman, Netavark, UID/GID mappings, AppArmor and /dev/net/tun.')
    if not fuse_available():
        print('Host is not ready for container tests: read/write access to /dev/fuse is required. '
              'Check that the host provides the FUSE device and inspect its permissions with `ls -l /dev/fuse`. '
              'Ordinary agent sessions are available.', file=sys.stderr)
        return not require_fuse
    print('Host read/write access to /dev/fuse passed.')
    print('The private engine checks /dev/fuse access inside the session at startup.')
    return True
