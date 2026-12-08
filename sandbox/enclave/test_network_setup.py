import json
import tempfile
import unittest
from pathlib import Path


class GatewayBuild(unittest.TestCase):
    def test_bind_mount_keeps_commas_in_paths_inside_one_field(self):
        import csv
        import docker_build
        fields = next(csv.reader([docker_build.bind_mount('/tmp/a,b/routes.json', '/run/routes.json')]))
        self.assertEqual(fields, ['type=bind', 'src=/tmp/a,b/routes.json', 'dst=/run/routes.json', 'readonly'])

    def test_enclave_long_file_option_gets_host_ca(self):
        import sys
        from unittest.mock import patch
        import docker_build
        with tempfile.TemporaryDirectory() as directory:
            dockerfile = Path(directory) / 'Dockerfile.gateway'
            dockerfile.write_text('FROM golang AS build\nRUN CGO_ENABLED=0 go build ./cmd/proxy\n'
                                 'FROM alpine\nRUN apk upgrade --no-cache ca-certificates-bundle\n')
            for flag in ('-f', '--file'):
                def inspect(command):
                    self.assertIn('--secret', command)
                    generated = Path(command[command.index(flag) + 1]).read_text()
                    self.assertEqual(generated.count('SSL_CERT_FILE=/run/secrets/jeap-build-ca'), 2)
                    return 0
                with patch.object(sys, 'argv', ['wrapper', '/usr/bin/docker', 'build',
                                               flag, str(dockerfile), directory]),                         patch.object(docker_build.foreground, 'call', side_effect=inspect):
                    self.assertEqual(docker_build.main(), 0)

    def test_direct_ports_extend_native_policy_without_touching_shared_context(self):
        import os
        import sys
        from unittest.mock import patch
        import docker_build
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            policy = base / 'gateway,policy'
            policy.mkdir()
            (policy / 'domains.txt').write_text('repo.example\n')
            (policy / 'dnsmasq.conf').write_text('server=10.0.0.53\nipset=/repo.example/enclave_allowed\n')
            routes = base / 'routes.json'
            routes.write_text(json.dumps(dict(ProxyIP='10.0.0.10', ProxyPort=8080, Direct=['repo.example'],
                                              DirectPorts=['repo.example:8444'])))
            calls = []
            # Paths with commas are CSV-quoted in the mount specification.
            mount = f'type=bind,"source={policy}",target=/etc/enclave-gateway-config,readonly'
            for _ in range(2):
                with patch.object(sys, 'argv', ['wrapper', 'podman', 'run', '--mount', mount,
                                               'enclave-gateway-x:latest']), \
                     patch.dict(os.environ, JEAP_GATEWAY_ROUTES=str(routes), JEAP_NATIVE_POLICY='1',
                                JEAP_GATEWAY_PROXY_USERINFO='user:secret'), \
                     patch.object(docker_build.foreground, 'call', side_effect=lambda c: calls.append(c) or 0):
                    docker_build.main()
            self.assertIn('ipset=/repo.example/enclave_allowed,jeap_port_8444',
                          (policy / 'dnsmasq.conf').read_text().splitlines())
            self.assertIn('JEAP_DIRECT_PORTS=8444', calls[-1])
            # Proxy credentials are forwarded by variable name, never as an argument value.
            self.assertIn('JEAP_GATEWAY_PROXY_USERINFO', calls[-1])
            self.assertFalse(any('secret' in arg for arg in calls[-1]))
            with patch.object(sys, 'argv', ['wrapper', 'podman', 'run', 'enclave-copilot:custom']), \
                 patch.dict(os.environ, JEAP_GATEWAY_ROUTES=str(routes)), \
                 patch.object(docker_build.foreground, 'call', side_effect=lambda c: calls.append(c) or 0):
                docker_build.main()
            self.assertIn('JEAP_DIRECT_ENDPOINTS=repo.example:8444', calls[-1])

            context = base / 'context'
            (context / 'internal/gateway/mitm').mkdir(parents=True)
            proxy = context / 'internal/gateway/mitm/proxy.go'
            proxy.write_text('Proxy:                 nil,\n'
                             'upstream, err := (&net.Dialer{Timeout: 10 * time.Second}).Dial("tcp", upstreamAddr)\n'
                             'func (p *proxy) hostPermitted(host string) bool {\n\t\tend := p.exchanges.begin()\n')
            entry = context / 'gateway-entrypoint.sh'
            entry.write_text('setup() {\n    iptables -A OUTPUT -m set --match-set "$IPSET_NAME" dst -j ACCEPT\n'
                             '\n    proxy_uid=$(id -u "$PROXY_USER")\n}\nobserve() {\n'
                             '        proxy_uid=$(id -u "$PROXY_USER")\n}\n')
            pristine = {path: path.read_text() for path in (proxy, entry)}
            dockerfile = base / 'Dockerfile'
            dockerfile.write_text('FROM golang\nRUN CGO_ENABLED=0 go build ./cmd/proxy\n')
            def inspect(command):
                built = Path(command[-1])
                self.assertNotEqual(built, context)
                script = (built / 'gateway-entrypoint.sh').read_text()
                self.assertEqual(script.count('--uid-owner'), 1)
                self.assertIn('--dport "$jeap_port" -m set --match-set "jeap_port_$jeap_port" dst '
                              '-m set --match-set "$IPSET_NAME" dst -j ACCEPT', script)
                self.assertIn('jeapGatewayDialLocalAware(upstreamAddr)', (built / 'internal/gateway/mitm/proxy.go').read_text())
                return 0
            with patch.object(sys, 'argv', ['wrapper', 'podman', 'build', '-f', str(dockerfile), str(context)]), \
                 patch.dict(os.environ, JEAP_GATEWAY_ROUTES=str(routes)), \
                 patch.object(docker_build.foreground, 'call', side_effect=inspect):
                self.assertEqual(docker_build.main(), 0)
            self.assertEqual({path: path.read_text() for path in (proxy, entry)}, pristine)
            self.assertFalse((context / 'internal/gateway/mitm/gateway_upstream.go').exists())
            proxy.write_text(pristine[proxy] * 2)
            with patch.object(sys, 'argv', ['wrapper', 'podman', 'build', '-f', str(dockerfile), str(context)]), \
                 patch.dict(os.environ, JEAP_GATEWAY_ROUTES=str(routes)), \
                 patch.object(docker_build.foreground, 'call', return_value=0), self.assertRaises(RuntimeError):
                docker_build.main()

class GatewayConfig(unittest.TestCase):
    def test_profile_routes_and_resolvers(self):
        import os
        from unittest.mock import patch
        from network_setup import configure_gateway
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'config/enclave').mkdir(parents=True)
            profile = root / 'profile.json'
            profile.write_text(json.dumps(dict(upstream_proxy_env='TEST_PROXY',
                allow_hosts=['external.example', 'internal.example'], direct_hosts=['internal.example'])))
            original = Path.read_text
            def read(path, *args, **kwargs):
                if str(path) == '/etc/resolv.conf':
                    return 'nameserver 127.0.0.53\nnameserver 10.0.0.53\n'
                return original(path, *args, **kwargs)
            with patch.dict(os.environ, TEST_PROXY='http://proxy.example:8080'),                  patch('network_setup.socket.gethostbyname', return_value='10.0.0.10'),                  patch.object(Path, 'read_text', read):
                env = {}
                configure_gateway(profile, root, env)
            routes = json.loads(Path(env['JEAP_GATEWAY_ROUTES']).read_text())
            self.assertEqual(routes['Proxy'], 'http://10.0.0.10:8080')
            self.assertEqual(routes['Direct'], ['internal.example'])
            policy = json.loads((root / 'config/enclave/network.jsonc').read_text())
            self.assertEqual(policy['advanced']['resolvers'], ['10.0.0.53'])

    def test_proxy_credentials_are_kept_out_of_the_routes_file(self):
        import os
        from unittest.mock import patch
        from network_setup import PROXY_USERINFO, configure_gateway
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'config/enclave').mkdir(parents=True)
            profile = root / 'profile.json'
            profile.write_text(json.dumps(dict(upstream_proxy_env='TEST_PROXY', allow_hosts=['external.example'])))
            with patch.dict(os.environ, TEST_PROXY='http://user%40corp:s%3Acret@proxy.example:8080'), \
                    patch('network_setup.socket.gethostbyname', return_value='10.0.0.10'), \
                    patch('network_setup.host_resolvers', return_value=['10.0.0.53']):
                env = {PROXY_USERINFO: 'stale'}
                configure_gateway(profile, root, env)
            text = Path(env['JEAP_GATEWAY_ROUTES']).read_text()
            self.assertNotIn('cret', text)
            self.assertEqual(json.loads(text)['Proxy'], 'http://10.0.0.10:8080')
            self.assertEqual(env[PROXY_USERINFO], 'user%40corp:s%3Acret')

    def test_resolvers_fall_back_to_systemd_resolved_upstreams(self):
        from network_setup import host_resolvers
        with tempfile.TemporaryDirectory() as directory:
            stub, upstream = Path(directory) / 'stub.conf', Path(directory) / 'upstream.conf'
            stub.write_text('# managed\nnameserver 127.0.0.53\noptions edns0\n')
            upstream.write_text('nameserver fe80::1%eth0\nnameserver 10.0.0.53 # site\nnameserver 10.0.0.53\n')
            self.assertEqual(host_resolvers((stub, upstream)), ['10.0.0.53'])
            with self.assertRaisesRegex(ValueError, 'stub.conf'):
                host_resolvers((stub, Path(directory) / 'missing.conf'))

    def test_direct_ports_only_for_direct_hosts_and_non_reserved_ports(self):
        from network_setup import parse_direct_ports
        hosts = ['repo.example']
        self.assertEqual(parse_direct_ports(['repo.example:8444', 'repo.example:8444'], hosts),
                         [('repo.example', 8444)])
        for value in ('repo.example:443', 'repo.example:0', 'repo.example:x', 'other.example:8444',
                      'Repo.example:8444', 'repo.example'):
            with self.assertRaises(ValueError):
                parse_direct_ports([value], hosts)

    def test_preset_direct_ports_require_proxy_routing(self):
        import native
        with tempfile.TemporaryDirectory() as directory:
            preset = Path(directory) / 'p.json'
            preset.write_text(json.dumps(dict(allow_hosts=['repo.example'], direct_hosts=['repo.example'],
                                              direct_ports=['repo.example:8444'])))
            with self.assertRaises(ValueError):
                native.load_presets(str(preset))

class HostTrustConfiguration(unittest.TestCase):
    def test_explicit_bundle_is_used_for_runtime_mounts_and_build_secret(self):
        import os
        import sys
        import csv
        from unittest.mock import patch
        import docker_build
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = root / 'company, trust.pem'
            bundle.write_text('synthetic certificate fixture')
            dockerfile = root / 'Dockerfile'
            dockerfile.write_text('FROM golang\nRUN CGO_ENABLED=0 go build ./cmd/proxy\n')
            with patch.dict(os.environ, {'JEAP_HOST_CA_BUNDLE': str(bundle)}, clear=True):
                mount = next(csv.reader([docker_build.ca_mount('/run/jeap-host-ca.crt')]))
                self.assertIn('src=' + str(bundle), mount)
                self.assertIn('readonly', mount)
                with patch.object(sys, 'argv', ['adapter', 'podman', 'build', '-f', str(dockerfile), temporary]), \
                        patch.object(docker_build.foreground, 'call', return_value=0) as call:
                    docker_build.main()
                command = call.call_args.args[0]
                secret = next(csv.reader([command[command.index('--secret') + 1]]))
                self.assertIn('src=' + str(bundle), secret)

    def test_missing_explicit_bundle_does_not_fall_back_to_platform(self):
        import os
        from unittest.mock import patch
        import docker_build
        with patch.dict(os.environ, JEAP_HOST_CA_BUNDLE='/nonexistent/custom-ca.pem'), \
                patch.object(docker_build.ssl, 'get_default_verify_paths') as default:
            with self.assertRaisesRegex(RuntimeError, 'Host CA bundle is unavailable'):
                docker_build.host_ca_bundle()
            default.assert_not_called()

    def test_platform_default_is_discovered_without_vm_path(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        import docker_build
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary) / 'system-ca.pem'
            bundle.touch()
            with patch.dict(os.environ, {}, clear=True), patch.object(docker_build.ssl,
                    'get_default_verify_paths', return_value=SimpleNamespace(cafile=str(bundle))):
                self.assertEqual(docker_build.host_ca_bundle(), bundle)

    def test_bundle_is_discovered_in_platform_ca_directory(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        import docker_build
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary) / 'ca-certificates.crt'
            bundle.touch()
            with patch.dict(os.environ, {}, clear=True), patch.object(docker_build.ssl,
                    'get_default_verify_paths', return_value=SimpleNamespace(cafile=None, capath=temporary)):
                self.assertEqual(docker_build.host_ca_bundle(), bundle)

    def test_preset_requires_absolute_host_bundle_path(self):
        import native
        with tempfile.TemporaryDirectory() as temporary:
            preset = Path(temporary) / 'p.json'
            for value in ('relative.pem', '', False):
                preset.write_text(json.dumps({'host_ca_bundle': value}))
                with self.assertRaises(ValueError):
                    native.load_presets(str(preset))
            preset.write_text(json.dumps({'host_ca_bundle': '/custom/trust.pem'}))
            self.assertEqual(native.load_presets(str(preset))['host_ca_bundle'], '/custom/trust.pem')

class AgentBuildTrust(unittest.TestCase):
    def test_agent_install_gets_ca_secret_with_and_without_cache_mounts(self):
        import os
        import sys
        from unittest.mock import patch
        import docker_build
        for mounts in ('', '--mount=type=cache,id=enclave-npm-${USER_ID}-claude,target=/home/agent/.npm '):
            with self.subTest(mounts=mounts), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dockerfile = root / 'Dockerfile'
                original = ('FROM debian:trixie-slim\nUSER agent\nRUN ' + mounts + '\\\n'
                            '    echo "Agent update stamp: unknown" && \\\n'
                            '    enclave-install-tool claude "${AGENT_TOOLS}"\n'
                            'RUN echo unrelated\n')
                dockerfile.write_text(original)
                ca = root / 'ca.pem'
                ca.write_text('test-ca')
                def inspect(command):
                    self.assertIn('id=jeap-build-ca,src=' + str(ca), command)
                    generated = Path(command[command.index('-f') + 1]).read_text()
                    self.assertIn('USER agent\n', generated)
                    self.assertIn('RUN --mount=type=secret,id=jeap-build-ca,mode=0444 ' + mounts, generated)
                    for name in ('SSL_CERT_FILE', 'CURL_CA_BUNDLE', 'NODE_EXTRA_CA_CERTS'):
                        self.assertIn(name + '=/run/secrets/jeap-build-ca', generated)
                    self.assertIn('enclave-install-tool claude "${AGENT_TOOLS}"', generated)
                    self.assertIn('RUN echo unrelated\n', generated)
                    return 0
                with patch.object(sys, 'argv', ['wrapper', 'podman', 'build', '-f', str(dockerfile), tmp]), \
                        patch.dict(os.environ, {'JEAP_HOST_CA_BUNDLE': str(ca)}, clear=True), \
                        patch.object(docker_build.foreground, 'call', side_effect=inspect):
                    self.assertEqual(docker_build.main(), 0)
                self.assertEqual(dockerfile.read_text(), original)
