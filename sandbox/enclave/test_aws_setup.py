import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aws_setup import configure_aws


class AWSSetup(unittest.TestCase):
    def test_only_example_sso_metadata_is_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); home=root/'host'; (home/'.aws').mkdir(parents=True)
            (home/'.aws/config').write_text('''[sso-session example]
sso_start_url=https://example.awsapps.com/start/#/
sso_region=eu-central-2
[profile example-read]
sso_session=example
sso_account_id=123456789012
sso_role_name=ReadOnly
region=eu-central-2
aws_access_key_id=DO_NOT_COPY
aws_secret_access_key=DO_NOT_COPY
credential_process=DO_NOT_EXECUTE
[profile unrelated]
aws_access_key_id=DO_NOT_COPY
[sso-session other]
sso_start_url=https://other.awsapps.com/start
''')
            (home/'.aws/credentials').write_text('DO_NOT_COPY')
            configure_aws(root/'enclave',home,('codex','copilot','claude','opencode'),
                          {'start_url': 'https://example.awsapps.com/start', 'region': 'eu-central-2', 'session': 'example'})
            for agent in ('codex','copilot','claude','opencode'):
                text=(root/'enclave/tools'/agent/'jeap-aws-config').read_text()
                self.assertIn('[profile example-read]',text)
                self.assertNotIn('DO_NOT',text)
                self.assertNotIn('unrelated',text)
                self.assertNotIn('other.awsapps',text)

    def test_malformed_host_config_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)/'host'; (home/'.aws').mkdir(parents=True)
            (home/'.aws/config').write_text('sso_region=missing-section\n')
            with self.assertRaisesRegex(ValueError, r'\.aws/config'):
                configure_aws(Path(tmp)/'enclave', home, ('codex',),
                              {'start_url': 'https://example.awsapps.com/start', 'region': 'eu-central-2', 'session': 'example'})

    def test_aws_config_file_variable_selects_the_host_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / 'custom-aws-config'
            custom.write_text('[sso-session example]\nsso_start_url=https://example.awsapps.com/start\n'
                              'sso_region=eu-central-2\n[profile example-read]\nsso_session=example\n')
            with patch.dict(os.environ, AWS_CONFIG_FILE=str(custom)):
                configure_aws(Path(tmp) / 'enclave', Path(tmp) / 'host', ('codex',),
                              {'start_url': 'https://example.awsapps.com/start', 'region': 'eu-central-2', 'session': 'example'})
            self.assertIn('[profile example-read]', (Path(tmp) / 'enclave/tools/codex/jeap-aws-config').read_text())
