#!/usr/bin/env python3
"""Report whether this Linux environment can run the real rootless sandbox."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from agent_integration import ROOT, cleanup_steps, isolated_env, remove_private_storage, redact, run


PROBE_IMAGE = ('docker.io/library/alpine:3.22@sha256:'
               '49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f')


REMEDIES = {
    'identity': 'Run the tests as an ordinary non-root user.',
    'devices': 'Check that the host exposes /dev/net/tun and /dev/fuse, '
               'with read/write access (pass them through if using an outer container).',
    'user-namespace': 'Check host user-namespace support and the outer Docker seccomp/AppArmor policy.',
    'podman-info': 'Check podman-info.log for the exact error. Verify Podman 5+, Netavark 1.7+, '
                   'newuidmap/newgidmap permissions and two disjoint subordinate ID ranges. '
                   'Installing packages alone cannot fix a host namespace restriction.',
    'apparmor': 'The host must have the jeap-agent-engine profile loaded and allow the '
                'test user to enter it. Image changes cannot load the host profile; '
                'ask the node administrator to verify it.',
    'inner-container': 'Check inner-container.log for image download, storage or runtime errors.',
    'cleanup': 'Check cleanup.log and remove only this probe\'s private storage if cleanup failed.',
}


def write_summary(suite, output):
    lines = ['Rootless sandbox prerequisites', '']
    for node in suite.findall('testcase'):
        failure = node.find('failure')
        skipped = node.find('skipped')
        name = node.get('name')
        status = 'FAIL' if failure is not None else 'SKIP' if skipped is not None else 'PASS'
        lines.append(f'{name}: {status}')
        if failure is not None:
            lines.extend(['  ' + failure.get('message', ''), '  ' + REMEDIES[name]])
        elif skipped is not None:
            lines.append('  ' + skipped.get('message', ''))
    lines.extend(['', 'No host profiles or kernel settings were changed.'])
    summary = '\n'.join(lines) + '\n'
    (output / 'summary.txt').write_text(summary)
    print(summary, flush=True)


def exercise(output, timeout=120, probe_image=PROBE_IMAGE):
    output.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix='jeap-podman-probe-'))
    env = isolated_env(base)
    suite = ET.Element('testsuite', name='podman-container-prerequisites')

    def case(name, action):
        node = ET.SubElement(suite, 'testcase', classname='podman-container', name=name)
        started = time.monotonic()
        try:
            action()
            print(name + ': PASS', flush=True)
            return True
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            ET.SubElement(node, 'failure', message=str(error)).text = str(error)
            print(name + ': FAIL: ' + str(error), flush=True)
            stderr = getattr(error, 'stderr', None)
            if stderr:
                if isinstance(stderr, bytes):
                    stderr = stderr.decode('utf-8', errors='replace')
                with (output / (name + '.log')).open('a') as handle:
                    handle.write('\n' + redact(stderr, env))
            log_path = output / (name + '.log')
            if log_path.is_file():
                print(redact(log_path.read_text(), env)[-8000:], flush=True)
            return False
        finally:
            node.set('time', f'{time.monotonic() - started:.3f}')

    def command(name, args):
        code, log = run(args, base, env, timeout)
        (output / (name + '.log')).write_text(log)
        if code:
            raise ValueError(f'{name}: exit {code}; see {name}.log')
        return log

    def identity():
        if os.getuid() == 0:
            raise ValueError('The probe must run as a non-root user')
        command('identity', ['id'])
        diagnostics = []
        for name in ('/proc/self/uid_map', '/proc/self/gid_map', '/proc/self/attr/current',
                     '/proc/sys/kernel/unprivileged_userns_clone',
                     '/proc/sys/kernel/apparmor_restrict_unprivileged_userns'):
            try:
                diagnostics.append(name + ': ' + Path(name).read_text().strip())
            except OSError as error:
                diagnostics.append(name + ': ' + str(error))
        (output / 'namespace-context.log').write_text('\n'.join(diagnostics) + '\n')

    def devices():
        for device in ('/dev/net/tun', '/dev/fuse'):
            if not Path(device).is_char_device() or not os.access(device, os.R_OK | os.W_OK):
                raise ValueError(f'{device} must be passed into the test environment with read/write access')

    def engine():
        info = json.loads(command('podman-info', ['podman', 'info', '--format=json']))
        sys.path.insert(0, str(ROOT / 'sandbox/enclave'))
        try:
            from nested_setup import validate_host
            validate_host(info)
        finally:
            sys.path.pop(0)

    prerequisites = [case('identity', identity), case('devices', devices),
                     case('user-namespace', lambda: command('user-namespace', ['unshare', '-Ur', 'true'])),
                     case('podman-info', engine)]
    # Never load/replace host profiles or disable the sandbox's AppArmor checks.
    prerequisites.append(case('apparmor', lambda: command('apparmor', ['aa-exec', '-p', 'jeap-agent-engine', '--', 'true'])))
    if all(prerequisites):
        case('inner-container', lambda: command('inner-container', [
            'podman', 'run', '--rm', '--cgroups=disabled', '--network=none',
            '--pull=missing', '--entrypoint=/bin/sh', probe_image,
            '-c', 'set -eu; test -r /etc/os-release; echo JEAP_INNER_CONTAINER_OK']))
    else:
        ET.SubElement(ET.SubElement(suite, 'testcase', classname='podman-container', name='inner-container'),
                      'skipped', message='Sandbox prerequisites failed; see summary.txt')

    def cleanup():
        cleanup_steps([
            ('private storage', lambda: remove_private_storage(base, env)),
            ('temporary directory ' + str(base), lambda: shutil.rmtree(base)),
        ])
    case('cleanup', cleanup)
    failures = len(suite.findall('testcase/failure'))
    if failures and (output / 'namespace-context.log').is_file():
        print('Namespace context:', flush=True)
        print((output / 'namespace-context.log').read_text(), flush=True)
    suite.set('tests', str(len(suite)))
    suite.set('failures', str(failures))
    suite.set('skipped', str(len(suite.findall('testcase/skipped'))))
    ET.ElementTree(suite).write(output / 'junit.xml', encoding='utf-8', xml_declaration=True)
    write_summary(suite, output)
    return failures == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--probe-image', default=PROBE_IMAGE)
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    return 0 if exercise(args.output.resolve(), args.timeout, args.probe_image) else 1


if __name__ == '__main__':
    sys.exit(main())
