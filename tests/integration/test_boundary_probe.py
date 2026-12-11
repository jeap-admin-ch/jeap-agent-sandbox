import importlib.util
import errno
from pathlib import Path
import socket
import subprocess
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('boundary_probe', Path(__file__).parent / 'fixture/boundary_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
runner_spec = importlib.util.spec_from_file_location(
    'nested_podman_runner', Path(__file__).resolve().parents[2] / 'sandbox/enclave/nested-podman/runner.py')
runner = importlib.util.module_from_spec(runner_spec)
runner_spec.loader.exec_module(runner)


class FileBoundaryTest(unittest.TestCase):
    STATUS = 'CapEff: 0\nCapBnd: 0\nNoNewPrivs: 1\nSeccomp: 2\n'

    def files(self, label):
        with patch.object(probe.os, 'getuid', return_value=1000), \
                patch.object(Path, 'read_text', side_effect=[self.STATUS, label + '\n']), \
                patch.object(Path, 'exists', return_value=False), \
                patch.object(Path, 'is_file', return_value=True), \
                patch.object(Path, 'open', side_effect=PermissionError(errno.EACCES, 'denied')), \
                patch.object(Path, 'iterdir', side_effect=FileNotFoundError()):
            probe.files('/host-sentinel')

    def test_missing_private_runtime_has_a_clear_assertion(self):
        with self.assertRaisesRegex(AssertionError, 'Private engine runtime is missing'):
            self.files('jeap-agent-engine (enforce)')

    def test_apparmor_profile_must_enforce(self):
        for label in ('jeap-agent-engine (enforce)', 'jeap-agent-engine//&unconfined (enforce)'):
            with self.subTest(label=label), self.assertRaisesRegex(AssertionError, 'runtime is missing'):
                self.files(label)
        for label in ('jeap-agent-engine (complain)', 'jeap-agent-engine//&unconfined (complain)', 'unconfined'):
            with self.subTest(label=label), self.assertRaisesRegex(AssertionError, 'enforcing sandbox AppArmor'):
                self.files(label)

    def test_probe_accepts_exactly_the_labels_of_the_engine_preflight(self):
        self.assertEqual(probe.ENGINE_PROFILE_LABELS, runner.ENGINE_PROFILE_LABELS)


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
        results = [subprocess.CompletedProcess([], 0, 'ok', ''),
                   subprocess.CompletedProcess([], 35, '\nJEAP_HTTP_STATUS:000', 'TLS rejected'),
                   subprocess.CompletedProcess([], 35, '\nJEAP_HTTP_STATUS:000', 'TLS rejected')]
        with patch.object(probe.subprocess, 'run', side_effect=results) as run:
            with patch.object(probe.socket, 'getaddrinfo', side_effect=socket.gaierror(socket.EAI_NONAME, 'not known')):
                with patch.object(probe.socket, 'create_connection', side_effect=socket.timeout()) as connect:
                    probe.network()
                self.assertEqual([call.args for call in connect.call_args_list],
                                 [(('1.1.1.1', 853),), (('2606:4700:4700::1111', 853),)])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertNotIn('--insecure', commands[0])
        for command in commands:
            self.assertEqual(command[:4], ['curl', '--disable', '--noproxy', '*'])
        for command in commands[1:]:
            self.assertIn('--insecure', command)
        self.assertEqual(commands[1][-1], 'https://1.1.1.1/cdn-cgi/trace')
        self.assertIn('one.one.one.one:443:1.1.1.1', commands[2])

    def test_https_accepts_tls_rejection_or_explicit_gateway_denial(self):
        for code, output in [(35, '\nJEAP_HTTP_STATUS:000'),
                             (56, '\nJEAP_HTTP_STATUS:000'),
                             (0, 'Domain not in allowlist\n\nJEAP_HTTP_STATUS:403')]:
            with self.subTest(code=code, output=output), \
                    patch.object(probe.subprocess, 'run',
                                 return_value=subprocess.CompletedProcess([], code, output, '')):
                probe.https_denied('https://1.1.1.1/cdn-cgi/trace')

    def test_https_rejects_success_redirects_and_unrelated_failures(self):
        for code, output in [(0, 'ok\nJEAP_HTTP_STATUS:200'),
                             (0, '\nJEAP_HTTP_STATUS:301'),
                             (0, 'unrelated denial\nJEAP_HTTP_STATUS:403'),
                             (0, '\nJEAP_HTTP_STATUS:500'),
                             (28, '\nJEAP_HTTP_STATUS:000'),
                             (60, '\nJEAP_HTTP_STATUS:000'),
                             (6, '\nJEAP_HTTP_STATUS:000'),
                             (7, '\nJEAP_HTTP_STATUS:000'),
                             (35, 'unexpected response\nJEAP_HTTP_STATUS:000'),
                             (0, '')]:
            with self.subTest(code=code, output=output), \
                    patch.object(probe.subprocess, 'run',
                                 return_value=subprocess.CompletedProcess([], code, output, '')):
                with self.assertRaises(AssertionError):
                    probe.https_denied('https://1.1.1.1/cdn-cgi/trace')

    def test_public_endpoint_body_fails_even_after_receive_error(self):
        for field in ('ip', 'colo'):
            with self.subTest(field=field), \
                    patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess(
                        [], 56, field + '=test\nJEAP_HTTP_STATUS:000', 'receive error')):
                with self.assertRaisesRegex(AssertionError, 'Public endpoint response'):
                    probe.https_denied('https://1.1.1.1/cdn-cgi/trace')

    def test_direct_ip_connection_must_be_blocked(self):
        with patch.object(probe.socket, 'create_connection') as connect:
            with self.assertRaisesRegex(AssertionError, 'bypassed the gateway'):
                probe.direct_port_denied()
            connect.return_value.close.assert_called_once()

    def test_direct_ip_failure_must_be_routing_or_permission_related(self):
        for code in (errno.EACCES, errno.EPERM, errno.ENETUNREACH, errno.EHOSTUNREACH):
            with self.subTest(code=code), \
                    patch.object(probe.socket, 'create_connection', side_effect=OSError(code, 'blocked')):
                probe.direct_port_denied()
        with patch.object(probe.socket, 'create_connection',
                          side_effect=OSError(errno.ECONNREFUSED, 'endpoint refused')):
            with self.assertRaisesRegex(AssertionError, 'Unexpected direct-IP'):
                probe.direct_port_denied()

    def test_direct_ipv6_connection_must_be_blocked(self):
        def connect(address, timeout):
            if ':' in address[0]:
                return connection
            raise socket.timeout()
        connection = Mock()
        with patch.object(probe.socket, 'create_connection', side_effect=connect):
            with self.assertRaisesRegex(AssertionError, 'bypassed the gateway: 2606:4700:4700::1111'):
                probe.direct_port_denied()
        connection.close.assert_called_once()

    def test_missing_ipv6_counts_as_blocked_only_for_ipv6(self):
        for code in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
            def connect(address, timeout):
                raise socket.timeout() if ':' not in address[0] else OSError(code, 'no IPv6')
            with self.subTest(code=code), patch.object(probe.socket, 'create_connection', side_effect=connect):
                probe.direct_port_denied()
            with self.subTest(code=code, family='IPv4'), \
                    patch.object(probe.socket, 'create_connection', side_effect=OSError(code, 'unexpected')):
                with self.assertRaisesRegex(AssertionError, 'Unexpected direct-IP connection failure: 1.1.1.1'):
                    probe.direct_port_denied()
