import hashlib
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

BOOTSTRAP = Path(__file__).resolve().parents[2] / 'install.sh'


class Bootstrap(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.archive = self.root / 'jeap-agent-sandbox-linux-amd64.tar.gz'
        self.marker = self.root / 'installed'
        curl = self.bin / 'curl'
        curl.write_text('''#!/usr/bin/env python3
import os, pathlib, shutil, sys
args = sys.argv[1:]
url = args[args.index('-o')-1]
name = url.rsplit('/', 1)[-1]
shutil.copyfile(pathlib.Path(os.environ['SANDBOX_TEST_DOWNLOADS'])/name, args[args.index('-o')+1])
''')
        curl.chmod(0o755)
        # Allow exercising the ordinary-user bootstrap even in a root CI container.
        identity = self.bin / 'id'
        identity.write_text('#!/bin/sh\necho 1000\n')
        identity.chmod(0o755)
        uname = self.bin / 'uname'
        uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo x86_64;; esac\n')
        uname.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin)+os.pathsep+os.environ['PATH'],
                        SANDBOX_TEST_DOWNLOADS=str(self.root), SANDBOX_TEST_MARKER=str(self.marker),
                        JEAP_SANDBOX_RELEASE_URL='https://release.example/v1.0.0')

    def create_archive(self, unsafe=None):
        with tarfile.open(self.archive, 'w:gz') as archive:
            data = b'#!/bin/sh\nprintf "%s\\n" "$@" > "$SANDBOX_TEST_MARKER"\n'
            entry = tarfile.TarInfo('jeap-agent-sandbox/install')
            entry.size, entry.mode = len(data), 0o755
            archive.addfile(entry, io.BytesIO(data))
            if unsafe:
                entry = tarfile.TarInfo(unsafe)
                entry.size = 1
                archive.addfile(entry, io.BytesIO(b'x'))
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.archive.with_name(self.archive.name+'.sha256').write_text(digest+'  '+self.archive.name+'\n')

    def run_installer(self):
        return subprocess.run(['bash', str(BOOTSTRAP), '--yes', '--preset', 'DEFAULT'],
                              env=self.env, capture_output=True, text=True, timeout=10)

    def test_verified_bundle_runs_installer_and_preserves_arguments(self):
        self.create_archive()
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.marker.read_text().splitlines(), ['--yes', '--preset', 'DEFAULT'])

    def test_checksum_failure_never_executes_bundle(self):
        self.create_archive()
        self.archive.write_bytes(self.archive.read_bytes()+b'changed')
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('checksum verification failed', result.stderr)
        self.assertFalse(self.marker.exists())

    def test_traversal_never_extracts_or_executes_bundle(self):
        self.create_archive('jeap-agent-sandbox/../../outside')
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unsafe path', result.stderr)
        self.assertFalse(self.marker.exists())

    def test_help_does_not_require_downloads_or_host_changes(self):
        result = subprocess.run(['bash', str(BOOTSTRAP), '--help'], env=self.env,
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--preset-git', result.stdout)
        self.assertFalse(self.marker.exists())
