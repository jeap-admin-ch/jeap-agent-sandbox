import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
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
assert (args[0] == '-q') == bool(os.environ.get('JEAP_INSTALL_LOCK_FD'))
assert args[args.index('--proto')+1] == '=https'
assert args[args.index('--proto-redir')+1] == '=https'
assert ('--max-time' in args) == bool(os.environ.get('JEAP_INSTALL_LOCK_FD'))
if '--max-time' in args:
    assert int(args[args.index('--max-time')+1]) > 0
for flag in ('--connect-timeout', '--speed-limit', '--speed-time'):
    assert int(args[args.index(flag)+1]) > 0
url = args[args.index('-o')-1]
name = url.rsplit('/', 1)[-1]
if name.endswith(os.environ.get('FAIL_DOWNLOAD', 'never')):
    sys.exit(28)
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
            data = b'#!/bin/sh\nset -e\npython3 "$(dirname "$0")/verify.py"\necho "channel=${JEAP_SANDBOX_UPDATE_CHANNEL:-}"\nprintf "%s\\n" "$@" > "$SANDBOX_TEST_MARKER"\n'
            entry = tarfile.TarInfo('jeap-agent-sandbox/install')
            entry.size, entry.mode = len(data), 0o755
            archive.addfile(entry, io.BytesIO(data))
            verify = b'import tarfile\n'
            entry = tarfile.TarInfo('jeap-agent-sandbox/verify.py')
            entry.size = len(verify)
            archive.addfile(entry, io.BytesIO(verify))
            metadata = b'{"version":"v1.0.0"}'
            entry = tarfile.TarInfo('jeap-agent-sandbox/RELEASE.json')
            entry.size = len(metadata)
            archive.addfile(entry, io.BytesIO(metadata))
            if unsafe:
                entry = tarfile.TarInfo(unsafe)
                entry.size = 1
                archive.addfile(entry, io.BytesIO(b'x'))
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.archive.with_name(self.archive.name+'.sha256').write_text(digest+'  '+self.archive.name+'\n')

    def run_installer(self, cwd=None):
        return subprocess.run(['bash', str(BOOTSTRAP), '--yes', '--preset', 'DEFAULT'],
                              cwd=cwd, env=self.env, capture_output=True, text=True, timeout=10)

    def test_verified_bundle_runs_installer_and_preserves_arguments(self):
        self.create_archive()
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.marker.read_text().splitlines(), ['--yes', '--preset', 'DEFAULT'])

    def test_only_standard_downloads_and_approved_updates_enable_github(self):
        self.create_archive()
        self.env['JEAP_SANDBOX_UPDATE_CHANNEL'] = 'github'
        self.assertIn('channel=\n', self.run_installer().stdout)
        del self.env['JEAP_SANDBOX_RELEASE_URL']
        self.assertIn('channel=github\n', self.run_installer().stdout)
        self.env['JEAP_SANDBOX_RELEASE_URL'] = 'https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases/download/v1.0.0'
        self.assertIn('channel=\n', self.run_installer().stdout)
        self.env['JEAP_EXPECTED_SANDBOX_VERSION'] = 'v1.0.0'
        self.env['JEAP_INSTALL_LOCK_FD'] = '9'
        self.assertIn('channel=github\n', self.run_installer().stdout)

    def test_installer_checks_dependencies_in_isolated_mode(self):
        installer = self.root / 'install'
        installer.write_bytes(BOOTSTRAP.with_name('install').read_bytes())
        module = self.root / 'sandbox/enclave/install.py'
        module.parent.mkdir(parents=True)
        module.write_text("import sys, site\nassert sys.flags.isolated and not site.ENABLE_USER_SITE\n"
                          "assert sys.argv[1:] == ['--yes', 'two words']\n")
        subprocess.run(['sh', str(installer), '--yes', 'two words'], check=True)

    def test_locked_update_reuses_installed_interpreter_in_both_stages(self):
        self.create_archive()
        interpreter = self.root / 'venv python'
        trace = self.root / 'calls'
        interpreter.write_text('#!/bin/sh\necho invoked >> "$TRACE"\nexec "$REAL_PYTHON" "$@"\n')
        interpreter.chmod(0o700)
        self.env.update(JEAP_INSTALL_LOCK_FD='9', JEAP_INSTALL_PYTHON=str(interpreter),
                        REAL_PYTHON=sys.executable, TRACE=str(trace))
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        subprocess.run([BOOTSTRAP.with_name('install'), '--help'], env=self.env,
                       check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(len(trace.read_text().splitlines()), 3)

    def test_bootstrap_ignores_project_python_modules(self):
        self.create_archive()
        project = self.root / 'project'
        project.mkdir()
        (project / 'tarfile.py').write_text("raise AssertionError('imported project module')")
        self.env['PYTHONPATH'] = str(project)
        result = self.run_installer(cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_approved_version_must_match_before_installation(self):
        self.create_archive()
        self.env['JEAP_EXPECTED_SANDBOX_VERSION'] = 'v1.1.0'
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match the approved update', result.stderr)
        self.assertFalse(self.marker.exists())
        self.env['JEAP_EXPECTED_SANDBOX_VERSION'] = 'v1.0.0'
        self.assertEqual(self.run_installer().returncode, 0)
        self.assertTrue(self.marker.exists())

    def test_only_locked_download_failures_defer(self):
        self.create_archive()
        for suffix in ('.tar.gz', '.sha256'):
            self.env['FAIL_DOWNLOAD'] = suffix
            self.env.pop('JEAP_INSTALL_LOCK_FD', None)
            self.assertEqual(self.run_installer().returncode, 28)
            self.env['JEAP_INSTALL_LOCK_FD'] = '9'
            self.assertEqual(self.run_installer().returncode, 75)
            self.assertFalse(self.marker.exists())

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
