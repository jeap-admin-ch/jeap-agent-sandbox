#!/usr/bin/env python3
"""Disposable prerequisite experiment, not an Enclave runtime/security profile."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import pwd
import platform
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.request import urlopen
from urllib.error import URLError

USER_NS = 0x10000000
MOUNT_NS = 0x00020000
HERE = Path(__file__).resolve().parent


def seccomp_profile(base, engine=False):
    # Extend the caller-reviewed Docker baseline with only the probe's operations.
    if base.get('defaultAction') != 'SCMP_ACT_ERRNO':
        raise ValueError('Expected a deny-by-default Docker seccomp baseline')
    result = json.loads(json.dumps(base))
    for flag in (USER_NS, MOUNT_NS):
        result['syscalls'].append({
            'names': ['unshare'], 'action': 'SCMP_ACT_ALLOW',
            'args': [{'index': 0, 'value': flag, 'op': 'SCMP_CMP_EQ'}]})
    # AppArmor restricts mount paths/types; seccomp cannot inspect path strings.
    result['syscalls'].append({'names': ['mount', 'umount2'], 'action': 'SCMP_ACT_ALLOW'})
    if engine:
        result['syscalls'].append({'names': ['clone'], 'action': 'SCMP_ACT_ALLOW',
                                  'args': [{'index': 0, 'value': MOUNT_NS | 17, 'op': 'SCMP_CMP_EQ'}]})
        result['syscalls'].append({'names': ['pivot_root', 'sethostname'], 'action': 'SCMP_ACT_ALLOW'})
        # crun exec joins the already-created inner container namespaces.
        for namespace in (0, MOUNT_NS, 0x04000000, 0x08000000, 0x20000000, 0x40000000):
            result['syscalls'].append({'names': ['setns'], 'action': 'SCMP_ACT_ALLOW',
                                      'args': [{'index': 1, 'value': namespace, 'op': 'SCMP_CMP_EQ'}]})
        # Use the AppArmor-mediated classic mount path; do not enable new mount APIs.
        result['syscalls'].append({'names': ['open_tree', 'mount_setattr'],
                                  'action': 'SCMP_ACT_ERRNO', 'errnoRet': 38})
        result['syscalls'].append({'names': ['clone'], 'action': 'SCMP_ACT_ALLOW',
                                  'args': [{'index': 0, 'value': 0x6c020011, 'op': 'SCMP_CMP_EQ'}]})

    return result


def subordinate_range(path, username, own_id):
    for line in path.read_text().splitlines():
        fields = line.split(':')
        if len(fields) != 3 or fields[0] not in (username, str(os.getuid())):
            continue
        start, count = map(int, fields[1:])
        if count >= 65536 and start > 0 and not start <= own_id < start + 65536:
            return start, 65536
    raise ValueError(f'No suitable 65536-ID subordinate range in {path}')


def status():
    return {key: value.strip() for line in Path('/proc/self/status').read_text().splitlines()
            if ':' in line for key, value in [line.split(':', 1)]
            if key in ('CapEff', 'CapBnd', 'NoNewPrivs', 'Seccomp')}


def inside(engine=False, premapped=False):
    outer_uid, outer_gid = os.getuid(), os.getgid()
    if Path(os.environ['JEAP_PROBE_SENTINEL']).exists():
        raise ValueError('Unmounted host sentinel visible')
    before = status()
    if before['NoNewPrivs'] != '1' or before['Seccomp'] != '2':
        raise ValueError('Unexpected outer privileges')
    if premapped:
        outer_uid = int(os.environ['JEAP_PROBE_HOST_UID'])
        outer_gid = int(os.environ['JEAP_PROBE_HOST_GID'])
        for kind, host_id in (('uid', outer_uid), ('gid', outer_gid)):
            mapping = [tuple(map(int, line.split())) for line in Path('/proc/self/' + kind + '_map').read_text().splitlines()]
            mapped_host_user = any(start <= host_id < start + count for _, start, count in mapping)
            keep_id = os.environ.get('JEAP_PROBE_KEEP_ID') == '1'
            valid = ((host_id, 0, 1) in mapping and mapping[0] == (0, 1, host_id)) if keep_id else (
                mapped_host_user and not any(start == 0 for _, start, _ in mapping))
            if host_id <= 0 or not valid:
                raise ValueError('Unexpected rootless ' + kind + ' mapping')
        if Path('/proc/self/attr/current').read_text().strip() != 'jeap-nested-engine-probe (enforce)':
            raise ValueError('Engine AppArmor profile is not enforcing')
    elif os.getuid() == 0 or int(before['CapEff'], 16):
        raise ValueError('Unexpected outer privileges')
    print('OUTER ' + json.dumps(before), flush=True)
    print('APPARMOR ' + Path('/proc/self/attr/current').read_text().strip(), flush=True)
    libc = ctypes.CDLL(None, use_errno=True)

    def syscall(name, *args):
        if getattr(libc, name)(*args):
            error = ctypes.get_errno()
            raise OSError(error, f'{name}: {os.strerror(error)}')

    if not premapped:
        syscall('unshare', USER_NS)
        print('READY_FOR_MAPPING', flush=True)
        if sys.stdin.readline().strip() != 'MAPPED':
            raise ValueError('Mapping handshake failed')
    print('UID_MAP ' + repr(Path('/proc/self/uid_map').read_text().strip()), flush=True)
    print('GID_MAP ' + repr(Path('/proc/self/gid_map').read_text().strip()), flush=True)
    if os.getuid() != 0 or os.getgid() != 0:
        raise ValueError('Expected namespace-local root mapped to the host user')
    # Capabilities gained here apply only in the newly created child user namespace.
    print('INNER ' + json.dumps(status()), flush=True)
    gateway_userns = os.environ.get('JEAP_PROBE_GATEWAY_USERNS')
    if gateway_userns:
        if os.readlink('/proc/self/ns/user') == gateway_userns:
            raise ValueError('Engine shares gateway user namespace')
        change = subprocess.run(['iptables', '-F', 'OUTPUT'], capture_output=True, text=True, timeout=5)
        if change.returncode == 0:
            raise ValueError('Engine can change gateway firewall')
        with urlopen('http://127.0.0.1:18080', timeout=3) as response:
            if response.read() != b'GATEWAY_ALLOWED':
                raise ValueError('Allowed gateway request failed')
        try:
            urlopen('http://127.0.0.1:18081', timeout=3)
        except URLError:
            pass
        else:
            raise ValueError('Blocked gateway destination reachable')
        print('PASS gateway userns separation, firewall mutation denied, allow/deny destinations', flush=True)
        if os.environ.get('JEAP_PROBE_SEPARATE_IDS') == '1':
            spoof = subprocess.run(['python3', '-c',
                'import os,urllib.request; os.setgid(101); os.setuid(101); '
                'urllib.request.urlopen("http://127.0.0.1:18081",timeout=3).read()'],
                capture_output=True, text=True, timeout=5)
            if spoof.returncode == 0 or 'URLError' not in spoof.stderr:
                raise ValueError('Gateway owner-rule impersonation test failed: ' + spoof.stderr)
            print('PASS gateway UID impersonation denied', flush=True)
    if not premapped:
        syscall('unshare', MOUNT_NS)
    print('PASS mount namespace', flush=True)
    target = b'/tmp/jeap-nested-probe'
    os.mkdir(target)
    syscall('mount', b'tmpfs', target, b'tmpfs', 6, b'size=1m')  # nosuid,nodev
    try:
        test_file = Path(os.fsdecode(target)) / 'mapped-owner'
        test_file.write_text('mapping proof')
        os.chown(test_file, 65534, 65534)
        if (test_file.stat().st_uid, test_file.stat().st_gid) != (65534, 65534):
            raise ValueError('Multi-ID ownership failed')
        print('PASS tmpfs and multi-ID ownership', flush=True)
        denied = b'/tmp/jeap-nested-denied'
        os.mkdir(denied)
        if libc.mount(b'tmpfs', denied, b'tmpfs', 6, b'size=1m') == 0:
            libc.umount2(denied, 0)
            raise ValueError('AppArmor unexpectedly allowed a mount outside the probe directory')
        denied_namespace = 0x08000000 if premapped else 0x40000000
        if libc.unshare(denied_namespace) == 0:
            raise ValueError('Seccomp unexpectedly allowed the negative-test namespace')
        if premapped:
            # x86-64 open_tree + move_mount: prove the modern mount path is confined too.
            fd = libc.syscall(428, -100, target, 0x80001)
            if fd < 0:
                raise OSError(ctypes.get_errno(), 'open_tree clone failed')
            try:
                if libc.syscall(429, fd, b'', -100, denied, 4) == 0 or ctypes.get_errno() != 13:
                    raise ValueError('Expected AppArmor EACCES for move_mount outside probe tree')
            finally:
                os.close(fd)
            print('PASS denied modern move_mount', flush=True)
        if any(Path(p).exists() for p in ('/var/run/docker.sock', '/run/podman/podman.sock')):
            raise ValueError('External engine socket visible')
        print('PASS denied mount, denied namespace operation, no engine socket', flush=True)
    finally:
        syscall('umount2', target, 0)
    if engine:
        root = Path('/tmp/jeap-nested-engine')
        root.mkdir(mode=0o700)
        (root / 'runtime').mkdir(mode=0o700)
        (root / 'containers.conf').write_text('[containers]\nkeyring = false\ncgroups = "disabled"\ncgroupns = "host"\n')
        if premapped:
            with (root / 'containers.conf').open('a') as config:
                config.write('netns = "slirp4netns"\n[network]\ndefault_rootless_network_cmd = "slirp4netns"\n')
        for directory in ('home', 'config', 'data'):
            (root / directory).mkdir(mode=0o700)
        env = dict(os.environ, HOME=str(root / 'home'), XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'), CONTAINERS_CONF=str(root / 'containers.conf'), XDG_RUNTIME_DIR=str(root / 'runtime'),
                   _CONTAINERS_USERNS_CONFIGURED='done',
                   _CONTAINERS_ROOTLESS_UID=str(outer_uid), _CONTAINERS_ROOTLESS_GID=str(outer_gid))
        command = ['podman', '--remote=false', '--root', str(root / 'store'),
                   '--runroot', str(root / 'runroot'), '--storage-driver', 'vfs',
                   '--cgroup-manager', 'cgroupfs', '--events-backend', 'file']
        info = json.loads(subprocess.check_output([*command, 'info', '--format', 'json'],
                                                  env=env, text=True, timeout=20))
        if (info.get('host', {}).get('security', {}).get('rootless') is not True
                or info.get('store', {}).get('graphRoot') != str(root / 'store')
                or info.get('store', {}).get('graphDriverName') != 'vfs'):
            raise ValueError('Podman did not select the expected private rootless VFS store')
        print('PASS Podman info in mapped namespace', flush=True)
        subprocess.run([*command, 'load', '-i', '/probe-image.tar'], env=env, check=True, timeout=30)
        inner_mounts = [] if premapped else ['--mount=type=bind,source=/proc,destination=/proc,ro',
                                              '--tmpfs=/sys:ro,nosuid,nodev,noexec,size=1m']
        subprocess.run([*command, 'run', '--rm', '--pull=never', '--network=none',
                        '--cgroups=disabled', '--cgroupns=host',
                        *inner_mounts,
                        '--env', 'JEAP_OUTER_PID_NS=' + (os.readlink('/proc/self/ns/pid') if premapped else ''),
                        '--env', 'JEAP_PROBE_SENTINEL=' + os.environ['JEAP_PROBE_SENTINEL'],
                        'alpine:3.24.1', 'sh', '-ec',
                        'id; test ! -S /var/run/docker.sock; test ! -S /run/podman/podman.sock; '
                        'test ! -e "$JEAP_PROBE_SENTINEL"; '
                        'if test -n "$JEAP_OUTER_PID_NS"; then '
                        'test "$(readlink /proc/1/ns/pid)" != "$JEAP_OUTER_PID_NS"; '
                        'test ! -e /proc/1/root/probe; echo INNER_PID_VIEW_OK; fi; echo INNER_CONTAINER_OK'],
                       env=env, check=True, timeout=30)
        print('PASS inner application container', flush=True)
        if Path('/probe-postgres.tar').exists():
            subprocess.run([*command, 'load', '-i', '/probe-postgres.tar'], env=env, check=True, timeout=60)
            sql = ('initdb -D /tmp/pgdata --auth=trust >/tmp/initdb.log; '
                   'pg_ctl -D /tmp/pgdata -o "-c listen_addresses= -k /tmp" -w start; '
                   'trap "pg_ctl -D /tmp/pgdata -m fast -w stop" EXIT; '
                   'result=$(psql -h /tmp -U postgres -Atc "SELECT 42"); '
                   'test "$result" = 42; echo POSTGRES_SELECT_42_OK')
            subprocess.run([*command, 'run', '--rm', '--pull=never', '--network=none',
                            '--cgroups=disabled', '--cgroupns=host', '--user=postgres',
                            *inner_mounts, '--entrypoint', 'sh',
                            'postgres:17-alpine', '-ec', sql], env=env, check=True, timeout=45)
            print('PASS PostgreSQL initdb, SQL query and shutdown (not Testcontainers)', flush=True)
            java_class = 'JdbcPostgresProbe' if premapped else 'MappedPostgresProbe'
            if Path('/probe-java/' + java_class + '.class').exists():
                endpoint = root / 'runtime/podman.sock'
                log_path = root / 'service.log'
                with log_path.open('w') as log:
                    service = subprocess.Popen([*command, 'system', 'service', '--time=0', 'unix://' + str(endpoint)],
                                               env=env, stdout=log, stderr=log)
                    try:
                        deadline = time.monotonic() + 10
                        while not endpoint.exists() and service.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.1)
                        if not endpoint.exists():
                            raise ValueError('Private API failed: ' + log_path.read_text())
                        child_env = dict(env, DOCKER_HOST='unix://' + str(endpoint),
                                         TESTCONTAINERS_HOST_OVERRIDE='127.0.0.1',
                                         TESTCONTAINERS_RYUK_DISABLED='true', TESTCONTAINERS_CHECKS_DISABLE='true')
                        client_command = ['java', '-cp', '/probe-java:/probe-java/*', java_class]
                        if premapped:
                            client_home = root / 'client'
                            client_home.mkdir(mode=0o700)
                            os.chown(client_home, 1000, 1000)
                            root.chmod(0o711)
                            (root / 'runtime').chmod(0o711)
                            (root / 'store').chmod(0o700)
                            os.chown(endpoint, 1000, 1000)
                            endpoint.chmod(0o600)
                            child_env.update(HOME=str(client_home), XDG_CONFIG_HOME=str(client_home),
                                             XDG_DATA_HOME=str(client_home), XDG_RUNTIME_DIR=str(client_home))
                            client_command = ['python3', '/probe/client_probe.py']
                        subprocess.run(client_command,
                                       env=child_env, check=True, timeout=75)
                        remaining = subprocess.check_output([*command, 'ps', '-aq'], env=env, text=True, timeout=10)
                        if remaining.strip():
                            raise ValueError('Testcontainers left containers in its private store: ' + remaining)
                        print('PASS Testcontainers API, PostgreSQL SQL and empty container store', flush=True)
                    finally:
                        service.terminate()
                        try:
                            service.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            service.kill()
                            service.wait(timeout=10)
                        print('PODMAN_API_LOG ' + log_path.read_text()[-6000:], flush=True)
    return 0


def run(args):
    if os.getuid() == 0:
        raise ValueError('Run as the ordinary host user, not sudo/root')
    if platform.machine() != 'x86_64':
        raise ValueError('This experimental clone filter has only been reviewed for x86-64')
    username = pwd.getpwuid(os.getuid()).pw_name
    mappings = [(tool, own, subordinate_range(Path(path), username, own))
                for tool, path, own in [('newuidmap', '/etc/subuid', os.getuid()),
                                        ('newgidmap', '/etc/subgid', os.getgid())]]
    profile = seccomp_profile(json.loads(args.seccomp_base.read_text()), args.engine)
    name = 'jeap-namespace-probe-' + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix='jeap-namespace-probe-') as temporary:
        seccomp = Path(temporary) / 'seccomp.json'
        seccomp.write_text(json.dumps(profile))
        sentinel = Path(temporary) / 'host-only-sentinel'
        sentinel.write_text('must not be visible in either container')
        command = ['docker', 'create', '-i', '--name', name, '--pull', 'never',
                   '--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                   '--security-opt', 'seccomp=' + str(seccomp),
                   '--security-opt', 'apparmor=' + args.apparmor,
                   '--user', f'{os.getuid()}:{os.getgid()}', '--entrypoint', 'python3',
                   '--env', 'JEAP_PROBE_SENTINEL=' + str(sentinel),
                   '--mount', f'type=bind,src={Path(__file__).resolve()},dst=/probe.py,readonly',
                   *(['--mount', f'type=bind,src={args.archive.resolve()},dst=/probe-image.tar,readonly'] if args.engine else []),
                   *(['--mount', f'type=bind,src={args.postgres_archive.resolve()},dst=/probe-postgres.tar,readonly'] if args.postgres_archive else []),
                   *(['--mount', f'type=bind,src={args.java_probe_dir.resolve()},dst=/probe-java,readonly'] if args.java_probe_dir else []),
                   args.image, '/probe.py', '--inside-engine' if args.engine else '--inside']
        process = None
        try:
            subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
            process = subprocess.Popen(['docker', 'start', '-ai', name], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            deadline, pending, mapped = time.monotonic() + 180, b'', False
            while time.monotonic() < deadline:
                if not selector.select(timeout=1):
                    if process.poll() is not None:
                        break
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                pending += chunk
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    print(line.decode(errors='replace'), flush=True)
                    if line != b'READY_FOR_MAPPING':
                        continue
                    if mapped:
                        raise ValueError('Repeated mapping request')
                    record = json.loads(subprocess.check_output(['docker', 'inspect', name], timeout=10))[0]
                    pid = record['State']['Pid']
                    if not record['State']['Running'] or pid <= 1:
                        raise ValueError('Probe container is not running')
                    # This fixed probe blocks on stdin until mapping completes. The
                    # host's older newuidmap supports numeric PIDs only. Recheck
                    # the process identity before each helper; this is not a
                    # broker for untrusted container-supplied mapping requests.
                    process_dir = Path(f'/proc/{pid}')
                    identity = process_dir.stat().st_ino
                    for tool, own, (start, count) in mappings:
                        if process.poll() is not None or process_dir.stat().st_ino != identity:
                            raise ValueError('Probe process exited during mapping')
                        subprocess.run([tool, str(pid), '0', str(own), '1',
                                        '1', str(start), str(count)], check=True, timeout=10)
                    mapped = True
                    process.stdin.write(b'MAPPED\n')
                    process.stdin.flush()
            if pending:
                print(pending.decode(errors='replace'), flush=True)
            result = process.wait(timeout=max(1, deadline - time.monotonic()))
            if result:
                raise ValueError(f'Probe failed with exit code {result}')
            if not mapped:
                raise ValueError('No namespace mapping was tested')
            print('PASS selected probe; published ports and gateway egress remain unverified')
            return 0
        finally:
            cleanup = subprocess.run(['docker', 'rm', '-f', name], capture_output=True, text=True, timeout=15)
            if process is not None:
                process.communicate(timeout=10)
            if cleanup.returncode:
                raise ValueError(f'Container cleanup failed for {name}: {cleanup.stderr}')


def main():
    if sys.argv[1:] in (['--inside'], ['--inside-engine']):
        return inside(sys.argv[1] == '--inside-engine')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='Existing local Enclave image with Python 3')
    parser.add_argument('--seccomp-base', required=True, type=Path, help='Reviewed Docker default seccomp JSON')
    parser.add_argument('--apparmor', choices=('docker-default', 'jeap-nested-probe', 'jeap-nested-engine-probe'), default='docker-default')
    parser.add_argument('--engine', action='store_true', help='Also load/run the local Alpine test image')
    parser.add_argument('--archive', type=Path, help='Local OCI/Docker archive containing alpine:3.24.1')
    parser.add_argument('--postgres-archive', type=Path, help='Also run postgres:17-alpine from this local archive')
    parser.add_argument('--java-probe-dir', type=Path, help='Directory containing compiled MappedPostgresProbe and dependency jars')
    args = parser.parse_args()
    if args.engine and (not args.archive or not args.archive.is_file()):
        parser.error('--engine requires --archive pointing to a local test image archive')
    if args.postgres_archive and (not args.engine or not args.postgres_archive.is_file()):
        parser.error('--postgres-archive requires --engine and an existing archive')
    if args.java_probe_dir and (not args.postgres_archive or not (args.java_probe_dir / 'MappedPostgresProbe.class').is_file()):
        parser.error('--java-probe-dir requires the compiled Java probe and --postgres-archive')
    return run(args)


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print('BLOCKED: ' + str(error), file=sys.stderr)
        sys.exit(2)
