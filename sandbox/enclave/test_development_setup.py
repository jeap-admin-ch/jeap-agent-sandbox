import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native
from development_setup import configure, resolve

spec = importlib.util.spec_from_file_location('install_development_tools', Path(__file__).parent / 'development/install_tools.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class DevelopmentProfiles(unittest.TestCase):
    def test_selection_is_composable_and_rejects_unknown_versions(self):
        self.assertEqual(resolve('full'), ['java', 'maven', 'node', 'python'])
        self.assertEqual(resolve('node-24,java-25,node-24'), ['node', 'java', 'maven'])
        self.assertEqual(resolve('core'), [])
        with self.assertRaises(ValueError):
            resolve('java-latest')

    def test_reconfiguration_removes_previous_java_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            configure(root, 'full')
            self.assertTrue((root / 'extensions/features/dev-tools/install.sh').stat().st_mode & 0o111)
            self.assertIn('JAVA_HOME', (root / 'extensions/features/dev-tools/spec.yaml').read_text())
            configure(root, 'node-24')
            self.assertNotIn('JAVA_HOME', (root / 'extensions/features/dev-tools/spec.yaml').read_text())
            self.assertEqual(json.loads((root / 'extensions/features/dev-tools/selected.json').read_text()), ['node'])

    def test_corrupt_archive_is_rejected_before_extraction(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / 'archive'
            archive.write_bytes(b'expected')
            record = {'url': 'https://example.org/tool', 'sha256': hashlib.sha256(b'expected').hexdigest()}
            installer.verify(archive, record)
            archive.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                installer.verify(archive, record)

    def test_default_preset_preserves_explicit_profile(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict('os.environ', XDG_CONFIG_HOME=temp), \
                patch.object(native, 'configure_gateway'), patch.object(native, 'configure_aws') as aws:
            native.init('DEFAULT', dev_profile='node-24')
            native.init('DEFAULT')
            root = Path(temp) / 'enclave'
            config = json.loads((root / 'config.json').read_text())
            self.assertIn('dev-tools', config['features'])
            self.assertEqual(json.loads((root / 'development.json').read_text())['profile'], 'node-24')
            aws.assert_not_called()

    def test_switching_presets_removes_organization_feature_and_owned_domains(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict('os.environ', XDG_CONFIG_HOME=temp), \
                patch.object(native, 'configure_gateway'), patch.object(native, 'configure_aws'):
            root = Path(temp) / 'enclave'
            native.write_json(root / 'preset-state.json', {'organization': 'Example', 'extensions': ['team'],
                                                           'allow_hosts': ['registry.example.org']})
            native.write_json(root / 'config.json', {'features': ['team'],
                                                     'allow_domains': ['registry.example.org', 'my-project.example']})
            native.init('DEFAULT')
            config = json.loads((root / 'config.json').read_text())
            self.assertNotIn('team', config['features'])
            self.assertNotIn('registry.example.org', config['allow_domains'])
            self.assertIn('my-project.example', config['allow_domains'])


    def test_cli_profile_change_preserves_saved_organization(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict('os.environ', XDG_CONFIG_HOME=temp):
            root = Path(temp) / 'enclave'
            root.mkdir()
            native.write_json(root / 'preset-state.json', {'sources': ['DEFAULT', '/presets/team.json']})
            with patch('sys.argv', ['launcher', 'init', '--dev-profile', 'node-24']), patch.object(native, 'init') as init:
                native.main()
            init.assert_called_once_with(['DEFAULT', '/presets/team.json'], dev_profile='node-24')
