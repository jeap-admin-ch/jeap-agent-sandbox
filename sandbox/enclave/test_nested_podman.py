import contextlib
import errno
import http.client
import importlib.util
import io
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

SPEC = importlib.util.spec_from_file_location('nested_podman_runner',
    Path(__file__).parent / 'nested-podman/runner.py')
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
SESSION_SPEC = importlib.util.spec_from_file_location('nested_podman_session',
    Path(__file__).parent / 'nested-podman/session.py')
session = importlib.util.module_from_spec(SESSION_SPEC)
SESSION_SPEC.loader.exec_module(session)


class NestedPodman(unittest.TestCase):
    def test_refuses_root_external_sockets_and_relaxed_boundary(self):
        status = {'CapEff': '0000000000000000', 'NoNewPrivs': '1', 'Seccomp': '2'}
        runner.check_boundary(1000, True, status, [False])
        for uid, container, fields, sockets in (
            (0, True, status, [False]), (1000, False, status, [False]),
            (1000, True, status, [True]),
            (1000, True, dict(status, CapEff='200000'), [False]),
            (1000, True, dict(status, NoNewPrivs='0'), [False]),
            (1000, True, dict(status, Seccomp='0'), [False]),
        ):
            with self.subTest(uid=uid, container=container, fields=fields, sockets=sockets):
                with self.assertRaises(runner.Blocked):
                    runner.check_boundary(uid, container, fields, sockets)

    def test_namespace_failure_never_starts_engine_or_tests(self):
        with patch.object(runner, 'preflight', side_effect=runner.Blocked('User namespaces are blocked')), \
                patch.object(runner, 'Engine') as engine:
            with self.assertRaisesRegex(runner.Blocked, 'namespaces'):
                runner.main(['run', '--', 'mvn', 'verify'])
            engine.assert_not_called()

    def test_unshare_failure_is_reported_without_fallback(self):
        status = 'CapEff:\t0000000000000000\nNoNewPrivs:\t1\nSeccomp:\t2\n'
        def exists(path):
            return str(path) == '/.dockerenv'
        with patch.object(runner.os, 'geteuid', return_value=1000), \
                patch.object(Path, 'exists', exists), patch.object(Path, 'read_text', return_value=status), \
                patch.object(runner.shutil, 'which', return_value='/usr/bin/unshare'), \
                patch.object(runner.subprocess, 'run', return_value=subprocess.CompletedProcess(
                    [], 1, '', 'unshare: Operation not permitted')) as call:
            with self.assertRaisesRegex(runner.Blocked, 'No security settings were changed'):
                runner.preflight()
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args[0], ['unshare', '--user', '--map-root-user', 'true'])

    def test_private_engine_requires_enforcing_profile_including_stacked_label(self):
        status = 'CapEff:\t0000000000000000\nNoNewPrivs:\t1\nSeccomp:\t2\n'
        def exists(path):
            return str(path) == '/.dockerenv'
        for label, accepted in (('jeap-agent-engine (enforce)', True),
                                ('jeap-agent-engine//&unconfined (enforce)', True),
                                ('jeap-agent-engine (complain)', False),
                                ('jeap-agent-engine//&unconfined (complain)', False),
                                ('unconfined', False)):
            with self.subTest(label=label), patch.object(runner.os, 'geteuid', return_value=1000), \
                    patch.dict(runner.os.environ, {'DOCKER_HOST': 'unix:///tmp/jeap-nested-engine/client.sock'}), \
                    patch.object(Path, 'exists', exists), \
                    patch.object(Path, 'read_text', side_effect=[status, label + '\n']):
                if accepted:
                    self.assertEqual(runner.preflight()['Seccomp'], '2')
                else:
                    with self.assertRaisesRegex(runner.Blocked, 'not enforcing'):
                        runner.preflight()
            with self.subTest(label=label, component='session'), \
                    patch.object(session.os, 'getuid', return_value=0), \
                    patch.object(Path, 'read_text', side_effect=[status, label + '\n']):
                if accepted:
                    session.check_security_prerequisites()
                else:
                    with self.assertRaisesRegex(ValueError, 'security prerequisites'):
                        session.check_security_prerequisites()
        self.assertEqual(session.ENGINE_PROFILE_LABELS, runner.ENGINE_PROFILE_LABELS)

    def test_test_process_can_only_select_private_endpoint(self):
        root = Path('/tmp/private-test-engine')
        env = runner.engine_environment(root, {
            'PATH': '/usr/bin', 'DOCKER_HOST': 'tcp://host:2375', 'CONTAINER_HOST': 'ssh://host',
            'DOCKER_CONTEXT': 'host', 'CONTAINERS_CONF_OVERRIDE': '/host/conf',
            '_CONTAINERS_USERNS_CONFIGURED': '1', 'TESTCONTAINERS_HOST_OVERRIDE': 'host'})
        self.assertNotIn('CONTAINER_HOST', env)
        self.assertNotIn('DOCKER_CONTEXT', env)
        self.assertNotIn('CONTAINERS_CONF_OVERRIDE', env)
        self.assertNotIn('_CONTAINERS_USERNS_CONFIGURED', env)
        child = runner.test_environment(env, root / 'runtime/podman.sock')
        self.assertEqual(child['DOCKER_HOST'], 'unix:///tmp/private-test-engine/runtime/podman.sock')
        self.assertEqual(child['TESTCONTAINERS_HOST_OVERRIDE'], '127.0.0.1')
        self.assertEqual(child['TESTCONTAINERS_RYUK_DISABLED'], 'true')
        self.assertEqual(child['CONTAINERS_STORAGE_CONF'], str(root / 'storage.conf'))

    def test_engine_checks_actual_private_rootless_store_before_api_start(self):
        engine = runner.Engine()
        data = {'host': {'security': {'rootless': True}},
                'store': {'graphRoot': '/other/store', 'graphDriverName': 'vfs'}}
        try:
            with patch.object(engine, 'call', return_value=subprocess.CompletedProcess([], 0, json.dumps(data), '')), \
                    patch.object(runner.subprocess, 'Popen') as popen:
                with self.assertRaisesRegex(runner.Blocked, 'private rootless VFS'):
                    engine.start()
                popen.assert_not_called()
            self.assertFalse(engine.verified)
        finally:
            engine.close()

    def test_session_refuses_vfs_before_serving_clients(self):
        engine = session.SessionEngine(1000, 1000)
        info = {'host': {'security': {'rootless': True}},
                'store': {'graphRoot': str(session.ROOT / 'store'), 'graphDriverName': 'vfs'}}
        with patch.object(Path, 'is_char_device', return_value=True), patch.object(Path, 'open') as device_open, \
                patch.object(session.os, 'access', return_value=True), \
                patch.object(subprocess, 'check_output', return_value=json.dumps(info)) as probe, \
                patch.object(subprocess, 'Popen') as service:
            with self.assertRaisesRegex(ValueError, 'Unexpected engine storage'):
                engine.activate()
            device_open.assert_called_once_with('r+b', buffering=0)
            device_open.return_value.close.assert_called_once_with()
            self.assertIn('--storage-driver=overlay', probe.call_args.args[0])
            self.assertIn('--storage-opt=overlay.mount_program=/usr/bin/fuse-overlayfs', probe.call_args.args[0])
            service.assert_not_called()

    def test_session_reports_missing_overlay_prerequisites_before_probing_engine(self):
        cases = [
            ('no device', False, None, True, 'requires /dev/fuse inside the session'),
            ('device not accessible', True, PermissionError(13, 'Permission denied'), True, 'cannot open /dev/fuse'),
            ('no helper', True, None, False, 'Rebuild the sandbox image'),
        ]
        for name, device, open_error, helper, message in cases:
            with self.subTest(name), patch.object(Path, 'is_char_device', return_value=device), \
                    patch.object(Path, 'open', side_effect=open_error), patch.object(session.os, 'access', return_value=helper), \
                    patch.object(subprocess, 'check_output') as probe, patch.object(subprocess, 'Popen') as service:
                with self.assertRaisesRegex(RuntimeError, message):
                    session.SessionEngine(1000, 1000).activate()
                probe.assert_not_called()
                service.assert_not_called()

    def test_transient_fuse_failure_is_retried(self):
        engine = session.SessionEngine(1000, 1000)
        failure = OSError(errno.EMFILE, 'Too many open files')
        with patch.object(Path, 'is_char_device', return_value=True), \
                patch.object(Path, 'open', side_effect=[failure, Mock()]), \
                patch.object(session.os, 'access', return_value=True), \
                patch.object(subprocess, 'check_output', side_effect=subprocess.TimeoutExpired('info', 20)) as info:
            with self.assertRaises(OSError) as first:
                engine.activate()
            self.assertEqual(first.exception.errno, errno.EMFILE)
            with self.assertRaises(subprocess.TimeoutExpired):
                engine.activate()
            info.assert_called_once()

    def test_legacy_readiness_retries_json_error(self):
        with patch.object(runner.http.client, 'HTTPConnection') as connection, patch.object(socket, 'socket'):
            response = connection.return_value.getresponse.return_value
            response.status = 500
            response.read.return_value = b'{"message":"starting"}'
            self.assertFalse(runner.api_ready('/legacy.sock'))
            response.status = 200
            response.read.return_value = b'OK'
            self.assertTrue(runner.api_ready('/legacy.sock'))

    def test_session_reports_missing_fuse_once_without_rechecking(self):
        engine = session.SessionEngine(1000, 1000)
        stderr = io.StringIO()
        with patch.object(Path, 'is_char_device', return_value=False) as device, \
                patch.object(subprocess, 'check_output') as probe, patch.object(session.sys, 'stderr', stderr):
            for _ in range(3):
                server, client = socket.socketpair()
                client.close()
                engine.forward(server)
        device.assert_called_once()
        probe.assert_not_called()
        self.assertEqual(stderr.getvalue().count('requires /dev/fuse'), 1)
        self.assertIn('jeap-agent-sandbox doctor', stderr.getvalue())

    def test_runner_shows_supervisor_prerequisite_error(self):
        engine = session.SessionEngine(1000, 1000)
        with tempfile.TemporaryDirectory() as temporary:
            endpoint = Path(temporary) / 'client.sock'
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(endpoint))
            listener.listen()
            with listener, patch.object(Path, 'open', side_effect=PermissionError(13, 'Permission denied')), \
                    patch.object(Path, 'is_char_device', return_value=True), \
                    patch.object(session.sys, 'stderr', io.StringIO()):
                server = threading.Thread(target=lambda: engine.forward(listener.accept()[0]))
                server.start()
                with self.assertRaisesRegex(runner.Blocked, 'cannot open /dev/fuse.*jeap-agent-sandbox doctor'):
                    runner.api_ready(endpoint, supervised=True)
                server.join(5)

    def test_supervised_runner_reports_missing_fuse_without_waiting(self):
        with patch.object(runner, 'preflight', return_value={}), \
                patch.dict(runner.os.environ, {'DOCKER_HOST': 'unix:///tmp/jeap-nested-engine/client.sock'}), \
                patch.object(Path, 'is_char_device', return_value=False), \
                patch.object(runner, 'api_ready') as ready:
            with self.assertRaisesRegex(runner.Blocked, 'jeap-agent-sandbox doctor'):
                runner.main(['doctor'])
        ready.assert_not_called()

    def test_failed_test_still_cleans_engine_and_returns_exit_code(self):
        engine = Mock()
        with patch.object(runner, 'preflight', return_value={}), \
                patch.object(runner, 'Engine', return_value=engine), \
                patch.object(runner, 'run_command', return_value=7) as run:
            self.assertEqual(runner.main(['run', '--', 'mvn', 'verify']), 7)
            run.assert_called_once_with(engine, ['mvn', 'verify'])
            engine.close.assert_called_once()

    def test_api_failure_still_cleans_engine(self):
        engine = Mock()
        engine.start.side_effect = runner.Blocked('API unavailable')
        with patch.object(runner, 'preflight', return_value={}), \
                patch.object(runner, 'Engine', return_value=engine):
            with self.assertRaisesRegex(runner.Blocked, 'API unavailable'):
                runner.main(['doctor'])
            engine.close.assert_called_once()

    def test_cleanup_only_resets_verified_private_engine(self):
        engine = runner.Engine()
        engine.verified = True
        with patch.object(engine, 'call', return_value=subprocess.CompletedProcess([], 0, '', '')) as call:
            engine.close()
            call.assert_called_once_with('system', 'reset', '--force', timeout=60)
        self.assertFalse(engine.root.exists())

    def test_cleanup_failure_is_not_reported_as_success(self):
        engine = runner.Engine()
        engine.verified = True
        try:
            with patch.object(engine, 'call', return_value=subprocess.CompletedProcess([], 1, '', 'busy')):
                with self.assertRaisesRegex(runner.Blocked, 'cleanup failed'):
                    engine.close()
            self.assertTrue(engine.root.exists())
        finally:
            engine.verified = False
            engine.close()


class EngineRelay(unittest.TestCase):
    def test_head_error_has_no_response_body(self):
        server, client = socket.socketpair()
        with server, client:
            client.sendall(b'HEAD /_ping HTTP/1.1\r\nHost: localhost\r\n\r\n')
            session.reject(server, 'missing helper')
            with client.makefile('rb') as stream:
                headers, body = stream.read().split(b'\r\n\r\n')
        self.assertIn(b'500 Internal Server Error', headers)
        self.assertEqual(body, b'')

    def test_uploading_http_client_receives_error(self):
        for chunked in (False, True):
            with self.subTest(chunked=chunked):
                server, client = socket.socketpair()
                def serve():
                    with server:
                        session.reject(server, 'missing helper')
                thread = threading.Thread(target=serve)
                thread.start()
                try:
                    client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
                    client.settimeout(5)
                    with contextlib.closing(http.client.HTTPConnection('localhost')) as connection:
                        connection.sock = client
                        data = b'x' * (1024 * 1024)
                        connection.request('POST', '/images/load', [data] if chunked else data, encode_chunked=chunked)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 500)
                        self.assertEqual(json.loads(response.read()), {'message': 'missing helper'})
                finally:
                    client.close()
                    thread.join(5)
                self.assertFalse(thread.is_alive())

    def test_client_reusing_a_connection_closed_by_the_engine_is_not_reported(self):
        client, relay_client = socket.socketpair()
        relay_upstream, engine = socket.socketpair()
        relay = session.SessionEngine(1000, 1000)
        with patch.object(relay, 'activate', return_value=relay_upstream), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            thread = threading.Thread(target=relay.forward, args=(relay_client,))
            thread.start()
            try:
                engine.sendall(b'response')
                engine.close()  # The engine ends the keep-alive connection.
                received = b''
                while True:
                    chunk = client.recv(1024)
                    if not chunk:
                        break
                    received += chunk
                client.sendall(b'next request')  # A pooled client reuses the connection.
                thread.join(10)
            finally:
                client.close()
                thread.join(10)
        self.assertEqual(received, b'response')
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors.getvalue(), '')
