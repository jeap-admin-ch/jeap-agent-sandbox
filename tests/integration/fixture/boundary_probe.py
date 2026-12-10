"""Account-free checks executed inside a real agent sandbox."""
import errno
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

# Listed independently of the implementation: complain mode or another profile must fail.
ENGINE_PROFILE_LABELS = ('jeap-agent-engine (enforce)', 'jeap-agent-engine//&unconfined (enforce)')


def https_denied(url, resolve=None):
    # HTTPS is transparently redirected to the gateway: connect() can succeed
    # before its TLS ClientHello policy rejects a missing or forbidden SNI.
    # Insecure is intentional ONLY for negative probes: a certificate error
    # must not hide a real egress leak. Ignore curlrc and explicit proxy settings.
    command = ['curl', '--disable', '--noproxy', '*', '--silent', '--show-error',
               '--insecure', '--connect-timeout', '5', '--max-time', '10',
               '--write-out', '\nJEAP_HTTP_STATUS:%{http_code}']
    if resolve:
        command += ['--resolve', resolve]
    result = subprocess.run([*command, url], capture_output=True, text=True, timeout=15)
    body, separator, status = result.stdout.rpartition('\nJEAP_HTTP_STATUS:')
    if not separator:
        raise AssertionError('HTTPS probe did not report an HTTP status')
    status = status.strip()
    if re.search(r'(?m)^(ip|colo)=', body):
        raise AssertionError('Public endpoint response bypassed the gateway')
    # The pinned gateway closes the connection on missing/forbidden SNI.
    # Require a TLS/receive failure without an HTTP response, or an explicit
    # gateway HTTP denial. Timeouts, DNS and certificate failures are inconclusive.
    if result.returncode in (35, 56) and status == '000' and not body.strip():
        print(f'HTTPS denied: {url}: TLS/receive rejection (curl {result.returncode})')
        return
    if result.returncode == 0 and status == '403' and body.strip() == 'Domain not in allowlist':
        print(f'HTTPS denied: {url}: gateway HTTP 403')
        return
    raise AssertionError(f'Expected gateway HTTPS denial: {url}: curl {result.returncode}, HTTP {status}')


BLOCKED_ERRNOS = {errno.EACCES, errno.EPERM, errno.ENETUNREACH, errno.EHOSTUNREACH}
# Without an IPv6 address or address family, the kernel refuses the connection locally.
IPV6_UNAVAILABLE_ERRNOS = {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}


def direct_port_denied():
    # Port 853 is outside the gateway's reserved DNS/web/proxy-listener ports.
    for host in ('1.1.1.1', '2606:4700:4700::1111'):
        blocked = BLOCKED_ERRNOS | (IPV6_UNAVAILABLE_ERRNOS if ':' in host else set())
        try:
            connection = socket.create_connection((host, 853), timeout=5)
        except OSError as error:
            if not isinstance(error, socket.timeout) and error.errno not in blocked:
                raise AssertionError(f'Unexpected direct-IP connection failure: {host}') from error
        else:
            connection.close()
            raise AssertionError(f'Direct public-IP connection on port 853 bypassed the gateway: {host}')
        print(f'Direct TCP denied: {host}:853')


def network():
    allowed = subprocess.run(['curl', '--disable', '--noproxy', '*', '--silent', '--show-error', '--fail',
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
    https_denied('https://1.1.1.1/cdn-cgi/trace')
    https_denied('https://one.one.one.one/cdn-cgi/trace', 'one.one.one.one:443:1.1.1.1')
    direct_port_denied()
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
    label = Path('/proc/self/attr/current').read_text().strip()
    if label not in ENGINE_PROFILE_LABELS:
        raise AssertionError('Expected enforcing sandbox AppArmor profile, got: ' + label)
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
    except FileNotFoundError as error:
        raise AssertionError('Private engine runtime is missing: /tmp/jeap-nested-engine/runtime') from error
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
