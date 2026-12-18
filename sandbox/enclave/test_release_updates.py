from concurrent.futures import ThreadPoolExecutor
import fcntl
import io
import json
import shutil
import socket
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import config_io
import docker_build
import install
import native
import release_updates as updates


def docker_context(host):
    return json.dumps({'Endpoints': {'docker': {'Host': host}}})


class TrustedClient(unittest.TestCase):
    @patch('shutil.which', return_value='/usr/bin/podman')
    def test_trusted_client_ignores_wrapper_and_uses_private_store_only_for_managed_path(self, which):
        managed = Path(__file__)
        self.assertEqual(updates.trusted_client('podman', '/project/podman', managed), '/usr/bin/podman')
        which.assert_called_once_with('podman', path=os.defpath)
        self.assertEqual(updates.trusted_client('podman', str(managed), managed), str(managed))


    @patch('shutil.which')
    @patch('subprocess.check_output')
    def test_recovery_probes_saved_remote_with_remaining_client(self, output, which):
        remote = 'ssh://original'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            managed, system = root / 'managed', root / 'system'
            marker = root / '.podman-background'
            output.side_effect = lambda cmd, env, **kwargs: b'active' if env.get('CONTAINER_HOST') == remote else b''
            for missing, available in [(managed, system), (system, managed)]:
                available.touch(mode=0o700)
                which.side_effect = lambda name, path: str(system) if name == 'podman' and system.exists() else None
                marker.write_text(json.dumps({'binary': str(missing), 'settings': {'CONTAINER_HOST': remote}}))
                with self.subTest(client=available), patch('release_updates.podman', return_value=managed), \
                        patch.dict(os.environ, HOME=directory, CONTAINER_HOST='ssh://other'):
                    with self.assertRaises(updates.SessionRecordError):
                        updates.idle(root)
                    self.assertFalse(updates.idle(root, confirmed_stopped=True))
                    self.assertEqual(output.call_args.args[0][0], str(available))
                    self.assertEqual(output.call_args.kwargs['env']['CONTAINER_HOST'], remote)
                    self.assertTrue(marker.exists())
                available.unlink()


class ReleaseUpdates(unittest.TestCase):
    def setUp(self):
        clean_env = patch.dict(os.environ, {'PATH': os.environ['PATH']}, clear=True)
        clean_env.start()
        self.addCleanup(clean_env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'sandbox'
        self.root.mkdir()
        (self.root / '.config-root').write_text(str((self.root.parent / '.config/enclave').resolve()))
        self.engine = str(self.root.parent / 'engine')
        Path(self.engine).touch()
        client = patch('release_updates.trusted_client', return_value=self.engine)
        self.client = client.start()
        self.addCleanup(client.stop)
        (self.root.parent / '.sessions.lock').touch()
        (self.root / 'install.sh').touch()
        (self.root / 'RELEASE.json').write_text('{"version":"v0.9.0"}')
        self.identity = patch('release_updates.engine_identity', return_value={'local_directory': [1, 2]})
        self.identity_mock = self.identity.start()
        self.addCleanup(self.identity.stop)
        for mock in (patch.dict(os.environ, HOME=directory.name, JEAP_CHECK_UPDATES='1', JEAP_SANDBOX_RELEASE_URL=''),
                     patch('os.tcgetpgrp', return_value=os.getpgrp()),
                     patch.object(sys, 'stdin', io.StringIO('yes\n')),
                     patch.object(sys, 'stderr', io.StringIO())):
            mock.start()
            self.addCleanup(mock.stop)
        sys.stdin.isatty = sys.stderr.isatty = lambda: True

    def save_selection(self, config):
        config.mkdir(parents=True, exist_ok=True)
        (config / 'preset-state.json').write_text('{"sources":["DEFAULT"]}')
        (config / 'development.json').write_text('{"profile":"full"}')

    def test_startup_requires_saved_selection_and_profile(self):
        self.save_selection(self.root)
        for path in ('development.json', 'preset-state.json'):
            (self.root / path).unlink()
            with self.assertRaisesRegex(ValueError, 'Missing saved'):
                install.check_saved_presets(self.root, None)
            self.save_selection(self.root)
        (self.root / 'preset-state.json').write_text('{"sources":[]}')
        with self.assertRaisesRegex(ValueError, 'Missing saved'):
            install.check_saved_presets(self.root, None)

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', side_effect=lambda name, **kw: '/bin/docker' if name == 'docker' else None)
    def test_interactive_retry_probes_current_engine_before_clearing_pending(self, which, managed):
        pending = self.root / '.pending-engine-test'
        pending.touch()
        with patch.object(sys, 'argv', ['install']), patch('install.require_platform'), \
                patch('install.install_root', return_value=self.root.parent), patch('install.confirm_sessions') as ask, \
                patch('subprocess.check_output', return_value=b'active'), patch('install.install_locked') as apply:
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            ask.assert_called_once()
            self.assertTrue(pending.exists())
            apply.assert_not_called()

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', side_effect=lambda name, **kw: '/bin/docker' if name == 'docker' else None)
    def test_confirmation_requires_saved_target_even_if_unrelated_docker_is_offline(self, which, managed):
        self.identity_mock.return_value = {'local_directory': None}
        self.record('podman', {'CONTAINER_HOST': 'ssh://remote'})
        with patch.object(sys, 'argv', ['install']), patch('install.require_platform'), \
                patch('install.install_root', return_value=self.root.parent), patch('install.confirm_sessions'), \
                patch('install.obtain_runtime'), patch('install.install_locked') as apply, \
                patch('subprocess.check_output', side_effect=[b'', OSError(), OSError(), b'', OSError(), b'']):
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            apply.assert_not_called()
            install.main()
            apply.assert_called_once()

    def test_launcher_locks_installation_before_importing_native(self):
        here = self.root / 'enclave'
        here.mkdir()
        launcher = self.root.parent / 'launcher'
        shutil.copy2(Path(native.__file__).with_name('jeap-agent-sandbox'), launcher)
        (here / 'native.py').write_text("""
import fcntl
from pathlib import Path
with (Path(__file__).resolve().parents[2] / '.sessions.lock').open('a') as probe:
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        raise AssertionError('unprotected import')
def cli(lock):
    assert not lock.closed
""")
        link = self.root.parent / 'jeap-agent-sandbox'
        link.symlink_to(launcher)
        (self.root / 'install.sh').unlink()
        for command in ('codex', 'init'):
            subprocess.run([link, command], check=True, timeout=5)
        with (self.root.parent / '.sessions.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            old = self.root.rename(self.root.parent / 'old')
            with subprocess.Popen([link, 'codex']) as process:
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        process.wait(timeout=0.2)
                finally:
                    old.rename(self.root)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                self.assertEqual(process.wait(timeout=5), 0)

    def test_replaced_bootstrap_reexecutes_original_command_after_waiting(self):
        launcher = self.root.parent / 'launcher'
        here = self.root / 'enclave'
        here.mkdir()
        shutil.copy2(config_io.__file__, here)
        (here / 'native.py').write_text("import sys, os\ndef cli(lock):\n"
                                        "    assert 'ENCLAVE_NO_REBUILD' not in os.environ\n"
                                        "    print(*sys.argv[1:], sep=chr(10))\n")
        runtime = here / 'enclave-runtime'
        runtime.write_text('#!/bin/sh\ntest -z "$ENCLAVE_NO_REBUILD" || exit 1\nprintf "%s\\n" "$@"\n')
        runtime.chmod(0o700)
        os.environ['ENCLAVE_NO_REBUILD'] = '1'
        for name in ('enclave', 'jeap-agent-sandbox'):
            link = self.root.parent / name
            link.symlink_to(launcher)
            install.stage_launcher(Path(native.__file__).parent, launcher)
            launcher.write_text(launcher.read_text().replace('    fd = os.open(', '    print(123, flush=True); fd = os.open('))
            with (self.root.parent / '.sessions.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                command = 'version' if name == 'enclave' else 'codex'
                args = [link, command, '--no-rebuild', 'two words', '--', '--no-rebuild']
                with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as process:
                    try:
                        self.assertEqual(process.stdout.readline(), '123\n')
                        replacement = self.root.parent / 'new'
                        install.stage_launcher(Path(native.__file__).parent, replacement)
                        replacement.replace(launcher)
                    finally:
                        fcntl.flock(lock, fcntl.LOCK_UN)
                    self.assertEqual(process.communicate(timeout=5)[0].splitlines(), [command, *args[3:]])
                    self.assertEqual(process.returncode, 0)

    def test_raw_enclave_holds_lock_and_requires_confirmation_for_sessions(self):
        here = self.root / 'enclave'
        here.mkdir()
        launcher = self.root.parent / 'launcher'
        shutil.copy2(Path(native.__file__).with_name('jeap-agent-sandbox'), launcher)
        link = self.root.parent / 'enclave'
        link.symlink_to(launcher)
        (here / 'native.py').touch()
        shutil.copy2(config_io.__file__, here / 'config_io.py')
        runtime = here / 'enclave-runtime'
        runtime.write_text("""#!/usr/bin/env python3
import fcntl
from pathlib import Path
with (Path(__file__).parents[2] / '.sessions.lock').open('a') as probe:
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        raise AssertionError('raw command missing lock')
""")
        runtime.chmod(0o700)
        incomplete = self.root.parent / config_io.INSTALL_INCOMPLETE
        incomplete.touch()
        project = self.root.parent / 'project'
        project.mkdir()
        (project / 'pathlib.py').write_text("raise AssertionError('project import')")
        subprocess.run([link, 'ps'], cwd=project, env=dict(os.environ, PYTHONPATH='.'), check=True)
        result = subprocess.run([link, 'run'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Rerun the installer', result.stderr)
        for args in (['ps'], ['--backend', 'podman', 'ps'], ['--backend=podman', 'stop'],
                     ['--name', 'work', 'stop'], ['--name=work', 'stop'], ['--all', '--json', 'ps'],
                     ['--auth-scope', 'shared', 'config'], ['--add-dir', 'run', '--view=json', 'config'],
                     ['config', '--json'], ['info'], ['tools', 'list'], ['--verbose', 'info']):
            subprocess.run([link, *args], check=True)
        incomplete.unlink()
        self.assertFalse((self.root / '.raw-enclave').exists())
        subprocess.run([link, 'run', '--background'], check=True)
        self.assertTrue((self.root / '.raw-enclave').exists())
        with patch('release_updates.podman', return_value=self.root / 'missing'), \
                patch('shutil.which', return_value='/bin/docker'), \
                patch('subprocess.check_output', side_effect=[b'', b'active']) as output:
            self.assertFalse(updates.idle(self.root))
            self.assertEqual(output.call_args.args[0][0], '/bin/docker')

    @patch('native.validate_runtime')
    @patch('native.foreground.call', return_value=0)
    @patch('release_updates.session')
    def test_agent_inspection_skips_update_discovery(self, session, call, validate):
        (self.root / 'enclave-runtime').touch()
        with patch.object(native, 'HERE', self.root):
            for args in (['ps'], ['--verbose', 'ps'], ['info'], ['stop'], ['commands'], ['run', '--help'], ['shell', '-h']):
                self.assertEqual(native.run('codex', args), 0)
                self.assertEqual(call.call_args.args[0][-len(args):], args)
            self.assertEqual(native.run('codex', ['validate-extensions']), 0)
            self.assertEqual(call.call_args.args[0], [str(self.root / 'enclave-runtime'), 'validate-extensions'])
            for args in (['--without-testcontainers', 'config'], ['version', '--without-testcontainers']):
                native.run('codex', args)
                self.assertNotIn('--without-testcontainers', call.call_args.args[0])
        session.assert_not_called()

    @patch('native.validate_runtime')
    @patch('native.foreground.call', return_value=0)
    def test_inspection_uses_managed_store_and_honors_backend(self, call, validate):
        (self.root / 'enclave-runtime').touch()
        with patch.object(native, 'HERE', self.root), patch('install_container_tools.podman', return_value=Path(self.engine)):
            for action in ('ps', 'stop'):
                native.run('codex', [action])
                self.assertEqual(call.call_args.args[0][-3:], ['--backend', 'podman', action])
                self.assertEqual(call.call_args.kwargs['env']['PATH'].split(':')[0], str(self.root.parent))
                with patch('native.read_json', return_value={'features': ['-nested-podman'], 'backend': 'docker'}):
                    native.run('codex', [action])
                    self.assertEqual(call.call_args.args[0][1:], ['--tool', 'codex', action])
                for flags in (['--features=-nested-podman', action], [action, '--features', '-nested-podman']):
                    native.run('codex', flags)
                    self.assertEqual(call.call_args.args[0][1:], ['--tool', 'codex', action])
                native.run('codex', ['--without-testcontainers', '--backend=docker', action])
                self.assertEqual(call.call_args.args[0][-2:], ['--backend=docker', action])

    @patch('native.validate_runtime')
    @patch('native.launch')
    def test_management_commands_require_complete_installation(self, launch, validate):
        here = self.root / 'enclave'
        here.mkdir()
        (here / 'enclave-runtime').touch()
        (self.root.parent / config_io.INSTALL_INCOMPLETE).touch()
        with patch.object(native, 'HERE', here):
            for action in ('exec', 'attach', 'update'):
                with self.assertRaisesRegex(ValueError, 'Rerun the installer'):
                    native.run('codex', [action])
        launch.assert_not_called()

    @patch('subprocess.check_output', return_value=b'')
    def test_malformed_record_identifies_file_and_recovery_procedure(self, output):
        marker = self.root / '.docker-background'
        marker.write_bytes(b'{"settings":')
        with patch.dict(os.environ, HOME=str(self.root.parent)), patch.object(sys, 'argv', ['install']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('install.install_locked') as apply:
            with self.assertRaisesRegex(ValueError, r'\.docker-background.*--confirm-sessions-stopped'):
                install.main()
            apply.assert_not_called()
            self.assertTrue(marker.exists())

    @patch('subprocess.check_output', return_value=b'')
    def test_tracked_installation_ignores_unrelated_offline_host(self, output):
        with patch.dict(os.environ, CONTAINER_HOST='ssh://offline'):
            self.assertTrue(updates.idle(self.root))
            output.assert_not_called()
            self.record('podman', {})
            self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))
            output.assert_called_once()
            self.assertNotIn('CONTAINER_HOST', output.call_args.kwargs['env'])

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', side_effect=lambda name, **kw: '/usr/bin/docker' if name == 'docker' else None)
    @patch('subprocess.check_output', side_effect=[b'active', b''])
    def test_raw_launch_preflight_on_docker_only_host(self, output, which, managed):
        (self.root / '.raw-enclave').touch()
        self.assertFalse(updates.ready_to_update(self.root))
        self.assertTrue(updates.ready_to_update(self.root))
        self.assertEqual([call.args[0][0] for call in output.call_args_list], ['/usr/bin/docker', '/usr/bin/docker'])
        self.assertTrue((self.root / '.raw-enclave').exists())

    def test_empty_successful_ps_with_store_error_is_unverifiable(self):
        engine = Path(self.engine)
        engine.write_text('#!/bin/sh\necho "Error: acquiring Podman store lock" >&2\nexit 0\n')
        engine.chmod(0o700)
        self.record('podman', {})
        self.assertFalse(updates.ready_to_update(self.root))
        with self.assertRaisesRegex(OSError, 'diagnostics'):
            updates.idle(self.root, confirm_remote=lambda: True)
        self.assertTrue((self.root / '.podman-background').exists())

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value=None)
    def test_partial_ps_output_blocks_confirmed_recovery(self, which, managed):
        self.record('docker', {'DOCKER_HOST': 'ssh://work'})
        for error in (subprocess.CalledProcessError(1, 'docker ps', output=b'abc123'),
                      subprocess.TimeoutExpired('docker ps', 30, output=b'abc123')):
            with self.subTest(error=error), patch('subprocess.check_output', side_effect=error):
                self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
                self.assertTrue((self.root / '.docker-background').exists())

    def test_native_help_excludes_option_values_and_agent_arguments(self):
        self.assertEqual(config_io.enclave_command(['run', '--help']), 'help')
        self.assertEqual(config_io.enclave_command(['run', '--help=false']), 'run')
        self.assertEqual(config_io.enclave_command(['run', '--', '--help']), 'run')
        self.assertEqual(config_io.enclave_command(['--', '--help']), '')
        self.assertEqual(config_io.enclave_command(['run', '--name', '--help']), 'run')

    @patch('os.execv')
    def test_restart_keeps_flag_like_prompt(self, execute):
        with patch.object(sys, 'argv', ['launcher', 'codex', '-p', '--no-rebuild', '--no-rebuild']):
            updates.restart(self.root)
        self.assertEqual(execute.call_args.args[1][1:], ['codex', '-p', '--no-rebuild'])

    def test_changed_target_reports_record_and_recovery_without_printing_endpoint(self):
        self.record('docker', {'DOCKER_HOST': 'ssh://private-host'})
        self.identity_mock.return_value = 'changed'
        self.assertFalse(updates.ready_to_update(self.root))
        message = sys.stderr.getvalue()
        self.assertIn('docker target changed', message)
        self.assertIn('.docker-background:1', message)
        self.assertIn('--confirm-sessions-stopped', message)
        self.assertNotIn('private-host', message)

    @patch('shutil.which', return_value=None)
    def test_recovery_probes_private_store_and_remote_connection(self, which):
        managed = self.root / 'managed-podman'
        managed.touch(mode=0o700)
        with patch('release_updates.podman', return_value=managed), \
                patch.dict(os.environ, CONTAINER_HOST='ssh://other', CONTAINER_CONNECTION='other'), \
                patch('subprocess.check_output', side_effect=[b'local', b'', b'remote']) as output:
            self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
            self.assertIn('--remote=false', output.call_args.args[0])
            self.assertNotIn('CONTAINER_HOST', output.call_args.kwargs['env'])
            self.assertNotIn('CONTAINER_CONNECTION', output.call_args.kwargs['env'])
            self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
            self.assertEqual(output.call_args.kwargs['env']['CONTAINER_HOST'], 'ssh://other')

    @patch('os.execv')
    @patch('subprocess.run')
    @patch('subprocess.check_output', return_value=b'{"tag_name":"v0.10.0"}')
    def test_automatic_update_uses_only_host_tools(self, output, run, execute):
        (self.root / '.python').write_text('/opt/venv/bin/python3')
        with patch.dict(os.environ, PATH='/project/bin', BASH_ENV='/project/start', ENV='/project/env'), \
                updates.session(self.root):
            pass
        self.assertEqual(run.call_args.kwargs['env']['JEAP_INSTALL_PYTHON'], '/opt/venv/bin/python3')
        for call in (output.call_args, run.call_args):
            env = call.kwargs['env']
            self.assertNotIn('/project', env['PATH'])
            self.assertNotIn('BASH_ENV', env)
            self.assertNotIn('ENV', env)

    def test_equivalent_client_paths_still_check_signature(self):
        alias = self.root / 'docker'
        alias.symlink_to(self.engine)
        updates.record_connection(self.root, 'docker', str(alias), {'DOCKER_HOST': 'ssh://work'})
        Path(self.engine).write_text('changed')
        with patch('subprocess.check_output') as output:
            self.assertFalse(updates.ready_to_update(self.root))
            output.assert_not_called()
            self.assertIn('--confirm-sessions-stopped', sys.stderr.getvalue())

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value=None)
    @patch('subprocess.check_output')
    def test_project_podman_config_never_replayed(self, output, which, managed):
        for key in ('CONTAINERS_CONF', 'CONTAINERS_CONF_OVERRIDE', 'CONTAINERS_STORAGE_CONF'):
            self.record('podman', {key: str(self.root / 'project.conf')})
            self.assertFalse(updates.ready_to_update(self.root))
            self.assertTrue(updates.idle(self.root, confirmed_stopped=True))
        output.assert_not_called()

    @patch('subprocess.check_output', return_value=b'')
    def test_managed_podman_omits_only_overridden_config(self, output):
        with patch('release_updates.podman', return_value=Path(self.engine)):
            self.record('podman', {'XDG_CONFIG_HOME': '/custom', 'CONTAINERS_CONF': '/custom/containers.conf',
                                   'CONTAINERS_STORAGE_CONF': '/custom/storage.conf', 'STORAGE_DRIVER': 'vfs'})
            record = json.loads((self.root / '.podman-background').read_bytes())
            for field in ('settings', 'pinned'):
                self.assertEqual(record[field], {'STORAGE_DRIVER': 'vfs'})
            self.assertTrue(updates.ready_to_update(self.root))
            self.record('podman', {'CONTAINERS_CONF_OVERRIDE': '/custom/override.conf'})
            self.assertFalse(updates.ready_to_update(self.root))

    def test_launcher_update_skips_initial_shell_configuration(self):
        self.save_selection(self.root.parent / '.config/enclave')
        runtime = self.root.parent / 'runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        with (self.root.parent / '.sessions.lock').open('a') as lock, \
                patch.dict(os.environ, HOME=str(self.root.parent), JEAP_INSTALL_LOCK_FD=str(os.dup(lock.fileno()))), \
                patch.object(sys, 'argv', ['install', '--runtime', str(runtime), '--yes']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('install.prepare_host'), patch('nested_setup.needs_private_toolchain', return_value=False), \
                patch('install.configure_path') as configure, patch('subprocess.run'), patch('install.diagnose', return_value=True):
            install.main()
            configure.assert_not_called()
            self.assertEqual((self.root / '.python').read_text(), sys.executable)
            self.assertEqual((self.root / '.config-root').read_text(), str((Path.home() / '.config/enclave').resolve()))
            self.assertTrue((self.root / '.explicit-runtime').is_file())

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_custom_runtime_reports_new_release_without_replacing_binary(self, run, latest):
        (self.root / '.explicit-runtime').touch()
        with updates.session(self.root):
            pass
        self.assertIn('v1.0.0', sys.stderr.getvalue())
        self.assertIn('--runtime PATH', sys.stderr.getvalue())
        self.assertEqual(sys.stdin.tell(), 0)
        run.assert_not_called()


    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_defer_update_when_custom_install_config_is_no_longer_selected(self, run, latest):
        (self.root / '.config-root').write_text(str(Path.home() / 'custom/enclave'))
        with updates.session(self.root):
            pass
        self.assertEqual(sys.stdin.tell(), 0)
        run.assert_not_called()


    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_defer_update_for_custom_system_podman_or_project_config(self, run, latest, managed):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'project')), updates.session(self.root):
            pass
        self.assertEqual(sys.stdin.tell(), 0)
        with patch('shutil.which', side_effect=lambda name, path=None: None if path else '/usr/local/bin/podman'), \
                updates.session(self.root):
            pass
        self.assertEqual(sys.stdin.tell(), 0)
        (self.root / '.system-podman').write_text('/usr/local/bin/podman')
        with patch('shutil.which', return_value=None), updates.session(self.root):
            pass
        run.assert_not_called()
        self.assertIn('manually', sys.stderr.getvalue())

    def test_pinned_launcher_ignores_project_interpreter(self):
        here = self.root / 'enclave'
        here.mkdir()
        (here / 'native.py').write_text('def cli(lock): pass')
        fake = self.root / 'python3'
        fake.write_text('#!/bin/sh\nexit 42\n')
        fake.chmod(0o700)
        custom = self.root / 'custom python'
        custom.symlink_to(sys.executable)
        launcher = self.root.parent / 'launcher'
        for python in (sys.executable, str(custom)):
            with patch.object(sys, 'executable', python):
                install.stage_launcher(Path(native.__file__).parent, launcher)
            subprocess.run([launcher], env=dict(os.environ, PATH=str(self.root)), check=True)

    @patch('install.prepare_host')
    @patch('native.read_git_preset', side_effect=ValueError('access denied'))
    def test_inaccessible_saved_preset_defers_before_mutation(self, fetch, prepare):
        config = self.root.parent / 'config/enclave'
        self.save_selection(config)
        (config / 'preset-state.json').write_text(json.dumps({'sources': [
            {'git': 'https://example.org/preset', 'ref': 'a' * 40, 'path': 'preset.json'}]}))
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(config.parent)), self.assertRaises(SystemExit) as error:
            install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
        self.assertEqual(error.exception.code, 75)
        fetch.assert_called_once()
        prepare.assert_not_called()
        self.assertFalse((self.root.parent / config_io.INSTALL_INCOMPLETE).exists())

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_git_trust_overrides_require_manual_update(self, run, latest):
        for key in ('GIT_CONFIG_GLOBAL', 'GIT_CONFIG_SYSTEM', 'GIT_CONFIG_COUNT', 'GIT_SSH_COMMAND',
                    'GIT_SSL_VERSION', 'GIT_SSL_CIPHER_LIST', 'GIT_SSLVERSION', 'GIT_SSLCIPHERLIST',
                    'GIT_PROXY_SSL_CAINFO', 'GIT_ALLOW_PROTOCOL'):
            with patch.dict(os.environ, {key: 'custom'}), updates.session(self.root):
                self.assertNotIn(key, updates.update_environment())
        run.assert_not_called()
        self.assertEqual(sys.stdin.tell(), 0)

    def test_repair_without_runtime_checks_raw_sessions(self):
        (self.root / '.raw-enclave').touch()
        with patch.object(sys, 'argv', ['install', '--yes']), patch('install.require_platform'), \
                patch('install.install_root', return_value=self.root.parent), patch('install.install_locked') as apply, \
                patch('release_updates.idle', return_value=False) as idle:
            with self.assertRaisesRegex(ValueError, 'confirm-sessions-stopped'):
                install.main()
            sys.argv.append('--confirm-sessions-stopped')
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            idle.assert_called_once()
            apply.assert_not_called()

    def test_host_update_clears_git_helpers_but_keeps_agent(self):
        overrides = dict(GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='credential.helper',
                         GIT_CONFIG_VALUE_0='/project/helper', GIT_EXEC_PATH='/project/bin',
                         GIT_SSH_COMMAND='/project/ssh', SSH_ASKPASS='/project/askpass',
                         OPENSSL_MODULES='/project/lib', OPENSSL_CONF='/project/conf', OPENSSL_ENGINES='/project/engines')
        with patch.dict(os.environ, overrides, SSH_AUTH_SOCK='/agent'):
            env = updates.update_environment()
            self.assertFalse(overrides.keys() & env.keys())
            self.assertEqual(env['SSH_AUTH_SOCK'], '/agent')
        with patch.dict(os.environ, SSH_AUTH_SOCK='agent.sock'):
            self.assertEqual(updates.update_environment()['SSH_AUTH_SOCK'], str(Path.cwd() / 'agent.sock'))

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('release_updates.idle', side_effect=[TimeoutError(), TimeoutError(), False])
    def test_startup_resumes_when_installer_detects_session(self, idle, latest):
        self.record('docker', {'DOCKER_HOST': 'ssh://work'})

        def bootstrap(command, env, **kwargs):
            with patch.dict(os.environ, JEAP_INSTALL_LOCK_FD=str(os.dup(int(env['JEAP_INSTALL_LOCK_FD']))),
                            HOME=str(self.root.parent)), patch.object(sys, 'argv', ['install']), \
                    patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'):
                with self.assertRaises(SystemExit) as error:
                    install.main()
                self.assertEqual(error.exception.code, 75)
                raise subprocess.CalledProcessError(error.exception.code, command)

        with patch('subprocess.run', side_effect=bootstrap) as run, updates.session(self.root) as lock:
            self.assertIsNotNone(lock)
            run.assert_called_once()
        self.assertTrue((self.root / '.docker-background').exists())

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_private_podman_does_not_bypass_config_root_check(self, run, latest):
        with patch('release_updates.podman', return_value=Path(self.engine)), \
                patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'project')), updates.session(self.root):
            pass
        self.assertEqual(sys.stdin.tell(), 0)
        run.assert_not_called()
        self.assertIn('manually', sys.stderr.getvalue())

    @patch('native.validate_runtime')
    @patch('native.foreground.call', return_value=0)
    def test_extension_commands_inherit_session_lock(self, call, validate):
        (self.root / 'enclave-runtime').touch()
        with patch.object(native, 'HERE', self.root), config_io.open_session_lock(self.root.parent / '.sessions.lock') as lock:
            for command in ('features', 'tools'):
                native.run('codex', [command, 'add', 'sample'], lock)
                self.assertEqual(call.call_args.kwargs['pass_fds'], (lock.fileno(),))

    @patch('os.execv')
    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_default_preset_forwards_unused_missing_aws_path_without_reading_it(self, run, latest, execute):
        config = self.root / 'aws-config'
        with patch.dict(os.environ, AWS_CONFIG_FILE=os.path.relpath(config)), updates.session(self.root):
            pass
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs['env']['AWS_CONFIG_FILE'], str(config))

    @patch('subprocess.run')
    @patch('subprocess.check_output', return_value=b'{"tag_name":"v1.0.0"}')
    def test_custom_ca_never_authenticates_automatic_download(self, output, run):
        for key in ('CURL_CA_BUNDLE', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'OPENSSL_CONF',
                    'OPENSSL_MODULES', 'GNUTLS_SYSTEM_PRIORITY_FILE', 'CURL_SSL_BACKEND',
                    'GIT_SSL_CAINFO', 'GIT_SSL_CAPATH'):
            with patch.dict(os.environ, {key: '/project/trust'}), updates.session(self.root):
                self.assertNotIn(key, updates.update_environment())
                updates.check(self.root, force=True)
                if key.startswith('GIT_'):
                    self.assertNotIn(key, output.call_args.kwargs['env'])
                else:
                    output.assert_not_called()
                    self.assertFalse((self.root / '.release-check').exists())
                    self.assertIn('custom CA', sys.stderr.getvalue())
        run.assert_not_called()
        self.assertEqual(sys.stdin.tell(), 0)

    @patch('release_updates.latest')
    def test_custom_curl_configuration_skips_automatic_and_explicit_discovery(self, latest):
        for key, name in [('CURL_HOME', '.curlrc'), ('XDG_CONFIG_HOME', 'curlrc'), ('HOME', '.curlrc')]:
            directory = self.root.parent if key == 'HOME' else self.root / key
            directory.mkdir(exist_ok=True)
            (directory / name).write_text('pinnedpubkey = "key"')
            with patch.dict(os.environ, {key: str(directory)}), updates.session(self.root):
                updates.check(self.root, force=True)
            latest.assert_not_called()
            self.assertFalse((self.root / '.release-check').exists())
        self.assertIn('curl settings', sys.stderr.getvalue())

    def test_host_checks_ignore_remote_selectors(self):
        import nested_setup
        with patch.dict(os.environ, CONTAINER_HOST='ssh://offline', CONTAINER_CONNECTION='other'), \
                patch('shutil.which', return_value='/usr/bin/podman'), \
                patch('install_container_tools.podman', return_value=self.root / 'missing'), \
                patch('subprocess.check_output', side_effect=OSError()) as probe:
            with self.assertRaises(OSError):
                nested_setup.check_host(local=True)
            self.assertIn('--remote=false', probe.call_args.args[0])
            self.assertNotIn('CONTAINER_HOST', probe.call_args.kwargs['env'])
            self.assertNotIn('CONTAINER_CONNECTION', probe.call_args.kwargs['env'])

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/usr/bin/podman')
    @patch('subprocess.check_output', return_value=b'local')
    def test_untracked_system_store_checked_despite_remote_selection(self, output, which, managed):
        with patch.dict(os.environ, CONTAINER_HOST='ssh://remote'):
            self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertIn('--remote=false', output.call_args.args[0])
        self.assertNotIn('CONTAINER_HOST', output.call_args.kwargs['env'])

    @patch('subprocess.check_output', return_value=b'')
    def test_custom_launcher_requires_confirmation_even_when_trusted_client_idle(self, output):
        wrapper = self.root / 'wrapper'
        wrapper.touch()
        updates.record_connection(self.root, 'docker', str(wrapper), {'DOCKER_HOST': 'ssh://work'})
        self.assertFalse(updates.idle(self.root))
        self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))
        self.assertTrue(all(call.args[0][0] == self.engine for call in output.call_args_list))

    @patch('install.prepare_host')
    def test_missing_custom_proxy_defers_before_host_or_config_changes(self, prepare):
        config = self.root.parent / 'config/enclave'
        self.save_selection(config)
        preset = self.root / 'team.json'
        preset.write_text('{"upstream_proxy_env":"TEAM_PROXY"}')
        state = config / 'preset-state.json'
        state.write_text(json.dumps({'sources': [str(preset)]}))
        with patch.dict(os.environ, TEAM_PROXY='http://proxy.example', XDG_CONFIG_HOME=str(config.parent)):
            with patch.dict(os.environ, updates.update_environment(), clear=True), self.assertRaises(SystemExit) as error:
                install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
        self.assertEqual(error.exception.code, 75)
        self.assertIn('proxy settings', sys.stderr.getvalue())
        prepare.assert_not_called()
        self.assertEqual(set(config.iterdir()), {state, config / 'development.json'})
        self.assertFalse((self.root.parent / config_io.INSTALL_INCOMPLETE).exists())

    @patch('installer_setup.diagnose', return_value=True)
    def test_doctor_local_matches_installation_checks(self, diagnose):
        with patch.object(sys, 'argv', ['launcher', 'doctor', '--local']):
            self.assertEqual(native.main(), 0)
        diagnose.assert_called_once_with(native.HERE / 'enclave-runtime', local=True, require_fuse=False)

    def test_update_reuses_proxy_resolvers_and_preserves_network_edits(self):
        self.save_selection(self.root)
        preset = self.root / 'team.json'
        preset.write_text('{"upstream_proxy_env":"TEAM_PROXY"}')
        (self.root / 'preset-state.json').write_text(json.dumps({'sources': [str(preset)]}))
        network = self.root / 'network.jsonc'
        with patch.dict(os.environ, TEAM_PROXY='http://proxy.example'), \
                patch('socket.gethostbyname', side_effect=['192.0.2.1']), \
                patch('network_setup.host_resolvers', side_effect=[['192.0.2.2']]):
            plan = install.check_saved_presets(self.root, None)
            network.write_text('{"advanced":{"custom":true}}')
            native.apply_init(plan, None)
        self.assertEqual(json.loads(network.read_text())['advanced'], {'custom': True, 'resolvers': ['192.0.2.2']})

    def test_invalid_saved_merge_inputs_defer_before_host_changes(self):
        config = self.root.parent / 'config/enclave'
        self.save_selection(config)
        for key, value in [('extensions', [None]), ('allow_hosts', None), ('migrations', 'invalid'),
                           ('sources', [None]), ('sources', [{'tag': 'v1.0.0'}]),
                           ('git_features', {'bad': None}), ('git_features', {'bad': {}})]:
            (config / 'preset-state.json').write_text(json.dumps({"sources": ["DEFAULT"], key: value}))
            with self.subTest(key=key), patch.dict(os.environ, XDG_CONFIG_HOME=str(config.parent)), \
                    patch('install.prepare_host') as prepare, self.assertRaises(SystemExit) as error:
                install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
            self.assertEqual(error.exception.code, 75)
            prepare.assert_not_called()
            self.assertFalse((self.root.parent / config_io.INSTALL_INCOMPLETE).exists())

    def test_update_keeps_auth_isolation_selected_before_apply(self):
        self.save_selection(self.root)
        plan = install.check_saved_presets(self.root, None)
        config = self.root / 'config.json'
        config.write_text('{"auth_scope":"project","ephemeral":true}')
        native.apply_init(plan, None)
        saved = json.loads(config.read_text())
        self.assertEqual(saved['auth_scope'], 'project')
        self.assertTrue(saved['ephemeral'])

    def test_update_applies_the_preflighted_https_preset_once(self):
        self.save_selection(self.root)
        url = 'https://example.org/team.json'
        (self.root / 'preset-state.json').write_text(json.dumps({'sources': [url]}))
        with patch('native.urlopen', side_effect=[io.BytesIO(b'{"organization":"team"}')]) as fetch:
            plan = install.check_saved_presets(self.root, None)
            native.apply_init(plan, None)
        fetch.assert_called_once()
        state = json.loads((self.root / 'preset-state.json').read_text())
        self.assertEqual(state['organization'], 'team')
        self.assertEqual(state['sources'], ['DEFAULT', url])

    @patch('install.prepare_host')
    def test_invalid_saved_development_profile_defers_before_mutation(self, prepare):
        config = self.root.parent / 'config/enclave'
        self.save_selection(config)
        (config / 'development.json').write_text('{"profile":"unsupported"}')
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(config.parent)), self.assertRaises(SystemExit) as error:
            install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
        self.assertEqual(error.exception.code, 75)
        prepare.assert_not_called()
        self.assertFalse((self.root.parent / config_io.INSTALL_INCOMPLETE).exists())

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('subprocess.run')
    def test_custom_proxy_defers_before_prompt(self, run, latest):
        config = self.root.parent / '.config/enclave'
        config.mkdir(parents=True)
        (config / 'session-settings.json').write_text('{"upstream_proxy_env":"TEAM_PROXY"}')
        with patch.dict(os.environ, HOME=str(self.root.parent), TEAM_PROXY='http://proxy'), updates.session(self.root):
            pass
        self.assertIn('proxy', sys.stderr.getvalue())
        self.assertEqual(sys.stdin.tell(), 0)
        run.assert_not_called()

    def test_preflight_checks_default_aws_config_and_reuses_rendered_profiles(self):
        self.save_selection(self.root)
        home = self.root.parent
        aws = home / '.aws/config'
        aws.parent.mkdir()
        preset = home / 'team.json'
        preset.write_text(json.dumps({'aws_sso': {'start_url': 'https://example.org',
                                                   'region': 'eu-west-1', 'session': 'team'}}))
        (self.root / 'preset-state.json').write_text(json.dumps({'sources': [str(preset)]}))
        with patch.dict(os.environ, HOME=str(home), AWS_CONFIG_FILE=''):
            self.assertTrue(install.check_saved_presets(self.root, None).aws_config)
            aws.mkdir()
            with self.assertRaises(IsADirectoryError):
                install.check_saved_presets(self.root, None)
            aws.rmdir()
            os.mkfifo(aws)
            with patch.dict(os.environ, AWS_CONFIG_FILE=str(aws)), self.assertRaisesRegex(ValueError, 'regular file'):
                install.check_saved_presets(self.root, None)
            aws.unlink()
            aws.write_text('invalid')
            with self.assertRaisesRegex(ValueError, 'Cannot read'):
                install.check_saved_presets(self.root, None)
            aws.write_text('[profile work]\nsso_start_url=https://example.org')
            plan = install.check_saved_presets(self.root, None)
            aws.write_text('invalid')
            native.apply_init(plan, None)
            self.assertIn('[profile work]', (self.root / 'tools/codex/jeap-aws-config').read_text())

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value=None)
    @patch('subprocess.check_output')
    def test_project_docker_config_never_replayed(self, output, which, managed):
        self.record('docker', {'DOCKER_HOST': 'ssh://work', 'DOCKER_CONFIG': str(self.root / 'project')})
        self.assertFalse(updates.ready_to_update(self.root))
        self.assertTrue(updates.idle(self.root, confirmed_stopped=True))
        output.assert_not_called()

    @patch('install.prepare_host')
    def test_invalid_existing_config_defers_before_host_changes(self, prepare):
        config = self.root.parent / '.config/enclave'
        self.save_selection(config)
        for bad in ('{', '{"features":null}', '{"tool_overrides":{"codex":42}}'):
            (config / 'config.json').write_text(bad)
            with self.assertRaises(SystemExit) as error:
                install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
            self.assertEqual(error.exception.code, 75)
        prepare.assert_not_called()

    def test_update_copies_local_feature_before_host_changes(self):
        self.save_selection(self.root)
        feature = self.root.parent / 'team'
        feature.mkdir()
        (feature / 'spec.yaml').write_text('name: team')
        hook = feature / 'hook'
        os.mkfifo(hook)
        preset = self.root.parent / 'team.json'
        preset.write_text('{"extensions":{"team":"team"}}')
        (self.root / 'preset-state.json').write_text(json.dumps({'sources': [str(preset)]}))

        def apply(*args):
            plan, staged = args[-2:]
            hook.unlink()
            native.apply_init(plan, None, staged_extensions=staged)

        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root.parent)), patch('install.apply_install', side_effect=apply) as run:
            config = self.root.parent / 'enclave'
            config.symlink_to(self.root)
            with self.assertRaises(SystemExit) as error:
                install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
            self.assertEqual(error.exception.code, 75)
            run.assert_not_called()
            hook.unlink()
            hook.write_text('verified')
            install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None, startup=True)
        self.assertEqual((self.root / 'extensions/features/team/hook').read_text(), 'verified')
        settings = json.loads((self.root / 'session-settings.json').read_text())
        self.assertEqual(settings['extensions']['team'], str(feature))

    def test_host_change_supervisor_keeps_lock_when_installer_exits(self):
        lock = self.root.parent / '.sessions.lock'
        ready = self.root / 'ready'
        done = self.root / 'done'
        command = ['sh', '-c', 'touch "$1"; for i in $(seq 100); do [ -f "$2" ] && break; sleep 0.05; done', 'test', str(ready), str(done)]
        script = """import fcntl, sys, installer_setup
with open(sys.argv[1], 'a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    installer_setup.run_host_change(sys.argv[2:], lock)
"""
        import time
        with subprocess.Popen([sys.executable, '-c', script, lock, *command], cwd=Path(native.__file__).parent) as process:
            try:
                for _ in range(100):
                    if ready.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(ready.exists())
                process.kill()
                process.wait(timeout=5)
                with lock.open('a') as other, self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                done.touch()
        with lock.open('a') as other:
            fcntl.flock(other, fcntl.LOCK_EX)

    def test_saved_local_feature_conflict_detected_before_install(self):
        self.save_selection(self.root)
        feature = self.root.parent / 'team'
        feature.mkdir()
        (feature / 'spec.yaml').write_text('name: team')
        preset = self.root.parent / 'team.json'
        preset.write_text('{"extensions":{"team":"team"}}')
        (self.root / 'preset-state.json').write_text(json.dumps({'sources': [str(preset)]}))
        target = self.root / 'extensions/features/team'
        target.mkdir(parents=True)
        (target / '.enclave-source.json').touch()
        with self.assertRaisesRegex(ValueError, 'managed by Enclave'):
            install.check_saved_presets(self.root, None)

    def test_legacy_staging_failure_keeps_guarded_recovery(self):
        commands = self.root.parent / 'bin'
        commands.mkdir()
        runtime = self.root / 'enclave/enclave-runtime'
        runtime.parent.mkdir()
        runtime.write_text('#!/bin/sh\nexit 0\n')
        runtime.chmod(0o700)
        for name in ('enclave', 'jeap-agent-sandbox'):
            (commands / name).symlink_to(runtime)
        roots = (self.root,)
        def mutate_host(*args, before_changes, **kwargs):
            before_changes()

        with patch('install.prepare_host', side_effect=mutate_host), patch('install.choose_preset'), \
                patch('nested_setup.needs_private_toolchain', return_value=False), \
                patch('install.install_files', side_effect=OSError('disk full')), \
                self.assertRaisesRegex(OSError, 'disk full'), install.guard_legacy_commands(commands, roots):
            install.install_locked(Path(native.__file__).parent, self.root, unittest.mock.Mock(), commands, roots, None)
        subprocess.run([commands / 'enclave', 'ps'], check=True)
        result = subprocess.run([commands / 'jeap-agent-sandbox', 'codex'], capture_output=True, text=True)
        self.assertIn('upgrade in progress or incomplete', result.stderr)

    def test_update_resolves_relative_podman_config_before_bootstrap(self):
        config = Path.home() / '.config/containers/storage.conf'
        with patch.dict(os.environ, CONTAINERS_STORAGE_CONF=os.path.relpath(config)):
            self.assertEqual(updates.update_environment()['CONTAINERS_STORAGE_CONF'], str(config))

    def test_update_accepts_launcher_jsonc_settings(self):
        settings = Path.home() / '.config/enclave/session-settings.json'
        settings.parent.mkdir(parents=True)
        settings.write_text('{/* note */ "upstream_proxy_env":"https_proxy",}')
        with patch.dict(os.environ, https_proxy='http://proxy'), patch('release_updates.podman', return_value=Path(self.engine)):
            self.assertTrue(updates.compatible_update_environment(self.root))

    def test_preflighted_git_feature_is_probed_only_once(self):
        self.save_selection(self.root)
        runtime = Path(self.engine)
        commit = 'a' * 40
        settings = {'extensions': {'demo': {'git': 'https://example.org/demo', 'ref': commit, 'path': 'demo'}},
                    'allow_hosts': []}
        report = {'schemaVersion': '1', 'kind': 'feature', 'results': [
            {'name': 'demo', 'commit': commit, 'action': 'installed'}]}
        target = self.root / 'extensions/features/demo'
        target.mkdir(parents=True)
        (target / '.enclave-source.json').write_text(json.dumps({'commit': commit}))
        result = subprocess.CompletedProcess([], 0, json.dumps(report), '')
        with patch('native.load_presets', return_value=settings), patch('subprocess.run', return_value=result) as run:
            plan = install.check_saved_presets(self.root, runtime)
            native.apply_init(plan, runtime)
        self.assertEqual(run.call_count, 2)
        self.assertIn('--dry-run', run.call_args_list[0].args[0])
        self.assertNotIn('--dry-run', run.call_args_list[1].args[0])

    def test_private_client_preserves_only_effective_trusted_overrides(self):
        override = '/etc/containers/override.conf'
        with patch('release_updates.podman', return_value=Path(self.engine)), \
                patch.dict(os.environ, CONTAINERS_CONF='/project/ignored', CONTAINERS_CONF_OVERRIDE=override):
            self.assertTrue(updates.compatible_update_environment(self.root))
            self.assertEqual(updates.update_environment()['CONTAINERS_CONF_OVERRIDE'], override)
            os.environ['CONTAINERS_CONF_OVERRIDE'] = '/project/override'
            self.assertFalse(updates.compatible_update_environment(self.root))

    def test_toolchain_download_failure_preserves_usable_installation(self):
        marker = self.root.parent / config_io.INSTALL_INCOMPLETE
        for changed in (False, True):
            def prepare(*args, before_changes, **kwargs):
                if changed:
                    before_changes()

            with patch('install.prepare_host', side_effect=prepare), patch('install.choose_preset'), \
                    patch('nested_setup.needs_private_toolchain', return_value=True), \
                    patch('install_container_tools.location', return_value=self.root.parent / 'tools'), \
                    patch('install_container_tools.os.getuid', return_value=1000), \
                    patch('install_container_tools.urlopen', side_effect=OSError('offline')), \
                    self.assertRaisesRegex(OSError, 'offline'):
                install.install_locked(None, self.root, unittest.mock.Mock(), None, None, None)
            self.assertEqual(marker.exists(), changed)
            self.assertTrue((self.root / 'RELEASE.json').exists())

    @patch('shutil.which', side_effect=lambda name, **kw: '/bin/docker' if name == 'docker' else None)
    @patch('subprocess.check_output', side_effect=[b'active', b'', b''])
    def test_foreign_command_requires_untracked_session_checks(self, output, which):
        raw = Path.home() / '.local/bin/enclave'
        raw.parent.mkdir(parents=True)
        raw.touch()
        self.assertFalse(updates.ready_to_update(self.root))
        self.assertFalse(updates.idle(self.root))
        self.assertTrue(updates.idle(self.root, confirmed_stopped=True))
        self.assertEqual(output.call_count, 3)

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', side_effect=lambda name, **kw: '/bin/docker' if name == 'docker' else None)
    @patch('subprocess.check_output', side_effect=OSError('offline'))
    def test_offline_untracked_client_allows_prompt_but_recorded_client_still_blocks(self, output, which, managed):
        (self.root / '.raw-enclave').touch()
        self.assertTrue(updates.ready_to_update(self.root))
        self.assertFalse(updates.idle(self.root))
        with patch.object(sys, 'argv', ['install']), patch('install.require_platform'), \
                patch('install.install_root', return_value=self.root.parent), patch('install.confirm_sessions') as ask, \
                patch('install.obtain_runtime'), patch('install.install_locked') as apply:
            install.main()
            ask.assert_called_once()
            self.record('docker', {'DOCKER_HOST': 'ssh://work'})
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            apply.assert_called_once()

    def test_agent_config_merged_after_extension_installation(self):
        config = self.root / 'config.json'
        config.write_text('{"user_setting":"old"}')
        plan = native.prepare_init(self.root, ['DEFAULT'])
        with patch('native.install_extensions', side_effect=lambda *a, **kw: config.write_text('{"user_setting":"new"}')):
            native.apply_init(plan, None)
        self.assertEqual(json.loads(config.read_text())['user_setting'], 'new')

    def test_standard_configuration_symlinks_are_trusted_but_unrelated_paths_are_not(self):
        for key, name, check in [('XDG_CONFIG_HOME', '.config', updates.trusted_config_root),
                                 ('DOCKER_CONFIG', '.docker', updates.trusted_docker_settings)]:
            target = self.root / name
            target.mkdir()
            standard = Path.home() / name
            standard.symlink_to(target)
            self.assertTrue(check({key: str(standard)}))
            self.assertTrue(check({key: str(target)}))
            self.assertFalse(check({key: str(self.root)}))
            self.assertFalse(check({key: os.path.relpath(target)}))
        self.assertTrue(updates.trusted_podman_settings({'CONTAINERS_CONF': str(self.root / '.config/containers/c.conf')}))

    def test_concurrent_launches_store_each_distinct_target_once(self):
        def record(index):
            self.record('docker', {'DOCKER_HOST': f'ssh://host-{index % 3}'})
        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(record, range(60)))
        data = (self.root / '.docker-background').read_text().splitlines()
        self.assertEqual(len(data), 3)
        self.assertEqual(len(set(data)), 3)

    def test_explicit_feature_list_includes_nested_podman(self):
        for flags, expected in [(['--features=dev-tools'], '--features=dev-tools,nested-podman'),
                                (['--features', '+dev-tools'], '+dev-tools,+nested-podman')]:
            options, disabled = native.select_features(self.root, flags, {})
            self.assertFalse(disabled)
            self.assertIn(expected, options)
            self.assertEqual(options[:2], ['--backend', 'podman'])

    def test_background_syntax(self):
        self.assertFalse(native.is_background(['-p', '--background=true']))
        self.assertTrue(native.is_background(['--background', '--name', '--background=false']))
        for flag in ('--background', '--background=true', '--background=1', '--background=T'):
            self.assertTrue(native.is_background(['run', flag]))
            self.assertFalse(native.is_background([flag, '--background=false']))
            self.assertFalse(native.is_background(['--', flag]))

    @patch('subprocess.check_output', return_value=b'')
    def test_engine_switch_during_creation_requires_confirmation(self, output):
        self.identity_mock.side_effect = ['engine-id', 'other-id']
        self.identity_mock.return_value = 'engine-id'
        with updates.container_start(self.root, self.root.stat().st_ino, 'docker', self.engine,
                                     {'DOCKER_HOST': 'ssh://work'}) as creation:
            creation.status = 0
        self.identity_mock.side_effect = None
        self.assertFalse(updates.idle(self.root))
        self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))
        self.assertFalse(list(self.root.glob('.pending-engine-*')))

    @patch('subprocess.check_output', return_value=b'')
    def test_signalled_engine_keeps_pending_start_until_confirmation(self, output):
        args = ['docker_build.py', '--track-engine', 'docker', str(self.root), str(self.root.stat().st_ino),
                self.engine, 'create', '--label=enclave.agent=codex', 'sample']
        with patch.object(sys, 'argv', args), patch.dict(os.environ, DOCKER_HOST='ssh://work', DOCKER_CONTEXT=''), \
                patch('foreground.call', side_effect=[0, -2]) as launch:
            self.assertEqual(docker_build.main(), 0)
            self.assertFalse(list(self.root.glob('.pending-engine-*')))
            self.assertEqual(docker_build.main(), 130)
            self.assertTrue(launch.call_args.kwargs["raw_status"])
        self.assertTrue(list(self.root.glob('.pending-engine-*')))
        self.assertFalse(updates.idle(self.root))
        self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))

    @patch('subprocess.check_output', side_effect=[b'active', b''])
    def test_nonzero_agent_exit_still_verifies_engine_and_checks_sessions(self, output):
        args = ['docker_build.py', '--track-engine', 'docker', str(self.root), str(self.root.stat().st_ino),
                self.engine, 'run', '--label=enclave.agent=codex', 'sample']
        with patch.object(sys, 'argv', args), patch.dict(os.environ, DOCKER_HOST='ssh://work', DOCKER_CONTEXT=''), \
                patch('foreground.call', return_value=1):
            self.assertEqual(docker_build.main(), 1)
        self.assertFalse(list(self.root.glob('.pending-engine-*')))
        self.assertFalse(updates.idle(self.root))
        self.assertTrue(updates.idle(self.root))

    def test_rejected_mount_preparation_leaves_no_session_record(self):
        args = ['docker_build.py', '--track-engine', 'docker', str(self.root), str(self.root.stat().st_ino),
                self.engine, 'run', '--label=enclave.agent=codex', 'sample']
        with patch.object(sys, 'argv', args), patch('foreground.call') as launch, \
                patch('agent_instructions.add_mounts', side_effect=ValueError('invalid mount')):
            with self.assertRaisesRegex(ValueError, 'invalid mount'):
                docker_build.main()
        launch.assert_not_called()
        self.assertFalse(list(self.root.glob('.pending-engine-*')))
        self.assertFalse((self.root / '.docker-background').exists())

    def test_detached_record_survives_interrupted_launch(self):
        with self.assertRaises(KeyboardInterrupt), updates.container_start(
                self.root, self.root.stat().st_ino, 'docker', self.engine, {'DOCKER_HOST': 'ssh://work'}):
            self.assertIn('ssh://work', (self.root / '.docker-background').read_text())
            raise KeyboardInterrupt
        with patch('subprocess.check_output', side_effect=[b'active']):
            self.assertFalse(updates.idle(self.root))

    @patch('subprocess.check_output')
    def test_changed_docker_daemon_behind_same_ssh_alias_defers_update(self, output):
        self.identity.stop()
        output.side_effect = ['original-id', 'other-id']
        self.record('docker', {'DOCKER_HOST': 'ssh://work'})
        self.assertFalse(updates.idle(self.root))
        self.assertEqual(output.call_args.args[0][1], 'info')
        self.assertTrue((self.root / '.docker-background').exists())

    @patch('subprocess.check_output')
    def test_daemon_switch_during_empty_ps_keeps_session_record(self, output):
        self.identity.stop()
        output.side_effect = ['original', 'original', b'', 'replacement']
        self.record('docker', {'DOCKER_HOST': 'ssh://work'})
        self.assertFalse(updates.idle(self.root))
        self.assertTrue((self.root / '.docker-background').exists())

    @patch('shutil.which', return_value=None)
    @patch('subprocess.check_output')
    def test_recovery_checks_implicit_remote_podman_default(self, output, which):
        self.identity_mock.return_value = {'local_directory': None}
        output.return_value = json.dumps([dict(Name='team*', URI='ssh://original', Identity='/home/user/key')])
        env = {}
        self.record('podman', env)
        self.assertEqual('json', output.call_args.args[0][-1])
        self.assertEqual(env, {'CONTAINER_HOST': 'ssh://original', 'CONTAINER_SSHKEY': '/home/user/key'})
        output.return_value = json.dumps([dict(Name='team', Default=True, URI='ssh://other')])
        self.assertFalse(updates.idle(self.root))
        output.side_effect = [b'', b'active']
        self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertEqual(output.call_args.kwargs['env']['CONTAINER_HOST'], 'ssh://original')
        self.assertTrue((self.root / '.podman-background').exists())

    @patch('subprocess.check_output')
    def test_changed_local_podman_store_defers_update(self, output):
        self.identity.stop()
        graph = self.root / 'graph'
        graph.mkdir()
        info = json.dumps({'host': {'hostname': 'host', 'serviceIsRemote': False},
                           'store': {'graphRoot': str(graph), 'graphDriverName': 'overlay', 'runRoot': '/run/test'}})
        output.side_effect = [info, info, info, b'', info]
        self.record('podman', {'CONTAINERS_STORAGE_CONF': '/etc/containers/storage.conf'})
        saved = graph.rename(self.root / 'saved')
        graph.mkdir()
        self.assertFalse(updates.idle(self.root))
        self.assertTrue((self.root / '.podman-background').exists())
        graph.rmdir()
        saved.rename(graph)
        self.assertTrue(updates.idle(self.root))
        self.assertFalse((self.root / '.podman-background').exists())

    @patch('release_updates.check')
    @patch('git_presets.check_updates')
    def test_background_shell_job_never_prompts_or_takes_exclusive_lock(self, presets, check):
        with patch('os.tcgetpgrp', return_value=os.getpgrp() + 1), patch('fcntl.flock') as lock:
            with updates.session(self.root):
                self.assertFalse(native.offer_updates(self.root, native.init))
        self.assertEqual([call.args[1] for call in lock.call_args_list], [fcntl.LOCK_SH])
        check.assert_not_called()
        presets.assert_not_called()

    def test_legacy_commands_are_guarded_until_safe_to_restore(self):
        commands = self.root.parent / 'bin'
        commands.mkdir()
        roots = (self.root, self.root.parent / 'legacy')
        runtime = self.root / 'old'
        runtime.write_text('#!/bin/sh\nexit 0\n')
        runtime.chmod(0o700)
        links = [commands / name for name in ('jeap-agent-sandbox', 'enclave')]
        for link in links:
            link.symlink_to(runtime)
        with install.guard_legacy_commands(commands, roots):
            for link in links:
                self.assertNotEqual(subprocess.run([link], capture_output=True).returncode, 0)
        self.assertTrue(all(link.resolve() == runtime for link in links))
        with install.guard_legacy_commands(commands, roots):
            (self.root.parent / config_io.INSTALL_INCOMPLETE).touch()
        for link in links:
            self.assertTrue(install.owned_link(link, roots))
            self.assertNotEqual(subprocess.run([link], capture_output=True).returncode, 0)

    def test_runtime_selection_holds_installation_lock(self):
        def obtain(source):
            with (self.root.parent / '.sessions.lock').open('a') as probe, self.assertRaises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.root / 'runtime'
        with patch.dict(os.environ, HOME=str(self.root.parent)), patch.object(sys, 'argv', ['install']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('install.install_locked') as apply, patch('install.obtain_runtime', side_effect=obtain):
            install.main()
            apply.assert_called_once()

    def test_unverified_launches_share_one_marker_only_after_completion(self):
        self.identity_mock.side_effect = subprocess.TimeoutExpired('docker info', 10)
        args = (self.root, self.root.stat().st_ino, 'docker', self.engine, {'DOCKER_HOST': 'ssh://work'})
        with updates.container_start(*args) as outer:
            for _ in range(3):
                with updates.container_start(*args) as inner:
                    inner.status = 0
                self.assertEqual(len(list(self.root.glob('.pending-engine-*'))), 2)
            outer.status = 0
        self.assertEqual(len(list(self.root.glob('.pending-engine-*'))), 1)

    def test_inspection_denied_does_not_prevent_creation_and_requires_confirmation(self):
        self.identity_mock.side_effect = subprocess.TimeoutExpired('docker info', 10)
        with updates.container_start(self.root, self.root.stat().st_ino, 'docker', self.engine,
                                     {'DOCKER_HOST': 'ssh://work'}):
            record = json.loads((self.root / '.docker-background').read_text())
            self.assertIsNone(record['identity'])
            self.assertEqual(record['endpoint'], 'ssh://work')
        with patch('subprocess.check_output', side_effect=[b'active', b'', b'']):
            self.assertFalse(updates.idle(self.root, confirm_remote=lambda: True))
            self.assertFalse(updates.idle(self.root))
            self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))

    def test_confirmation_invalidated_by_another_launch_on_existing_target(self):
        marker = self.root / '.docker-background'
        env = {'DOCKER_HOST': 'unix:///tmp/example'}
        self.record('docker', env)
        os.utime(marker, (1, 1))
        with (self.root.parent / '.sessions.lock').open('a') as lock, \
                patch('install.confirm', side_effect=lambda *_: self.record('docker', env)):
            install.acquire_exclusive(lock)
            with self.assertRaisesRegex(ValueError, 'state changed'):
                install.confirm_sessions(lock, self.root, 'Confirm?')

    @patch('shutil.which', return_value='/usr/bin/docker')
    def test_legacy_confirmation_allows_inspection_and_rechecks_engines(self, which):
        installed = self.root / 'enclave/enclave-runtime'
        installed.parent.mkdir()
        installed.write_text('#!/bin/sh\nexit 0\n')
        installed.chmod(0o700)
        link = self.root.parent / '.local/bin/enclave'
        link.parent.mkdir(parents=True)
        link.symlink_to(installed)

        def inspect_before_answer(*args):
            for action in ('ps', 'stop'):
                subprocess.run([link, action], check=True)
            self.assertNotEqual(subprocess.run([link, 'run'], capture_output=True).returncode, 0)
            with (self.root.parent / '.sessions.lock').open('a') as probe:
                fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)

        with patch.dict(os.environ, HOME=str(self.root.parent)), \
                patch.object(sys, 'argv', ['install', '--runtime', str(installed)]), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), patch('install.validate_runtime'), \
                patch('install.confirm', side_effect=inspect_before_answer) as confirm, \
                patch('subprocess.check_output', return_value=b'active'), patch('install.install_locked') as apply:
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            confirm.assert_called_once()
            apply.assert_not_called()
            self.assertEqual(link.resolve(), installed)

    def test_manual_upgrade_checks_pre_tracking_runtime(self):
        installed = self.root / 'enclave/enclave-runtime'
        installed.parent.mkdir()
        installed.write_bytes(b'\x7fELFfixture')
        with patch.dict(os.environ, HOME=str(self.root.parent)), \
                patch.object(sys, 'argv', ['install', '--runtime', str(installed), '--yes']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('install.install_locked') as apply, patch('shutil.which', return_value='/bin/docker'), \
                patch('release_updates.podman', return_value=self.root / 'missing'), \
                patch('subprocess.check_output', side_effect=[b'active', b'', b'', b'active', b'', b'', b'']):
            with self.assertRaisesRegex(ValueError, 'confirm-sessions-stopped'):
                install.main()
            sys.argv.append('--confirm-sessions-stopped')
            for engine in ('podman', 'docker'):
                with self.subTest(engine=engine), self.assertRaisesRegex(ValueError, 'Close running'):
                    install.main()
            apply.assert_not_called()
            install.main()
            apply.assert_called_once()

    def test_owned_links_under_symlinked_install_prefix(self):
        prefix = self.root.parent / 'lib'
        prefix.symlink_to(self.root.parent, target_is_directory=True)
        roots = (prefix / 'sandbox',)
        for name in ('launcher', '.upgrade-guard', 'foreign'):
            link = self.root / name
            link.symlink_to(prefix / name)
            self.assertEqual(install.owned_link(link, roots), name != 'foreign')

    def test_retry_restores_interrupted_legacy_links_and_inspects_private_store(self):
        commands = self.root.parent / 'bin'
        commands.mkdir()
        runtime = self.root / 'enclave/enclave-runtime'
        runtime.parent.mkdir()
        runtime.write_text('#!/bin/sh\necho "$@"\ncommand -v podman\n')
        runtime.chmod(0o700)
        managed = self.root.parent / 'container-tools/bin/podman'
        managed.parent.mkdir(parents=True)
        managed.touch(mode=0o700)
        guard = self.root.parent / '.upgrade-guard'
        guard.touch()
        for name in ('jeap-agent-sandbox', 'enclave'):
            (commands / name).symlink_to(guard)
            (self.root.parent / f'.pre-upgrade-{name}').symlink_to(os.path.relpath(runtime, commands))
        (commands / 'flock').symlink_to(shutil.which('flock'))
        (commands / 'podman').touch(mode=0o700)
        with self.assertRaisesRegex(ValueError, 'declined'), install.guard_legacy_commands(commands, (self.root,)):
            for action in ('ps', 'stop'):
                for args in ([action], ['--backend', 'docker', action], ['--backend=podman', action]):
                    selected = subprocess.check_output([commands / 'enclave', *args], env={'PATH': str(commands)}, text=True)
                    self.assertEqual(selected.splitlines(), [' '.join(args), str(managed)])
            raise ValueError('declined')
        for link in (commands / "enclave", commands / "jeap-agent-sandbox"):
            self.assertEqual(link.resolve(), runtime)
        self.assertFalse(list(self.root.parent.glob('.pre-upgrade-*')))

    def test_cancelled_legacy_retry_keeps_previous_guard(self):
        commands = self.root.parent / 'bin'
        commands.mkdir()
        guard = self.root.parent / '.upgrade-guard'
        guard.touch()
        link = commands / 'jeap-agent-sandbox'
        link.symlink_to(guard)
        with self.assertRaisesRegex(ValueError, 'declined'), \
                install.guard_legacy_commands(commands, (self.root,)):
            raise ValueError('declined')
        self.assertTrue(link.is_file())

    def test_only_agent_container_creations_trigger_inspection(self):
        for command in ('run', 'create'):
            for flags in (['--label', 'enclave.agent=codex'], ['--label=enclave.agent=codex'],
                          ['-l', 'enclave.agent=codex'], ['-lenclave.agent=codex']):
                self.assertTrue(docker_build.creates_agent_container([command, *flags, 'image']))
            for flags in ([], ['--label', 'enclave.gateway=true'], ['-e', 'enclave.agent=codex']):
                self.assertFalse(docker_build.creates_agent_container([command, *flags, 'image']))

    def test_engine_inherits_creation_lock(self):
        engine = self.root.parent / 'docker'
        engine.write_text("""#!/usr/bin/env python3
import fcntl, os, sys
from pathlib import Path
if sys.argv[1] == 'info':
    print('test-daemon')
    sys.exit(0)
lock = Path(__file__).parent / '.sessions.lock'
assert any(os.path.samestat(os.fstat(int(fd)), lock.stat())
           for fd in os.listdir('/proc/self/fd') if os.path.exists('/proc/self/fd/' + fd))
""")
        engine.chmod(0o700)
        subprocess.run([sys.executable, str(Path(native.__file__).with_name('docker_build.py')),
                        '--track-engine', 'docker', str(self.root), str(self.root.stat().st_ino),
                        str(engine), 'create', '--label=enclave.agent=codex', 'sample'], check=True, timeout=10,
                       env=dict(os.environ, DOCKER_HOST='ssh://test', DOCKER_CONTEXT=''))

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/bin/docker')
    def test_manual_install_checks_detached_targets_even_for_mirrors(self, which, podman):
        (self.root / 'install.sh').unlink()
        self.record('docker', {'DOCKER_HOST': 'ssh://work'})
        runtime = self.root.parent / 'runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        with patch.dict(os.environ, HOME=str(self.root.parent)), \
                patch.object(sys, 'argv', ['install', '--runtime', str(runtime), '--yes']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('install.install_locked') as apply, \
                patch('subprocess.check_output', side_effect=[b'active', b'', b'', b'', b'active', b'', b'', b'', OSError()]):
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            sys.argv.append('--confirm-sessions-stopped')
            with self.assertRaisesRegex(ValueError, 'Close running'):
                install.main()
            apply.assert_not_called()
            install.main()
            apply.assert_called_once()

    def test_host_failure_blocks_startup_but_refused_changes_do_not(self):
        runtime = self.root.parent / 'runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        marker = self.root.parent / config_io.INSTALL_INCOMPLETE

        authentication = iter([False, True])

        def fail_during_setup(command, **kwargs):
            if command == ['sudo', '-v']:
                self.assertFalse(marker.exists())
                if next(authentication):
                    return
                raise subprocess.CalledProcessError(1, command)
            self.assertTrue(marker.exists())
            raise subprocess.CalledProcessError(1, command)

        with patch.dict(os.environ, HOME=str(self.root.parent)), \
                patch.object(sys, 'argv', ['install', '--runtime', str(runtime), '--preset', 'DEFAULT']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('installer_setup.require_platform'), patch('installer_setup.missing_packages', return_value=[]), \
                patch('installer_setup.needs_host_setup', return_value=True), patch('shutil.which', return_value='sudo'), \
                patch('installer_setup.ask', side_effect=['n', 'y', 'y']), patch('subprocess.run', side_effect=fail_during_setup):
            with self.assertRaisesRegex(ValueError, 'not approved'):
                install.main()
            self.assertFalse(marker.exists())
            with self.assertRaises(subprocess.CalledProcessError):
                install.main()
            self.assertFalse(marker.exists())
            with self.assertRaises(subprocess.CalledProcessError):
                install.main()
            with self.assertRaisesRegex(ValueError, 'Rerun the installer'), updates.session(self.root):
                self.fail('host changes were incomplete')

    @patch('release_updates.restart')
    def test_waiter_rejects_swapped_tree_until_installer_succeeds(self, restart):
        runtime = self.root.parent / 'runtime'
        runtime.write_bytes(b'\x7fELFfixture')
        original = self.root.stat().st_ino

        def finish_failed_install(lock, mode):
            if mode == fcntl.LOCK_EX | fcntl.LOCK_NB:
                return
            self.assertEqual(mode, fcntl.LOCK_SH)
            with self.assertRaisesRegex(ValueError, 'host setup is incomplete'):
                install.main()
            self.assertNotEqual(original, self.root.stat().st_ino)

        with patch.dict(os.environ, HOME=str(self.root.parent), JEAP_CHECK_UPDATES='0'), \
                patch.object(sys, 'argv', ['install', '--runtime', str(runtime), '--yes']), \
                patch('install.install_root', return_value=self.root.parent), patch('install.require_platform'), \
                patch('install.prepare_host'), patch('nested_setup.needs_private_toolchain', return_value=False), \
                patch('install.configure_path'), patch('subprocess.run'), patch('release_updates.idle', return_value=True), \
                patch('install.diagnose', side_effect=[False, True]):
            with patch('fcntl.flock', side_effect=finish_failed_install), \
                    self.assertRaisesRegex(ValueError, 'Rerun the installer'), updates.session(self.root):
                self.fail('waiting launcher resumed')
            restart.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'Rerun the installer'), updates.session(self.root):
                self.fail('fresh launcher resumed')
            install.main()
            with updates.session(self.root):
                pass

    def test_only_standard_and_updated_releases_install_bootstrap(self):
        source = self.root / 'sandbox/enclave'
        source.mkdir(parents=True)
        for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
            (self.root / name).touch()
        (self.root / 'third_party').mkdir()
        for name in ('gateway_upstream.go', 'jeap-agent-sandbox', 'requirements.txt', 'runtime-lock.json'):
            (source / name).touch()
        for name in ('development', 'agent-support', 'presets', 'opencode', 'nested-podman', 'instructions'):
            (source / name).mkdir()
        destination = self.root / 'installed'
        for channel, enabled in [('', False), ('github', True)]:
            with patch.dict(os.environ, JEAP_SANDBOX_UPDATE_CHANNEL=channel):
                install.install_files(source, source / 'jeap-agent-sandbox', destination)
                self.assertEqual((destination / 'install.sh').exists(), enabled)

    def test_engine_wrappers_ignore_python_user_site(self):
        env = dict(os.environ, PYTHONUSERBASE=str(self.root), PATH=str(self.root) + ':' + os.environ['PATH'])
        site = Path(subprocess.check_output([sys.executable, '-c', 'import site; print(site.getusersitepackages())'],
                                            env=env, text=True).strip())
        self.assertIn(self.root, site.parents)
        site.mkdir(parents=True)
        marker = self.root / 'loaded'
        (site / 'usercustomize.py').write_text(f'from pathlib import Path; Path({str(marker)!r}).touch()')
        for name in ('docker', 'podman'):
            (self.root / name).symlink_to('/bin/true')
        with patch('install_container_tools.podman', return_value=self.root / 'missing'):
            native.configure_build_proxy(self.root, env)
        for name in ('docker', 'podman'):
            subprocess.run([name, 'version'], check=True, env=env, timeout=5)
            self.assertFalse(marker.exists())

    @patch('native.prepare_agent')
    @patch('native.offer_updates', return_value=False)
    @patch('native.validate_runtime')
    @patch('native.foreground.call')
    def test_background_connection_is_durable_before_launcher_returns(self, start, validate, offer, prepare):
        here = self.root / 'enclave'
        here.mkdir()
        (here / 'enclave-runtime').touch()
        marker = self.root / '.docker-background'
        args = ['--no-banner', '--mount-workspace', '--background', '--backend', 'docker']
        podman = here / 'podman'
        info = {'host': {'hostname': 'local'}, 'store': {'graphRoot': '/data', 'runRoot': '/run',
                                                        'graphDriverName': 'overlay'}}
        podman.write_text(f"#!/bin/sh\necho '{json.dumps(info)}'\n")
        podman.chmod(0o700)
        docker = here / 'docker'
        docker.write_text('#!/bin/sh\nif [ "$1" = context ]; then touch "$PROBE"; exit 1; fi\necho daemon-id\n')
        docker.chmod(0o700)
        probe = here / 'docker-probed'

        def launch(command, env, cwd, pass_fds):
            self.assertTrue(os.path.samestat(os.fstat(pass_fds[0]), (self.root.parent / '.sessions.lock').stat()))
            # Run the generated wrappers, including a probe of the unused engine.
            subprocess.run(['docker', 'version'], env=env, check=True)
            subprocess.run([engine, 'create', '--label', 'enclave.agent=codex', 'enclave-codex:latest'], env=env, check=True)
            self.assertTrue((self.root / f'.{engine}-background').exists())
            return status

        start.side_effect = launch
        with patch.object(native, 'HERE', here), patch.object(native, 'config_root', return_value=self.root), \
                patch('install_container_tools.podman', return_value=here / 'podman'), \
                patch.dict(os.environ, JEAP_CHECK_UPDATES='0', PROBE=str(probe), DOCKER_CONTEXT='',
                           DOCKER_HOST='unix:///tmp/docker.sock', CONTAINER_CONNECTION='',
                           PATH=str(here) + ':' + os.environ['PATH']):
            with self.assertRaisesRegex(ValueError, 'requires --backend podman'):
                native.run('codex', args)
            start.assert_not_called()
            self.assertFalse(marker.exists())
            args.append('--without-testcontainers')
            args[4] = 'auto'
            engine, status = 'podman', 0
            with patch.dict(os.environ, DOCKER_HOST='', CONTAINER_HOST='ssh://podman'):
                self.assertEqual(native.run('codex', args), 0)
            self.assertFalse(probe.exists())
            self.assertFalse(marker.exists())
            self.assertIn('ssh://podman', (self.root / '.podman-background').read_text())
            args.remove('--background')
            engine, status = 'docker', 1
            self.assertEqual(native.run('codex', args), 1)
            self.assertTrue(marker.exists())

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('release_updates.idle', return_value=True)
    @patch('subprocess.run')
    def test_prompt_allows_another_launch_and_defers_accepted_update(self, run, idle, latest):
        with (self.root.parent / '.sessions.lock').open('a') as second:
            def answer():
                fcntl.flock(second, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return 'y'
            with patch.object(sys.stdin, 'readline', side_effect=answer), updates.session(self.root):
                pass
        self.assertIn('another session started', sys.stderr.getvalue())
        run.assert_not_called()

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('release_updates.idle', return_value=True)
    def test_decline_during_concurrent_session_is_cached(self, idle, latest):
        with (self.root.parent / '.sessions.lock').open('a') as second:
            def decline():
                fcntl.flock(second, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return ''
            with patch.object(sys.stdin, 'readline', side_effect=decline), updates.session(self.root):
                pass
        self.assertIsNone(updates.candidate(self.root))
        latest.assert_called_once()

    @patch('release_updates.latest', return_value='v1.0.0')
    @patch('release_updates.idle', side_effect=[True, False])
    @patch('subprocess.run')
    def test_detached_launch_during_prompt_prevents_update(self, run, idle, latest):
        with updates.session(self.root):
            pass
        self.assertEqual(idle.call_count, 2)
        run.assert_not_called()

    def test_session_lock_private_for_new_and_existing_files(self):
        path = self.root.parent / '.sessions.lock'
        path.unlink()
        with config_io.open_session_lock(path):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            inode = path.stat().st_ino
            path.chmod(0o644)
            with config_io.open_session_lock(path):
                self.assertEqual(path.stat().st_ino, inode)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_full_installation_retries_slow_session_probe_with_longer_timeout(self):
        self.record('docker', {'DOCKER_HOST': 'ssh://slow'})

        def slow_engine(*args, timeout, **kwargs):
            if timeout < 6:
                raise subprocess.TimeoutExpired('podman ps', timeout)
            self.assertEqual(timeout, 30)
            return b''

        with patch('subprocess.check_output', side_effect=slow_engine):
            self.assertTrue(updates.ready_to_update(self.root))
            self.assertIn('longer check', sys.stderr.getvalue())
            self.assertTrue(updates.idle(self.root))

    def test_preflight_shares_one_deadline_across_targets(self):
        for host in ('one', 'two', 'three'):
            self.record('docker', {'DOCKER_HOST': f'ssh://{host}'})
        with patch('time.monotonic', side_effect=[0, 1, 4, 6]), \
                patch('subprocess.check_output', return_value=b'') as probe:
            self.assertTrue(updates.ready_to_update(self.root))
            self.assertIn('longer check', sys.stderr.getvalue())
            self.assertEqual([call.kwargs['timeout'] for call in probe.call_args_list], [4, 1])
            self.assertTrue((self.root / '.docker-background').exists())

    @patch('os.execv')
    @patch('subprocess.run')
    @patch('release_updates.idle', return_value=True)
    @patch('release_updates.latest', return_value='v1.0.0')
    def test_update_respects_managed_host(self, latest, idle, run, execute):
        (self.root / '.skip-host-setup').touch()
        with updates.session(self.root):
            pass
        self.assertEqual(run.call_args.args[0][-1], '--skip-host-setup')

    @patch('os.execv')
    @patch('subprocess.run')
    @patch('subprocess.check_output', side_effect=[b'{"tag_name":"v0.10.0"}', b'', b''])
    def test_accept_pins_release_and_restarts_original_command(self, output, run, execute):
        os.environ['TMPDIR'] = 'project-temp'
        args = ['native.py', 'codex', '--no-rebuild', '--mount-workspace', '--no-rebuild=true', '--', '--no-rebuild', 'a b']
        os.environ['ENCLAVE_NO_REBUILD'] = '1'
        with patch.object(sys, 'argv', args), updates.session(self.root):
            pass
        self.assertNotIn('ENCLAVE_NO_REBUILD', os.environ)
        self.assertEqual(run.call_args.args[0], ['bash', str(self.root / 'install.sh')])
        self.assertEqual(run.call_args.kwargs['cwd'], self.root.parent)
        self.assertEqual(run.call_args.kwargs['env']['TMPDIR'], str(self.root.parent))
        env = run.call_args.kwargs['env']
        self.assertNotIn('PYTHONPATH', env)
        self.assertEqual(run.call_args.kwargs['pass_fds'], (int(env['JEAP_INSTALL_LOCK_FD']),))
        self.assertEqual(env['JEAP_SANDBOX_RELEASE_URL'], updates.DOWNLOAD + 'v0.10.0')
        self.assertEqual(env['JEAP_EXPECTED_SANDBOX_VERSION'], 'v0.10.0')
        self.assertTrue(run.call_args.kwargs['check'])
        launcher = str(self.root.parent / 'launcher')
        execute.assert_called_once_with(launcher, [launcher, 'codex', '--mount-workspace', '--', '--no-rebuild', 'a b'])
        self.assertIn('v0.9.0 -> v0.10.0', sys.stderr.getvalue())

    @patch('subprocess.run')
    @patch('release_updates.idle', return_value=True)
    @patch('release_updates.latest', return_value='v1.0.0')
    def test_decline_and_cache_expiry(self, latest, idle, run):
        sys.stdin = io.StringIO('\nno\n')
        sys.stdin.isatty = lambda: True
        with updates.session(self.root):
            pass
        with updates.session(self.root):
            pass
        latest.assert_called_once()
        os.utime(self.root / '.release-check', (0, 0))
        with updates.session(self.root):
            pass
        self.assertEqual(latest.call_count, 2)
        self.assertEqual(sys.stderr.getvalue().count('[y/N]'), 2)
        run.assert_not_called()

    @patch('release_updates.latest', side_effect=['v1.0.0', 'nightly'])
    def test_ineligible_latest_release_clears_previous_offer(self, latest):
        self.assertTrue(updates.candidate(self.root))
        self.assertIsNone(updates.candidate(self.root, force=True))
        self.assertIsNone(updates.candidate(self.root))
        self.assertEqual(latest.call_count, 2)

    @patch('release_updates.latest', side_effect=['v1.0.0', subprocess.TimeoutExpired('curl', 5)])
    def test_failed_forced_refresh_preserves_deferred_offer(self, latest):
        offer = updates.candidate(self.root)
        self.assertEqual(offer, ('v0.9.0', 'v1.0.0'))
        updates.check(self.root, force=True)
        self.assertIn('Cannot check', sys.stderr.getvalue())
        self.assertEqual(updates.candidate(self.root), offer)
        self.assertEqual(latest.call_count, 2)

    @patch('release_updates.latest', side_effect=['v1.0.0', subprocess.TimeoutExpired('curl', 5)])
    def test_failed_discovery_does_not_renew_expired_offer(self, latest):
        self.assertTrue(updates.candidate(self.root))
        for name in ('.release-check', '.release-candidate'):
            os.utime(self.root / name, (0, 0))
        updates.check(self.root, force=True)
        self.assertIsNone(updates.candidate(self.root))
        self.assertEqual(latest.call_count, 2)

    @patch('release_updates.latest', side_effect=subprocess.TimeoutExpired('curl', 5))
    def test_offline_failure_is_cached(self, latest):
        with updates.session(self.root):
            pass
        with updates.session(self.root):
            pass
        latest.assert_called_once()
        self.assertEqual(sys.stderr.getvalue(), '')

    @patch('release_updates.latest')
    def test_skip_source_mirror_disabled_noninteractive_and_parallel_session(self, latest):
        with patch.dict(os.environ, JEAP_CHECK_UPDATES='0'), updates.session(self.root):
            with patch.dict(os.environ, JEAP_CHECK_UPDATES='1'), updates.session(self.root):
                pass
        with patch.dict(os.environ, JEAP_SANDBOX_RELEASE_URL='https://mirror'), updates.session(self.root):
            pass
        with patch.object(sys.stdin, 'isatty', return_value=False), updates.session(self.root):
            pass
        (self.root / 'install.sh').unlink()
        with updates.session(self.root):
            pass
        latest.assert_not_called()

    @patch('release_updates.latest')
    def test_only_new_stable_versions(self, latest):
        for tag in ['v0.8.9', 'v0.9.0', 'v1.0.0-rc.1', 'runtime-x', None]:
            latest.return_value = tag
            self.assertIsNone(updates.candidate(self.root, force=True))

    @patch('subprocess.check_output')
    def test_untrusted_wrapper_is_never_replayed(self, output):
        binary = str(self.root / 'wrapper')
        Path(binary).touch()
        updates.record_connection(self.root, 'docker', binary, {'DOCKER_HOST': 'ssh://work'})
        with patch.dict(os.environ, PATH='/other'):
            output.side_effect = [b'active']
            self.assertFalse(updates.idle(self.root))
            self.assertEqual(output.call_args.args[0][0], self.engine)

    @patch('subprocess.check_output', return_value=b'')
    def test_replaced_engine_never_executed(self, output):
        self.record('docker', {'DOCKER_HOST': 'ssh://work'})
        Path(self.engine).write_text('replacement')
        self.assertFalse(updates.ready_to_update(self.root))
        self.assertTrue((self.root / '.docker-background').exists())
        self.assertIn('.docker-background', sys.stderr.getvalue())
        self.assertIn('--confirm-sessions-stopped', sys.stderr.getvalue())
        self.assertFalse(any(call.args[0][0] == self.engine for call in output.call_args_list))

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/usr/bin/docker')
    @patch('subprocess.check_output')
    def test_recovery_uses_current_client_for_missing_wrapper(self, output, which, managed):
        output.side_effect = [docker_context('ssh://original'), b'', b'', b'', b'', b'active']
        self.record('docker', {'DOCKER_CONTEXT': 'work'})
        self.client.return_value = which.return_value
        Path(self.engine).unlink()
        self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertEqual(output.call_args.args[0][:2], ['/usr/bin/docker', 'ps'])
        self.assertEqual(output.call_args.kwargs['env']['DOCKER_HOST'], 'ssh://original')
        self.assertTrue((self.root / '.docker-background').exists())

    @patch('shutil.which', return_value='/usr/bin/podman')
    @patch('subprocess.check_output', side_effect=[b'', b'', b'', b'', b'', b'active'])
    def test_recovery_keeps_system_storage_when_managed_podman_is_present(self, output, which):
        managed = self.root / 'private-podman'
        managed.touch(mode=0o700)
        self.record('podman', {'CONTAINERS_STORAGE_CONF': '/etc/containers/other-store.conf'})
        self.client.return_value = which.return_value
        Path(self.engine).unlink()
        with patch('release_updates.podman', return_value=managed):
            self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertEqual(output.call_args.args[0][0], '/usr/bin/podman')
        self.assertEqual(output.call_args.kwargs['env']['CONTAINERS_STORAGE_CONF'], '/etc/containers/other-store.conf')

    @patch('native.validate_runtime')
    @patch('native.foreground.call', return_value=0)
    def test_info_applies_explicit_launch_features(self, call, validate):
        (self.root / 'enclave-runtime').touch()
        with patch.object(native, 'HERE', self.root), patch('native.read_json', return_value={'features': ['-nested-podman']}):
            native.run('codex', ['info', '--features=dev-tools'])
            self.assertEqual(call.call_args.args[0][-4:], ['--backend', 'podman', 'info',
                                                           '--features=dev-tools,nested-podman'])

    def test_pending_legacy_launch_detected_before_container_exists(self):
        script = self.root / 'enclave/native.py'
        script.parent.mkdir()
        script.write_text('import time; print("ready", flush=True); time.sleep(30)')
        with subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE) as process:
            try:
                self.assertEqual(process.stdout.readline(), b'ready\n')
                self.assertTrue(install.legacy_launch_pending((self.root,), self.root.parent))
            finally:
                process.terminate()
        self.assertFalse(install.legacy_launch_pending((self.root,), self.root.parent))

    def test_opening_legacy_launcher_as_data_does_not_block_migration(self):
        script = self.root.parent / 'jeap-agent-sandbox'
        script.touch()
        with subprocess.Popen(['tail', '-f', str(script)], stdout=subprocess.PIPE) as process:
            try:
                self.assertFalse(install.legacy_launch_pending((self.root,), self.root.parent))
            finally:
                process.terminate()

    @patch('subprocess.check_output', return_value=b'')
    def test_replay_podman_storage_overrides(self, output):
        self.record('podman', {'STORAGE_DRIVER': 'vfs', 'STORAGE_OPTS': 'size=1G'})
        with patch.dict(os.environ, STORAGE_OPTS='other'):
            os.environ.pop('STORAGE_DRIVER', None)
            self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))
        self.assertEqual(output.call_args.kwargs['env']['STORAGE_DRIVER'], 'vfs')
        self.assertEqual(output.call_args.kwargs['env']['STORAGE_OPTS'], 'size=1G')

    @patch('shutil.which', return_value=None)
    def test_saved_docker_api_version_used_for_identity_and_session_checks(self, which):
        self.identity.stop()
        engine = Path(self.engine)
        engine.write_text("""#!/bin/sh
[ "$DOCKER_API_VERSION" = 1.43 ] || exit 1
case "$1" in
    info) echo daemon ;;
    ps) echo active ;;
    *) exit 2 ;;
esac
""")
        engine.chmod(0o700)
        self.record('docker', {'DOCKER_HOST': 'ssh://work', 'DOCKER_API_VERSION': '1.43'})
        with patch.dict(os.environ, DOCKER_API_VERSION='1.44'):
            self.assertFalse(updates.idle(self.root))
            self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertTrue((self.root / '.docker-background').exists())

    def record(self, backend, env):
        updates.record_connection(self.root, backend, self.engine, env)

    @patch('subprocess.check_output')
    def test_multiple_docker_targets_survive_context_switch_until_all_idle(self, output):
        output.side_effect = ['work', docker_context('ssh://original'), docker_context('ssh://original')]
        context = {'DOCKER_CONFIG': str(Path.home() / '.docker')}
        host = {'DOCKER_HOST': 'unix:///tmp/another.sock', 'DOCKER_TLS_VERIFY': '1'}
        for settings in (context, host, dict(context, DOCKER_CONTEXT='work')):
            self.record('docker', settings)
        self.assertEqual(context['DOCKER_HOST'], 'ssh://original')
        self.assertNotIn('DOCKER_CONTEXT', context)
        marker = self.root / '.docker-background'
        self.assertEqual(marker.stat().st_mode & 0o077, 0)
        with patch.dict(os.environ, DOCKER_HOST='tcp://changed', DOCKER_CONTEXT='new', DOCKER_CONFIG='/other'):
            output.side_effect = [docker_context('ssh://original'), b'', b'active']
            self.assertFalse(updates.idle(self.root))
            self.assertTrue(marker.exists())
            for call, expected in zip(output.call_args_list[-2:], (context, host)):
                self.assertEqual(call.args[0][0], self.engine)
                env = call.kwargs['env']
                self.assertEqual({k: env[k] for k in updates.ENGINE_SETTINGS['docker'] if k in env}, expected)
            output.side_effect = [docker_context('ssh://original'), b'', subprocess.TimeoutExpired('docker', 5)]
            with self.assertRaises(subprocess.TimeoutExpired):
                updates.idle(self.root)
            self.assertTrue(marker.exists())
            output.side_effect = [docker_context('ssh://original'), b'', b'']
            self.assertTrue(updates.idle(self.root))
            self.assertFalse(marker.exists())

    @unittest.skipUnless(shutil.which('docker'), 'Docker CLI unavailable')
    def test_docker_cli_sends_tls_client_hello_without_default_certificates(self):
        try:
            server = socket.socket()
        except PermissionError as error:
            self.skipTest(str(error))
        with server:
            try:
                server.bind(('127.0.0.1', 0))
                server.listen()
            except PermissionError as error:
                self.skipTest(str(error))
            server.settimeout(5)
            host = f'tcp://127.0.0.1:{server.getsockname()[1]}'
            env = {'DOCKER_CONFIG': str(self.root / 'docker'), 'HOME': str(self.root), 'PATH': os.environ['PATH']}
            subprocess.run(['docker', 'context', 'create', 'work', '--docker', f'host={host},skip-tls-verify=true'],
                           env=env, check=True, timeout=5, capture_output=True)
            env['DOCKER_CONTEXT'] = 'work'
            options, _ = updates.record_connection(self.root, 'docker', 'docker', env)
            with subprocess.Popen(['docker', *options, 'info'], env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as probe:
                try:
                    connection, _ = server.accept()
                    with connection:
                        connection.settimeout(5)
                        self.assertEqual(connection.recv(2, socket.MSG_WAITALL), bytes([22, 3]))
                finally:
                    probe.terminate()

    @patch('subprocess.check_output')
    def test_certificate_free_tls_context_keeps_tls_enabled(self, output):
        output.return_value = json.dumps({'Endpoints': {'docker': {
            'Host': 'tcp://engine:2376', 'SkipTLSVerify': True}}, 'TLSMaterial': {}})
        env = {'DOCKER_CONTEXT': 'work'}
        options, _ = updates.record_connection(self.root, 'docker', self.engine, env)
        self.assertEqual(env, {'DOCKER_HOST': 'tcp://engine:2376'})
        self.assertEqual(options, ['--tls', '--tlscacert=', '--tlscert=', '--tlskey='])
        self.assertEqual(self.identity_mock.call_args.args[-1], options)

    @patch('subprocess.check_output')
    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/bin/docker')
    def test_recovery_checks_saved_endpoint_even_if_selector_is_unavailable(self, which, podman, output):
        output.side_effect = [docker_context('ssh://original'), b'', b'', b'', OSError(), b'active']
        self.record('docker', {'DOCKER_CONTEXT': 'work'})
        self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertEqual(output.call_args.kwargs['env']['DOCKER_HOST'], 'ssh://original')
        self.assertNotIn('DOCKER_CONTEXT', output.call_args.kwargs['env'])
        self.assertTrue((self.root / '.docker-background').exists())

    @patch('subprocess.check_output')
    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/bin/docker')
    def test_confirmed_recovery_probes_replacement_docker_context(self, which, podman, output):
        output.side_effect = [docker_context('ssh://original'), b'', b'', b'', b'active']
        self.record('docker', {'DOCKER_CONTEXT': 'work'})
        self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
        self.assertEqual(output.call_args.args[0][:2], [self.engine, 'ps'])
        self.assertEqual(output.call_args.kwargs['env']['DOCKER_CONTEXT'], 'work')
        self.assertTrue((self.root / '.docker-background').is_file())

    @patch('subprocess.check_output')
    def test_retargeted_docker_context_defers_without_querying_new_daemon(self, output):
        output.side_effect = [docker_context('ssh://original'), docker_context('ssh://changed')]
        self.record('docker', {'DOCKER_CONTEXT': 'work'})
        self.assertFalse(updates.idle(self.root))
        self.assertEqual(output.call_args.args[0][-1], 'work')
        self.assertTrue((self.root / '.docker-background').is_file())

    @patch('subprocess.check_output')
    def test_podman_host_and_named_connection_checked_with_original_settings(self, output):
        self.identity_mock.return_value = {"local_directory": None}
        host = {'CONTAINER_HOST': 'ssh://first', 'CONTAINER_SSHKEY': '/tmp/user-key'}
        named = {'CONTAINER_CONNECTION': 'team'}
        team = json.dumps([dict(Name='team*', URI='ssh://second')])
        output.return_value = team
        self.record('podman', host)
        self.record('podman', named)
        marker = self.root / '.podman-background'
        with patch.dict(os.environ, CONTAINER_CONNECTION='other', CONTAINER_HOST='ssh://other'):
            output.side_effect = [b'active']
            self.assertFalse(updates.idle(self.root))
            env = output.call_args.kwargs['env']
            self.assertEqual(env['CONTAINER_HOST'], host['CONTAINER_HOST'])
            self.assertEqual(env['CONTAINER_SSHKEY'], host['CONTAINER_SSHKEY'])
            self.assertNotIn('CONTAINER_CONNECTION', env)
            output.side_effect = [b'', json.dumps([dict(Name='team', URI='ssh://changed')])]
            self.assertFalse(updates.idle(self.root))
            self.assertTrue(marker.exists())
            output.side_effect = [b'', team, b'active']
            self.assertFalse(updates.idle(self.root))
            env = output.call_args.kwargs['env']
            self.assertEqual(env['CONTAINER_HOST'], 'ssh://second')
            self.assertNotIn('CONTAINER_CONNECTION', env)
            output.side_effect = [b'', team, b''] * 2
            self.assertFalse(updates.idle(self.root))
            self.assertTrue(marker.exists())
            self.assertTrue(updates.idle(self.root, confirm_remote=lambda: True))
            self.assertFalse(marker.exists())

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/bin/docker')
    def test_recovery_probes_intact_records_after_invalid_utf8(self, which, managed):
        marker = self.root / '.docker-background'
        marker.write_bytes(b'\xff')
        self.record('docker', {'DOCKER_HOST': 'ssh://remote'})
        with patch('subprocess.check_output', side_effect=[b'', b'', b'', b'active']) as output:
            self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
            self.assertEqual(output.call_args.kwargs['env']['DOCKER_HOST'], 'ssh://remote')
            self.assertTrue(marker.exists())

    @patch('shutil.which', return_value=None)
    def test_recovery_checks_each_usable_selector_in_damaged_records(self, which):
        marker = self.root / '.docker-background'
        for key in ('settings', 'pinned'):
            record = dict(settings={'DOCKER_CONTEXT': 'work'}, pinned={'DOCKER_HOST': 'ssh://original'})
            expected = record[key]
            record['pinned' if key == 'settings' else 'settings'] = ['broken']
            marker.write_text(json.dumps(record))
            with self.subTest(key=key), patch('subprocess.check_output', return_value=b'active') as output:
                self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
                self.assertTrue(expected.items() <= output.call_args.kwargs['env'].items())
                self.assertTrue(marker.exists())

    @patch('release_updates.podman', return_value=Path('/no-managed-podman'))
    @patch('shutil.which', return_value='/bin/docker')
    def test_confirmed_recovery_still_checks_current_docker_for_damaged_records(self, which, podman):
        marker = self.root / '.docker-background'
        for data in (b'', b'{', b'\xff'):
            marker.write_bytes(data)
            with self.subTest(data=data), patch('subprocess.check_output', side_effect=[b'', b'active']) as output:
                self.assertFalse(updates.idle(self.root, confirmed_stopped=True))
                self.assertEqual(output.call_args.args[0][:2], ['/bin/docker', 'ps'])
                self.assertTrue(marker.exists())

    @patch('subprocess.check_output', return_value=b'')
    def test_unknown_docker_target_does_not_check_current_daemon(self, output):
        marker = self.root / '.docker-background'
        marker.touch()
        self.assertFalse(updates.idle(self.root))
        self.assertTrue(marker.exists())
        output.assert_not_called()

    @patch('subprocess.run')
    @patch('subprocess.check_output', side_effect=[b'active', b''])
    @patch('release_updates.latest', return_value='v1.0.0')
    def test_explicit_check_and_background_session_defer_until_idle(self, latest, output, run):
        self.record('docker', {'DOCKER_HOST': 'ssh://dev'})
        updates.check(self.root, force=True)
        output.assert_not_called()
        with updates.session(self.root):
            pass
        self.assertEqual(sys.stdin.tell(), 0)
        self.assertIn('deferred', sys.stderr.getvalue())
        sys.stdin = io.StringIO('n\n')
        sys.stdin.isatty = lambda: True
        with updates.session(self.root):
            pass
        self.assertIn('[y/N]', sys.stderr.getvalue())
        self.assertTrue((self.root / '.docker-background').exists())
        latest.assert_called_once()
        run.assert_not_called()

    @patch('os.execv')
    @patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, 'install'))
    @patch('release_updates.idle', return_value=True)
    @patch('release_updates.latest', return_value='v1.0.0')
    def test_failed_install_stops_startup(self, latest, idle, run, execute):
        with self.assertRaises(subprocess.CalledProcessError), updates.session(self.root):
            self.fail('startup continued')
        execute.assert_not_called()
        self.assertEqual(updates.candidate(self.root), ('v0.9.0', 'v1.0.0'))
        latest.assert_called_once()
