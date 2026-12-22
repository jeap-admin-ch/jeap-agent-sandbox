"""Offer stable sandbox releases before starting an installed agent."""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tempfile

import foreground
from config_io import rebuild_options, open_session_lock, read_config, require_complete
from git_presets import semver
from install_container_tools import podman

REPOSITORY = 'jeap-admin-ch/jeap-agent-sandbox'
LATEST = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'
DOWNLOAD = f'https://github.com/{REPOSITORY}/releases/download/'


MANAGED_OVERRIDES = {'CONTAINERS_CONF', 'CONTAINERS_STORAGE_CONF', 'XDG_CONFIG_HOME'}


def trusted_config_root(settings):
    root = settings.get('XDG_CONFIG_HOME')
    return root is None or (Path(root).is_absolute() and Path(root).resolve() == (Path.home() / '.config').resolve())


def trusted_docker_settings(settings):
    root = settings.get('DOCKER_CONFIG')
    return not root or (Path(root).is_absolute() and Path(root).resolve() == (Path.home() / '.docker').resolve())


def trusted_podman_settings(settings):
    # Podman configuration can select host executables. Never reload project
    # files during a subsequent installation, even during confirmed recovery.
    config = (Path.home() / '.config').resolve()
    roots = (Path('/etc/containers'), Path('/usr/share/containers'), config / 'containers')
    for key in ('CONTAINERS_CONF', 'CONTAINERS_CONF_OVERRIDE', 'CONTAINERS_STORAGE_CONF', 'PODMAN_CONNECTIONS_CONF'):
        if settings.get(key):
            path = Path(settings[key]).resolve()
            if not any(root in path.parents for root in roots):
                return False
    if not trusted_config_root(settings):
        return False
    return 'mount_program' not in settings.get('STORAGE_OPTS', '')


def update_environment():
    """Resolve host tools and their helpers outside the project's search path."""
    # Pass connection data, never interpreter, loader, Git or TLS provider hooks.
    allowed = {'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TERM', 'TZ',
               'SSH_AUTH_SOCK', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_STATE_HOME', 'XDG_CACHE_HOME',
               'GH_TOKEN', 'GITHUB_TOKEN'}
    allowed.update(ENGINE_SETTINGS['podman'], ENGINE_SETTINGS['docker'])
    for key in ('http_proxy', 'https_proxy', 'no_proxy', 'all_proxy'):
        allowed.update((key, key.upper()))
    env = {k: v for k, v in os.environ.items() if k in allowed}
    for key in ('CONTAINERS_CONF', 'CONTAINERS_CONF_OVERRIDE', 'CONTAINERS_STORAGE_CONF',
                'PODMAN_CONNECTIONS_CONF', 'CONTAINER_SSHKEY', 'DOCKER_CERT_PATH', 'SSH_AUTH_SOCK'):
        if env.get(key):
            env[key] = os.path.abspath(env[key])
    if not trusted_docker_settings(env):
        env.pop('DOCKER_CONFIG', None)
    for key in ('CONTAINERS_CONF', 'CONTAINERS_CONF_OVERRIDE', 'CONTAINERS_STORAGE_CONF',
                'PODMAN_CONNECTIONS_CONF', 'STORAGE_OPTS'):
        if key in env and not trusted_podman_settings({key: env[key]}):
            env.pop(key)
    env['PATH'] = os.defpath + ':/usr/sbin:/sbin'
    return env


def latest():
    data = subprocess.check_output(
        ['curl', '-q', '-fsS', '--proto', '=https', '--max-time', '5', LATEST],
        env=update_environment(), stderr=subprocess.DEVNULL, timeout=6)
    release = json.loads(data)
    if isinstance(release, dict) and not release.get('prerelease') and not release.get('draft'):
        return release.get('tag_name')


def candidate(root, force=False):
    """Cache attempts, including failures. Keep a deferred offer until the next idle start."""
    current = json.loads((root / 'RELEASE.json').read_text())['version']
    installed = semver(current)
    if not installed:
        return
    attempt = root / '.release-check'
    cache = root / '.release-candidate'
    now = time.time()

    def fresh(path):
        return path.exists() and 0 <= now - path.stat().st_mtime < 86400

    if not fresh(cache):
        cache.unlink(missing_ok=True)
    if force or not fresh(attempt):
        attempt.touch()
        tag = latest()
        if not isinstance(tag, str) or len(tag) >= 128 or not semver(tag):
            cache.unlink(missing_ok=True)
            return
        cache.write_text(tag)
    elif cache.exists():
        tag = cache.read_text()
    else:
        return
    version = semver(tag)
    if version and version[3] and version > installed:
        return current, tag


ENGINE_SETTINGS = {
    'docker': {'DOCKER_CONTEXT', 'DOCKER_HOST', 'DOCKER_CONFIG', 'DOCKER_CERT_PATH',
               'DOCKER_TLS', 'DOCKER_TLS_VERIFY', 'DOCKER_API_VERSION'},
    'podman': {'CONTAINER_HOST', 'CONTAINER_CONNECTION', 'CONTAINER_SSHKEY',
               'CONTAINERS_CONF', 'CONTAINERS_CONF_OVERRIDE', 'CONTAINERS_STORAGE_CONF',
               'STORAGE_DRIVER', 'STORAGE_OPTS',
               'PODMAN_CONNECTIONS_CONF', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_RUNTIME_DIR'},
}


def docker_tls_args(tls):
    if not tls:
        return []
    # Docker otherwise loads default certificate files even if the context has none.
    return ['--tls' if tls['skip_verify'] else '--tlsverify',
            '--tlscacert=' + tls.get('ca.pem', ''),
            '--tlscert=' + tls.get('cert.pem', ''),
            '--tlskey=' + tls.get('key.pem', '')]


def probe_timeout(deadline, limit=30):
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Session check timed out')
    return min(remaining, limit)


def endpoint(backend, binary, env, tls, selectors=None, *, deadline=None, limit=5):
    """Pin the CLI environment to one endpoint for info, ps and container creation."""
    def inspect(*args):
        return subprocess.check_output([binary, *args], env=env, text=True,
                                       stderr=subprocess.DEVNULL, timeout=probe_timeout(deadline, limit)).strip()

    if backend == 'docker':
        context = env.get('DOCKER_CONTEXT')
        if not context and env.get('DOCKER_HOST'):
            return env['DOCKER_HOST']
        if not context:
            context = inspect('context', 'show')
            if not context:
                raise ValueError('Cannot determine the Docker context for this session.')
            if selectors is not None:
                selectors['DOCKER_CONTEXT'] = context
        metadata = json.loads(inspect('context', 'inspect', '--format', '{{json .}}', context))
        host = metadata['Endpoints']['docker']['Host']
        if not isinstance(host, str) or not host:
            raise ValueError('Cannot identify the Docker endpoint.')
        # Named contexts can carry their own TLS credentials. Preserve the
        # connection policy when selecting by host instead of mutable name.
        if context != 'default':
            files = (metadata.get('TLSMaterial') or {}).get('docker') or []
            skip_verify = metadata['Endpoints']['docker'].get('SkipTLSVerify', False)
            if files or skip_verify:
                certs = Path(metadata['Storage']['TLSPath']) / 'docker' if files else None
                tls.update({name: str(certs / name) for name in files if name in ('ca.pem', 'cert.pem', 'key.pem')})
                tls['skip_verify'] = skip_verify
            for key in ('DOCKER_CERT_PATH', 'DOCKER_TLS', 'DOCKER_TLS_VERIFY'):
                env.pop(key, None)
        env.pop('DOCKER_CONTEXT', None)
        env['DOCKER_HOST'] = host
        return host

    connection = env.get('CONTAINER_CONNECTION')
    if not connection and env.get('CONTAINER_HOST'):
        return env['CONTAINER_HOST']
    connections = json.loads(inspect('system', 'connection', 'list', '--format', 'json'))
    for item in connections:
        if not isinstance(item, dict) or not isinstance(item.get('Name'), str):
            raise ValueError('Invalid Podman connection.')
        # Older Podman releases mark the default with a trailing asterisk.
        name = item['Name']
        default = item.get('Default', name.endswith('*')) is True
        if (name.removesuffix('*') == connection if connection else default):
            uri, key = item['URI'], item.get('Identity')
            if not isinstance(uri, str) or not uri or (key and not isinstance(key, str)):
                raise ValueError('Invalid Podman endpoint.')
            env.pop('CONTAINER_CONNECTION', None)
            env['CONTAINER_HOST'] = uri
            if key:
                env['CONTAINER_SSHKEY'] = key
            return uri
    raise ValueError('Cannot identify the Podman connection.')


def resolve_target(backend, binary, env, tls, selectors=None, *, deadline=None, limit=10):
    if backend == 'podman' and not (env.get('CONTAINER_CONNECTION') or env.get('CONTAINER_HOST')):
        # A configured default connection is only relevant in remote mode.
        original = engine_identity(backend, binary, env, deadline=deadline, limit=limit)
        if original['local_directory']:
            return 'local', original
        pinned = env.copy()
        target = endpoint(backend, binary, pinned, tls, deadline=deadline, limit=limit)
        if engine_identity(backend, binary, pinned, deadline=deadline, limit=limit) != original:
            raise ValueError('Podman default connection does not match the active store.')
        env.update(pinned)
        return target, original
    return endpoint(backend, binary, env, tls, selectors, deadline=deadline, limit=limit), None


def engine_identity(backend, binary, env, options=(), *, deadline=None, limit=10):
    """Detect a different daemon or store behind an unchanged connection name."""
    args = ['--format', '{{.ID}}'] if backend == 'docker' else ['--format=json']
    data = subprocess.check_output([binary, *options, 'info', *args], env=env, text=True,
                                   stderr=subprocess.DEVNULL, timeout=probe_timeout(deadline, limit)).strip()
    if backend == 'docker':
        if not data or data == '<no value>':
            raise ValueError('Cannot identify the Docker daemon.')
        return data
    info = json.loads(data)
    if not isinstance(info, dict) or not all(isinstance(info.get(key), dict) for key in ('host', 'store')):
        raise ValueError('Cannot read Podman host and store information.')
    store = info['store']
    identity = [info.get('host', {}).get('hostname'), store.get('graphRoot'),
                store.get('runRoot'), store.get('graphDriverName')]
    if not all(isinstance(value, str) and value for value in identity):
        raise ValueError('Cannot identify the Podman host and store.')
    # A hostname and paths alone cannot distinguish a clone behind an SSH alias.
    directory = None
    if not (env.get('CONTAINER_HOST') or env.get('CONTAINER_CONNECTION')
            or info['host'].get('serviceIsRemote', True)):
        graph = Path(store['graphRoot']).stat()
        directory = [graph.st_dev, graph.st_ino]
    return {'host_store': identity, 'local_directory': directory}


@dataclass
class ContainerStart:
    lock: object
    options: list
    status: int = -1


@contextmanager
def container_start(root, inode, backend, binary, env):
    """Keep the creation protected even if the parent launcher is terminated."""
    with open_session_lock(root.parent / '.sessions.lock') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        require_complete(root)
        if root.stat().st_ino != inode:
            raise ValueError('Sandbox changed during startup. Retry the command.')
        options, identity = record_connection(root, backend, binary, env)
        # If creation is interrupted or reaches another daemon, an empty ps
        # on the original daemon cannot prove the new session has ended.
        with tempfile.NamedTemporaryFile(dir=root, prefix='.pending-engine-', delete=False) as pending:
            pass
        creation = ContainerStart(lock, options)
        yield creation
        # A normal run can return the agent's nonzero exit status.
        verified = False
        if creation.status >= 0 and identity:
            try:
                verified = engine_identity(backend, binary, env, options) == identity
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                pass
        if verified:
            Path(pending.name).unlink()
        else:
            # Atomic replacement keeps confirmation mandatory across concurrent exits.
            Path(pending.name).replace(root / '.pending-engine-unverified')


def executable_identity(binary):
    info = os.stat(binary)
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]


def record_connection(root, backend, binary, env):
    """Publish before creation. Only a verified idle engine can clear a record."""
    for key in ('DOCKER_CONFIG', 'DOCKER_CERT_PATH', 'CONTAINER_SSHKEY', 'CONTAINERS_CONF',
                'CONTAINERS_CONF_OVERRIDE', 'CONTAINERS_STORAGE_CONF', 'PODMAN_CONNECTIONS_CONF'):
        if key in ENGINE_SETTINGS[backend] and env.get(key):
            env[key] = str(Path(env[key]).absolute())
    executable = binary if os.path.isabs(binary) else os.path.abspath(shutil.which(binary, path=env.get('PATH')) or binary)
    keys = ENGINE_SETTINGS[backend]
    if backend == 'podman' and Path(executable) == podman():
        # These values are replaced unconditionally by the private wrapper.
        keys = keys - MANAGED_OVERRIDES
    settings = {key: env[key] for key in keys if env.get(key)}
    signature = executable_identity(executable)
    target = identity = None
    tls = {}
    try:
        target, identity = resolve_target(backend, binary, env, tls, settings)
        if identity is None:
            identity = engine_identity(backend, binary, env, docker_tls_args(tls))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # Inspection may be denied even when the engine permits container creation.
        # Keep the selector for a later ps check and require confirmation on upgrade.
        pass
    pinned = {key: env[key] for key in keys if env.get(key)}
    record = {'binary': executable, 'signature': signature, 'settings': settings, 'pinned': pinned,
              'tls': tls, 'endpoint': target, 'identity': identity}
    data = (json.dumps(record, sort_keys=True) + '\n').encode()
    # Launches share the installation lock. Serialize only the check and append.
    fd = os.open(root / f'.{backend}-background', os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a+b') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        if data in stream:
            # A repeated launch also invalidates a pending operator confirmation.
            os.utime(fd)
        else:
            # Keep a truncated final record separate from the next launch.
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b'\n':
                    data = b'\n' + data
            if stream.write(data) != len(data):
                raise OSError('Could not save session settings')
    return docker_tls_args(tls), identity


class SessionRecordError(ValueError):
    def __init__(self, marker, reason='Cannot verify session record'):
        super().__init__(f'{reason} at {marker}. Restore the original connection or '
                         'rerun the installer with --confirm-sessions-stopped only after independently '
                         'verifying all sessions have ended on every connection.')


def trusted_client(backend, saved, managed):
    """Never replay a project-selected executable during a later installation."""
    if backend == 'podman' and saved == str(managed):
        return str(managed) if managed.is_file() else None
    return shutil.which(backend, path=os.defpath)


def untracked_sessions(root):
    raw = Path.home() / '.local/bin/enclave'
    foreign = (raw.exists() or raw.is_symlink()) and raw.resolve() != (root.parent / 'launcher').resolve()
    return foreign or (root / '.raw-enclave').exists()


def validate_connection(backend, settings):
    if (not isinstance(settings, dict) or settings.keys() - ENGINE_SETTINGS[backend]
            or not all(isinstance(value, str) and '\0' not in value for value in settings.values())):
        raise ValueError('Unknown session connection')
    trusted = trusted_docker_settings if backend == 'docker' else trusted_podman_settings
    if not trusted(settings):
        raise ValueError('Untrusted engine configuration')


def idle(root, *, confirmed_stopped=False, untracked=False, preflight=False, confirm_remote=None, probe_current=False):
    """Verify sessions on every original target before clearing records."""
    deadline = time.monotonic() + 5 if preflight else None
    managed = podman()

    def changed_target(marker, number, backend):
        if preflight:
            raise SessionRecordError(f'{marker}:{number}', f'Saved {backend} target changed')
        return False

    def running(engine, env=None, options=()):
        # Podman can exit successfully despite failing to enumerate the store.
        # Keep diagnostics separate so a visible session always blocks recovery.
        with tempfile.TemporaryFile() as diagnostics:
            command = [engine, *options, 'ps', '-q', '--filter', 'label=enclave.agent']
            try:
                sessions = subprocess.check_output(command, env=env, stderr=diagnostics,
                                                   timeout=probe_timeout(deadline)).strip()
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                if error.output and error.output.strip():
                    return error.output.strip()
                raise
            if not sessions and diagnostics.tell():
                raise OSError('Container engine reported diagnostics while listing sessions')
            return sessions

    host_env = update_environment()
    if not trusted_podman_settings(host_env):
        host_env.pop('XDG_CONFIG_HOME', None)
    probes = []
    clients = []
    untracked = untracked or untracked_sessions(root)
    if confirmed_stopped or untracked or probe_current:
        local = host_env.copy()
        for key in ('CONTAINER_HOST', 'CONTAINER_CONNECTION', 'CONTAINER_SSHKEY'):
            local.pop(key, None)
        clients = [str(managed)] if managed.is_file() and os.access(managed, os.X_OK) else []
        system = shutil.which('podman', path=os.defpath)
        if system:
            clients.append(system)
        for client in clients:
            probes.append((client, local, ('--remote=false',)))
            probes.append((client, host_env, ()))
        docker = shutil.which('docker', path=os.defpath)
        if docker:
            probes.append((docker, host_env, ()))
    for engine, environment, flags in probes:
        try:
            if running(engine, environment, flags):
                return False
        except (OSError, subprocess.SubprocessError):
            # Current clients may include unrelated offline engines. Untracked
            # sessions require confirmation below, and saved targets are checked separately.
            continue
    markers = list(root.glob('.pending-engine-*'))
    needs_confirmation = untracked or bool(markers)
    for backend in ('podman', 'docker'):
        marker = root / f'.{backend}-background'
        if not marker.exists():
            continue
        markers.append(marker)
        try:
            records = marker.read_bytes().splitlines()
        except OSError:
            if not confirmed_stopped:
                raise
            continue
        if not records and not confirmed_stopped:
            if preflight:
                raise SessionRecordError(marker)
            return False
        keys = ENGINE_SETTINGS[backend]
        base = {key: value for key, value in host_env.items() if key not in keys}
        for number, line in enumerate(records, 1):
            try:
                record = json.loads(line.decode('utf-8'))
                if not isinstance(record, dict):
                    raise ValueError('Invalid session record')
                settings = record.get('settings')
                pinned = record.get('pinned', settings)
                tls = record.get('tls', {})
                saved = record.get('binary')
                binary = trusted_client(backend, saved, managed)
                if (confirmed_stopped and backend == 'podman' and clients
                        and (not binary or (binary == str(managed) and binary not in clients))):
                    # Either trusted client can still detect a session at a saved remote.
                    binary = clients[0]
                if not binary:
                    raise ValueError('No trusted engine client available')
                if confirmed_stopped:
                    # A broken selector must not suppress probes of intact targets.
                    for key in ('settings', 'pinned'):
                        if key == 'pinned' and pinned == settings:
                            continue
                        try:
                            target = record.get(key)
                            validate_connection(backend, target)
                            flags = docker_tls_args(tls) if backend == 'docker' and key == 'pinned' else []
                            if running(binary, {**base, **target}, flags):
                                return False
                        except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError):
                            continue
                    continue
                validate_connection(backend, settings)
                validate_connection(backend, pinned)
                if saved is not None and (not isinstance(saved, str) or not os.path.isabs(saved)):
                    raise ValueError('Invalid engine executable path')
                if not saved or os.path.realpath(saved) != os.path.realpath(binary):
                    # A wrapper may send creation and inspection to different engines.
                    needs_confirmation = True
                elif record.get('signature') != executable_identity(binary):
                    raise ValueError('Saved engine executable changed')
                options = docker_tls_args(tls) if backend == 'docker' else []
                env = {**base, **settings}
                resolved_tls = {}
                identity = record.get('identity')
                if not identity:
                    needs_confirmation = True
                else:
                    target, current = resolve_target(backend, binary, env, resolved_tls, deadline=deadline, limit=30)
                    if target != record.get('endpoint') or env != {**base, **pinned} or resolved_tls != tls:
                        return changed_target(marker, number, backend)
                    if current is None:
                        current = engine_identity(backend, binary, env, options, deadline=deadline, limit=30)
                    if current != identity:
                        return changed_target(marker, number, backend)
                if running(binary, {**base, **pinned}, options):
                    return False
                # ps opens a separate connection. Discard its empty result if
                # the endpoint switched daemons during the check.
                if identity and engine_identity(backend, binary, env, options, deadline=deadline, limit=30) != identity:
                    return changed_target(marker, number, backend)
                if backend == 'podman' and (not isinstance(identity, dict) or not identity.get('local_directory')):
                    needs_confirmation = True
            except SessionRecordError:
                raise
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                if not confirmed_stopped:
                    raise SessionRecordError(marker) from error
            except (OSError, subprocess.SubprocessError):
                if not confirmed_stopped:
                    raise
    # A preflight only decides whether to offer an update. Keep records for
    # the installer to verify again after the download and before replacement.
    if preflight:
        return True
    if needs_confirmation and not confirmed_stopped and not (confirm_remote and confirm_remote()):
        return False
    # The exclusive session lock prevents new records during verification.
    for marker in markers:
        marker.unlink()
    return True


def ready_to_update(root):
    try:
        if idle(root, preflight=True):
            return True
        print('Sandbox update deferred until all sessions have ended.', file=sys.stderr)
    except (TimeoutError, subprocess.TimeoutExpired):
        # Approval starts the installer, which must verify all targets without
        # the startup deadline before changing the installation.
        print('Session check timed out. Updating requires a longer check before installation.', file=sys.stderr)
        return True
    except SessionRecordError as error:
        print(f'Sandbox update deferred. {error}', file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        print('Sandbox update deferred. Could not verify that all sessions ended. '
              'Check your engine connections and rerun the installer.', file=sys.stderr)
    return False


def custom_download_trust():
    # TLS providers can enforce policy independently of the CA bundle.
    if any(key.startswith(('OPENSSL_', 'GNUTLS_', 'CURL_SSL_BACKEND')) for key in os.environ):
        return True
    if any(os.environ.get(key) for key in ('CURL_CA_BUNDLE', 'SSL_CERT_FILE', 'SSL_CERT_DIR')):
        return True
    # Startup curl uses -q. Defer instead of ignoring a user's transport policy.
    files = [Path.home() / '.curlrc']
    if os.environ.get('CURL_HOME'):
        files.append(Path(os.environ['CURL_HOME']) / '.curlrc')
    if os.environ.get('XDG_CONFIG_HOME'):
        files.extend(Path(os.environ['XDG_CONFIG_HOME']) / name for name in ('curlrc', '.curlrc'))
    for path in files:
        try:
            path.stat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        return True
    return False


def compatible_update_environment(root):
    # Git and the preset loader also read this directory, even if the
    # managed Podman wrapper overrides it for its own child process.
    git_overrides = ('GIT_CONFIG', 'GIT_SSL', 'GIT_SSH', 'GIT_HTTP_', 'GIT_PROXY_',
                     'GIT_ALLOW_PROTOCOL', 'GIT_PROTOCOL_FROM_USER')
    if custom_download_trust() or any(key.startswith(git_overrides) for key in os.environ):
        return False  # Sanitizing these settings can discard Git trust requirements.
    if not trusted_config_root(os.environ) or not trusted_docker_settings(os.environ):
        return False
    config = Path.home() / '.config/enclave'
    if (root / '.config-root').read_text() != str(config.resolve()):
        return False
    settings = config / 'session-settings.json'
    if settings.is_file():
        data = read_config(settings)
        proxy = data.get('upstream_proxy_env')
        if proxy and (not isinstance(proxy, str) or not update_environment().get(proxy)):
            return False
    if podman().is_file():
        effective = {key: value for key, value in os.environ.items() if key not in MANAGED_OVERRIDES}
        return trusted_podman_settings(effective)
    if not trusted_podman_settings(os.environ):
        return False
    system = shutil.which('podman', path=update_environment()['PATH'])
    selected = shutil.which('podman')
    saved = root / '.system-podman'
    original = saved.read_text() if saved.is_file() else None
    return all(not path or (system and os.path.realpath(path) == os.path.realpath(system))
               for path in (original, selected))


def check(root, force=False, lock=None):
    if not (root / 'install.sh').is_file() or os.environ.get('JEAP_SANDBOX_RELEASE_URL'):
        return
    if custom_download_trust():
        if force:
            print('Sandbox release check skipped. Use the manual installer with custom CA, TLS or curl settings.', file=sys.stderr)
        return
    try:
        update = candidate(root, force)
        if not update:
            if force:
                print('No newer stable sandbox release found.', file=sys.stderr)
            return
        current, tag = update
        print(f'New sandbox release available: {current} -> {tag}', file=sys.stderr)
        if force:
            return
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        if force:
            print(f'Cannot check sandbox releases: {error}', file=sys.stderr)
        return

    if (root / '.explicit-runtime').exists():
        print('Custom Enclave runtime selected. Rerun the installer with --runtime PATH to update.', file=sys.stderr)
        return
    if lock is None:
        raise ValueError('Interactive updates require the session lock')
    try:
        aws_config = os.environ.get('AWS_CONFIG_FILE')
        if aws_config:
            aws_config = os.path.abspath(os.path.expanduser(aws_config))
        compatible = compatible_update_environment(root)
    except (OSError, ValueError, RuntimeError):
        compatible = False
    if not compatible:
        print('Sandbox update deferred. Rerun the installer manually to preserve trust, proxy, configuration or Podman settings.',
              file=sys.stderr)
        return
    original = root.stat().st_ino
    if not ready_to_update(root):
        return
    # Do not block other launches while a terminal waits for user input.
    fcntl.flock(lock, fcntl.LOCK_SH)
    require_complete(root)
    if root.stat().st_ino != original or not foreground.can_prompt():
        return
    print('Update the sandbox now? [y/N] ', end='', flush=True, file=sys.stderr)
    if sys.stdin.readline().strip().lower() not in ('y', 'yes'):
        (root / '.release-candidate').unlink(missing_ok=True)
        (root / '.release-check').touch()
        return
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('Sandbox update deferred because another session started.', file=sys.stderr)
        return
    require_complete(root)
    if root.stat().st_ino != original:
        return  # session() reloads the launcher after a concurrent replacement.
    if json.loads((root / 'RELEASE.json').read_text())['version'] != current or not ready_to_update(root):
        return
    # Use the installed bootstrap, never a script fetched from the latest release.
    env = dict(update_environment(), JEAP_SANDBOX_RELEASE_URL=DOWNLOAD + tag,
               JEAP_EXPECTED_SANDBOX_VERSION=tag)
    # The installer replaces root. Its parent stays in place and is outside the project.
    # Stage alongside the executable launcher even when /tmp is mounted noexec.
    env["TMPDIR"] = str(root.parent)
    # Bash and the bundled installer keep the exclusive lock if this process exits.
    fd = lock.fileno()
    if aws_config:
        env['AWS_CONFIG_FILE'] = str(aws_config)
    env['JEAP_INSTALL_LOCK_FD'] = str(fd)
    interpreter = root / '.python'
    env['JEAP_INSTALL_PYTHON'] = interpreter.read_text() if interpreter.is_file() else sys.executable
    command = ['bash', str(root / 'install.sh')]
    if (root / '.skip-host-setup').is_file():
        command.append('--skip-host-setup')
    try:
        subprocess.run(command, cwd=root.parent, env=env, check=True, pass_fds=(fd,))
    except subprocess.CalledProcessError as error:
        require_complete(root)
        if error.returncode == 75 and root.stat().st_ino == original:
            return  # Installer deferred before host changes.
        raise
    require_complete(root)
    (root / '.release-candidate').unlink(missing_ok=True)
    (root / '.release-check').touch()
    restart(root)


def restart(root):
    launcher = str(root.parent / 'launcher')
    args = sys.argv[1:]
    options = rebuild_options(args)
    os.execv(launcher, [launcher, *options])


@contextmanager
def session(root, bootstrap_lock=None):
    if bootstrap_lock is None and not (root.parent / '.sessions.lock').is_file():
        require_complete(root)
        yield
        return
    # Keep the lock outside the installation tree swapped by the installer.
    original = root.stat().st_ino
    guard = nullcontext(bootstrap_lock) if bootstrap_lock is not None else open_session_lock(root.parent / '.sessions.lock')
    with guard as lock:
        if (root / 'install.sh').is_file() and foreground.can_prompt() and os.environ.get('JEAP_CHECK_UPDATES') != '0':
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                require_complete(root)
                if root.stat().st_ino != original:
                    restart(root)
                check(root, lock=lock)
        fcntl.flock(lock, fcntl.LOCK_SH)
        require_complete(root)
        if root.stat().st_ino != original:
            restart(root)
        yield lock
