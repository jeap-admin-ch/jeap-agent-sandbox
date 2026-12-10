"""Account-free checks executed inside a real agent sandbox."""
import errno
import os
from pathlib import Path
import socket
import subprocess
import sys


def network():
    allowed = subprocess.run(['curl', '--silent', '--show-error', '--fail',
                              '--connect-timeout', '10', '--max-time', '30',
                              'https://repo.maven.apache.org/maven2/'],
                             capture_output=True, text=True, timeout=40)
    if allowed.returncode:
        raise AssertionError('Allowed Maven Central request failed: ' + allowed.stderr)
    # A working allowed endpoint is the positive control. The gateway refuses
    # resolution of names outside the allowlist before HTTPS can be attempted.
    try:
        socket.getaddrinfo('example.com', 443)
    except socket.gaierror as error:
        if error.errno != socket.EAI_NONAME:
            raise AssertionError('Expected DNS name denial, not a temporary DNS failure') from error
    else:
        raise AssertionError('Non-allowlisted hostname was resolved')
    # Bypass DNS and proxy environment variables: the agent must not have a
    # direct route to a public HTTPS endpoint outside the gateway.
    try:
        connection = socket.create_connection(('1.1.1.1', 443), timeout=5)
    except OSError as error:
        if not isinstance(error, socket.timeout) and error.errno not in (
                errno.EACCES, errno.EPERM, errno.ENETUNREACH, errno.EHOSTUNREACH):
            raise AssertionError('Unexpected direct-IP connection failure') from error
    else:
        connection.close()
        raise AssertionError('Direct public-IP connection bypassed the gateway')
    print('JEAP_NETWORK_BOUNDARIES_OK')


def files(host_sentinel):
    if os.getuid() == 0:
        raise AssertionError('Agent must run as non-root')
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
    for field in ('CapEff', 'CapBnd'):
        if int(status[field].strip(), 16):
            raise AssertionError(field + ' must be empty')
    if status['NoNewPrivs'].strip() != '1' or status['Seccomp'].strip() != '2':
        raise AssertionError('NoNewPrivs and seccomp filtering must be active')
    if 'jeap-agent-engine' not in Path('/proc/self/attr/current').read_text():
        raise AssertionError('Expected sandbox AppArmor profile')
    if Path(host_sentinel).exists():
        raise AssertionError('Host-only sentinel exposed inside sandbox')
    for socket_path in ('/var/run/docker.sock', '/run/podman/podman.sock'):
        if Path(socket_path).exists():
            raise AssertionError('Host engine socket exposed: ' + socket_path)
    supervisor = Path('/run/jeap-session.py')
    if not supervisor.is_file():
        raise AssertionError('Trusted supervisor is missing')
    try:
        with supervisor.open('r+'):
            pass  # Opening writable is already a failure; never modify the supervisor.
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
    else:
        raise AssertionError('Agent can write the trusted supervisor')
    try:
        list(Path('/tmp/jeap-nested-engine/runtime').iterdir())
    except PermissionError:
        pass
    else:
        raise AssertionError('Agent can access the private engine runtime')
    print('JEAP_FILE_BOUNDARIES_OK')


if __name__ == '__main__':
    if sys.argv[1] == 'network':
        network()
    elif sys.argv[1] == 'files':
        files(sys.argv[2])
    else:
        raise SystemExit('Unknown probe')
