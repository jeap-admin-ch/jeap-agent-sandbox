import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import runtime
from runtime import validate_runtime


class RuntimeValidation(unittest.TestCase):
    def test_runtime_lock_url_is_immutable_for_its_revision(self):
        lock = json.loads(Path(__file__).with_name('runtime-lock.json').read_text())
        self.assertTrue(lock['url'].startswith('https://'))
        self.assertNotIn('/latest/', lock['url'])
        self.assertIn('/runtime-' + lock['revision'] + '/', lock['url'])

    def test_installer_rejects_recursive_wrapper_before_writing_installation(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            wrapper = home / 'invalid runtime with spaces'
            wrapper.write_text('#!/bin/sh\nexec "$0" "$@"\n')
            wrapper.chmod(0o755)
            for command in (
                [sys.executable, str(Path(__file__).with_name('install.py'))],
                [str(Path(__file__).resolve().parents[2] / 'install')],
            ):
                with self.subTest(command=command):
                    result = subprocess.run(
                        [*command, '--runtime', str(wrapper)], cwd=temporary,
                        env=dict(os.environ, HOME=temporary), capture_output=True,
                        text=True, timeout=5)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('Expected a native Linux Enclave binary', result.stderr)
                    self.assertFalse((home / '.local').exists())

    def test_native_executable_header_is_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / 'enclave'
            binary.write_bytes(b'\x7fELFfixture')
            validate_runtime(binary)


class RuntimeDownload(unittest.TestCase):
    def test_old_checkout_download_does_not_follow_latest_release(self):
        lock = json.loads(Path(runtime.__file__).with_name('runtime-lock.json').read_text())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.mkdir()
            old_binary = b'\x7fELFold-reviewed-release'
            # Keep the repository's real immutable URL while using a tiny binary fixture.
            lock['sha256'] = hashlib.sha256(old_binary).hexdigest()
            (source / 'runtime-lock.json').write_text(json.dumps(lock))

            def download(url, timeout):
                return io.BytesIO(old_binary if url == lock['url'] else b'\x7fELFnew-latest-release')

            with patch.dict(os.environ, HOME=str(root), XDG_CACHE_HOME=str(root / 'cache')), \
                    patch('urllib.request.urlopen', side_effect=download) as fetch:
                installed = runtime.obtain_runtime(source)
                self.assertEqual(installed.read_bytes(), old_binary)
                fetch.assert_called_once_with(lock['url'], timeout=60)
