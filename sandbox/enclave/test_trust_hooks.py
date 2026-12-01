import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class SessionTrust(unittest.TestCase):
    def test_wget_uses_combined_ca_and_preserves_user_settings_on_repeat(self):
        hook = Path(__file__).parent / 'agent-support/feature-entrypoint.d/trust.sh'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host = root / 'host.pem'
            host.write_text('HOST CERTIFICATE\n')
            base = root / 'gateway.pem'
            base.write_text('GATEWAY CERTIFICATE\n')
            wgetrc = root / '.wgetrc'
            wgetrc.write_text('timeout = 5\n')
            text = hook.read_text().replace('/run/jeap-host-ca.crt', str(host))
            script = root / 'trust.sh'
            script.write_text(text)
            env = dict(os.environ, HOME=directory, JEAP_BASE_CA_FILE=str(base))
            command = f'. "{script}"; . "{script}"; printf "%s\\n" "$WGETRC"'
            output = subprocess.check_output(['sh', '-c', command], env=env, text=True).strip()
            self.assertEqual(output, str(root / '.cache/jeap-wgetrc'))
            self.assertEqual((root / '.cache/jeap-host-ca.pem').read_text(),
                             'GATEWAY CERTIFICATE\nHOST CERTIFICATE\n')
            settings = Path(output).read_text()
            self.assertIn('timeout = 5\n', settings)
            self.assertEqual(settings.count('ca_certificate = '), 1)
            self.assertIn('ca_certificate = ' + str(root / '.cache/jeap-host-ca.pem'), settings)
