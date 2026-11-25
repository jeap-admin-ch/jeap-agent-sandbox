import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import docker_build
import native
from config_io import read_config


class RuntimeTrust(unittest.TestCase):
    def test_explicit_ca_is_mounted_without_proxy_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            ca = Path(directory) / 'custom, ca.pem'
            ca.write_text('certificate fixture')
            for operation in ('run', 'create'):
                for image, destination in (('enclave-gateway-test:latest', '/run/jeap-gateway-ca.crt'),
                                           ('enclave-codex:test', '/run/jeap-host-ca.crt')):
                    with self.subTest(operation=operation, image=image), \
                            patch.dict(os.environ, {'JEAP_HOST_CA_BUNDLE': str(ca)}, clear=True), \
                            patch.object(sys, 'argv', ['adapter', 'podman', operation, image]), \
                            patch.object(docker_build.foreground, 'call', return_value=0) as run:
                        docker_build.main()
                    args = run.call_args.args[0]
                    mounts = [next(csv.reader([args[i+1]])) for i, arg in enumerate(args) if arg == '--mount']
                    self.assertEqual(len(mounts), 1)
                    self.assertIn('src=' + str(ca), mounts[0])
                    self.assertIn('dst=' + destination, mounts[0])
                    self.assertIn('readonly', mounts[0])
                    self.assertFalse(any('JEAP_GATEWAY_ROUTES=' in arg or 'JEAP_DIRECT_ENDPOINTS=' in arg for arg in args))
                    if image.startswith('enclave-gateway'):
                        self.assertIn('SSL_CERT_FILE=' + destination, args)

    def test_gateway_cache_identity_changes_for_proxy_credential_protocol(self):
        # Inspection, build and run must all use the same new image identity,
        # including when the runtime elects not to rebuild an existing image.
        for operation in ('image', 'build', 'run'):
            args = ['inspect', 'enclave-gateway-test:latest'] if operation == 'image' else ['enclave-gateway-test:latest']
            with tempfile.TemporaryDirectory() as directory:
                routes = Path(directory) / 'routes.json'
                routes.write_text(json.dumps({'ProxyIP': '127.0.0.1', 'ProxyPort': 8080, 'Direct': []}))
                with patch.dict(os.environ, {'JEAP_GATEWAY_ROUTES': str(routes)}, clear=True), \
                        patch.object(sys, 'argv', ['adapter', 'podman', operation, *args]), \
                        patch.object(docker_build, 'ca_mount', return_value='fixture'), \
                        patch.object(docker_build.foreground, 'call', return_value=0) as run:
                    docker_build.main()
                self.assertIn('enclave-gateway-test:gateway-v6', run.call_args.args[0])
                self.assertNotIn('enclave-gateway-test:gateway-v5', run.call_args.args[0])


class TomlAuthCleanup(unittest.TestCase):
    def test_multiline_instructions_and_array_examples_survive_exactly(self):
        for quote in ('"""', "'''"):
            for container in ('direct', 'array'):
                for actual in ('', 'forced_login_method = "chatgpt"\n'):
                    with self.subTest(quote=quote, container=container, actual=bool(actual)), tempfile.TemporaryDirectory() as directory:
                        example = quote + '\nforced_login_method = "chatgpt"\n[example]\ncli_auth_credentials_store = "file"\n' + quote
                        value = example if container == 'direct' else '[\n' + example + '\n]'
                        instructions = 'developer_instructions = ' + value + '\n'
                        original = instructions + actual + '# Keep comment\nmodel = "m"\n[profiles.test]\nforced_login_method = "chatgpt"\n'
                        path = Path(directory) / 'tools/codex/config.toml'
                        path.parent.mkdir(parents=True)
                        path.write_text(original)
                        before = read_config(path, toml=True)
                        native.remove_legacy_codex_auth_defaults(Path(directory))
                        self.assertEqual(path.read_text(), original.replace(instructions + actual, instructions, 1))
                        after = read_config(path, toml=True)
                        self.assertEqual(after['developer_instructions'], before['developer_instructions'])
                        self.assertEqual(after['profiles'], before['profiles'])
                        self.assertNotIn('forced_login_method', after)
