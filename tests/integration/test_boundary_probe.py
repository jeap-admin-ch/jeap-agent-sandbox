import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('boundary_probe', Path(__file__).parent / 'fixture/boundary_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class NetworkBoundaryTest(unittest.TestCase):
    def test_denial_requires_explicit_policy_response(self):
        allowed = subprocess.CompletedProcess([], 0, 'ok', '')
        for code, error in [(0, ''), (28, 'Operation timed out'), (6, 'Could not resolve host')]:
            with self.subTest(code=code), patch.object(probe.subprocess, 'run', side_effect=[
                    allowed, subprocess.CompletedProcess([], code, '', error)]):
                with self.assertRaisesRegex(AssertionError, 'explicit HTTP 403'):
                    probe.network()

    def test_allowed_endpoint_must_work(self):
        with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 22, '', '403')):
            with self.assertRaisesRegex(AssertionError, 'Allowed Maven'):
                probe.network()

    def test_explicit_gateway_denial_passes(self):
        with patch.object(probe.subprocess, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, 'ok', ''),
                subprocess.CompletedProcess([], 22, '', 'HTTP error 403')]):
            probe.network()
