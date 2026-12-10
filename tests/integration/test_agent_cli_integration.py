import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import agent_cli_integration as cli  # noqa: E402
sys.path.pop(0)


class CliIntegrationTest(unittest.TestCase):
    def test_authentication_and_personal_configuration_are_not_forwarded(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
                'ANTHROPIC_API_KEY': 'secret', 'OPENAI_API_KEY': 'secret',
                'GH_TOKEN': 'secret', 'CLAUDE_CONFIG_DIR': '/personal',
                'NODE_EXTRA_CA_CERTS': '/trusted-ca.pem'}), \
                patch.object(cli.shutil, 'which', side_effect=lambda name: '/usr/bin/' + name):
            home = Path(temp)
            env = cli.cli_env(home, home / 'helpers')
            self.assertEqual(env['npm_config_prefix'], str(home / '.local'))
            self.assertEqual(env['NODE_EXTRA_CA_CERTS'], '/trusted-ca.pem')
            for key in ('ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'GH_TOKEN', 'CLAUDE_CONFIG_DIR',
                        'CONTAINERS_STORAGE_CONF', 'DOCKER_HOST'):
                self.assertNotIn(key, env)

    def exercise(self, install_result=(0, 'installed'), create_binary=True, version_result=(0, '1.2.3')):
        commands = []
        revision = json.loads((ROOT / 'sandbox/enclave/runtime-lock.json').read_text())['revision']

        def fake_run(command, cwd, env, timeout):
            commands.append(command)
            home = Path(env['HOME'])
            if command[0] == 'git':
                if 'checkout' in command:
                    helpers = Path(cwd) / 'runtime-assets/build-scripts/bin'
                    helpers.mkdir(parents=True)
                    for name in ('enclave-agent-npm-install', 'enclave-install-npm-tool'):
                        (helpers / name).write_text('#!/bin/bash\n')
                return 0, revision + '\n' if 'rev-parse' in command else 'git ok'
            if command[0] == 'bash':
                if create_binary:
                    binary = home / '.local/bin/claude'
                    binary.parent.mkdir(parents=True)
                    binary.write_text('#!/bin/bash\n')
                    binary.chmod(0o755)
                return install_result
            if command[0].endswith('/claude') and '--version' in command:
                return version_result
            return 0, 'Usage: agent [options]'

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(cli, 'run', side_effect=fake_run), \
                patch.object(cli.shutil, 'which', side_effect=lambda name: '/usr/bin/' + name):
            output = Path(temp)
            success = cli.exercise('claude', output, 1)
            report = ET.parse(output / 'junit.xml').getroot()
            return success, report, commands

    def test_success_requires_fresh_install_and_actual_cli_invocations(self):
        success, report, commands = self.exercise()
        self.assertTrue(success)
        self.assertEqual(report.get('failures'), '0')
        self.assertTrue(any(command[0] == 'bash' and command[1].endswith('/tools/claude/install.sh')
                            for command in commands))
        starts = [command for command in commands if command[0].endswith('/.local/bin/claude')]
        self.assertEqual([command[1:] for command in starts], [['--version'], ['--help']])

    def test_failed_install_skips_cli_start_and_reports_failure(self):
        success, report, _ = self.exercise(install_result=(1, 'download failed'))
        self.assertFalse(success)
        self.assertEqual(report.get('failures'), '1')
        self.assertEqual(report.get('skipped'), '2')

    def test_exit_zero_without_new_binary_cannot_use_preinstalled_cli(self):
        success, report, _ = self.exercise(create_binary=False)
        self.assertFalse(success)
        self.assertIn('fresh home', report.find('testcase/failure').get('message'))

    def test_failed_version_does_not_skip_help(self):
        success, report, commands = self.exercise(version_result=(1, 'start failed'))
        self.assertFalse(success)
        self.assertEqual(report.get('failures'), '1')
        self.assertEqual(report.get('skipped'), '0')
        self.assertEqual(commands[-1][1:], ['--help'])

    def test_opencode_uses_the_repository_v2_override(self):
        self.assertEqual(cli.installer_path('opencode', Path('/upstream')),
                         ROOT / 'sandbox/enclave/opencode/install.sh')
