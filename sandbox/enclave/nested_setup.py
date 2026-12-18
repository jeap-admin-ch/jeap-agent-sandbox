"""Host checks and the pinned Enclave CLI adapter for private session engines."""
import json
import csv
import io
import os
from pathlib import Path
import re
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
CAPS = 'CHOWN,DAC_OVERRIDE,FOWNER,FSETID,KILL,SETGID,SETUID,SETPCAP,NET_BIND_SERVICE,NET_ADMIN,SYS_CHROOT,MKNOD,SETFCAP,SYS_ADMIN,SYS_PTRACE'


def validate_engine(info):
    """Checks a Podman installation itself, independent of host ID mappings."""
    host = info.get('host', {})
    if host.get('security', {}).get('rootless') is not True or host.get('serviceIsRemote'):
        raise ValueError('Testcontainers requires rootless host Podman; do not run the launcher with sudo.')
    version = info.get('version', {}).get('Version', '')
    major = re.match(r'^(\d+)\.', version)
    if not major or int(major[1]) < 5:
        raise ValueError(f'Testcontainers requires host Podman 5 or newer; found {version or "unknown"}.')
    if host.get('networkBackend') != 'netavark':
        raise ValueError('Testcontainers requires Netavark networking; CNI is unsupported by the Enclave gateway.')
    network_version = host.get('networkBackendInfo', {}).get('version', '')
    match = re.search(r'(\d+)\.(\d+)', network_version)
    if not match or tuple(map(int, match.groups())) < (1, 7):
        raise ValueError('Netavark 1.7 or newer is required for strict network isolation.')
    if host.get('arch') != 'amd64':
        raise ValueError('The reviewed namespace syscall profile currently requires x86-64.')


def validate_host(info):
    validate_engine(info)
    host = info.get('host', {})
    for kind in ('uidmap', 'gidmap'):
        mappings = host.get('idMappings', {}).get(kind, [])
        if sum(row.get('size', 0) for row in mappings) < 131073:
            raise ValueError('Two disjoint 65536-ID ranges are required. Rerun the installer to allocate them '
                             '(or ask your administrator), then stop sandbox sessions and run "podman system migrate" '
                             'with the sandbox Podman; see docs/nested-testcontainers.md.')


def local_podman_env():
    return {key: value for key, value in os.environ.items()
            if key not in ('CONTAINER_HOST', 'CONTAINER_CONNECTION', 'CONTAINER_SSHKEY')}


def needs_private_toolchain():
    """Refresh an existing managed toolchain (to apply pin changes); otherwise
    install it only when the system Podman itself is missing or unsuitable."""
    from install_container_tools import podman as managed_podman
    if managed_podman().is_file():
        return True
    podman = shutil.which('podman')
    if not podman:
        return True
    try:
        # A broken system store can emit lock errors even with exit status 0.
        # Keep this optional probe quiet and use our separate store instead.
        result = subprocess.run([podman, '--remote=false', 'info', '--format=json'], env=local_podman_env(),
                                capture_output=True, text=True, timeout=20, check=True)
        if result.stderr.strip():
            raise ValueError('System Podman reported diagnostics')
        validate_engine(json.loads(result.stdout))
    except (ValueError, OSError, subprocess.SubprocessError):
        print('System Podman is unsuitable or reported problems; using the private sandbox toolchain.')
        return True
    return False


def fuse_available():
    return Path('/dev/fuse').is_char_device() and os.access('/dev/fuse', os.R_OK | os.W_OK)


def check_host(*, local=False):
    from install_container_tools import podman as managed_podman
    managed = managed_podman()
    podman = str(managed) if managed.is_file() else shutil.which('podman')
    if not podman:
        raise ValueError('Install rootless Podman 5+ and Netavark 1.7+ for standard Testcontainers support.')
    flags = ['--remote=false'] if local else []
    info = json.loads(subprocess.check_output([podman, *flags, 'info', '--format=json'], text=True, timeout=20,
                                              env=local_podman_env() if local else None))
    validate_host(info)
    if not Path('/dev/net/tun').exists():
        raise ValueError('Rootless container networking requires /dev/net/tun.')
    aa_exec = shutil.which('aa-exec')
    if not aa_exec or subprocess.run([aa_exec, '-p', 'jeap-agent-engine', '--', 'true'],
                                     capture_output=True, timeout=5).returncode:
        raise ValueError('Load nested-podman/apparmor.profile using sudo apparmor_parser -r before starting sessions.')
    return podman


def option(args, key):
    for i, arg in enumerate(args):
        if arg == key and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(key + '='):
            return arg[len(key) + 1:]
    return None


def remove_options(args, keys):
    result = []
    i = 0
    while i < len(args):
        if args[i] in keys:
            if i + 1 >= len(args):
                raise ValueError('Missing option value: ' + args[i])
            i += 2
        elif any(args[i].startswith(key + '=') for key in keys):
            i += 1
        else:
            result.append(args[i])
            i += 1
    return result


def is_session(args):
    return (any(arg.startswith('enclave.agent=') for arg in args)
            and any(arg.startswith(('enclave.session=', 'enclave.hash=')) for arg in args)
            and not any(arg.startswith('enclave.gateway=') for arg in args))


def identity_maps(uid, gid, gateway=False):
    """Disjoint subordinate identities; only the unprivileged host user is shared."""
    base = 65537 if gateway else 1
    result = []
    for kind, own in (('uid', uid), ('gid', gid)):
        if own <= 0:
            raise ValueError('Non-root UID and GID required')
        maps = [(own, 0, 1)]
        if own < 65536:
            maps += [(0, base, own), (own + 1, base + own, 65536 - own)]
        else:
            maps += [(0, base, 65536)]
        result += [f'--{kind}map={inside}:{outside}:{count}' for inside, outside, count in maps]
    return result


def adapt_session(args, image_config, uid, gid):
    """Adapt only a real session, never gateway/build/auth/warmup containers."""
    if not args or args[0] not in ('run', 'create'):
        return args
    if not is_session(args):
        return args
    if any(arg.startswith('enclave.gateway=') for arg in args):
        return args
    gateway = option(args, '--network') or ''
    if not gateway.startswith('container:'):
        raise ValueError('Standard Testcontainers sessions require the Enclave gateway.')
    if '--privileged' in args:
        raise ValueError('Privileged sessions are incompatible with the private engine.')
    index = next((i for i, arg in enumerate(args) if re.match(r'^(localhost/)?enclave-(codex|claude|copilot|opencode):', arg)), None)
    if index is None:
        raise ValueError('Unrecognized session image; refusing to alter its security configuration.')
    options, image, command = args[:index], args[index], args[index + 1:]
    entrypoint = option(options, '--entrypoint')
    original = [entrypoint] if entrypoint else image_config.get('Entrypoint', [])
    if not isinstance(original, list) or not original:
        raise ValueError('Session image must have an explicit original entrypoint.')
    if not command:
        command = image_config.get('Cmd') or []
    options = remove_options(options, {'--userns', '--user', '--entrypoint', '--cap-add', '--cap-drop'})
    # Preserve no-new-privileges and any existing security restrictions; reject
    # conflicting profiles instead of silently deleting them.
    if any(arg.removeprefix('--security-opt=').startswith(('apparmor=', 'seccomp=')) for arg in options):
        raise ValueError('Conflicting session security profile')
    options += identity_maps(uid, gid)
    mount = io.StringIO()
    csv.writer(mount, lineterminator='').writerow([
        'type=bind', 'src=' + str(HERE / 'nested-podman/session.py'),
        'dst=/run/jeap-session.py', 'readonly'])
    options += ['--mount', mount.getvalue()]
    # Keep sessions usable for non-container work on hosts without FUSE.
    if fuse_available():
        options.append('--device=/dev/fuse')
    options += ['--user=0:0', '--http-proxy=false', '--cap-drop=ALL', '--cap-add=' + CAPS,
                '--label=jeap.private-engine=1',
                '--device=/dev/net/tun', '--security-opt=no-new-privileges',
                '--security-opt=seccomp=' + str(HERE / 'nested-podman/seccomp.json'),
                '--entrypoint=/usr/bin/aa-exec',
                '--env=DOCKER_HOST=unix:///tmp/jeap-nested-engine/client.sock',
                '--env=TESTCONTAINERS_HOST_OVERRIDE=127.0.0.1',
                '--env=TESTCONTAINERS_RYUK_DISABLED=true', '--env=TESTCONTAINERS_REUSE_ENABLE=false']
    options.append('--env=TESTCONTAINERS_CHECKS_DISABLE=true')
    return [*options, image, '-p', 'jeap-agent-engine', '--', 'python3',
            '/run/jeap-session.py', '--uid', str(uid), '--gid', str(gid),
            '--', *original, *command]


def adapt(args, binary):
    if args and args[0] in ('run', 'create') and any(a.startswith('enclave.gateway=') for a in args):
        # An engine may choose arbitrary *inner* UIDs. Its mappings must never
        # include the gateway proxy/DNS IDs used by owner-based firewall rules.
        return [args[0], '--http-proxy=false', *identity_maps(os.getuid(), os.getgid(), gateway=True),
                *remove_options(args[1:], {'--userns'})]
    if args and args[0] == 'exec' and '--interactive' in args:
        index = 1
        while index < len(args) and args[index].startswith('-'):
            index += 2 if args[index] in ('--user', '--env', '--workdir') else 1
        if index >= len(args):
            raise ValueError('Missing exec container')
        container = args[index]
        config = json.loads(subprocess.check_output([binary, 'inspect', container, '--format={{json .Config}}'],
                                                   text=True, timeout=20))
        if config.get('Labels', {}).get('jeap.private-engine') == '1':
            if option(args[:index], '--user'):
                raise ValueError('Admin/user overrides are unsupported for private-engine sessions.')
            return [*args[:index], '--user=0:0', container, 'python3',
                    '/run/jeap-session.py', '--client',
                    '--uid', str(os.getuid()), '--gid', str(os.getgid()), '--', *args[index + 1:]]
        return args
    if not args or args[0] not in ('run', 'create') or not is_session(args):
        return args
    if any(a.startswith('enclave.gateway=') for a in args):
        return args
    image = next((arg for arg in args if re.match(r'^(localhost/)?enclave-(codex|claude|copilot|opencode):', arg)), None)
    if not image:
        raise ValueError('Unsupported session image for the private engine')
    config = json.loads(subprocess.check_output([binary, 'image', 'inspect', image, '--format={{json .Config}}'],
                                               text=True, timeout=20))
    return adapt_session(args, config, os.getuid(), os.getgid())
