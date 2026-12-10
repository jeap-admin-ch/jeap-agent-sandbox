import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('cli_probe', Path(__file__).parent / 'fixture/cli_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class CliProbeTest(unittest.TestCase):
    def check(self, option, result):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(probe.subprocess, 'run', return_value=result) as run, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = probe.check_cli('codex', option)
        run.assert_called_once_with(['codex', option], capture_output=True, text=True, timeout=120)
        return code, stdout.getvalue()

    def test_empty_or_invalid_version_output_fails_even_with_successful_exit(self):
        for output in ('', 'Agent started'):
            with self.subTest(output=output):
                code, log = self.check('--version', subprocess.CompletedProcess([], 0, output, ''))
                self.assertEqual(code, 1)
                self.assertNotIn('JEAP_AGENT_VERSION_OK', log)

    def test_version_can_be_printed_to_stdout_or_stderr(self):
        for stdout, stderr in [('codex 1.2.3', ''), ('', 'codex 1.2.3')]:
            with self.subTest(stdout=stdout, stderr=stderr):
                code, log = self.check('--version', subprocess.CompletedProcess([], 0, stdout, stderr))
                self.assertEqual(code, 0)
                self.assertIn('\nJEAP_AGENT_VERSION_OK\n', log)

    def test_nonzero_exit_fails_despite_valid_version(self):
        code, log = self.check('--version', subprocess.CompletedProcess([], 7, 'codex 1.2.3', 'failed'))
        self.assertEqual(code, 1)
        self.assertNotIn('JEAP_AGENT_VERSION_OK', log)

    def test_help_requires_actual_help_output(self):
        for output, expected in [('', 1), ('1.2.3', 1), ('Usage: codex [OPTIONS]', 0)]:
            with self.subTest(output=output):
                code, log = self.check('--help', subprocess.CompletedProcess([], 0, output, ''))
                self.assertEqual(code, expected)
                self.assertEqual('JEAP_AGENT_HELP_OK' in log, expected == 0)
