import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native


class PresetCommands(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'config/enclave'
        self.first = self.base / 'first.json'
        self.second = self.base / 'second.json'
        self.first.write_text(json.dumps({'allow_hosts': ['first.example'], 'organization': 'First'}))
        self.second.write_text(json.dumps({'allow_hosts': ['second.example'], 'organization': 'Second'}))
        for context in (patch.dict(os.environ, XDG_STATE_HOME=str(self.base / 'state')),
                        patch.object(native, 'config_root', return_value=self.root),
                        patch.object(native, 'configure_gateway'), contextlib.redirect_stdout(io.StringIO())):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def command(self, *args):
        with patch('sys.argv', ['launcher', 'preset', *args]):
            return native.main()

    def sources(self):
        return native.read_json(self.root / 'preset-state.json')['sources']

    def test_add_preserves_existing_selection_and_append_precedence(self):
        self.command('add', str(self.first))
        self.command('add', str(self.second))
        self.assertEqual(self.sources(), ['DEFAULT', str(self.first), str(self.second)])
        config = native.read_json(self.root / 'config.json')
        for host in ('github.com', 'first.example', 'second.example'):
            self.assertIn(host, config['allow_domains'])
        self.assertEqual(native.read_json(self.root / 'session-settings.json')['organization'], 'Second')
        self.command('add', str(self.first))
        self.assertEqual(self.sources(), ['DEFAULT', str(self.first), str(self.second)])
        self.assertEqual(native.read_json(self.root / 'session-settings.json')['organization'], 'Second')

    def test_remove_missing_file_preserves_other_preset_and_user_settings(self):
        native.init([str(self.first), str(self.second)])
        config = native.read_json(self.root / 'config.json')
        config['allow_domains'].append('user.example')
        config['features'].append('custom')
        native.write_json(self.root / 'config.json', config)
        self.first.unlink()
        self.command('remove', str(self.first))
        self.assertEqual(self.sources(), ['DEFAULT', str(self.second)])
        config = native.read_json(self.root / 'config.json')
        self.assertNotIn('first.example', config['allow_domains'])
        self.assertIn('second.example', config['allow_domains'])
        self.assertIn('user.example', config['allow_domains'])
        self.assertIn('custom', config['features'])

    def test_relative_and_absolute_paths_identify_same_selection(self):
        previous = Path.cwd()
        try:
            os.chdir(self.base)
            self.command('add', './first.json')
            self.command('add', str(self.first))
            self.assertEqual(self.sources(), ['DEFAULT', str(self.first)])
            self.command('remove', 'first.json')
            self.assertEqual(self.sources(), ['DEFAULT'])
        finally:
            os.chdir(previous)

    def test_remove_disables_owned_feature_but_keeps_auth_store(self):
        feature = self.base / 'feature'
        feature.mkdir()
        (feature / 'spec.yaml').write_text('name: example\nkind: mixin\n')
        self.first.write_text(json.dumps({'extensions': {'example': str(feature)}}))
        self.command('add', str(self.first))
        # Auth data is outside preset-managed feature files.
        auth = self.base / 'state/features/example/auth/token'
        auth.parent.mkdir(parents=True)
        auth.write_text('fixture')
        self.command('remove', str(self.first))
        self.assertNotIn('example', native.read_json(self.root / 'config.json')['features'])
        self.assertTrue((self.root / 'extensions/features/example/spec.yaml').exists())
        self.assertEqual(auth.read_text(), 'fixture')

    def test_git_add_changes_only_matching_source_in_place(self):
        old = {'git': 'https://example.org/team.git', 'ref': 'a'*40, 'tag': 'v1.0.0', 'path': 'presets/team.json'}
        native.write_json(self.root / 'preset-state.json', {'sources': ['DEFAULT', old, str(self.second)]})
        with patch.object(native, 'init') as initialize:
            self.command('add', '--git', old['git'], 'v1.1.0', old['path'])
        selected = initialize.call_args.args[0]
        self.assertEqual(selected, ['DEFAULT', {'git': old['git'], 'ref': 'v1.1.0', 'path': old['path']}, str(self.second)])

    def test_git_remove_does_not_resolve_or_fetch_removed_repository(self):
        git = {'git': 'https://unavailable.example/repo.git', 'ref': 'a'*40, 'path': 'presets/team.json'}
        native.write_json(self.root / 'preset-state.json', {'sources': ['DEFAULT', git, str(self.first)]})
        with patch.object(native, 'read_git_preset', side_effect=AssertionError('must not fetch')):
            self.command('remove', '--git', git['git'], git['path'])
        self.assertEqual(self.sources(), ['DEFAULT', str(self.first)])

    def test_url_add_and_remove(self):
        url = 'https://config.example/team.json'
        with patch.object(native, 'urlopen', return_value=io.BytesIO(b'{"allow_hosts":["remote.example"]}')):
            self.command('add', url)
        self.assertEqual(self.sources(), ['DEFAULT', url])
        with patch.object(native, 'urlopen', side_effect=AssertionError('must not fetch')):
            self.command('remove', url)
        self.assertEqual(self.sources(), ['DEFAULT'])

    def test_invalid_add_and_unknown_or_default_remove_leave_state_unchanged(self):
        self.command('add', str(self.first))
        state = (self.root / 'preset-state.json').read_bytes()
        for action, source in (('add', str(self.base / 'missing.json')),
                               ('remove', str(self.second)), ('remove', 'default')):
            with self.subTest(action=action, source=source), self.assertRaises(ValueError):
                self.command(action, source)
            self.assertEqual((self.root / 'preset-state.json').read_bytes(), state)

    def test_subcommand_requires_exactly_one_selection(self):
        for args in (('add',), ('remove',), ('add', str(self.first), '--git', 'https://example.org/repo.git', 'v1.0.0', 'preset.json')):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                self.command(*args)
            self.assertEqual(error.exception.code, 2)
