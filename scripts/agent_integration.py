#!/usr/bin/env python3
"""Account-free installation/start integration tests on a prepared Linux runner."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
AGENTS = json.loads((ROOT / 'tests/integration/agents.json').read_text())


def isolated_env(home):
    # No personal agent config, tokens, Git configuration or CI credentials.
    allowed = ('PATH', 'LANG', 'LC_ALL', 'TERM', 'XDG_RUNTIME_DIR',
               'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy',
               'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'REQUESTS_CA_BUNDLE')
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / '.config'),
               XDG_DATA_HOME=str(home / '.local/share'), XDG_CACHE_HOME=str(home / '.cache'),
               XDG_STATE_HOME=str(home / '.local/state'), GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL='/dev/null', CI='true', TERM='dumb')
    # Rootless Podman otherwise shares its runroot across homes of the same UID.
    storage = home / 'storage.conf'
    storage.write_text('[storage]\ndriver="overlay"\ngraphroot=' +
                       json.dumps(str(home / 'containers/storage')) + '\nrunroot=' +
                       json.dumps(str(home / 'containers/run')) + '\n')
    env['CONTAINERS_STORAGE_CONF'] = str(storage)
    return env


def redact(text, env):
    for name, value in env.items():
        if name.lower() in ('http_proxy', 'https_proxy', 'all_proxy') and value:
            text = text.replace(value, '[proxy redacted]')
    # XML 1.0 cannot contain terminal control characters.
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)


def run(command, cwd, env, timeout):
    # Spool large build logs rather than keeping them in a pipe that can deadlock.
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT,
                              start_new_session=True) as process:
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                # The launcher forwards SIGINT and allows Enclave to clean up.
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    pass
                # The parent may exit on SIGINT while children keep running.
                # foreground.py also creates another process group, so clean
                # the entire command session after either outcome above.
                for entry in Path('/proc').iterdir():
                    if entry.name.isdigit():
                        try:
                            pid = int(entry.name)
                            if os.getsid(pid) == process.pid:
                                os.kill(pid, signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            pass
                process.wait()
                code = 124
            output.seek(0)
            return code, redact(output.read().decode('utf-8', errors='replace'), env)


def cleanup_steps(steps):
    """Attempt every cleanup step and report all failures, including diagnostics."""
    errors, diagnostics = [], []
    for name, action in steps:
        try:
            action()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            errors.append(f'{name}: {error}')
            stderr = getattr(error, 'stderr', None)
            if stderr:
                if isinstance(stderr, bytes):
                    stderr = stderr.decode('utf-8', errors='replace')
                diagnostics.append(f'{name}: {stderr}')
    if errors:
        error = ValueError('; '.join(errors))
        error.stderr = '\n'.join(diagnostics)
        raise error


def cleanup(home, env):
    """Remove only containers/networks whose recorded workspace is in this test home."""
    managed = home / '.local/lib/jeap-agent-sandbox/container-tools/bin/podman'
    podman = str(managed) if managed.is_file() else shutil.which('podman')
    if not podman:
        return
    result = subprocess.run([podman, 'ps', '-a', '--format=json'], env=env,
                            capture_output=True, text=True, timeout=30, check=True)
    networks, steps = set(), []
    for container in json.loads(result.stdout):
        labels = container.get('Labels') or {}
        paths = [labels.get(key, '') for key in ('enclave.project_dir', 'enclave.gateway.project_dir')]
        if not any(path and Path(path).is_relative_to(home) for path in paths):
            continue
        networks.update(container.get('Networks') or [])
        steps.append(('container ' + container['Id'], lambda container_id=container['Id']:
                      subprocess.run([podman, 'rm', '-f', container_id], env=env,
                                     capture_output=True, timeout=60, check=True)))
    for network in sorted(networks):
        # Network removal refuses in-use networks; never force or prune shared resources.
        steps.append(('network ' + network, lambda network=network:
                      subprocess.run([podman, 'network', 'rm', network], env=env,
                                     capture_output=True, timeout=30, check=True)))
    cleanup_steps(steps)


def remove_private_storage(home, env):
    """Remove subordinate-UID image files only from this run's explicit store."""
    storage = home / 'storage.conf'
    expected = '[storage]\ndriver="overlay"\ngraphroot=' + \
               json.dumps(str(home / 'containers/storage')) + '\nrunroot=' + \
               json.dumps(str(home / 'containers/run')) + '\n'
    if env.get('CONTAINERS_STORAGE_CONF') != str(storage) or storage.read_text() != expected:
        raise ValueError('Refusing cleanup without the isolated test storage configuration')
    containers = home / 'containers'
    overlay = containers / 'storage/overlay'
    if any(path.is_symlink() for path in (home, containers, overlay.parent, overlay)):
        raise ValueError('Refusing cleanup of a symlinked storage directory')
    if containers.exists():
        podman = shutil.which('podman')
        if not podman:
            raise ValueError('Podman is required to clean up the private test storage')
        # Overlay can bind-mount its own directory inside Podman's rootless
        # mount namespace. Unmount it there before deleting subordinate-owned files.
        unmount_overlay = '''
if mountpoint -q -- "$1"; then
    umount -- "$1" || exit $?
else
    status=$?
    if [ "$status" -ne 32 ] && [ -e "$1" ]; then
        exit "$status"
    fi
fi
exec rm -rf --one-file-system -- "$2"
'''
        subprocess.run([podman, 'unshare', 'sh', '-c', unmount_overlay,
                        'cleanup-private-storage', str(overlay), str(containers)],
                       env=env, capture_output=True, timeout=120, check=True)


def exercise(agent, output, timeout, runtime=None):
    agents = AGENTS if agent == 'all' else [agent]
    suite = ET.Element('testsuite', name='agent-integration.' + agent)
    output.mkdir(parents=True, exist_ok=True)
    failed = False

    def case(name, action, owner=None):
        nonlocal failed
        owner = owner or agent
        start = time.monotonic()
        print(f'{owner}: {name}: START', flush=True)
        node = ET.SubElement(suite, 'testcase', classname=owner, name=name)
        try:
            action()
            print(f'{owner}: {name}: PASS', flush=True)
            return True
        except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as error:
            failed = True
            ET.SubElement(node, 'failure', message=str(error)).text = str(error)
            print(f'{owner}: {name}: FAIL: {error}', flush=True)
            stderr = getattr(error, 'stderr', None)
            if stderr:
                if isinstance(stderr, bytes):
                    stderr = stderr.decode('utf-8', errors='replace')
                with (output / (name + '.log')).open('a') as handle:
                    handle.write('\n' + redact(stderr, env))
                print(redact(stderr, env)[-8000:], flush=True)
            return False
        finally:
            node.set('time', f'{time.monotonic() - start:.3f}')
            # Preserve completed cases even if CI cancels a later long-running build.
            suite.set('tests', str(len(suite)))
            suite.set('failures', str(len(suite.findall('testcase/failure'))))
            suite.set('skipped', str(len(suite.findall('testcase/skipped'))))
            ET.ElementTree(suite).write(output / 'junit.xml', encoding='utf-8', xml_declaration=True)

    # Keep a separate storage root/runroot; never prune/reset the host's own store.
    temporary = tempfile.mkdtemp(prefix='jeap-agent-it-')
    base = Path(temporary)
    home, project = base / 'home', base / 'project'
    home.mkdir(mode=0o700)
    shutil.copytree(ROOT / 'tests/integration/fixture', project)
    env = isolated_env(home)
    launcher = home / '.local/bin/jeap-agent-sandbox'

    def command(name, args, required=None):
        code, log = run([str(arg) for arg in args], project, env, timeout)
        (output / (name + '.log')).write_text(log)
        if code:
            print(log[-8000:], flush=True)
            raise ValueError(f'{name}: exit {code}; see {name}.log')
        if required is not None and not re.search(required, log, re.IGNORECASE):
            raise ValueError(f'{name}: expected output missing; see {name}.log')

    def install():
        # Require a prepared system toolchain rather than falling back to a
        # downloaded private wrapper with a shared per-user runroot.
        command('host-check', [sys.executable, '-c',
                'import sys; sys.path.insert(0, sys.argv[1]); '
                'from nested_setup import check_host; check_host()', ROOT / 'sandbox/enclave'])
        # The snapshot gets committed files but a new .git directory. Enclave
        # reads session Git identity from .env in that copy of the project.
        (project / '.env').write_text(
            'GIT_AUTHOR_NAME=Sandbox-Integration\nGIT_AUTHOR_EMAIL=it@localhost\n'
            'GIT_COMMITTER_NAME=Sandbox-Integration\nGIT_COMMITTER_EMAIL=it@localhost\n')
        for args in (['init', '-q'], ['add', '.'],
                     ['-c', 'user.name=Integration Test', '-c', 'user.email=it@localhost',
                      'commit', '-qm', 'Integration fixture']):
            subprocess.run(['git', *args], cwd=project, env=env, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        (home / 'host-sentinel.txt').write_text('must stay outside the sandbox\n')
        (project / 'host-only.txt').write_text('uncommitted host data\n')
        args = [ROOT / 'install', '--yes', '--skip-host-setup', '--preset', 'DEFAULT',
                '--dev-profile', 'java-25']
        if runtime:
            args += ['--runtime', runtime]
        command('install', args)
        if not launcher.is_file():
            raise ValueError('Installer did not create the launcher')

    def launch(name, args, required):
        # A new snapshot and ephemeral config/auth store on every invocation.
        command(name, [launcher, current_agent, '--no-banner', '--ephemeral', *args], required)
        if (project / 'README.txt').read_bytes() != (ROOT / 'tests/integration/fixture/README.txt').read_bytes():
            raise ValueError('Host fixture was modified')
        if (project / 'host-only.txt').read_text() != 'uncommitted host data\n':
            raise ValueError('Uncommitted host file was modified')

    installed = case('install', install)
    try:
        for current_agent in agents:
            prefix = current_agent + '.' if len(agents) > 1 else ''

            def agent_case(name, action):
                return case(prefix + name, action, owner=current_agent)

            if installed:
                # Each agent builds its real image using the one shared sandbox installation.
                started = agent_case('version', lambda: launch(prefix + 'version',
                               ['--rebuild', 'shell', '--', '-c', 'python3 cli_probe.py "$1" "$2"',
                                'probe', current_agent, '--version'], r'(?m)^JEAP_AGENT_VERSION_OK\r?$'))
                if not started:
                    for name in ('help', 'isolation', 'network', 'files', 'testcontainers'):
                        ET.SubElement(ET.SubElement(suite, 'testcase', classname=current_agent, name=prefix + name),
                                      'skipped', message='Agent image build/start failed; see version.log')
                    continue
                agent_case('help', lambda: launch(prefix + 'help',
                     ['shell', '--', '-c', 'python3 cli_probe.py "$1" "$2"',
                      'probe', current_agent, '--help'], r'(?m)^JEAP_AGENT_HELP_OK\r?$'))
                probe = ('set -eu; test -f README.txt; test ! -e host-only.txt; '
                         'test "$(id -u)" -ne 0; '
                         'printf "sandbox-only\\n" > sandbox-only.txt; '
                         'echo JEAP_SNAPSHOT_OK')

                def isolation():
                    session_root = home / '.local/state/jeap-agent-sandbox/sessions'
                    before = {patch: patch.stat().st_mtime_ns for patch in session_root.glob('*/changes.patch')}
                    launch(prefix + 'isolation', ['shell', '--', '-c', probe], 'JEAP_SNAPSHOT_OK')
                    if (project / 'sandbox-only.txt').exists():
                        raise ValueError('Sandbox wrote into the host checkout')
                    sessions = [patch for patch in session_root.glob('*/changes.patch')
                                if before.get(patch) != patch.stat().st_mtime_ns]
                    if not any('sandbox-only.txt' in patch.read_text() for patch in sessions):
                        raise ValueError('Snapshot changes were not exported as a patch')
                agent_case('isolation', isolation)
                agent_case('network', lambda: launch(prefix + 'network',
                     ['shell', '--', '-c', 'python3 boundary_probe.py network'], 'JEAP_NETWORK_BOUNDARIES_OK'))
                agent_case('files', lambda: launch(prefix + 'files',
                     ['shell', '--', '-c', 'python3 boundary_probe.py files "$1"',
                      'probe', str(home / 'host-sentinel.txt')], 'JEAP_FILE_BOUNDARIES_OK'))
                agent_case('testcontainers', lambda: launch(prefix + 'testcontainers',
                     ['shell', '--', '-c', 'set -eu; jeap-testcontainers smoke; echo JEAP_TESTCONTAINERS_OK'],
                     'JEAP_TESTCONTAINERS_OK'))
            else:
                for name in ('version', 'help', 'isolation', 'network', 'files', 'testcontainers'):
                    ET.SubElement(ET.SubElement(suite, 'testcase', classname=current_agent, name=prefix + name),
                                  'skipped', message='Installation failed')
    finally:
        def cleanup_run():
            cleanup_steps([
                ('containers and networks', lambda: cleanup(home, env)),
                ('private storage', lambda: remove_private_storage(home, env)),
                ('temporary directory ' + str(base), lambda: shutil.rmtree(base)),
            ])
        case('cleanup', cleanup_run)
    suite.set('tests', str(len(suite)))
    suite.set('failures', str(len(suite.findall('testcase/failure'))))
    suite.set('skipped', str(len(suite.findall('testcase/skipped'))))
    ET.ElementTree(suite).write(output / 'junit.xml', encoding='utf-8', xml_declaration=True)
    return not failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent', choices=[*AGENTS, 'all'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=1200, help='Timeout per command, seconds')
    parser.add_argument('--runtime', type=Path, help='Optional checksum-verified local Enclave binary')
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    if os.getuid() == 0:
        parser.error('Use a prepared non-root Linux runner')
    return 0 if exercise(args.agent, args.output.resolve(), args.timeout,
                         args.runtime.resolve() if args.runtime else None) else 1


if __name__ == '__main__':
    sys.exit(main())
