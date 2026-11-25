from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import docker_build


class DevelopmentBuildTrust(unittest.TestCase):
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
