import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import ANY, patch

import installer_setup as setup
import native
import runtime
from test_git_presets import GitFixture


class InstallerSetup(unittest.TestCase):
    def test_declining_host_changes_runs_no_privileged_commands(self):
        with patch.object(setup, 'require_platform'), patch.object(setup, 'missing_packages', return_value=['uidmap']), \
                patch.object(setup, 'needs_host_setup', return_value=True), patch.object(setup.shutil, 'which', return_value='/bin/tool'), \
                patch.object(setup, 'ask', return_value='n'), patch.object(setup.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'not approved'):
                setup.prepare_host(Path('/checkout'))
            run.assert_not_called()

    def test_approved_host_setup_uses_only_explicit_package_and_profile_commands(self):
        with patch.object(setup, 'require_platform'), patch.object(setup, 'missing_packages', return_value=['uidmap']), \
                patch.object(setup, 'needs_host_setup', return_value=True), patch.object(setup.shutil, 'which', return_value='/bin/tool'), \
                patch.object(setup, 'ask', return_value='y'), patch.object(setup.subprocess, 'run') as run:
            setup.prepare_host(Path('/checkout'))
        self.assertEqual(run.call_args_list[0].args[0], ['sudo', '-v'])
        self.assertEqual(run.call_args_list[1].args[0], ['sudo', 'apt-get', 'update'])
        self.assertEqual(run.call_args_list[2].args[0], ['sudo', 'apt-get', 'install', '-y', 'uidmap'])
        self.assertIn('/checkout/setup_host.py', run.call_args_list[3].args[0])
        self.assertIn('--apply', run.call_args_list[3].args[0])

    def test_managed_host_option_makes_no_host_changes(self):
        with patch.object(setup, 'require_platform'), patch.object(setup.subprocess, 'run') as run:
            setup.prepare_host(Path('/checkout'), skip=True)
        run.assert_not_called()

    def test_git_preset_choice_includes_default(self):
        args = argparse.Namespace(preset=None, preset_git=None, yes=False)
        with tempfile.TemporaryDirectory() as tmp, patch.object(setup, 'ask', side_effect=['3', 'https://git.example/team.git', 'v1.2.0', 'presets/team.json']):
            setup.choose_preset(args, Path(tmp))
        self.assertEqual(args.preset, ['DEFAULT'])
        self.assertEqual(args.preset_git, [['https://git.example/team.git', 'v1.2.0', 'presets/team.json']])

    def test_reinstall_preserves_saved_selection_without_prompt(self):
        args = argparse.Namespace(preset=None, preset_git=None, yes=False)
        with tempfile.TemporaryDirectory() as tmp, patch.object(setup, 'ask') as ask:
            (Path(tmp) / 'preset-state.json').write_text('{}')
            setup.choose_preset(args, Path(tmp))
        ask.assert_not_called()
        self.assertIsNone(args.preset)

    def test_path_change_is_opt_in_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, SHELL='/bin/bash', PATH='/usr/bin'), \
                patch.object(setup, 'ask', return_value='n'):
            setup.configure_path()
            rc = Path(tmp) / '.bashrc'
            self.assertFalse(rc.exists())
            setup.configure_path(yes=True)
            first = rc.read_text()
            setup.configure_path(yes=True)
            self.assertEqual(rc.read_text(), first)

    def test_doctor_reports_unavailable_fuse_and_install_can_continue(self):
        with patch.object(setup, 'require_toml'), patch('runtime.validate_runtime'), \
                patch('nested_setup.check_host', return_value='/usr/bin/podman') as check_host, \
                patch('nested_setup.fuse_available', return_value=False), contextlib.redirect_stderr(io.StringIO()) as errors, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(setup.diagnose(Path('/runtime')))
            check_host.assert_called_once_with(local=False)
            self.assertTrue(setup.diagnose(Path('/runtime'), require_fuse=False, local=True))
            check_host.assert_called_with(local=True)
        self.assertIn('not ready for container tests', errors.getvalue())
        self.assertIn('Podman: /usr/bin/podman', output.getvalue())
        self.assertIn('AppArmor and /dev/net/tun', output.getvalue())

    def test_failed_diagnostic_reports_incomplete_setup(self):
        with patch('runtime.validate_runtime'), patch('nested_setup.check_host', side_effect=ValueError('missing AppArmor')):
            self.assertFalse(setup.diagnose(Path('/runtime')))


class RuntimeDownload(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.binary = b'\x7fELFreviewed test binary'
        self.lock = {'sha256': hashlib.sha256(self.binary).hexdigest(), 'url': 'https://example.org/enclave'}
        (self.source / 'runtime-lock.json').write_text(json.dumps(self.lock))
        env = patch.dict(os.environ, HOME=str(self.root), XDG_CACHE_HOME=str(self.root / 'cache'))
        env.start()
        self.addCleanup(env.stop)

    def test_bundled_binary_is_verified_without_network(self):
        (self.source / 'enclave-runtime').write_bytes(self.binary)
        with patch('urllib.request.urlopen') as fetch:
            result = runtime.obtain_runtime(self.source)
        self.assertEqual(result.read_bytes(), self.binary)
        fetch.assert_not_called()

    def test_download_is_checked_and_cached(self):
        with patch('urllib.request.urlopen', return_value=io.BytesIO(self.binary)) as fetch:
            path = runtime.obtain_runtime(self.source)
            self.assertEqual(path.read_bytes(), self.binary)
            self.assertEqual(runtime.obtain_runtime(self.source), path)
            self.assertEqual(fetch.call_count, 1)

    def test_mismatch_never_becomes_an_installed_or_cached_runtime(self):
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'\x7fELFunexpected')):
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                runtime.obtain_runtime(self.source)
        self.assertEqual(list((self.root / 'cache/jeap-agent-sandbox/runtime').iterdir()), [])

    def test_corrupt_bundle_does_not_fall_back_to_unreviewed_download(self):
        (self.source / 'enclave-runtime').write_bytes(b'\x7fELFunexpected')
        with patch('urllib.request.urlopen') as fetch:
            with self.assertRaises(ValueError):
                runtime.obtain_runtime(self.source)
        fetch.assert_not_called()


class TerminalPrompt(unittest.TestCase):
    def test_prompt_reads_controlling_terminal_when_stdin_is_a_pipe(self):
        import pty
        import select
        import signal
        import time
        pid, master = pty.fork()
        if pid == 0:
            # Model curl | bash: ordinary stdin contains no interactive answers.
            read_fd, write_fd = os.pipe()
            os.close(write_fd)
            os.dup2(read_fd, 0)
            os.close(read_fd)
            os.execv(setup.sys.executable, [setup.sys.executable, '-c',
                     'import sys; sys.path.insert(0, ' + repr(str(Path(setup.__file__).parent)) + '); from installer_setup import ask; print("ANSWER=" + ask("Continue? "))'])
        output = b''
        answered = False
        deadline = time.monotonic() + 5
        try:
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.1)
                if not ready:
                    continue
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
                if b'Continue?' in output and not answered:
                    os.write(master, b'yes\n')
                    answered = True
                if b'ANSWER=yes' in output:
                    break
            self.assertIn(b'ANSWER=yes', output)
        finally:
            os.close(master)
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)


class InterpreterPackages(unittest.TestCase):
    def test_missing_tomli_in_venv_or_custom_python_stops_before_sudo(self):
        for executable, prefix, base in (('/tmp/venv/bin/python', '/tmp/venv', '/usr'),
                                          ('/opt/python/bin/python3', '/opt/python', '/opt/python')):
            with self.subTest(executable=executable), patch.object(setup, 'require_platform'), \
                    patch.object(setup.sys, 'version_info', (3, 10)), \
                    patch.object(setup.sys, 'executable', executable), \
                    patch.object(setup.sys, 'prefix', prefix), patch.object(setup.sys, 'base_prefix', base), \
                    patch.object(setup.importlib, 'import_module', side_effect=ImportError('tomli')), \
                    patch.object(setup.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, executable + ' -m pip install tomli'):
                    setup.prepare_host(Path('/source'), yes=True)
                run.assert_not_called()

    def test_distribution_package_is_rechecked_in_active_interpreter(self):
        for still_missing in (False, True):
            with self.subTest(still_missing=still_missing), patch.object(setup, 'require_platform'), \
                    patch.object(setup, 'tomli_missing', side_effect=[True, still_missing]) as check, \
                    patch.object(setup, 'uses_distribution_python', return_value=True), \
                    patch.object(setup.shutil, 'which', return_value='/bin/tool'), \
                    patch.object(setup, 'needs_host_setup', return_value=True), \
                    patch.object(setup.subprocess, 'run') as run:
                if still_missing:
                    with self.assertRaisesRegex(ValueError, 'not importable'):
                        setup.prepare_host(Path('/source'), yes=True)
                    self.assertEqual(run.call_count, 3)  # No AppArmor/ID changes after dependency failure.
                else:
                    setup.prepare_host(Path('/source'), yes=True)
                    self.assertEqual(run.call_count, 4)
                self.assertEqual(check.call_count, 2)
                self.assertIn('python3-tomli', run.call_args_list[2].args[0])

    def test_skip_host_setup_and_doctor_still_require_toml_support(self):
        with patch.object(setup, 'require_platform'), patch.object(setup, 'tomli_missing', return_value=True), \
                patch.object(setup.subprocess, 'run') as run, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, 'not importable'):
                setup.prepare_host(Path('/source'), skip=True)
            self.assertFalse(setup.diagnose(Path('/runtime')))
            run.assert_not_called()

    def test_python_311_does_not_need_tomli(self):
        with patch.object(setup.sys, 'version_info', (3, 11)), patch.object(setup.importlib, 'import_module') as imported:
            self.assertFalse(setup.tomli_missing())
            imported.assert_not_called()


@unittest.skipUnless(sys.version_info < (3, 11), 'Python 3.11+ includes tomllib')
class IsolatedPython(unittest.TestCase):
    def test_real_venv_without_tomli_stops_before_host_changes(self):
        import subprocess
        import venv
        with tempfile.TemporaryDirectory() as directory:
            venv.EnvBuilder(with_pip=False).create(directory)
            interpreter = str(Path(directory) / 'bin/python')
            script = '''import sys
sys.path.insert(0, MODULE_DIRECTORY)
from pathlib import Path
from unittest.mock import patch
import installer_setup as setup
with patch.object(setup, 'require_platform'), patch.object(setup.subprocess, 'run', side_effect=AssertionError('host mutation')):
    try:
        setup.prepare_host(Path('/unused'), yes=True)
    except ValueError as error:
        assert 'tomli is not importable by ' + sys.executable in str(error), str(error)
        assert sys.executable + ' -m pip install tomli' in str(error), str(error)
    else:
        raise AssertionError('missing interpreter dependency was accepted')
'''.replace('MODULE_DIRECTORY', repr(str(Path(setup.__file__).parent)))
            result = subprocess.run([interpreter, '-I', '-c', script], text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)


class InstallerRun(GitFixture):
    def test_installer_copies_git_helper_and_forwards_source(self):
        runtime = self.base / 'verified-runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        home = self.base / 'home'
        home.mkdir()
        arguments = ['install', '--confirm-sessions-stopped', '--runtime', str(runtime), '--preset', 'DEFAULT',
                     '--preset-git', str(self.repo), self.commit, 'presets/team.json']
        # A previous release: legacy root with command links, and a retired module.
        legacy = home / '.local/lib/jeap-enclave/sandbox/enclave'
        legacy.mkdir(parents=True)
        (legacy / 'jeap-agent-sandbox').touch()
        (home / '.local/bin').mkdir(parents=True)
        (home / '.local/bin/jeap-agent-sandbox').symlink_to(legacy / 'jeap-agent-sandbox')
        stale = home / '.local/lib/jeap-agent-sandbox/sandbox/enclave/retired_module.py'
        stale.parent.mkdir(parents=True)
        stale.touch()
        with patch.dict(os.environ, HOME=str(home)), patch('sys.argv', arguments), \
                patch('nested_setup.needs_private_toolchain', return_value=False), patch('installer_setup.prepare_host'), \
                patch('installer_setup.diagnose', return_value=True), patch('installer_setup.configure_path'), \
                patch('release_updates.idle', return_value=True), patch('subprocess.run') as run:
            runpy.run_path(str(Path(native.__file__).parent / 'install.py'), run_name='__main__')
        self.assertEqual(run.call_args.args[0][2:], ['init', '--preset', 'DEFAULT',
                         '--preset-git', str(self.repo), self.commit, 'presets/team.json'])
        self.assertTrue((home / '.local/lib/jeap-agent-sandbox/sandbox/enclave/git_presets.py').is_file())
        source = Path(native.__file__).parent
        installed = home / '.local/lib/jeap-agent-sandbox/sandbox/enclave'
        modules = {path.name for path in source.glob('*.py') if not path.name.startswith('test_')}
        self.assertEqual(modules, {path.name for path in installed.glob('*.py')})
        self.assertFalse((home / '.local/lib/jeap-enclave').exists())
        self.assertEqual(os.readlink(home / '.local/bin/jeap-agent-sandbox'), str(installed.parents[1] / 'launcher'))
        self.assertTrue(os.access(installed / 'enclave-runtime', os.X_OK))

    def test_existing_enclave_command_is_kept_and_setup_continues(self):
        runtime = self.base / 'verified-runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        home = self.base / 'home'
        (home / '.local/bin').mkdir(parents=True)
        foreign = self.base / 'own-enclave'
        foreign.touch()
        (home / '.local/bin/enclave').symlink_to(foreign)
        with patch.dict(os.environ, HOME=str(home)), patch('sys.argv', ['install', '--runtime', str(runtime), '--yes']), \
                patch('nested_setup.needs_private_toolchain', return_value=False), patch('installer_setup.prepare_host'), \
                patch('installer_setup.diagnose', return_value=True) as diagnose, patch('installer_setup.configure_path'), \
                patch('subprocess.run') as run:
            runpy.run_path(str(Path(native.__file__).parent / 'install.py'), run_name='__main__')
        self.assertEqual(os.readlink(home / '.local/bin/enclave'), str(foreign))
        self.assertTrue((home / '.local/lib/jeap-agent-sandbox/sandbox/.raw-enclave').exists())
        self.assertTrue((home / '.local/bin/jeap-agent-sandbox').is_symlink())
        run.assert_called_once()
        diagnose.assert_called_once_with(ANY, require_fuse=False, local=True)

    def test_foreign_launcher_command_stops_before_any_link_changes(self):
        runtime = self.base / 'verified-runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        home = self.base / 'home'
        (home / '.local/bin').mkdir(parents=True)
        (home / '.local/bin/jeap-agent-sandbox').write_text('other tool')
        with patch.dict(os.environ, HOME=str(home)), patch('sys.argv', ['install', '--runtime', str(runtime), '--yes']), \
                patch('installer_setup.prepare_host') as prepare, \
                patch('subprocess.run') as run, self.assertRaisesRegex(SystemExit, 'manual review'):
            runpy.run_path(str(Path(native.__file__).parent / 'install.py'), run_name='__main__')
        self.assertFalse((home / '.local/bin/enclave').exists())
        self.assertFalse((home / '.local/lib/jeap-agent-sandbox').exists())
        prepare.assert_not_called()
        run.assert_not_called()
