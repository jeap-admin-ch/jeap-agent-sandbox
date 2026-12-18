import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import native
from git_presets import git_source
from preset_extensions import install_extensions


class GitFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.feature = self.repo / 'features/demo'
        self.feature.mkdir(parents=True)
        (self.feature / 'spec.yaml').write_text('schemaVersion: "1"\nkind: mixin\nname: demo\ndisplayName: Demo\ndescription: Test fixture\n')
        self.preset = self.repo / 'presets/team.json'
        self.preset.parent.mkdir()
        self.preset.write_text(json.dumps({'extensions': {'demo': '../features/demo'},
                                          'allow_hosts': ['first.example']}))
        self.git('init', '-q')
        self.commit = self.commit_files('first')
        self.source = {'git': str(self.repo), 'ref': self.commit, 'path': 'presets/team.json'}

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), '-c', 'user.name=Test',
                                        '-c', 'user.email=test@example.org', *args], text=True).strip()

    def commit_files(self, message):
        self.git('add', '.')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')


class GitPresets(GitFixture):
    def test_preset_and_features_stay_on_commit_when_branch_moves(self):
        self.preset.write_text(json.dumps({'allow_hosts': ['new.example']}))
        self.commit_files('changed branch')
        result = native.load_presets(['DEFAULT', self.source])
        self.assertIn('first.example', result['allow_hosts'])
        self.assertNotIn('new.example', result['allow_hosts'])
        self.assertEqual(result['extensions']['demo'], {**self.source, 'path': 'features/demo'})

    def test_read_ignores_ambient_git_directory(self):
        with patch.dict(os.environ, GIT_DIR=str(self.base / 'must-not-be-written')):
            self.assertIn('first.example', native.load_presets([self.source])['allow_hosts'])
        self.assertFalse((self.base / 'must-not-be-written').exists())

    def test_git_transports_exclude_plain_http(self):
        # Git applies the same list to redirects, so https:// cannot fall back to http://.
        from git_presets import git_environment
        result = subprocess.run(['git', 'ls-remote', 'http://127.0.0.1:9/repository.git'], env=git_environment(),
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("transport 'http' not allowed", result.stderr)

    def test_init_help_describes_git_arguments(self):
        with patch('sys.argv', ['launcher', 'init', '--help']), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as exit_status:
                native.main()
        self.assertEqual(exit_status.exception.code, 0)
        self.assertIn('--preset-git REPOSITORY VERSION_OR_COMMIT PATH', output.getvalue())

    def test_rejects_mutable_refs_traversal_and_embedded_credentials(self):
        for change in ({'ref': 'main'}, {'ref': self.commit[:10]}, {'path': '../outside'},
                       {'path': '/etc/passwd'}, {'git': 'https://token@example.org/repo.git'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                git_source({**self.source, **change})

    def test_rejects_unauthenticated_transports_and_accepts_secure_ones(self):
        for remote in ('http://example.org/repo.git', 'git://example.org/repo.git'):
            with self.subTest(remote=remote), self.assertRaisesRegex(ValueError, 'https://, ssh://'):
                git_source({**self.source, 'git': remote})
        for remote in ('https://example.org/repo.git', 'ssh://git@example.org/repo.git',
                       'git@example.org:team/repo.git'):
            with self.subTest(remote=remote):
                self.assertEqual(git_source({**self.source, 'git': remote})['git'], remote)

    def test_git_preset_cannot_escape_repository_or_repin_features(self):
        for value in ('../../outside', '/etc', {'git': str(self.repo), 'ref': self.commit, 'path': 'features/demo'}):
            self.preset.write_text(json.dumps({'extensions': {'demo': value}}))
            commit = self.commit_files('invalid extension')
            with self.subTest(value=value), self.assertRaises(ValueError):
                native.load_presets([{**self.source, 'ref': commit}])

    def test_rejects_symlink_preset(self):
        self.preset.unlink()
        self.preset.symlink_to('../features/demo/spec.yaml')
        commit = self.commit_files('symlink')
        with self.assertRaisesRegex(ValueError, 'regular JSON file'):
            native.load_presets([{**self.source, 'ref': commit}])

    def test_raw_json_can_declare_pinned_git_features(self):
        body = {'extensions': {'demo': {**self.source, 'path': 'features/demo'}}}
        with patch.object(native, 'urlopen', return_value=io.BytesIO(json.dumps(body).encode())):
            self.assertEqual(native.load_presets('https://example.org/team.json')['extensions'], body['extensions'])

    def test_cli_appends_git_presets_and_preserves_saved_pin(self):
        arguments = ['launcher', 'init', '--preset', 'DEFAULT', '--preset-git',
                     str(self.repo), self.commit, 'presets/team.json']
        with patch('sys.argv', arguments), patch.object(native, 'init') as initialize:
            native.main()
        initialize.assert_called_once_with(['DEFAULT', self.source], dev_profile=None,
                                           refresh_sources=['DEFAULT', self.source])
        with patch('sys.argv', ['launcher', 'init']), patch.object(native, 'read_json',
                return_value={'sources': ['DEFAULT', self.source]}), patch.object(native, 'init') as initialize:
            native.main()
        initialize.assert_called_once_with(['DEFAULT', self.source], dev_profile=None)

    def test_preflight_rejects_wrong_name_before_installation(self):
        runtime = self.base / 'enclave'
        runtime.touch()
        report = {'schemaVersion': '1', 'kind': 'feature', 'results': [
            {'name': 'other', 'commit': self.commit, 'action': 'skipped'}]}
        with patch('preset_extensions.subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(report))) as run:
            with self.assertRaisesRegex(ValueError, 'does not match'):
                install_extensions(self.base / 'config/enclave',
                                   {'demo': {**self.source, 'path': 'features/demo'}}, runtime)
        self.assertEqual(run.call_count, 1)
        self.assertIn('--dry-run', run.call_args.args[0])
        self.assertNotIn('--force', run.call_args.args[0])

    def test_preflight_failure_reports_enclave_diagnostics(self):
        runtime = self.base / 'enclave'
        runtime.touch()
        failed = subprocess.CompletedProcess([], 1, '', 'progress\nfatal: Authentication failed for repository\n')
        with patch('preset_extensions.subprocess.run', return_value=failed), \
                self.assertRaisesRegex(ValueError, 'demo.*Authentication failed'):
            install_extensions(self.base / 'config/enclave', {'demo': {**self.source, 'path': 'features/demo'}}, runtime)


@unittest.skipUnless(os.environ.get('ENCLAVE_TEST_RUNTIME'), 'Set ENCLAVE_TEST_RUNTIME for native Git installation checks')
class NativeGitInstallation(GitFixture):
    def test_native_install_pins_preserves_edits_and_reinitializes(self):
        runtime = Path(os.environ['ENCLAVE_TEST_RUNTIME']).resolve()
        runtime_dir = self.base / 'runtime'
        runtime_dir.mkdir()
        (runtime_dir / 'enclave-runtime').symlink_to(runtime)
        # Core assets stay real; only the runtime location is overridden.
        for path in Path(native.__file__).parent.iterdir():
            if path.name != 'enclave-runtime' and path.is_dir():
                (runtime_dir / path.name).symlink_to(path.resolve(), target_is_directory=True)
        environment = {'HOME': str(self.base), 'XDG_CONFIG_HOME': str(self.base / 'config'),
                       'XDG_CACHE_HOME': str(self.base / 'cache'), 'XDG_STATE_HOME': str(self.base / 'state')}
        with patch.dict(os.environ, environment), patch.object(native, 'HERE', runtime_dir), contextlib.redirect_stdout(io.StringIO()):
            native.init(['DEFAULT', self.source])
            root = self.base / 'config/enclave'
            state = native.read_json(root / 'preset-state.json')
            self.assertEqual(state['sources'], ['DEFAULT', self.source])
            native.init(state['sources'])
            destination = root / 'extensions/features/demo'
            origin = json.loads((destination / '.enclave-source.json').read_text())
            self.assertEqual(origin['commit'], self.commit)
            (self.feature / 'new.txt').write_text('new committed content')
            next_commit = self.commit_files('next version')
            updated_source = {**self.source, 'ref': next_commit}
            native.init(['DEFAULT', updated_source])
            self.assertEqual((destination / 'new.txt').read_text(), 'new committed content')
            self.assertEqual(json.loads((destination / '.enclave-source.json').read_text())['commit'], next_commit)
            spec = destination / 'spec.yaml'
            spec.write_text(spec.read_text() + '# local edit\n')
            before = (root / 'preset-state.json').read_bytes()
            with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                native.init(['DEFAULT', updated_source])
            self.assertIn('# local edit', spec.read_text())
            self.assertEqual((root / 'preset-state.json').read_bytes(), before)


    def test_native_tag_install_and_upgrade_keep_bundle_on_same_commit(self):
        runtime = Path(os.environ['ENCLAVE_TEST_RUNTIME']).resolve()
        runtime_dir = self.base / 'runtime'
        runtime_dir.mkdir()
        (runtime_dir / 'enclave-runtime').symlink_to(runtime)
        for path in Path(native.__file__).parent.iterdir():
            if path.name != 'enclave-runtime' and path.is_dir():
                (runtime_dir / path.name).symlink_to(path.resolve(), target_is_directory=True)
        environment = {'HOME': str(self.base), 'XDG_CONFIG_HOME': str(self.base / 'config'),
                       'XDG_CACHE_HOME': str(self.base / 'cache'), 'XDG_STATE_HOME': str(self.base / 'state')}
        self.git('tag', '-a', 'v1.0.0', '-m', 'initial release')
        with patch.dict(os.environ, environment), patch.object(native, 'HERE', runtime_dir), contextlib.redirect_stdout(io.StringIO()):
            native.init(['DEFAULT', {**self.source, 'ref': 'v1.0.0'}])
            root = self.base / 'config/enclave'
            destination = root / 'extensions/features/demo'
            self.assertEqual(json.loads((destination / '.enclave-source.json').read_text())['commit'], self.commit)
            (self.feature / 'VERSION').write_text('1.1.0\n')
            next_commit = self.commit_files('new release')
            self.git('tag', '-a', 'v1.1.0', '-m', 'new release')
            native.init(['DEFAULT', {**self.source, 'ref': 'v1.1.0'}])
            state = native.read_json(root / 'preset-state.json')
            self.assertEqual(state['sources'][1]['tag'], 'v1.1.0')
            self.assertEqual(state['sources'][1]['ref'], next_commit)
            self.assertEqual(json.loads((destination / '.enclave-source.json').read_text())['commit'], next_commit)
            self.assertEqual((destination / 'VERSION').read_text(), '1.1.0\n')
            # Rollback also installs the complete preset/feature snapshot.
            native.init(['DEFAULT', {**self.source, 'ref': 'v1.0.0'}])
            self.assertFalse((destination / 'VERSION').exists())
            self.assertEqual(json.loads((destination / '.enclave-source.json').read_text())['commit'], self.commit)


class SemanticReleases(GitFixture):
    def setUp(self):
        super().setUp()
        self.root = self.base / 'config/enclave'

    def initialize(self, source):
        with patch.object(native, 'config_root', return_value=self.root), \
                patch.object(native, 'install_extensions'), patch.object(native, 'configure_gateway'), \
                contextlib.redirect_stdout(io.StringIO()):
            native.init(source)

    def test_lightweight_and_annotated_tags_resolve_to_commit(self):
        from git_presets import resolve_source
        self.git('tag', '1.0.0')
        self.git('tag', '-a', 'v1.0.1', '-m', 'release')
        for tag in ('1.0.0', 'v1.0.1'):
            selected = {**self.source, 'ref': tag}
            resolved = resolve_source(selected)
            self.assertEqual(resolved, {**self.source, 'tag': tag})
            result = native.load_presets([selected])
            self.assertEqual(result['extensions']['demo']['ref'], self.commit)
            self.assertEqual(result['extensions']['demo']['tag'], tag)

    def test_init_saves_commit_and_does_not_follow_moved_tag(self):
        self.git('tag', 'v1.0.0')
        selected = {**self.source, 'ref': 'v1.0.0'}
        self.initialize([selected])
        state = native.read_json(self.root / 'preset-state.json')
        self.assertEqual(state['sources'], ['DEFAULT', {**self.source, 'tag': 'v1.0.0'}])
        self.assertEqual(state['git_features']['demo']['ref'], self.commit)
        self.preset.write_text('{"allow_hosts": ["changed.example"]}')
        self.commit_files('next')
        self.git('tag', '-f', 'v1.0.0')
        self.initialize(state['sources'])
        self.assertIn('first.example', native.read_json(self.root / 'config.json')['allow_domains'])
        with self.assertRaisesRegex(ValueError, 'tag .* moved'):
            self.initialize([selected])

    def test_update_uses_numeric_precedence_skips_prereleases_and_never_mutates_pins(self):
        from git_presets import check_updates
        self.git('tag', 'v1.9.0')
        self.initialize([{**self.source, 'ref': 'v1.9.0'}])
        self.preset.write_text('{"allow_hosts": ["next.example"]}')
        self.commit_files('next')
        for tag in ('v1.10.0', 'v1.11.0-rc.1', 'v0.99.0', 'unrelated'):
            self.git('tag', tag)
        before = (self.root / 'preset-state.json').read_bytes()
        messages = check_updates(self.root, force=True)
        self.assertEqual(len(messages), 1)  # Bundled feature does not duplicate the preset notice.
        self.assertIn('v1.9.0 -> v1.10.0', messages[0])
        self.assertEqual((self.root / 'preset-state.json').read_bytes(), before)
        with patch('git_presets.remote_tags', side_effect=AssertionError('cached')):
            self.assertEqual(check_updates(self.root), messages)
        self.git('tag', 'v2.0.0')
        self.assertIn('(major version)', check_updates(self.root, force=True)[0])

    def test_moved_and_missing_tags_are_reported_without_changing_pin(self):
        from git_presets import check_updates
        self.git('tag', 'v1.0.0')
        self.initialize([{**self.source, 'ref': 'v1.0.0'}])
        self.git('tag', '-d', 'v1.0.0')
        self.assertIn('missing', check_updates(self.root, force=True)[0])
        self.preset.write_text('{}')
        self.commit_files('next')
        self.git('tag', 'v1.0.0')
        self.assertIn('moved', check_updates(self.root, force=True)[0])

    def test_offline_check_is_advisory_and_failure_is_cached(self):
        from git_presets import check_updates
        self.initialize([self.source])
        with patch('git_presets.remote_tags', side_effect=subprocess.TimeoutExpired('git', 5)) as fetch:
            self.assertIn('unavailable', check_updates(self.root, force=True)[0])
            self.assertEqual(check_updates(self.root), [])
            self.assertEqual(fetch.call_count, 1)

    def test_tagged_feature_from_local_preset_is_pinned_and_checked(self):
        from git_presets import check_updates
        self.git('tag', 'v1.0.0')
        local = self.base / 'local.json'
        local.write_text(json.dumps({'extensions': {'demo': {**self.source, 'ref': 'v1.0.0', 'path': 'features/demo'}}}))
        self.initialize([str(local)])
        state = native.read_json(self.root / 'preset-state.json')
        self.assertEqual(state['git_features']['demo']['tag'], 'v1.0.0')
        self.git('tag', 'v1.1.0')
        self.assertIn('v1.0.0 -> v1.1.0', check_updates(self.root, force=True)[0])

    def test_check_updates_command_does_not_initialize_or_start_session(self):
        with patch('sys.argv', ['launcher', 'check-updates']), patch.object(native, 'notify_updates') as notify, \
                patch.object(native, 'init') as initialize, patch.object(native, 'run') as run:
            self.assertEqual(native.main(), 0)
        notify.assert_called_once_with(native.config_root(), force=True)
        initialize.assert_not_called()
        run.assert_not_called()

    def test_semver_precedence_and_validation(self):
        from git_presets import semver
        versions = ['1.0.0-alpha', '1.0.0-alpha.1', '1.0.0-alpha.beta', '1.0.0-beta',
                    '1.0.0-beta.2', '1.0.0-beta.11', '1.0.0-rc.1', '1.0.0', '1.1.0', '2.0.0']
        self.assertEqual(sorted(reversed(versions), key=semver), versions)
        self.assertEqual(semver('v1.0.0+build.1'), semver('1.0.0+build.2'))
        for invalid in ('1.0', '01.0.0', '1.0.0-01', 'main', 'latest', '', None):
            self.assertIsNone(semver(invalid))
        with self.assertRaises(ValueError):
            native.load_presets([{'git': str(self.repo), 'ref': 'v9.9.9', 'path': 'presets/team.json'}])

    def test_sandbox_tag_resolves_preset_and_bundled_feature(self):
        self.git('tag', '-a', 'sandbox-v1.0.0', '-m', 'sandbox release')
        self.initialize(['DEFAULT', {**self.source, 'ref': 'sandbox-v1.0.0'}])
        state = native.read_json(self.root / 'preset-state.json')
        self.assertEqual(state['sources'][1]['tag'], 'sandbox-v1.0.0')
        self.assertEqual(state['sources'][1]['ref'], self.commit)
        self.assertEqual(state['git_features']['demo']['tag'], 'sandbox-v1.0.0')

    def test_updates_and_prompt_keep_namespaces_separate_at_same_commit(self):
        from git_presets import check_updates
        for tag in ('v1.0.0', 'sandbox-v1.0.0'):
            self.git('tag', tag)
        self.initialize([{**self.source, 'ref': 'sandbox-v1.0.0'}])
        state = native.read_json(self.root / 'preset-state.json')
        state['sources'].append({**self.source, 'tag': 'v1.0.0', 'path': 'presets/plugin.json'})
        native.write_json(self.root / 'preset-state.json', state)
        self.preset.write_text('{"allow_hosts": ["updated.example"]}')
        next_commit = self.commit_files('releases')
        for tag in ('sandbox-v1.1.0', 'sandbox-v2.0.0-rc.1', 'v9.0.0'):
            self.git('tag', tag)
        messages = check_updates(self.root, force=True)
        self.assertEqual(len(messages), 2)
        self.assertTrue(any('sandbox-v1.0.0 -> sandbox-v1.1.0' in m for m in messages))
        self.assertTrue(any('v1.0.0 -> v9.0.0' in m for m in messages))
        result, apply, _ = self.offer('yes')
        self.assertTrue(result)
        apply.assert_called_once_with([
            'DEFAULT',
            {**self.source, 'ref': next_commit, 'tag': 'sandbox-v1.1.0'},
            {**self.source, 'ref': next_commit, 'tag': 'v9.0.0', 'path': 'presets/plugin.json'},
        ])

    def test_commit_with_multiple_tag_namespaces_requires_explicit_selection(self):
        from git_presets import check_updates
        for tag in ('v1.0.0', 'sandbox-v1.0.0', 'sandbox-v1.1.0'):
            self.git('tag', tag)
        self.initialize([self.source])
        candidates = []
        messages = check_updates(self.root, force=True, candidates=candidates)
        self.assertIn('select an explicit release tag', messages[0])
        self.assertEqual(candidates, [])

    def test_sandbox_release_tags_keep_semver_validation(self):
        from git_presets import release_version, semver
        self.assertEqual(release_version('sandbox-v1.2.3-rc.1+build.2'), semver('1.2.3-rc.1'))
        for tag in ('sandbox-main', 'sandbox-v01.0.0', 'sandbox-v1.0.0-01', 'other-v1.0.0'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                git_source({**self.source, 'ref': tag})

    def test_preset_version_is_validated(self):
        self.preset.write_text('{"version":"1.0.0"}')
        native.load_presets(str(self.preset))
        self.preset.write_text('{"version":"latest"}')
        with self.assertRaisesRegex(ValueError, 'semantic version'):
            native.load_presets(str(self.preset))

    def test_corrupt_cache_and_saved_state_cannot_block_notification(self):
        from git_presets import notify_updates
        self.initialize([self.source])
        (self.root / 'release-check.json').write_text('[]')
        with patch('git_presets.remote_tags', return_value={}):
            notify_updates(self.root)
        (self.root / 'preset-state.json').write_text('[]')
        with contextlib.redirect_stderr(io.StringIO()) as output:
            notify_updates(self.root, force=True)
        self.assertIn('unavailable', output.getvalue())

    def test_force_checks_each_repository_once_for_independent_features(self):
        from git_presets import check_updates
        self.initialize([self.source])
        state = native.read_json(self.root / 'preset-state.json')
        other_commit = 'a' * 40
        state['git_features']['other'] = {**self.source, 'ref': other_commit, 'path': 'features/other'}
        native.write_json(self.root / 'preset-state.json', state)
        with patch('git_presets.remote_tags', return_value={'v1.0.0': self.commit, 'v1.1.0': other_commit}) as fetch:
            messages = check_updates(self.root, force=True)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(messages), 2)

    def offer(self, answer='y', apply=None):
        from git_presets import offer_updates
        from unittest.mock import Mock
        apply = apply or Mock()
        with patch('sys.stdin.isatty', return_value=True), patch('sys.stderr.isatty', return_value=True), \
                patch.dict(os.environ, JEAP_CHECK_UPDATES='1'), patch('builtins.input', return_value=answer, side_effect=answer if isinstance(answer, BaseException) else None), \
                contextlib.redirect_stderr(io.StringIO()) as output:
            # redirect_stderr replaces the stream whose isatty was patched above.
            with patch.object(output, 'isatty', return_value=True), patch('os.tcgetpgrp', return_value=os.getpgrp()):
                result = offer_updates(self.root, apply)
        return result, apply, output.getvalue()

    def prepare_update(self):
        self.git('tag', 'v1.0.0')
        self.initialize(['DEFAULT', {**self.source, 'ref': 'v1.0.0'}])
        self.preset.write_text('{"allow_hosts": ["updated.example"]}')
        next_commit = self.commit_files('release update')
        self.git('tag', 'v1.1.0')
        return next_commit

    def test_prompt_acceptance_preserves_selection_and_uses_approved_commit(self):
        next_commit = self.prepare_update()
        result, apply, output = self.offer('yes')
        self.assertTrue(result)
        apply.assert_called_once_with(['DEFAULT', {**self.source, 'ref': next_commit, 'tag': 'v1.1.0'}])
        self.assertIn('[y/N]', output)
        self.assertIn('Ready to update: presets/team.json -> v1.1.0', output)

    def test_prompt_default_and_negative_answers_do_not_update(self):
        self.prepare_update()
        before = (self.root / 'preset-state.json').read_bytes()
        for answer in ('', 'n', 'no', 'anything', EOFError()):
            with self.subTest(answer=answer):
                result, apply, output = self.offer(answer)
                self.assertFalse(result)
                apply.assert_not_called()
                self.assertIn('Keeping the installed versions.', output)
                self.assertEqual((self.root / 'preset-state.json').read_bytes(), before)

    def test_noninteractive_and_disabled_checks_never_prompt(self):
        from git_presets import offer_updates
        from unittest.mock import Mock
        for stdin, stderr, enabled in ((False, True, '1'), (True, False, '1'), (True, True, '0')):
            with patch('sys.stdin.isatty', return_value=stdin), patch('sys.stderr.isatty', return_value=stderr), \
                    patch.dict(os.environ, JEAP_CHECK_UPDATES=enabled), patch('builtins.input') as ask, \
                    patch('git_presets.check_updates') as check:
                self.assertFalse(offer_updates(self.root, Mock()))
                ask.assert_not_called()
                check.assert_not_called()

    def test_changed_tag_after_notice_rejects_update(self):
        from git_presets import check_updates
        self.prepare_update()
        check_updates(self.root)  # Cache the version displayed to the user.
        self.git('tag', '-f', 'v1.1.0', self.commit)
        with self.assertRaisesRegex(ValueError, 'changed since the update notice'):
            self.offer('y')

    def test_update_failure_propagates_to_abort_startup(self):
        from unittest.mock import Mock
        self.prepare_update()
        with self.assertRaisesRegex(ValueError, 'local edits'):
            self.offer('y', Mock(side_effect=ValueError('local edits')))

    def test_accepted_update_reconfigures_saved_preset(self):
        next_commit = self.prepare_update()
        self.offer('y', self.initialize)
        state = native.read_json(self.root / 'preset-state.json')
        self.assertEqual(state['sources'][1]['ref'], next_commit)
        self.assertEqual(state['sources'][1]['tag'], 'v1.1.0')
        self.assertIn('updated.example', native.read_json(self.root / 'config.json')['allow_domains'])


class SavedFeaturePins(GitFixture):
    def setUp(self):
        super().setUp()
        self.root = self.base / 'config/enclave'
        self.local = self.base / 'local.json'
        self.extra = self.base / 'extra.json'
        self.extra.write_text('{"allow_hosts": ["extra.example"]}')
        self.git('tag', 'v1.0.0')
        self.declaration = {**self.source, 'ref': 'v1.0.0', 'path': 'features/demo'}
        for context in (patch.object(native, 'config_root', return_value=self.root),
                        patch.object(native, 'configure_gateway'), patch.object(native, 'install_extensions'),
                        contextlib.redirect_stdout(io.StringIO())):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def body(self):
        return json.dumps({'extensions': {'demo': self.declaration}}).encode()

    def command(self, *args):
        self.local.write_bytes(self.body())
        with patch('sys.argv', ['launcher', *args]):
            return native.main()

    def saved_feature(self):
        return native.read_json(self.root / 'preset-state.json')['git_features']['demo']

    def test_deleted_tag_does_not_break_refresh_or_other_preset_changes(self):
        for source in (str(self.local), 'https://example.org/team.json'):
            with self.subTest(source=source), patch.object(native, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(self.body())):
                self.command('init', '--preset', source)
                self.git('tag', '-d', 'v1.0.0')
                with patch('git_presets.remote_tags', side_effect=AssertionError('unchanged feature must reuse its pin')):
                    self.command('init')
                    self.command('preset', 'add', str(self.extra))
                    self.command('preset', 'remove', str(self.extra))
                self.assertEqual(self.saved_feature()['ref'], self.commit)
                before = (self.root / 'preset-state.json').read_bytes()
                # Explicit reselection does look up the declared tag again.
                for command in (('init', '--preset', source), ('preset', 'add', source)):
                    with self.assertRaisesRegex(ValueError, 'No semantic version tag'):
                        self.command(*command)
                    self.assertEqual((self.root / 'preset-state.json').read_bytes(), before)
                self.git('tag', 'v1.0.0')

    def test_moved_tag_is_ignored_on_refresh_but_rejected_on_reselection(self):
        self.command('init', '--preset', str(self.local))
        (self.repo / 'new.txt').write_text('new')
        self.commit_files('new commit')
        self.git('tag', '-f', 'v1.0.0')
        self.command('init')
        self.assertEqual(self.saved_feature()['ref'], self.commit)
        with self.assertRaisesRegex(ValueError, 'tag .* moved'):
            self.command('preset', 'add', str(self.local))

    def test_changed_declaration_resolves_new_tag(self):
        self.command('init', '--preset', str(self.local))
        (self.repo / 'new.txt').write_text('new')
        new_commit = self.commit_files('new release')
        self.git('tag', 'v1.1.0')
        self.declaration['ref'] = 'v1.1.0'
        self.command('init')
        self.assertEqual(self.saved_feature()['ref'], new_commit)
        self.assertEqual(self.saved_feature()['tag'], 'v1.1.0')


@unittest.skipUnless(os.environ.get('ENCLAVE_TEST_RUNTIME'), 'Set ENCLAVE_TEST_RUNTIME for native installation checks')
class NativeFeaturePinReuse(GitFixture):
    def test_native_feature_reinitializes_after_tag_deletion(self):
        runtime_dir = self.base / 'runtime'
        runtime_dir.mkdir()
        (runtime_dir / 'enclave-runtime').symlink_to(Path(os.environ['ENCLAVE_TEST_RUNTIME']).resolve())
        for path in Path(native.__file__).parent.iterdir():
            if path.name != 'enclave-runtime' and path.is_dir():
                (runtime_dir / path.name).symlink_to(path.resolve(), target_is_directory=True)
        self.git('tag', 'v1.0.0')
        local = self.base / 'local.json'
        local.write_text(json.dumps({'extensions': {'demo': {**self.source, 'ref': 'v1.0.0', 'path': 'features/demo'}}}))
        environment = {'HOME': str(self.base), 'XDG_CONFIG_HOME': str(self.base / 'config'),
                       'XDG_CACHE_HOME': str(self.base / 'cache'), 'XDG_STATE_HOME': str(self.base / 'state')}
        with patch.dict(os.environ, environment), patch.object(native, 'HERE', runtime_dir), contextlib.redirect_stdout(io.StringIO()):
            native.init([str(local)])
            self.git('tag', '-d', 'v1.0.0')
            with patch('git_presets.remote_tags', side_effect=AssertionError('must reuse saved commit')), \
                    patch('sys.argv', ['launcher', 'init']):
                native.main()
            provenance = self.base / 'config/enclave/extensions/features/demo/.enclave-source.json'
            self.assertEqual(json.loads(provenance.read_text())['commit'], self.commit)
