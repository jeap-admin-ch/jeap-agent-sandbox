import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('session_engine', Path(__file__).parent / 'nested-podman/session.py')
session = importlib.util.module_from_spec(spec)
spec.loader.exec_module(session)


class RelayShutdown(unittest.TestCase):
    def test_expected_socket_close_is_quiet_but_live_failures_are_reported(self):
        for closing in (True, False):
            engine = session.SessionEngine(1000, 1000)
            if closing:
                engine.closed.set()
            client = Mock()
            output = io.StringIO()
            with patch.object(engine, 'activate', side_effect=OSError('closed socket')), patch('sys.stderr', output):
                engine.forward(client)
            self.assertEqual(bool(output.getvalue()), not closing)
            client.close.assert_called_once_with()


class RelayHalfClose(unittest.TestCase):
    def test_client_stdin_eof_keeps_upstream_output_flowing(self):
        import socket
        import threading
        client, client_peer = socket.socketpair()
        upstream, upstream_peer = socket.socketpair()
        engine = session.SessionEngine(1000, 1000)
        with patch.object(engine, 'activate', return_value=upstream):
            relay = threading.Thread(target=engine.forward, args=(client_peer,))
            relay.start()
            client.sendall(b'stdin')
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(upstream_peer.recv(16), b'stdin')
            self.assertEqual(upstream_peer.recv(16), b'')
            upstream_peer.sendall(b'output')
            upstream_peer.close()
            received = b''
            while chunk := client.recv(16):
                received += chunk
            relay.join(timeout=5)
        client.close()
        self.assertEqual(received, b'output')
        self.assertFalse(relay.is_alive())


class DirectRegistryTrust(unittest.TestCase):
    def test_host_ca_is_trusted_only_for_validated_direct_endpoints(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / 'host-ca.crt'
            bundle.write_text('host ca')
            certs = Path(directory) / 'certs.d'
            with patch.dict(os.environ, JEAP_DIRECT_ENDPOINTS='repo.example:8444'):
                session.trust_direct_endpoints(certs, bundle)
            self.assertEqual((certs / 'repo.example:8444/ca.crt').read_text(), 'host ca')
            for endpoint in ('../escape:1', 'repo.example/x:1', 'repo.example', 'repo.example:0',
                             'repo.example:99999'):
                with patch.dict(os.environ, JEAP_DIRECT_ENDPOINTS=endpoint), self.assertRaises(ValueError):
                    session.trust_direct_endpoints(Path(directory) / 'other', bundle)
