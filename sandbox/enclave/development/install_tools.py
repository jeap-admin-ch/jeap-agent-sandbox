#!/usr/bin/env python3
"""Install only reviewed version-lock artifacts; never inspect the host toolchain."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent


def verify(path, record):
    algorithm = 'sha256' if 'sha256' in record else 'sha512'
    digest = hashlib.new(algorithm)
    with path.open('rb') as incoming:
        for block in iter(lambda: incoming.read(1024 * 1024), b''):
            digest.update(block)
    if digest.hexdigest() != record[algorithm]:
        raise ValueError('Tool archive checksum mismatch: ' + record['url'])


def main():
    if platform.machine() != 'x86_64':
        raise ValueError('The reviewed development tool locks currently support Linux x86-64')
    versions = json.loads((HERE / 'versions.json').read_text())
    selected = json.loads((HERE / 'selected.json').read_text())
    root = Path('/opt/jeap-tools')
    root.mkdir(parents=True, exist_ok=True)
    binaries = Path('/usr/local/bin')
    binaries.mkdir(parents=True, exist_ok=True)
    for name in selected:
        record = versions[name]
        with tempfile.TemporaryDirectory(prefix='jeap-tool-') as temp:
            cache = Path('/var/cache/jeap-tools')
            digest = record.get('sha256', record.get('sha512'))
            archive = cache / digest if cache.is_dir() else Path(temp) / 'archive'
            print('Installing ' + name + ' ' + record['version'], flush=True)
            if not archive.exists():
                # Use a temporary file on the cache filesystem for atomic publish.
                with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as output:
                    pending = Path(output.name)
                try:
                    subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location', '--retry', '3',
                                    '--connect-timeout', '20', '--max-time', '600',
                                    '--output', str(pending), record['url']], check=True)
                    verify(pending, record)
                    os.replace(pending, archive)
                finally:
                    pending.unlink(missing_ok=True)
            verify(archive, record)
            destination = root / name
            if destination.exists():
                shutil.rmtree(destination)
            destination.mkdir()
            # Extraction only follows a successful check against our reviewed lock.
            subprocess.run(['tar', '-xf', str(archive), '--strip-components=1',
                            '--no-same-owner', '-C', str(destination)], check=True)
        commands = {'java': ['java', 'javac', 'jar', 'javadoc', 'jshell', 'jlink', 'jdeps', 'keytool'],
                    'node': ['node', 'npm', 'npx'], 'maven': [], 'python': ['python3', 'python3.13']}[name]
        for command in commands:
            target = binaries / command
            target.unlink(missing_ok=True)
            target.symlink_to(destination / 'bin' / command)
    if 'python' in selected:
        (binaries / 'python').unlink(missing_ok=True)
        (binaries / 'python').symlink_to(root / 'python/bin/python3')
        for command in ('pip', 'pip3'):
            target = binaries / command
            target.unlink(missing_ok=True)
            target.write_text('#!/bin/sh\nexec /opt/jeap-tools/python/bin/python3 -m pip "$@"\n')
            target.chmod(0o755)
    if 'maven' in selected:
        target = binaries / 'mvn'
        target.unlink(missing_ok=True)
        target.write_text('#!/bin/sh\nexport JAVA_HOME=/opt/jeap-tools/java\n'
                          'exec /opt/jeap-tools/maven/bin/mvn "$@"\n')
        target.chmod(0o755)
    if 'java' in selected:
        shutil.copy2(HERE / 'merge-trust.java', root / 'merge-trust.java')
    (root / 'versions.json').write_text(json.dumps({name: versions[name] for name in selected}, indent=2) + '\n')
    check_env = dict(os.environ)
    # Enclave exposes its separate agent-internal Node during root build phases.
    # Validate the developer toolchain installed here, not that private runtime.
    check_env['PATH'] = str(binaries) + os.pathsep + check_env.get('PATH', '')
    for command in ([['git', '--version']] +
                    ([['java', '-version'], ['javac', '-version'], ['mvn', '-version']] if 'java' in selected else []) +
                    ([['node', '--version'], ['npm', '--version']] if 'node' in selected else []) +
                    ([['python3', '--version'], ['python3', '-m', 'pip', '--version']] if 'python' in selected else [])):
        subprocess.run(command, check=True, env=check_env)


if __name__ == '__main__':
    main()
