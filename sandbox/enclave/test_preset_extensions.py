import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import io

import native


class ExternalPresets(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'config/enclave'
        self.feature = self.base / 'bundle/features/example'
        self.feature.mkdir(parents=True)
        (self.feature / 'spec.yaml').write_text('name: example\nkind: mixin\n')
        self.preset = self.base / 'bundle/team.json'
        self.preset.write_text(json.dumps({'organization': 'Any organization',
                                          'extensions': {'example': 'features/example'},
                                          'allow_hosts': ['internal.example']}))

    def initialize(self, sources):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root.parent)), patch.object(native, 'configure_gateway'):
            native.init(sources)

    def test_explicit_selection_installs_bundle_and_reset_removes_only_owned_policy(self):
        self.initialize(['DEFAULT', str(self.preset)])
        installed = self.root / 'extensions/features/example'
        self.assertTrue((installed / 'spec.yaml').is_file())
        config = native.read_json(self.root / 'config.json')
        config['allow_domains'].append('user.example')
        config['features'].append('user-feature')
        native.write_json(self.root / 'config.json', config)
        self.initialize('DEFAULT')
        config = native.read_json(self.root / 'config.json')
        self.assertNotIn('example', config['features'])
        self.assertNotIn('internal.example', config['allow_domains'])
        self.assertIn('user.example', config['allow_domains'])
        self.assertIn('user-feature', config['features'])
        self.assertNotIn('aws_sso', native.read_json(self.root / 'session-settings.json'))

    def test_update_removes_obsolete_hooks_and_preserves_feature_opt_out(self):
        hook = self.feature / 'old.sh'
        hook.write_text('old hook')
        self.initialize(str(self.preset))
        hook.unlink()
        config = native.read_json(self.root / 'config.json')
        config['features'] = ['-example']
        native.write_json(self.root / 'config.json', config)
        self.initialize(str(self.preset))
        self.assertFalse((self.root / 'extensions/features/example/old.sh').exists())
        self.assertIn('-example', native.read_json(self.root / 'config.json')['features'])

    def test_rejects_remote_local_extensions_reserved_names_symlinks_and_missing_sources(self):
        with patch.object(native, 'urlopen', return_value=io.BytesIO(self.preset.read_bytes())):
            with self.assertRaisesRegex(ValueError, 'Remote presets'):
                native.load_presets('https://example.test/preset.json')
        for name, path in [('nested-podman', str(self.feature)), ('../escape', str(self.feature)),
                           ('absent', 'absent')]:
            self.preset.write_text(json.dumps({'extensions': {name: path}}))
            with self.assertRaises(ValueError):
                self.initialize(str(self.preset))
            self.assertFalse(self.root.exists())
        (self.feature / 'escape').symlink_to('/etc/passwd')
        self.preset.write_text(json.dumps({'extensions': {'example': str(self.feature)}}))
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            self.initialize(str(self.preset))

    def test_relative_source_is_persisted_as_absolute_and_organization_has_no_behavior(self):
        previous = Path.cwd()
        try:
            os.chdir(self.base)
            self.initialize('bundle/team.json')
        finally:
            os.chdir(previous)
        self.assertEqual(native.read_json(self.root / 'preset-state.json')['sources'], ['DEFAULT', str(self.preset)])
        self.assertFalse((self.root / 'tools/codex/jeap-aws-config').exists())

    def test_unknown_builtin_preset_fails_without_writing_configuration(self):
        with self.assertRaisesRegex(ValueError, 'Cannot load preset'):
            self.initialize('RETIRED')
        self.assertFalse(self.root.exists())

    def test_external_preset_always_retains_public_defaults_and_overrides_scalars(self):
        self.preset.write_text(json.dumps({'organization': 'Example', 'development_profile': 'core',
                                          'allow_hosts': ['internal.example']}))
        result = native.load_presets(str(self.preset))
        self.assertIn('github.com', result['allow_hosts'])
        self.assertIn('internal.example', result['allow_hosts'])
        self.assertEqual(result['organization'], 'Example')
        self.assertEqual(result['development_profile'], 'core')
        self.assertEqual(native.load_presets([str(self.preset), 'default', 'DEFAULT']), result)

    def test_base_cannot_be_shadowed_by_local_default_file(self):
        previous = Path.cwd()
        try:
            os.chdir(self.base)
            Path('DEFAULT').write_text('{"allow_hosts": ["unexpected.example"]}')
            result = native.load_presets([])
            self.assertIn('github.com', result['allow_hosts'])
            self.assertNotIn('unexpected.example', result['allow_hosts'])
            self.assertEqual(native.canonical_sources(['default', 'DEFAULT']), ['DEFAULT'])
        finally:
            os.chdir(previous)
