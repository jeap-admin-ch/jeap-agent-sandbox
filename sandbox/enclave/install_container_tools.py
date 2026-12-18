#!/usr/bin/env python3
"""Install a pinned user-local Podman toolchain with a dedicated storage root."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import tarfile
import tempfile
from urllib.request import urlopen

from config_io import install_root

VERSION = 'v5.8.10'
SHA256 = '9e7f117bb301aeab4f930935d4f3ae1b04243f449d83265fb635e5b103c23a80'
URL = f'https://github.com/mgoltzsche/podman-static/releases/download/{VERSION}/podman-linux-amd64.tar.gz'
# Digest above verified against the release signature, primary fingerprint:
# 0CCF102C4F95D89E583FF1D4F8B5AF50344BB503 (mgoltzsche/podman-static README).


def location():
    return install_root() / "container-tools"


def podman():
    return location() / "bin/podman"


def user_policy():
    # Podman reads the signature policy from $HOME, not XDG_CONFIG_HOME, before /etc.
    return Path.home() / '.config/containers/policy.json'


def provide_user_policy(source):
    """Create the user's signature policy when absent; never replace an existing one."""
    target = user_policy()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, 'wb') as policy:
        policy.write(source.read_bytes())
    print('Created Podman signature policy: ' + str(target))
    return True


def extract(archive, destination):
    with tarfile.open(archive) as source:
        for member in source.getmembers():
            relative = Path(member.name)
            if relative.is_absolute() or '..' in relative.parts or relative.parts[0] != 'podman-linux-amd64':
                raise ValueError('Unsafe archive member')
            relative = Path(*relative.parts[1:])
            # Install files/directories only, not service-generator symlinks,
            # setuid helpers or device nodes. No service is registered.
            target = destination / relative
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as incoming, target.open('wb') as out:
                    shutil.copyfileobj(incoming, out)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
            elif not member.issym():
                raise ValueError('Unsupported archive member')


def unpack(package, root, archive):
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=root) as temporary:
        staging = Path(temporary)
        if archive is None:
            archive = staging / 'release.tar.gz'
            with urlopen(URL, timeout=60) as incoming, archive.open('wb') as out:
                shutil.copyfileobj(incoming, out)
        with Path(archive).open('rb') as source:
            digest = hashlib.sha256()
            while block := source.read(1024 * 1024):
                digest.update(block)
        if digest.hexdigest() != SHA256:
            raise ValueError('Podman archive does not match the pinned, signature-verified SHA-256')
        if not package.exists():
            payload = staging / 'payload'
            payload.mkdir()
            extract(archive, payload)
            payload.rename(package)


def install(archive=None, *, before_changes=None):
    if platform.machine() != 'x86_64' or os.getuid() == 0:
        raise ValueError('Install as the ordinary host user on x86-64 Linux')
    root = location()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    package = root / VERSION
    # A package directory only appears after a verified, complete extraction.
    if archive is None and package.is_dir():
        print('Private Podman toolchain ' + VERSION + ' is already present')
    else:
        unpack(package, root, archive)
    # The verified version directory is inert until we repoint active config.
    if before_changes:
        before_changes()
    prefix = package / 'usr/local'
    quote = lambda value: json.dumps(str(value))
    config = root / 'containers.conf'
    config.write_text(
        '[containers]\nseccomp_profile=' + quote(package / 'etc/containers/seccomp.json') + '\n'
        '[network]\nnetwork_backend="netavark"\n'
        'network_config_dir=' + quote(root / 'networks') + '\n'
        'default_rootless_network_cmd="slirp4netns"\n'
        '[engine]\ncgroup_manager="cgroupfs"\nevents_logger="file"\nruntime="crun"\nlock_type="file"\n'
        'helper_binaries_dir=[' + ','.join(quote(prefix / part) for part in ('bin', 'lib/podman', 'libexec/podman')) + ']\n'
        'conmon_path=[' + quote(prefix / 'lib/podman/conmon') + ']\n'
        'init_path=' + quote(prefix / 'lib/podman/catatonit') + '\n'
        '[engine.runtimes]\ncrun=[' + quote(prefix / 'bin/crun') + ']\n')
    storage = root / 'storage.conf'
    storage.write_text('[storage]\ndriver="overlay"\ngraphroot=' + quote(root / 'storage') + '\n'
                       'runroot=' + quote(Path('/run/user') / str(os.getuid()) / 'jeap-containers') + '\n')
    # Isolate image policy/auth configuration from hosts without containers-common.
    private_config = root / 'config'
    (private_config / 'containers').mkdir(parents=True, exist_ok=True)
    shutil.copyfile(package / 'etc/containers/policy.json', private_config / 'containers/policy.json')
    # Hosts without containers-common have no /etc/containers/policy.json.
    provide_user_policy(package / 'etc/containers/policy.json')
    bindir = root / 'bin'
    bindir.mkdir(exist_ok=True)
    wrapper = bindir / 'podman'
    wrapper.write_text('#!/bin/sh\nexport CONTAINERS_CONF=' + shlex.quote(str(config)) + '\n'
                       'export CONTAINERS_STORAGE_CONF=' + shlex.quote(str(storage)) + '\n'
                       'export CONTAINERS_REGISTRIES_CONF=' + shlex.quote(str(package / 'etc/containers/registries.conf')) + '\n'
                       'export XDG_CONFIG_HOME=' + shlex.quote(str(private_config)) + '\n'
                       'exec ' + shlex.quote(str(prefix / 'bin/podman')) + ' "$@"\n')
    wrapper.chmod(0o755)
    for previous in root.glob('v*'):
        if previous != package and previous.is_dir():
            shutil.rmtree(previous)
    print('Installed private Podman toolchain: ' + str(wrapper))
    return wrapper


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Existing archive matching the pinned SHA-256')
    args = parser.parse_args()
    try:
        install(args.archive)
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
