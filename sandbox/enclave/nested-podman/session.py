#!/usr/bin/env python3
"""Supervise one agent and its lazily activated, namespace-local Podman API."""
import argparse
import ctypes
import errno
import json
import os
import pwd
import re
from pathlib import Path
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time

FUSE_HINT = ('Run `jeap-agent-sandbox doctor` to check host access. If it passes, check /dev/fuse '
             'permissions for the mapped session identity: the host user may have access only through '
             'a supplementary group. Start a new session after correcting permissions.')
ROOT = Path('/tmp/jeap-nested-engine')
ENDPOINT = ROOT / 'client.sock'
# Keep equal to runner.ENGINE_PROFILE_LABELS; the stack with "unconfined" is the same policy.
ENGINE_PROFILE_LABELS = ('jeap-agent-engine (enforce)', 'jeap-agent-engine//&unconfined (enforce)')


def state():
    return dict((key, value.strip()) for key, value in
                (line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line))


def check_security_prerequisites():
    current = state()
    if (os.getuid() != 0 or current['NoNewPrivs'] != '1' or current['Seccomp'] != '2'
            or Path('/proc/self/attr/current').read_text().strip() not in ENGINE_PROFILE_LABELS):
        raise ValueError('Missing session security prerequisites')


def drop_privileges(uid, gid):
    if uid <= 0 or gid <= 0:
        raise ValueError('Agent UID/GID must be non-root')
    libc = ctypes.CDLL(None, use_errno=True)
    for cap in range(int(Path('/proc/sys/kernel/cap_last_cap').read_text()) + 1):
        if libc.prctl(24, cap, 0, 0, 0):
            raise OSError(ctypes.get_errno(), 'Cannot remove capability from bounding set')
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    current = state()
    if int(current['CapEff'], 16) or int(current['CapBnd'], 16) or current['NoNewPrivs'] != '1':
        raise ValueError('Failed to remove agent capabilities')


def terminate(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def trust_direct_endpoints(certs, bundle=Path('/run/jeap-host-ca.crt')):
    """Registries on direct ports bypass the gateway MITM and present host-trusted certificates."""
    endpoints = [item for item in os.environ.get('JEAP_DIRECT_ENDPOINTS', '').split(',') if item]
    if not endpoints:
        return
    if not bundle.is_file():
        raise RuntimeError('Direct registry endpoints require the host CA bundle')
    for endpoint in endpoints:
        if (not re.fullmatch(r'[a-z0-9.-]+:[0-9]{1,5}', endpoint) or '..' in endpoint
                or not 1 <= int(endpoint.rsplit(':', 1)[1]) <= 65535):
            raise ValueError('Invalid direct registry endpoint: ' + endpoint)
        directory = certs / endpoint
        directory.mkdir(parents=True, mode=0o755)
        (directory / 'ca.crt').write_bytes(bundle.read_bytes())


def overlay_prerequisite_error():
    fuse = Path('/dev/fuse')
    if not fuse.is_char_device():
        return 'Private Overlay store requires /dev/fuse inside the session. ' + FUSE_HINT
    try:
        fuse.open('r+b', buffering=0).close()
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EPERM, errno.ENOENT):
            raise
        return (f'Private Overlay store cannot open /dev/fuse for reading and writing inside the session: '
                f'{error}. ' + FUSE_HINT)
    if not os.access('/usr/bin/fuse-overlayfs', os.X_OK):
        return 'Private Overlay store requires fuse-overlayfs. Rebuild the sandbox image with `jeap-agent-sandbox <agent> --rebuild`.'
    return None


def reject(client, message):
    """Answer one request with a Docker API error so clients show the cause."""
    body = json.dumps({'message': message}).encode()
    try:
        client.settimeout(2)
        request = b''
        while b'\r\n\r\n' not in request and len(request) < 65536:
            data = client.recv(4096)
            if not data:
                break
            request += data
        headers, _, received_body = request.partition(b'\r\n\r\n')
        payload = b'' if headers.startswith(b'HEAD ') else body
        client.sendall(b'HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n'
                       b'Content-Length: ' + str(len(body)).encode() + b'\r\nConnection: close\r\n\r\n' + payload)
        client.shutdown(socket.SHUT_WR)
        # Let a client still writing its upload finish and read the error response.
        length = re.search(rb'(?im)^content-length:[ \t]*([0-9]{1,19})[ \t]*\r?$', headers)
        streamed = re.search(rb'(?im)^transfer-encoding:', headers)
        remaining = int(length[1]) - len(received_body) if length else 0
        deadline = time.monotonic() + 2
        while streamed or remaining > 0:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                break
            client.settimeout(timeout)
            chunk = client.recv(65536 if streamed else min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
    except OSError:
        pass


class SessionEngine:
    def __init__(self, uid, gid):
        self.uid, self.gid = uid, gid
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.process = self.log = self.listener = None
        # Device passthrough is fixed at session start; a missing prerequisite stays missing.
        self.prerequisite_error = None
        self.reported = set()
        self.connections = set()
        self.command = ['podman', '--remote=false', '--root', str(ROOT / 'store'),
                        '--runroot', str(ROOT / 'runroot'), '--storage-driver=overlay',
                        '--storage-opt=overlay.mount_program=/usr/bin/fuse-overlayfs',
                        '--cgroup-manager=cgroupfs', '--events-backend=file']
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('DOCKER_', 'CONTAINER_', 'CONTAINERS_', '_CONTAINERS_',
                                           'PODMAN_', 'TESTCONTAINERS_'))}
        self.env.update(HOME=str(ROOT / 'home'), XDG_CONFIG_HOME=str(ROOT / 'config'),
                        XDG_DATA_HOME=str(ROOT / 'data'), XDG_RUNTIME_DIR=str(ROOT / 'runtime'),
                        CONTAINERS_CONF=str(ROOT / 'containers.conf'),
                        _CONTAINERS_USERNS_CONFIGURED='done',
                        _CONTAINERS_ROOTLESS_UID=str(uid), _CONTAINERS_ROOTLESS_GID=str(gid))

    def listen(self):
        ROOT.mkdir(mode=0o711)  # Refuse stale or user-controlled state.
        for name in ('home', 'config', 'data', 'runtime', 'store'):
            (ROOT / name).mkdir(mode=0o700)
        (ROOT / 'containers.conf').write_text(
            '[containers]\nkeyring=false\ncgroups="disabled"\ncgroupns="host"\n'
            'dns_servers=["10.0.2.3"]\nnetns="slirp4netns"\n[network]\ndefault_rootless_network_cmd="slirp4netns"\n'
            '[engine]\nlock_type="file"\n')
        # containers/image reads per-registry CAs from $HOME, not XDG_CONFIG_HOME.
        trust_direct_endpoints(ROOT / 'home/.config/containers/certs.d')
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(ENDPOINT))
        os.chown(ENDPOINT, self.uid, self.gid)
        ENDPOINT.chmod(0o600)
        self.listener.listen(32)
        self.listener.settimeout(0.5)
        threading.Thread(target=self.accept, daemon=True).start()

    def activate(self):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('Session is closing')
            endpoint = ROOT / 'runtime/api.sock'
            if self.prerequisite_error:
                raise RuntimeError(self.prerequisite_error)
            if self.process is None:
                self.prerequisite_error = overlay_prerequisite_error()
                if self.prerequisite_error:
                    raise RuntimeError(self.prerequisite_error)
                info = json.loads(subprocess.check_output([*self.command, 'info', '--format=json'],
                                                         env=self.env, text=True, timeout=20))
                if (not info['host']['security']['rootless']
                        or info['store']['graphRoot'] != str(ROOT / 'store')
                        or info['store']['graphDriverName'] != 'overlay'):
                    raise ValueError('Unexpected engine storage or privileges')
                self.log = (ROOT / 'service.log').open('w')
                self.process = subprocess.Popen([*self.command, 'system', 'service', '--time=0',
                                                 'unix://' + str(endpoint)], env=self.env,
                                                stdout=self.log, stderr=self.log)
                deadline = time.monotonic() + 15
                while not endpoint.exists():
                    if self.process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError('Engine startup failed: ' + (ROOT / 'service.log').read_text()[-2000:])
                    time.sleep(0.05)
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            upstream.settimeout(5)
            upstream.connect(str(endpoint))
            upstream.settimeout(None)
            self.connections.add(upstream)
            return upstream

    def accept(self):
        while not self.closed.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                self.connections.add(client)
            threading.Thread(target=self.forward, args=(client,), daemon=True).start()

    def forward(self, client):
        upstream = None
        try:
            upstream = self.activate()
            # Relay raw streams, including Docker's upgraded exec/log streams. Clients half-close
            # to signal stdin EOF and keep reading, so EOF is forwarded per direction.
            with selectors.DefaultSelector() as selector:
                selector.register(client, selectors.EVENT_READ, upstream)
                selector.register(upstream, selectors.EVENT_READ, client)
                open_directions = 2
                engine_done = False
                while open_directions and not self.closed.is_set():
                    for key, _ in selector.select(timeout=0.5):
                        data = key.fileobj.recv(65536)
                        if data:
                            try:
                                key.data.sendall(data)
                            except (BrokenPipeError, ConnectionResetError):
                                if engine_done and key.data is upstream:
                                    return  # A pooled client reused a connection the engine closed.
                                raise
                            continue
                        engine_done = engine_done or key.fileobj is upstream
                        selector.unregister(key.fileobj)
                        open_directions -= 1
                        try:
                            key.data.shutdown(socket.SHUT_WR)
                        except OSError:
                            return
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            if upstream is None and str(error) == self.prerequisite_error:
                reject(client, self.prerequisite_error)
            # close() deliberately interrupts active relay sockets on shutdown.
            if not self.closed.is_set() and str(error) not in self.reported:
                if str(error) == self.prerequisite_error:
                    self.reported.add(str(error))
                print('Private engine: ' + str(error), file=sys.stderr, flush=True)
        finally:
            with self.lock:
                for connection in (client, upstream):
                    if connection:
                        self.connections.discard(connection)
                        connection.close()

    def close(self):
        self.closed.set()
        if self.listener:
            self.listener.close()
        with self.lock:
            for connection in self.connections:
                connection.close()
            self.connections.clear()
            terminate(self.process)
            if self.log:
                self.log.close()
            if self.process:
                subprocess.run([*self.command, 'system', 'reset', '--force'], env=self.env,
                               check=True, timeout=45, stdout=subprocess.DEVNULL)
        ENDPOINT.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    parser.add_argument('--client', action='store_true')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('Missing agent command')
    if args.client:
        account = pwd.getpwuid(args.uid)
        os.environ.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
        drop_privileges(args.uid, args.gid)
        os.execvpe(command[0], command, os.environ)
    check_security_prerequisites()
    # In the separately mapped userns, even engine NET_ADMIN cannot read/alter the
    # gateway firewall. Refuse a namespace layout that grants that authority.
    firewall = subprocess.run(['iptables', '-S'], capture_output=True, timeout=5)
    if firewall.returncode == 0:
        raise ValueError('Engine has authority over gateway networking')
    engine = SessionEngine(args.uid, args.gid)
    child = None
    try:
        engine.listen()
        env = dict(os.environ, DOCKER_HOST='unix://' + str(ENDPOINT),
                   TESTCONTAINERS_HOST_OVERRIDE='127.0.0.1', TESTCONTAINERS_RYUK_DISABLED='true',
                   TESTCONTAINERS_REUSE_ENABLE='false', TESTCONTAINERS_CHECKS_DISABLE='true')
        account = pwd.getpwuid(args.uid)
        env.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
        env.pop('ENCLAVE_RUNTIME_UID', None)
        env.pop('ENCLAVE_RUNTIME_GID', None)
        child = subprocess.Popen([sys.executable, __file__, '--client', '--uid', str(args.uid),
                                  '--gid', str(args.gid), '--', *command], env=env)
        return child.wait()
    finally:
        terminate(child)
        engine.close()


if __name__ == '__main__':
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit('Private engine: ' + str(error))
