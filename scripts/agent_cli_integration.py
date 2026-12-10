#!/usr/bin/env python3
"""Local CLI diagnostics without model accounts.

WARNING: Executes upstream installers, npm packages and agent CLIs directly on
the host with your user permissions, without sandbox isolation. A temporary
HOME does not protect host files. Use only on a disposable host.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from agent_integration import AGENTS, ROOT, isolated_env, run


def installer_path(agent, upstream):
    # OpenCode V2 overrides the pinned upstream V1 installer in the real sandbox.
    if agent == 'opencode':
        return ROOT / 'sandbox/enclave/opencode/install.sh'
    return upstream / 'extensions/tools' / agent / 'install.sh'


def cli_env(home, helpers):
    env = isolated_env(home)
    env.pop('CONTAINERS_STORAGE_CONF', None)
    for name in ('NODE_EXTRA_CA_CERTS', 'CURL_CA_BUNDLE', 'npm_config_cafile'):
        if name in os.environ:
            env[name] = os.environ[name]
    for name in ('node', 'npm'):
        binary = shutil.which(name)
        if not binary:
            raise ValueError(f'{name} is missing from the diagnostic host')
        env['ENCLAVE_AGENT_' + name.upper() + '_BIN'] = binary
    env['PATH'] = os.pathsep.join([str(home / '.local/bin'), str(helpers), env.get('PATH', '')])
    env['npm_config_prefix'] = str(home / '.local')
    env['npm_config_cache'] = str(home / '.cache/npm')
    env['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC'] = '1'
    return env


def exercise(agent, output, timeout):
    print('WARNING: Running upstream installers and CLIs directly on the host, '
          'without sandbox isolation. Use only on a disposable host.', file=sys.stderr, flush=True)
    output.mkdir(parents=True, exist_ok=True)
    suite = ET.Element('testsuite', name='agent-cli-install.' + agent)
    with tempfile.TemporaryDirectory(prefix='jeap-agent-cli-it-') as temporary:
        base = Path(temporary)
        home, upstream, helpers = [base / name for name in ('home', 'upstream', 'helpers')]
        for path in (home, upstream, helpers):
            path.mkdir(mode=0o700)
        env = None

        def case(name, action, skip=False):
            node = ET.SubElement(suite, 'testcase', classname=agent, name=name)
            start = time.monotonic()
            try:
                if skip:
                    ET.SubElement(node, 'skipped', message='Required setup or installation failed')
                    return False
                action()
                print(f'{agent}: {name}: PASS', flush=True)
                return True
            except (OSError, ValueError, AssertionError) as error:
                ET.SubElement(node, 'failure', message=str(error)).text = str(error)
                print(f'{agent}: {name}: FAIL: {error}', flush=True)
                return False
            finally:
                node.set('time', f'{time.monotonic() - start:.3f}')

        def command(name, args, required=None, cwd=None):
            code, log = run([str(arg) for arg in args], cwd or base, env, timeout)
            with (output / (name + '.log')).open('a') as handle:
                handle.write(log)
            if code:
                raise ValueError(f'{name}: exit {code}; see {name}.log')
            if required and not re.search(required, log, re.IGNORECASE):
                raise ValueError(f'{name}: expected output missing; see {name}.log')
            return log

        def prepare():
            nonlocal env
            env = cli_env(home, helpers)
            revision = json.loads((ROOT / 'sandbox/enclave/runtime-lock.json').read_text())['revision']
            if not re.fullmatch(r'[0-9a-f]{40}', revision):
                raise ValueError('Enclave revision must be an immutable commit SHA')
            command('prepare', ['git', '-c', 'init.templateDir=', 'init', '-q', upstream])
            command('prepare', ['git', '-c', 'core.hooksPath=/dev/null', 'fetch', '--depth=1',
                                'https://github.com/eclipse-enclave/enclave.git', revision], cwd=upstream)
            command('prepare', ['git', '-c', 'core.hooksPath=/dev/null', 'checkout', '--detach', 'FETCH_HEAD'],
                    cwd=upstream)
            actual = command('prepare', ['git', 'rev-parse', 'HEAD'], cwd=upstream).strip()
            if actual != revision:
                raise ValueError('Fetched installer revision does not match runtime-lock.json')
            for name in ('enclave-agent-npm-install', 'enclave-install-npm-tool'):
                shutil.copy2(upstream / 'runtime-assets/build-scripts/bin' / name, helpers / name)
            command('prepare', ['python3', '--version'])
            command('prepare', ['node', '--version'])
            command('prepare', ['npm', '--version'])

        binary = home / '.local/bin' / agent

        def install():
            command('install', ['bash', installer_path(agent, upstream)])
            if not binary.is_file() or not os.access(binary, os.X_OK):
                raise ValueError(f'Installer did not create an executable {agent} in the fresh home')
            if not binary.resolve().is_relative_to(home):
                raise ValueError('Agent executable resolves outside the fresh installation')

        ready = case('prepare', prepare)
        installed = case('install', install, skip=not ready)
        case('version', lambda: command('version', [binary, '--version'], r'\d+\.\d+'), skip=not installed)
        case('help', lambda: command('help', [binary, '--help'], r'usage|options|commands'), skip=not installed)
    failures = len(suite.findall('testcase/failure'))
    suite.set('tests', str(len(suite)))
    suite.set('failures', str(failures))
    suite.set('skipped', str(len(suite.findall('testcase/skipped'))))
    ET.ElementTree(suite).write(output / 'junit.xml', encoding='utf-8', xml_declaration=True)
    return not failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent', choices=AGENTS, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=600)
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error('Run the CLI installation tests as a non-root user')
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    return 0 if exercise(args.agent, args.output.resolve(), args.timeout) else 1


if __name__ == '__main__':
    sys.exit(main())
