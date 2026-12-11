import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('agent_integration', ROOT / 'scripts/agent_integration.py')
it = importlib.util.module_from_spec(spec)
spec.loader.exec_module(it)


class HarnessTest(unittest.TestCase):
    def test_redaction_preserves_proxy_bypass_hosts(self):
        env = {'NO_PROXY': 'localhost', 'no_proxy': '127.0.0.1',
               'HTTPS_PROXY': 'https://user:password@proxy.invalid'}
        self.assertEqual(it.redact('localhost 127.0.0.1 https://user:password@proxy.invalid', env),
                         'localhost 127.0.0.1 [proxy redacted]')

    def test_cleanup_attempts_every_resource_and_collects_errors(self):
        containers = [{'Id': name, 'Labels': {'enclave.project_dir': '/test/home/project'},
                       'Networks': [name + '-net']} for name in ('one', 'two')]
        result = subprocess.CompletedProcess([], 0, json.dumps(containers), '')
        failure = subprocess.CalledProcessError(1, 'podman', stderr=b'removal failed')
        with patch.object(it.shutil, 'which', return_value='/usr/bin/podman'), \
                patch.object(it.subprocess, 'run', side_effect=[result, failure, None, failure, None]) as run:
            with self.assertRaises(ValueError) as raised:
                it.cleanup(Path('/test/home'), {})
        self.assertEqual(len(run.call_args_list), 5)
        self.assertIn('container one', str(raised.exception))
        self.assertIn('network one-net', str(raised.exception))
        self.assertIn('removal failed', raised.exception.stderr)

    def test_failed_cleanup_still_attempts_storage_and_directory_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            base, output = Path(temp) / 'run', Path(temp) / 'report'
            base.mkdir()
            with patch.object(it.tempfile, 'mkdtemp', return_value=str(base)), \
                    patch.object(it, 'run', return_value=(1, 'host unavailable')), \
                    patch.object(it, 'cleanup', side_effect=ValueError('container failure')), \
                    patch.object(it, 'remove_private_storage', side_effect=ValueError('storage failure')) as storage:
                self.assertFalse(it.exercise('claude', output, 1))
            storage.assert_called_once()
            self.assertFalse(base.exists())
            failure = ET.parse(output / 'junit.xml').find("testcase[@name='cleanup']/failure")
            self.assertIn('container failure', failure.text)
            self.assertIn('storage failure', failure.text)

    def test_case_stderr_preserves_existing_command_log(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            (output / 'install.log').write_text('original command output')
            failure = subprocess.CalledProcessError(1, 'installer', stderr=b'additional diagnostic')
            with patch.object(it, 'run', side_effect=failure), patch.object(it, 'cleanup'):
                self.assertFalse(it.exercise('claude', output, 1))
            self.assertEqual((output / 'install.log').read_text(),
                             'original command output\nadditional diagnostic')

    def test_environment_does_not_inherit_credentials_or_personal_configuration(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'OPENAI_API_KEY': 'secret', 'ANTHROPIC_API_KEY': 'secret',
                                    'COPILOT_GITHUB_TOKEN': 'secret', 'CODEX_HOME': '/personal',
                                    'DOCKER_HOST': '/personal/socket', 'GIT_CONFIG_COUNT': '1'}):
            env = it.isolated_env(Path(temp))
        self.assertEqual(env['HOME'], temp)
        for name in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'COPILOT_GITHUB_TOKEN',
                     'CODEX_HOME', 'DOCKER_HOST', 'GIT_CONFIG_COUNT'):
            self.assertNotIn(name, env)

    def test_real_subprocess_failure_timeout_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            env = it.isolated_env(Path(temp))
            env['HTTPS_PROXY'] = 'https://user:password@proxy.invalid'
            code, output = it.run([sys.executable, '-c',
                                   'import os,sys; print(os.environ["HTTPS_PROXY"]); sys.exit(7)'],
                                  temp, env, 5)
            self.assertEqual(code, 7)
            self.assertNotIn('password', output)
            self.assertIn('[proxy redacted]', output)
            code, _ = it.run([sys.executable, '-c', 'import time; time.sleep(60)'], temp, env, 1)
            self.assertEqual(code, 124)

    def test_failed_install_is_reported_and_cleanup_still_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            with patch.object(it, 'run', side_effect=[(0, 'host ready'), (1, 'installer failed')]), \
                    patch.object(it, 'cleanup') as cleanup:
                self.assertFalse(it.exercise('claude', output, 1))
            cleanup.assert_called_once()
            report = ET.parse(output / 'junit.xml').getroot()
            self.assertEqual(report.attrib['failures'], '1')
            self.assertEqual(report.attrib['skipped'], '6')
            self.assertEqual((output / 'install.log').read_text(), 'installer failed')

    def test_timeout_kills_child_in_another_group_after_parent_exits(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            child_pid = home / 'child.pid'
            script = '''import os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                         preexec_fn=os.setpgrp)
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)
'''
            try:
                code, _ = it.run([sys.executable, '-c', script, str(child_pid)],
                                 home, it.isolated_env(home), 1)
                self.assertEqual(code, 124)
                pid = int(child_pid.read_text())
                status = Path('/proc') / str(pid) / 'status'
                deadline = time.monotonic() + 2
                while status.exists():
                    try:
                        state = status.read_text()
                    except FileNotFoundError:
                        break
                    if '\nState:\tZ' in state:
                        break
                    if time.monotonic() >= deadline:
                        self.fail('Child survived timeout after its parent exited')
                    time.sleep(0.01)
            finally:
                if child_pid.exists():
                    try:
                        os.kill(int(child_pid.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_cleanup_never_removes_another_projects_containers(self):
        containers = [
            {'Id': 'owned', 'Labels': {'enclave.project_dir': '/test/home/sessions/one'}, 'Networks': ['owned-net']},
            {'Id': 'other', 'Labels': {'enclave.project_dir': '/test/home-other/project'}, 'Networks': ['shared']},
            {'Id': 'unrelated', 'Labels': {}, 'Networks': ['shared']},
        ]
        result = subprocess.CompletedProcess([], 0, json.dumps(containers), '')
        with patch.object(it.shutil, 'which', return_value='/usr/bin/podman'), \
                patch.object(it.subprocess, 'run', return_value=result) as run:
            it.cleanup(Path('/test/home'), {})
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands, [['/usr/bin/podman', 'ps', '-a', '--format=json'],
                                    ['/usr/bin/podman', 'rm', '-f', 'owned'],
                                    ['/usr/bin/podman', 'network', 'rm', 'owned-net']])

    def test_failed_agent_start_skips_dependent_checks(self):
        self.assert_start_rejected((1, 'Agent failed to start'), 'version: exit 1; see version.log')

    def test_build_versions_cannot_satisfy_agent_version_check(self):
        self.assert_start_rejected((0, 'git version 2.49.0\nApache Maven 3.9.12\n'),
                                   'version: expected output missing; see version.log')

    def assert_start_rejected(self, result, expected_message):
        commands = []

        def fake_run(command, cwd, env, timeout):
            commands.append(command)
            home = Path(env['HOME'])
            if command[0] == str(ROOT / 'install'):
                launcher = home / '.local/bin/jeap-agent-sandbox'
                launcher.parent.mkdir(parents=True)
                launcher.touch()
            if '--version' in command:
                return result
            if '--help' in command:
                return 0, 'Usage: agent [options]'
            if 'shell' in command and any('boundary_probe.py network' in str(arg) for arg in command):
                return 0, 'JEAP_NETWORK_BOUNDARIES_OK'
            if 'shell' in command and any('boundary_probe.py files' in str(arg) for arg in command):
                return 0, 'JEAP_FILE_BOUNDARIES_OK'
            if 'shell' in command and any('jeap-testcontainers smoke' in str(arg) for arg in command):
                return 0, 'JEAP_TESTCONTAINERS_OK'
            if 'shell' in command:
                session = home / '.local/state/jeap-agent-sandbox/sessions/test'
                session.mkdir(parents=True)
                (session / 'changes.patch').write_text('diff --git a/sandbox-only.txt b/sandbox-only.txt')
                return 0, 'JEAP_SNAPSHOT_OK'
            return 0, 'ok'

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp) / 'run'
            base.mkdir()
            with patch.object(it, 'run', side_effect=fake_run), \
                    patch.object(it, 'cleanup'), \
                    patch.object(it.tempfile, 'mkdtemp', return_value=str(base)):
                self.assertFalse(it.exercise('codex', Path(temp) / 'reports', 1))
            report = ET.parse(Path(temp) / 'reports/junit.xml').getroot()
            self.assertEqual(report.attrib['failures'], '1')
            self.assertEqual(report.attrib['skipped'], '5')
            self.assertEqual(report.find('testcase/failure').get('message'),
                             expected_message)
        launches = [command for command in commands if command[0].endswith('/jeap-agent-sandbox')]
        self.assertEqual(len(launches), 1)
        self.assertTrue(all('--ephemeral' in command for command in launches))
        self.assertIn('--rebuild', launches[0])

    def test_private_storage_cleanup_is_scoped_and_rejects_changed_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = it.isolated_env(home)
            (home / 'containers').mkdir()
            with patch.object(it.shutil, 'which', return_value='/usr/bin/podman'), \
                    patch.object(it.subprocess, 'run') as run:
                it.remove_private_storage(home, env)
                args = run.call_args.args[0]
                self.assertEqual(args[:4], ['/usr/bin/podman', 'unshare', 'sh', '-c'])
                self.assertEqual(args[-2:],
                                 [str(home / 'containers/storage/overlay'), str(home / 'containers')])
                run.reset_mock()
                (home / 'storage.conf').write_text('[storage]\ngraphroot="/shared"\n')
                with self.assertRaisesRegex(ValueError, 'Refusing cleanup'):
                    it.remove_private_storage(home, env)
                run.assert_not_called()

    def test_private_storage_cleanup_rejects_directory_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = it.isolated_env(home)
            graph = home / 'containers/storage'
            graph.mkdir(parents=True)
            (graph / 'overlay').symlink_to('/tmp', target_is_directory=True)
            with patch.object(it.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'symlinked storage'):
                    it.remove_private_storage(home, env)
                run.assert_not_called()

    def test_matrix_covers_all_supported_agents(self):
        sys.path.insert(0, str(ROOT / 'sandbox/enclave'))
        try:
            import native
            self.assertEqual(set(it.AGENTS), set(native.AGENTS))
        finally:
            sys.path.pop(0)

    def test_workflow_dispatch_covers_exactly_the_supported_agents(self):
        workflow = (ROOT / '.github/workflows/checks.yml').read_text()
        dispatch = workflow.split('  workflow_dispatch:\n', 1)[1].split('  workflow_call:', 1)[0]
        options = re.search(r'^        options: \[([^\]]+)\]$', dispatch, re.MULTILINE)
        self.assertIsNotNone(options, 'Update this check if the dispatch options format changes')
        agents = [option.strip() for option in options.group(1).split(',')]
        self.assertCountEqual(agents, ['all', *it.AGENTS])

    def test_all_agents_share_one_install_and_continue_after_agent_failure(self):
        commands = []

        def fake_run(command, cwd, env, timeout):
            commands.append(command)
            home = Path(env['HOME'])
            if command[0] == str(ROOT / 'install'):
                # The snapshot copies HEAD, so an untracked .env would not help.
                identity = subprocess.check_output(
                    ['git', 'show', 'HEAD:.env'], cwd=cwd, env=env, text=True)
                self.assertEqual({line.split('=', 1)[0] for line in identity.splitlines()},
                                 {'GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL',
                                  'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL'})
                launcher = home / '.local/bin/jeap-agent-sandbox'
                launcher.parent.mkdir(parents=True)
                launcher.touch()
            if '--version' in command:
                return (1, 'failed') if command[1] == 'claude' else (0, '1.2.3\nJEAP_AGENT_VERSION_OK\n')
            if '--help' in command:
                return 0, 'Usage: agent\nJEAP_AGENT_HELP_OK\n'
            if 'shell' in command and any('boundary_probe.py network' in str(arg) for arg in command):
                return 0, 'JEAP_NETWORK_BOUNDARIES_OK'
            if 'shell' in command and any('boundary_probe.py files' in str(arg) for arg in command):
                return 0, 'JEAP_FILE_BOUNDARIES_OK'
            if 'shell' in command and any('jeap-testcontainers smoke' in str(arg) for arg in command):
                return 0, 'JEAP_TESTCONTAINERS_OK'
            if 'shell' in command:
                session = home / '.local/state/jeap-agent-sandbox/sessions' / command[1]
                session.mkdir(parents=True)
                (session / 'changes.patch').write_text('sandbox-only.txt')
                return 0, 'JEAP_SNAPSHOT_OK'
            return 0, 'ok'

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / 'run'
            base.mkdir()
            with patch.object(it, 'run', side_effect=fake_run), \
                    patch.object(it, 'cleanup'), \
                    patch.object(it.tempfile, 'mkdtemp', return_value=str(base)):
                self.assertFalse(it.exercise('all', Path(temporary) / 'reports', 1))
            report = ET.parse(Path(temporary) / 'reports/junit.xml').getroot()
        self.assertEqual(sum(command[0] == str(ROOT / 'install') for command in commands), 1)
        starts = [command for command in commands if command[0].endswith('/jeap-agent-sandbox')]
        self.assertEqual(len(starts), 19)
        self.assertEqual({command[1] for command in starts}, set(it.AGENTS))
        self.assertEqual(len({command[0] for command in starts}), 1)
        self.assertEqual(report.get('failures'), '1')
        self.assertEqual(report.get('tests'), '26')
        self.assertEqual(report.get('skipped'), '5')
        for name in ('install', 'cleanup'):
            self.assertEqual(report.find(f"testcase[@name='{name}']").get('classname'), 'all')
        self.assertEqual(report.find("testcase[@name='codex.version']").get('classname'), 'codex')
