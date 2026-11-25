#!/usr/bin/env python3
"""Package reviewed source and runtime into a self-contained Linux release."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'sandbox/enclave'))
from git_presets import semver
from runtime import verified_runtime


def tracked_files():
    """Committed or staged files of a Git checkout; None for an exported source tree."""
    try:
        top = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', '--show-toplevel'], check=True,
                             capture_output=True, text=True).stdout.strip()
        if Path(top).resolve() != ROOT:
            return None  # An enclosing repository does not describe this tree.
        listing = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z'], check=True,
                                 capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return {os.fsdecode(name) for name in listing.split(b'\0') if name}


def package(runtime, version, output):
    if not semver(version):
        raise ValueError('Release version must be a semantic version, for example v1.0.0')
    lock = json.loads((ROOT / 'sandbox/enclave/runtime-lock.json').read_text())
    verified_runtime(runtime, lock)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / 'jeap-agent-sandbox-linux-amd64.tar.gz'
    files = []
    tracked = tracked_files()
    # Explicit allowlist: never bundle .git, credentials or personal configuration.
    for name in ('install', 'install.sh', 'README.md', 'CHANGELOG.md', 'LICENSE',
                 'THIRD_PARTY_NOTICES.md', 'CONTRIBUTING.md', 'SECURITY.md', 'publiccode.yml',
                 'sandbox', 'docs', 'examples', 'third_party', 'scripts'):
        path = ROOT / name
        candidates = path.rglob('*') if path.is_dir() else [path]
        for item in candidates:
            if tracked is not None and item.is_file() and item.relative_to(ROOT).as_posix() not in tracked:
                continue  # Untracked local files never enter a release.
            if any(part in ('__pycache__', 'target', '.git') for part in item.relative_to(ROOT).parts):
                continue
            if item.suffix in ('.pyc', '.pyo'):
                continue
            if item.is_symlink():
                raise ValueError('Release input contains a symlink: ' + str(item))
            if item.is_file() and item.name != 'enclave-runtime':
                files.append((item, str(item.relative_to(ROOT))))
    files.append((Path(runtime), 'sandbox/enclave/enclave-runtime'))
    with archive.open('wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=0, filename='') as compressed:
        with tarfile.open(fileobj=compressed, mode='w') as tar:
            for path, name in sorted(files, key=lambda item: item[1]):
                info = tarfile.TarInfo('jeap-agent-sandbox/' + name)
                info.size = path.stat().st_size
                info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                with path.open('rb') as source:
                    tar.addfile(info, source)
            data = json.dumps({'version': version, 'enclave_revision': lock['revision']}).encode()
            info = tarfile.TarInfo('jeap-agent-sandbox/RELEASE.json')
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(archive.name + '.sha256').write_text(checksum + '  ' + archive.name + '\n')
    # Also support automatic runtime acquisition from a source checkout.
    shutil.copyfile(runtime, output / 'enclave-linux-amd64')
    shutil.copyfile(ROOT / 'install.sh', output / 'install.sh')
    print('Release artifacts prepared in ' + str(output))
    print('Retain the standalone runtime at its immutable URL: ' + lock['url'])
    print('Nothing has been tagged, uploaded or published.')
    return archive


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    options = parser.parse_args()
    try:
        package(options.runtime, options.version, options.output)
    except (ValueError, OSError) as error:
        parser.exit(1, str(error) + '\n')
