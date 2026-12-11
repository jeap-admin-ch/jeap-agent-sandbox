import json
import io
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import podman_container_probe as probe
sys.path.pop(0)


class ProbeTest(unittest.TestCase):
    def exercise(self, engine_ready=True, profile_ready=True, cleanup_fails=False, devices_ready=True):
        commands = []

        def fake_run(command, cwd, env, timeout):
            commands.append(command)
            if command[:2] == ['podman', 'info']:
                if not engine_ready:
                    return 125, 'cannot clone: Operation not permitted'
                return 0, json.dumps({'version': {'Version': '5.8.10'}, 'host': {
                    'security': {'rootless': True}, 'arch': 'amd64',
                    'networkBackend': 'netavark', 'networkBackendInfo': {'version': '1.17.2'},
                    'idMappings': {'uidmap': [{'size': 131073}], 'gidmap': [{'size': 131073}]}}})
            if command[0] == 'aa-exec' and not profile_ready:
                return 1, 'profile does not exist'
            return 0, 'ok'

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'home'
            base.mkdir()
            with patch.object(probe, 'run', side_effect=fake_run), \
                    patch.object(probe.tempfile, 'mkdtemp', return_value=str(base)), \
                    patch.object(probe.os, 'getuid', return_value=6488), \
                    patch.object(probe.os, 'access', return_value=True), \
                    patch.object(Path, 'is_char_device', return_value=devices_ready), \
                    patch.object(probe, 'remove_private_storage',
                                 side_effect=subprocess.CalledProcessError(1, 'podman') if cleanup_fails else None):
                success = probe.exercise(Path(directory) / 'report')
            report = ET.parse(Path(directory) / 'report/junit.xml').getroot()
            self.assertFalse(base.exists(), 'Cleanup must attempt temporary directory removal')
            self.summary = (Path(directory) / 'report/summary.txt').read_text()
        return success, report, commands

    def test_complete_probe_runs_an_inner_container(self):
        success, report, commands = self.exercise()
        self.assertTrue(success)
        self.assertEqual(report.get('failures'), '0')
        self.assertTrue(any(command[:2] == ['podman', 'run'] for command in commands))
        image = next(command for command in commands if command[:2] == ['podman', 'run'])[-3]
        self.assertRegex(image, r'^docker.io/library/alpine:3\.22@sha256:[0-9a-f]{64}$')

    def test_case_stderr_preserves_existing_command_log(self):
        def fail_info(command, cwd, env, timeout):
            if command[:2] == ['podman', 'info']:
                (output / 'podman-info.log').write_text('original command output')
                raise subprocess.CalledProcessError(1, command, stderr=b'additional diagnostic')
            return 0, 'ok'

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'reports'
            with patch.object(probe, 'run', side_effect=fail_info), \
                    patch.object(probe, 'remove_private_storage'):
                self.assertFalse(probe.exercise(output))
            self.assertEqual((output / 'podman-info.log').read_text(),
                             'original command output\nadditional diagnostic')

    def test_namespace_failure_is_reported_and_inner_container_skipped(self):
        console = io.StringIO()
        with redirect_stdout(console):
            success, report, commands = self.exercise(engine_ready=False)
        self.assertIn('cannot clone: Operation not permitted', console.getvalue())
        self.assertFalse(success)
        self.assertEqual(report.get('failures'), '1')
        self.assertEqual(report.get('skipped'), '1')
        self.assertFalse(any(command[:2] == ['podman', 'run'] for command in commands))

    def test_missing_profile_prevents_success_without_loading_host_profiles(self):
        console = io.StringIO()
        with redirect_stdout(console):
            success, report, commands = self.exercise(profile_ready=False)
        self.assertIn('profile does not exist', console.getvalue())
        self.assertFalse(success)
        self.assertEqual(report.find('testcase/failure').get('message'), 'apparmor: exit 1; see apparmor.log')
        self.assertFalse(any('apparmor_parser' in arg for command in commands for arg in command))
        self.assertFalse(any(command[:2] == ['podman', 'run'] for command in commands))
        self.assertEqual(report.get('skipped'), '1')
        self.assertIn('apparmor: FAIL', self.summary)
        self.assertIn('ask the node administrator', self.summary)

    def test_missing_devices_skip_container_but_collect_other_diagnostics(self):
        success, report, commands = self.exercise(devices_ready=False)
        self.assertFalse(success)
        self.assertEqual(report.get('failures'), '1')
        self.assertEqual(report.get('skipped'), '1')
        self.assertFalse(any(command[:2] == ['podman', 'run'] for command in commands))
        self.assertTrue(any(command[:2] == ['podman', 'info'] for command in commands))
        self.assertTrue(any(command[0] == 'aa-exec' for command in commands))
        self.assertIn('devices: FAIL', self.summary)
        self.assertIn('apparmor: PASS', self.summary)

    def test_cleanup_failure_still_writes_junit(self):
        success, report, _ = self.exercise(cleanup_fails=True)
        self.assertFalse(success)
        self.assertEqual(report.get('failures'), '1')
