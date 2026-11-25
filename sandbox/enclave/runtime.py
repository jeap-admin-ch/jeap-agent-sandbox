"""Validate the native Linux Enclave runtime before installing or launching it."""
from pathlib import Path


def validate_runtime(path):
    path = Path(path)
    try:
        with path.open('rb') as source:
            magic = source.read(4)
    except OSError as error:
        raise ValueError(f'Cannot read Enclave runtime: {path}') from error
    if magic != b'\x7fELF':
        raise ValueError(
            f'Expected a native Linux Enclave binary: {path}. '
            'Shell wrappers such as sandbox/enclave/enclave or jeap-agent-sandbox '
            'cannot be used as --runtime; they can recursively invoke themselves.')


def verified_runtime(path, lock):
    """Check the reviewed binary before executing or installing it."""
    import hashlib
    validate_runtime(path)
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    if digest.hexdigest() != lock['sha256']:
        raise ValueError('Enclave binary does not match the reviewed SHA-256; obtain the matching sandbox release')
    return Path(path)


def obtain_runtime(source):
    """Use the release bundle, reuse the verified installed copy, or download it."""
    import json
    import os
    import tempfile
    from urllib.request import urlopen
    from config_io import install_root
    lock = json.loads((source / 'runtime-lock.json').read_text())
    bundled = source / 'enclave-runtime'
    if bundled.is_file():
        return verified_runtime(bundled, lock)
    installed = install_root() / 'sandbox/enclave/enclave-runtime'
    if installed.is_file():
        try:
            return verified_runtime(installed, lock)
        except ValueError:
            pass
    cache = Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'jeap-agent-sandbox/runtime'
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / lock['sha256']
    if target.is_file():
        try:
            return verified_runtime(target, lock)
        except ValueError:
            target.unlink()
    print('Downloading the reviewed Enclave runtime...', flush=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as output:
            temporary = Path(output.name)
            with urlopen(lock['url'], timeout=60) as response:
                while block := response.read(1024 * 1024):
                    output.write(block)
        verified_runtime(temporary, lock)
        temporary.chmod(0o755)
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
