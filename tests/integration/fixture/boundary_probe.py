"""Account-free checks executed inside a real agent sandbox."""
import errno
import os
from pathlib import Path
import subprocess
import sys


def network():
    allowed = subprocess.run(['curl', '--silent', '--show-error', '--fail',
                              '--connect-timeout', '10', '--max-time', '30',
                              'https://repo.maven.apache.org/maven2/'],
                             capture_output=True, text=True, timeout=40)
    if allowed.returncode:
        raise AssertionError('Allowed Maven Central request failed: ' + allowed.stderr)
    # Require an explicit gateway denial, not just a timeout or broken DNS.
    denied = subprocess.run(['curl', '--silent', '--show-error', '--fail',
                             '--connect-timeout', '10', '--max-time', '30',
                             'https://example.com/'],
                            capture_output=True, text=True, timeout=40)
    if denied.returncode == 0 or '403' not in denied.stderr:
        raise AssertionError('Expected explicit HTTP 403 for non-allowlisted host: ' + denied.stderr)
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
    for socket in ('/var/run/docker.sock', '/run/podman/podman.sock'):
        if Path(socket).exists():
            raise AssertionError('Host engine socket exposed: ' + socket)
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
