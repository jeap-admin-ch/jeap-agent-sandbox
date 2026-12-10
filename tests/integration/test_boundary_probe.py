import importlib.util
from pathlib import Path
import socket
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('boundary_probe', Path(__file__).parent / 'fixture/boundary_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class NetworkBoundaryTest(unittest.TestCase):
    def test_temporary_dns_failure_is_not_policy_denial(self):
        with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'ok', '')):
            with patch.object(probe.socket, 'getaddrinfo', side_effect=socket.gaierror(socket.EAI_AGAIN, 'temporary')):
                with self.assertRaisesRegex(AssertionError, 'temporary DNS failure'):
                    probe.network()

    def test_resolved_forbidden_name_fails(self):
        with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'ok', '')):
            with patch.object(probe.socket, 'getaddrinfo', return_value=[('resolved',)]):
                with self.assertRaisesRegex(AssertionError, 'was resolved'):
                    probe.network()

    def test_allowed_endpoint_must_work(self):
        with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 22, '', '403')):
            with self.assertRaisesRegex(AssertionError, 'Allowed Maven'):
                probe.network()

    def test_name_denial_with_working_positive_control_passes(self):
        with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'ok', '')):
            with patch.object(probe.socket, 'getaddrinfo', side_effect=socket.gaierror(socket.EAI_NONAME, 'not known')):
                probe.network()
