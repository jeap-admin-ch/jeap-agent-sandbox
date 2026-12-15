#!/usr/bin/env python3
"""Use the session's private Testcontainers engine; retain legacy diagnostics."""
import argparse
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


# Newer kernels report the private profile stacked with "unconfined"; the
# stack confines to the intersection, so it is the same policy.
ENGINE_PROFILE_LABELS = ('jeap-agent-engine (enforce)', 'jeap-agent-engine//&unconfined (enforce)')


class Blocked(RuntimeError):
    pass


def check_boundary(uid, container, status, sockets):
    """Prerequisite checks, not an attestation of the complete sandbox policy."""
    if not container or uid == 0:
        raise Blocked("Run inside an Enclave sandbox as its non-root agent user.")
    if any(sockets):
        raise Blocked("An external container-engine socket is present; refusing to use it.")
    if int(status.get('CapEff', '1'), 16) != 0:
        raise Blocked("Outer effective capabilities must be empty.")
    if status.get('NoNewPrivs') != '1' or status.get('Seccomp') != '2':
        raise Blocked("Keep outer no-new-privileges and seccomp filtering enabled.")


def preflight():
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    status = {key: value.strip() for key, value in status.items()}
    check_boundary(os.geteuid(), Path('/.dockerenv').exists() or Path('/run/.containerenv').exists(),
                   status, [Path(p).exists() for p in ('/var/run/docker.sock', '/run/podman/podman.sock')])
    if os.environ.get('DOCKER_HOST') == 'unix:///tmp/jeap-nested-engine/client.sock':
        if Path('/proc/self/attr/current').read_text().strip() not in ENGINE_PROFILE_LABELS:
            raise Blocked('The private session profile is not enforcing.')
        return {key: status[key] for key in ('CapEff', 'NoNewPrivs', 'Seccomp')}
    if not shutil.which('unshare'):
        raise Blocked("Missing unshare; enable the nested-podman feature.")
    probe = subprocess.run(['unshare', '--user', '--map-root-user', 'true'],
                           capture_output=True, text=True, timeout=10)
    if probe.returncode:
        raise Blocked("User namespaces are blocked by the current outer sandbox/host policy. "
                      "Rootless Podman cannot start. No security settings were changed. "
                      + probe.stderr.strip())
    missing = [name for name in ('podman', 'crun', 'slirp4netns') if not shutil.which(name)]
    if missing:
        raise Blocked("Enable the nested-podman feature; missing: " + ', '.join(missing))
    return {key: status[key] for key in ('CapEff', 'NoNewPrivs', 'Seccomp')}


def engine_environment(root, inherited):
    env = dict(inherited)
    # Never inherit remote-engine selection or user-supplied engine configuration.
    for key in list(env):
        if key.startswith(('DOCKER_', 'CONTAINER_', 'CONTAINERS_', 'PODMAN_', 'TESTCONTAINERS_')):
            del env[key]
    env.pop('_CONTAINERS_USERNS_CONFIGURED', None)
    env.update(XDG_RUNTIME_DIR=str(root / 'runtime'),
               CONTAINERS_CONF=str(root / 'containers.conf'),
               CONTAINERS_STORAGE_CONF=str(root / 'storage.conf'))
    return env


def test_environment(engine_env, endpoint):
    return dict(engine_env, DOCKER_HOST='unix://' + str(endpoint),
                TESTCONTAINERS_HOST_OVERRIDE='127.0.0.1', TESTCONTAINERS_RYUK_DISABLED='true',
                TESTCONTAINERS_REUSE_ENABLE='false')


def stop_process(process):
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        return
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=10)


def api_ready(endpoint, *, supervised=False):
    connection = http.client.HTTPConnection('localhost', timeout=1)
    try:
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(1)
        connection.sock.connect(str(endpoint))
        connection.request('GET', '/_ping')
        response = connection.getresponse()
        body = response.read()
        if supervised and response.status == 500:
            try:
                message = json.loads(body)['message']
            except (ValueError, KeyError, TypeError):
                message = None
            if message:
                raise Blocked(message)
        return response.status == 200 and body == b'OK'
    except OSError:
        return False
    finally:
        connection.close()


class Engine:
    """One private store/API per command; never operate on the user's store."""
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix='jeap-tc-'))
        self.env = engine_environment(self.root, os.environ)
        self.command = ['podman', '--remote=false']
        self.endpoint = self.root / 'runtime/podman.sock'
        self.service = self.log = None
        self.verified = False

    def call(self, *args, timeout=30):
        return subprocess.run([*self.command, *args], env=self.env, capture_output=True,
                              text=True, timeout=timeout)

    def start(self):
        print('Legacy standalone engine: using VFS because the supervised session endpoint is absent. '
              'VFS copies parent layers and can consume substantially more disk space.', file=sys.stderr)
        (self.root / 'runtime').mkdir(mode=0o700)
        (self.root / 'storage.conf').write_text(
            '[storage]\ndriver = "vfs"\n'
            'graphroot = ' + json.dumps(str(self.root / 'storage')) + '\n'
            'runroot = ' + json.dumps(str(self.root / 'runroot')) + '\n')
        (self.root / 'containers.conf').write_text(
            '[containers]\ncgroups = "disabled"\nnetns = "slirp4netns"\n'
            '[engine]\ncgroup_manager = "cgroupfs"\nevents_logger = "file"\nruntime = "crun"\n')
        info = self.call('info', '--format', 'json')
        if info.returncode:
            raise Blocked('Rootless Podman initialization failed (UID mappings or nested mounts may be blocked): '
                          + info.stderr.strip())
        data = json.loads(info.stdout)
        if (data.get('host', {}).get('security', {}).get('rootless') is not True
                or Path(data.get('store', {}).get('graphRoot', '/')).resolve() != self.root / 'storage'
                or data.get('store', {}).get('graphDriverName') != 'vfs'):
            raise Blocked('Podman did not select the private rootless VFS store; refusing to continue.')
        self.verified = True
        self.log = (self.root / 'service.log').open('w')
        self.service = subprocess.Popen([*self.command, 'system', 'service', '--time=0',
                                         'unix://' + str(self.endpoint)], env=self.env,
                                        stdout=self.log, stderr=self.log, start_new_session=True)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.service.poll() is not None:
                break
            if api_ready(self.endpoint):
                return
            time.sleep(0.1)
        raise Blocked('Private Podman API did not become ready: ' + (self.root / 'service.log').read_text())

    def close(self):
        # Stop the API before cleanup to prevent creation of new containers.
        stop_process(self.service)
        if self.log:
            self.log.close()
        if self.verified:
            result = self.call('system', 'reset', '--force', timeout=60)
            if result.returncode:
                raise Blocked(f'Private engine cleanup failed; retained {self.root}: {result.stderr.strip()}')
        # Failed initialization may leave files owned by mapped UIDs. Do not
        # silently claim cleanup succeeded or fall back to host privileges.
        try:
            shutil.rmtree(self.root)
        except OSError as error:
            raise Blocked(f'Could not clean private directory {self.root}: {error}') from error


def run_command(engine, command):
    child = subprocess.Popen(command, env=test_environment(engine.env, engine.endpoint), start_new_session=True)
    try:
        return child.wait()
    finally:
        stop_process(child)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('doctor', help='Check prerequisites and the private Docker-compatible API')
    run = commands.add_parser('run', help='Run a test command with a private rootless engine')
    run.add_argument('command', nargs=argparse.REMAINDER)
    smoke = commands.add_parser('smoke', help='Run the bundled PostgreSQL Testcontainers smoke test')
    smoke.add_argument('--image', default='docker.io/library/postgres:17-alpine')
    args = parser.parse_args(argv)
    command = getattr(args, 'command', [])
    if command[:1] == ['--']:
        command = command[1:]
    if args.action == 'run' and not command:
        parser.error('run requires a command after --')
    report = preflight()
    print('Outer sandbox prerequisites: ' + json.dumps(report), file=sys.stderr)
    if os.environ.get('DOCKER_HOST') == 'unix:///tmp/jeap-nested-engine/client.sock':
        if not Path('/dev/fuse').is_char_device():
            raise Blocked('The private Overlay store requires /dev/fuse inside the session. Grant read/write '
                          'access to /dev/fuse on the host, check it with `jeap-agent-sandbox doctor` '
                          'and start a new session.')
        if not os.access('/usr/bin/fuse-overlayfs', os.X_OK):
            raise Blocked('The private Overlay store requires fuse-overlayfs. Rebuild the sandbox image with `jeap-agent-sandbox <agent> --rebuild`.')
        endpoint = Path('/tmp/jeap-nested-engine/client.sock')
        # The first request activates the supervised engine, which can need time
        # for initial storage setup. No second engine or user namespace is made.
        deadline = time.monotonic() + 40
        while not api_ready(endpoint, supervised=True):
            if time.monotonic() >= deadline:
                raise Blocked('The private session engine did not become ready.')
            time.sleep(0.2)
        if args.action == 'doctor':
            print('PASS: private session engine ready; no host engine socket is used.')
            return 0
        with tempfile.TemporaryDirectory(prefix='jeap-tc-smoke-') as temporary:
            if args.action == 'smoke':
                target = Path(temporary) / 'smoke'
                shutil.copytree('/usr/local/share/jeap-testcontainers-smoke', target)
                command = ['mvn', '-B', '-f', str(target / 'pom.xml'),
                           '-Dtestcontainers.postgres.image=' + args.image, 'test']
            child = subprocess.Popen(command, start_new_session=True)
            try:
                return child.wait()
            finally:
                stop_process(child)
    engine = Engine()
    try:
        engine.start()
        if args.action == 'doctor':
            print('PASS: private rootless Podman API ready. Nested containers and egress still require smoke tests.')
            return 0
        if args.action == 'smoke':
            source = Path('/usr/local/share/jeap-testcontainers-smoke')
            target = engine.root / 'smoke'
            shutil.copytree(source, target)
            command = ['mvn', '-B', '-f', str(target / 'pom.xml'),
                       '-Dtestcontainers.postgres.image=' + args.image, 'test']
        return run_command(engine, command)
    finally:
        engine.close()


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print('BLOCKED: ' + str(error), file=sys.stderr)
        sys.exit(2)
