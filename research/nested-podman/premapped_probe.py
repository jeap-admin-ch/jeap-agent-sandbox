#!/usr/bin/env python3
"""Rootless outer-container experiment; not the normal Enclave launcher."""
import argparse
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from namespace_probe import inside, seccomp_profile

HERE = Path(__file__).resolve().parent
# The standard feature whose session code these probes exercise.
FEATURE = HERE.parents[1] / 'sandbox/enclave/nested-podman'


def engine_profile(base):
    # Namespace-local SYS_ADMIN must not activate the baseline's broad cap-based
    # allowlists (bpf, unrestricted namespaces, etc.). Retain unprivileged rules.
    baseline = json.loads(json.dumps(base))
    rules = []
    for rule in baseline.get('syscalls', []):
        if rule.get('includes', {}).get('caps'):
            continue
        if 'caps' in rule.get('excludes', {}):
            del rule['excludes']['caps']
            if not rule['excludes']:
                del rule['excludes']
        rules.append(rule)
    baseline['syscalls'] = rules
    result = seccomp_profile(baseline, engine=True)
    result['syscalls'] = [rule for rule in result['syscalls']
                          if rule['names'] != ['open_tree', 'mount_setattr']]
    result['syscalls'].append({'names': ['open_tree', 'mount_setattr', 'move_mount'],
                              'action': 'SCMP_ACT_ALLOW'})
    for name, value in (('unshare', 0x40000000),
                        ('clone', 0x2c020011),  # OCI namespaces; join slirp's existing netns
                        ('clone', 0x25111)):  # Go: NEWNS|VM|VFORK|PIDFD|SIGCHLD
        result['syscalls'].append({'names': [name], 'action': 'SCMP_ACT_ALLOW',
                                  'args': [{'index': 0, 'value': value, 'op': 'SCMP_CMP_EQ'}]})
    return result


def main():
    if sys.argv[1:] == ['--inside']:
        return inside(engine=True, premapped=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True, type=Path, help='Dedicated rootless VFS graph root')
    parser.add_argument('--runroot', required=True, type=Path)
    parser.add_argument('--image', required=True, help='Already imported local flat image')
    parser.add_argument('--seccomp-base', required=True, type=Path)
    parser.add_argument('--archive', required=True, type=Path)
    parser.add_argument('--postgres-archive', type=Path)
    parser.add_argument('--java-probe-dir', type=Path)
    parser.add_argument('--keep-id', action='store_true', help='Preserve host UID for the future agent')
    parser.add_argument('--gateway-test', action='store_true', help='Offline gateway/firewall separation test')
    parser.add_argument('--session-test', action='store_true', help='Test the standard lazy session supervisor')
    parser.add_argument('--separate-ids', action='store_true', help='Use disjoint engine/gateway subordinate IDs')
    parser.add_argument('--storage-driver', default='vfs', choices=('vfs', 'overlay'))
    args = parser.parse_args()
    if args.session_test and (not args.gateway_test or not args.java_probe_dir):
        parser.error('--session-test requires --gateway-test and --java-probe-dir')
    if os.getuid() == 0 or platform.machine() != 'x86_64':
        parser.error('Requires a non-root host user on x86-64')
    if args.java_probe_dir and (not args.postgres_archive or not
            (args.java_probe_dir / 'JdbcPostgresProbe.class').is_file()):
        parser.error('Java probe requires PostgreSQL archive and compiled JdbcPostgresProbe')
    command = ['podman', '--root', str(args.store.resolve()), '--runroot',
               str(args.runroot.resolve()), '--storage-driver', args.storage_driver]
    info = json.loads(subprocess.check_output([*command, 'info', '--format', 'json'], text=True, timeout=20))
    if not info['host']['security']['rootless']:
        raise ValueError('Expected rootless outer Podman')
    with tempfile.TemporaryDirectory(prefix='jeap-premapped-') as temporary:
        root = Path(temporary)
        profile = root / 'seccomp.json'
        profile.write_text(json.dumps(engine_profile(json.loads(args.seccomp_base.read_text()))))
        sentinel = root / 'unmounted-host-sentinel'
        sentinel.write_text('must not be visible inside')
        name = 'jeap-premapped-' + uuid.uuid4().hex[:12]
        gateway = name + '-gateway'
        run = [*command, 'run', '--rm', '--pull=never', '--name', name,
               '--network=none', '--device=/dev/net/tun', '--cap-drop=ALL',
               '--cap-add=CHOWN,DAC_OVERRIDE,FOWNER,FSETID,KILL,SETGID,SETUID,SETPCAP,NET_BIND_SERVICE,NET_ADMIN,SYS_CHROOT,MKNOD,SETFCAP,SYS_ADMIN,SYS_PTRACE',
               '--security-opt=no-new-privileges', '--security-opt=seccomp=' + str(profile),
               '--env=JEAP_PROBE_HOST_UID=' + str(os.getuid()),
               '--env=JEAP_PROBE_HOST_GID=' + str(os.getgid()),
               '--env=JEAP_PROBE_SENTINEL=' + str(sentinel)]
        if args.keep_id or args.gateway_test:
            run.extend(['--userns=keep-id', '--user=0:0', '--env=JEAP_PROBE_KEEP_ID=1'])
        if args.separate_ids:
            sys.path.insert(0, str(FEATURE.parent))
            from nested_setup import identity_maps, validate_host
            validate_host(info)
            run.remove('--userns=keep-id')
            run.extend(identity_maps(os.getuid(), os.getgid()))
            run.append('--env=JEAP_PROBE_SEPARATE_IDS=1')
        mounts = [(HERE, '/probe'), (Path('/usr/bin/aa-exec'), '/probe-aa-exec'),
                  (args.archive, '/probe-image.tar')]
        if args.session_test:
            mounts.append((FEATURE, '/session-code'))
            if os.environ.get('JEAP_SESSION_TEST_HOLD') == '1':
                run.append('--env=JEAP_SESSION_TEST_HOLD=1')
        if args.postgres_archive:
            mounts.append((args.postgres_archive, '/probe-postgres.tar'))
        if args.java_probe_dir:
            mounts.append((args.java_probe_dir, '/probe-java'))
        for source, destination in mounts:
            source = source.resolve(strict=True)
            if ',' in str(source):
                raise ValueError('Mount paths containing commas are unsupported')
            run.extend(['--mount', f'type=bind,src={source},dst={destination},ro'])
        # This host Podman cannot select AppArmor directly. Trusted aa-exec selects
        # the loaded enforcing profile before Python, engine or Java can run.
        run.extend(['--entrypoint=/probe-aa-exec', args.image, '-p', 'jeap-nested-engine-probe',
                    '--', 'python3', '/probe/premapped_probe.py', '--inside'])
        if args.session_test:
            index = run.index('--entrypoint=/probe-aa-exec')
            run[index:] = ['--entrypoint=/probe-aa-exec', args.image, '-p', 'jeap-agent-engine',
                           '--', 'python3', '/session-code/session.py', '--uid', str(os.getuid()),
                           '--gid', str(os.getgid()), '--', 'python3', '/probe/session_client_probe.py']
        try:
            if args.gateway_test:
                gateway_mapping = (identity_maps(os.getuid(), os.getgid(), gateway=True)
                                   if args.separate_ids else ['--userns=keep-id'])
                subprocess.run([*command, 'run', '-d', '--name', gateway, '--pull=never',
                                '--network=none', *gateway_mapping, '--user=0:0',
                                '--cap-drop=ALL', '--cap-add=NET_ADMIN',
                                '--security-opt=no-new-privileges',
                                '--mount', f'type=bind,src={HERE},dst=/probe,ro',
                                '--entrypoint=python3', args.image, '/probe/gateway_probe.py'],
                               check=True, stdout=subprocess.DEVNULL, timeout=60)
                for _ in range(100):
                    logs = subprocess.check_output([*command, 'logs', gateway], text=True, timeout=5)
                    if 'GATEWAY_READY ' in logs:
                        break
                    time.sleep(0.1)
                else:
                    raise ValueError('Gateway fixture did not become ready')
                gateway_userns = logs.split('GATEWAY_READY ', 1)[1].splitlines()[0]
                run[run.index('--network=none')] = '--network=container:' + gateway
                run[run.index('--entrypoint=/probe-aa-exec'):run.index('--entrypoint=/probe-aa-exec')] = [
                    '--env=JEAP_PROBE_GATEWAY_USERNS=' + gateway_userns]
            subprocess.run(run, check=True, timeout=180)
        finally:
            subprocess.run([*command, 'rm', '-f', '--ignore', name], check=True, timeout=30,
                           stdout=subprocess.DEVNULL)
            if args.gateway_test:
                subprocess.run([*command, 'rm', '-f', '--ignore', gateway], check=True, timeout=30,
                               stdout=subprocess.DEVNULL)
    return 0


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
