from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import docker_build


class DevelopmentBuildTrust(unittest.TestCase):
    @unittest.skipUnless(shutil.which('java') and shutil.which('keytool'), 'Java tooling unavailable')
    def test_java_trust_merges_each_certificate_in_host_bundle(self):
        bundle = Path(ssl.get_default_verify_paths().cafile or '/etc/ssl/certs/ca-certificates.crt')
        if not bundle.is_file():
            self.skipTest('system PEM bundle unavailable')
        certificates = re.findall(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',
                                  bundle.read_text(), re.S)
        if len(certificates) < 2:
            self.skipTest('system PEM bundle has fewer than two certificates')
        java_home = Path(shutil.which('java')).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            selected = Path(temp) / 'host.pem'
            selected.write_text('\n'.join(certificates[:2]) + '\n')
            output = Path(temp) / 'cacerts'
            subprocess.run(['java', str(Path(__file__).parent / 'development/merge-trust.java'),
                            str(java_home / 'lib/security/cacerts'), str(selected), str(output)], check=True)
            result = subprocess.run(['keytool', '-list', '-keystore', str(output), '-storepass', 'changeit'],
                                    check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.count('jeap-'), 2)

    def test_tool_downloads_receive_ca_as_secret_and_cache_outside_image(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'Dockerfile'
            source.write_text("FROM debian:trixie\nRUN FEATURES='dev-tools' ENCLAVE_FEATURE_PHASE=root /opt/enclave/build-scripts/run-feature-installs.sh\n")
            captured = []
            def execute(args):
                captured.append(args)
                body = Path(args[args.index('-f') + 1]).read_text()
                self.assertIn('--mount=type=secret,id=jeap-build-ca', body)
                self.assertIn('CURL_CA_BUNDLE=/run/secrets/jeap-build-ca', body)
                self.assertIn('target=/var/cache/jeap-tools,sharing=locked', body)
                self.assertNotIn('COPY /etc/ssl', body)
                return 0
            with patch.dict('os.environ', {}, clear=True), \
                    patch('sys.argv', ['adapter', '/usr/bin/podman', 'build', '-f', str(source), temp]), \
                    patch.object(docker_build.foreground, 'call', side_effect=execute):
                self.assertEqual(docker_build.main(), 0)
            self.assertIn('--secret', captured[0])
            self.assertNotIn('--mount', source.read_text())

    def test_external_feature_installs_receive_temporary_ca_trust(self):
        for phase in ('root', 'user'):
            for script in ('run-feature-installs.sh', 'install-feature-apt-packages.sh'):
                with self.subTest(phase=phase, script=script), tempfile.TemporaryDirectory() as temp:
                    source = Path(temp) / 'Dockerfile'
                    mounts = '--mount=type=cache,id=enclave-apt-cache,target=/var/cache/apt,sharing=locked '
                    original = ('FROM debian:trixie\nRUN ' + mounts + '\\\n'
                                "    FEATURES='margun' \\\n"
                                '    ENCLAVE_FEATURE_PHASE=' + phase + ' \\\n'
                                '    /opt/enclave/build-scripts/' + script + '\n'
                                'RUN echo unrelated\n')
                    source.write_text(original)
                    ca = Path(temp) / 'ca.pem'
                    ca.write_text('test-ca')
                    def execute(args):
                        self.assertIn('id=jeap-build-ca,src=' + str(ca), args)
                        body = Path(args[args.index('-f') + 1]).read_text()
                        self.assertEqual(body.count('--mount=type=secret,id=jeap-build-ca'), 1)
                        self.assertIn('--mount=type=secret,id=jeap-build-ca,mode=0444 ', body)
                        self.assertIn(mounts, body)
                        for variable in ('SSL_CERT_FILE', 'CURL_CA_BUNDLE', 'NODE_EXTRA_CA_CERTS'):
                            self.assertIn(variable + '=/run/secrets/jeap-build-ca', body)
                        self.assertIn("FEATURES='margun'", body)
                        self.assertIn('ENCLAVE_FEATURE_PHASE=' + phase, body)
                        self.assertIn('/opt/enclave/build-scripts/' + script, body)
                        self.assertIn('RUN echo unrelated\n', body)
                        self.assertNotIn('COPY ', body)
                        return 0
                    with patch.dict('os.environ', {'JEAP_HOST_CA_BUNDLE': str(ca)}, clear=True), \
                            patch('sys.argv', ['adapter', 'podman', 'build', '-f', str(source), temp]), \
                            patch.object(docker_build.foreground, 'call', side_effect=execute):
                        self.assertEqual(docker_build.main(), 0)
                    self.assertEqual(source.read_text(), original)
