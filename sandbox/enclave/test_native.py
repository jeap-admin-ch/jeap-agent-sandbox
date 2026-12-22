import contextlib
import json
import io
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

import docker_build
import native

PEM_CERTIFICATE = '-----BEGIN CERTIFICATE-----\nMIIBfixture\n-----END CERTIFICATE-----\n'
PEM_KEY = '-----BEGIN PRIVATE KEY-----\nMIIEsecret\n-----END PRIVATE KEY-----\n'


class NativeSetup(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        feature = base / 'features/team'
        feature.mkdir(parents=True)
        (feature / 'spec.yaml').write_text('name: team\nkind: mixin\n')
        self.preset = str(base / 'team.json')
        Path(self.preset).write_text(json.dumps({
            'allow_hosts': ['service.example', 'github.com'],
            'direct_hosts': ['service.example'], 'organization': 'Example',
            'extensions': {'team': 'features/team'},
            'aws_sso': {'start_url': 'https://example.awsapps.com/start',
                        'region': 'eu-central-1', 'session': 'example'}}))


    def test_nested_tooling_default_preserves_feature_selection_syntax_and_opt_out(self):
        for previous, expected in (
                (None, ['team', 'agent-support', 'dev-tools', 'nested-podman']),
                (['+python-dev'], ['+python-dev', '+team', '+agent-support', '+dev-tools', '+nested-podman']),
                (['-nested-podman'], ['-nested-podman', '+team', '+agent-support', '+dev-tools'])):
            with self.subTest(previous=previous), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / 'enclave'
                root.mkdir()
                (root / 'config.json').write_text(json.dumps(
                    {} if previous is None else {'features': previous}))
                with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                        patch.object(native, 'configure_gateway'), patch.object(native, 'configure_aws'):
                    native.init(self.preset)
                    native.init(self.preset)
                self.assertEqual(json.loads((root / 'config.json').read_text())['features'], expected)

    def test_reinstalling_bundled_features_removes_hooks_dropped_by_a_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            hooks = root / 'extensions/features/agent-support/feature-entrypoint.d'
            native.install_bundled_features(root)
            (hooks / 'zz-retired.sh').write_text('#!/bin/sh\n')
            native.install_bundled_features(root)
            self.assertFalse((hooks / 'zz-retired.sh').exists())
            self.assertTrue((hooks / 'trust.sh').is_file())
            self.assertEqual([path.name for path in root.joinpath('extensions/features').iterdir()
                              if path.name.startswith('.')], [])

    def test_inspection_with_organization_settings_skips_all_session_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            for command in ('config', 'features', 'tools', '--help', '-h'):
                with self.subTest(command=command), patch.object(native, 'HERE', root), \
                        patch.object(native, 'read_json', return_value={
                            'upstream_proxy_env': 'https_proxy', 'host_ca_bundle': str(root / 'missing.pem')}), \
                        patch.dict(os.environ, {}, clear=True), \
                        patch.object(native, 'configure_gateway') as gateway, \
                        patch.object(native, 'configure_build_proxy') as build, \
                        patch.object(native, 'import_plugins') as plugins, \
                        patch.object(native, 'configure_aws') as aws, \
                        patch.object(native, 'configure_service_credentials') as credentials, \
                        patch.object(native, 'create_workspace') as workspace, \
                        patch.object(native.foreground, 'call', return_value=0) as call:
                    self.assertEqual(native.run('codex', [command]), 0)
                    self.assertEqual(call.call_args.args[0][1:], ['--tool', 'codex', command])
                    for setup in (gateway, build, plugins, aws, credentials, workspace):
                        setup.assert_not_called()

    def test_named_file_and_url_presets_complement_each_other_and_are_saved(self):
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary) / 'team.json'
            local.write_text(json.dumps({'allow_hosts': ['team.example', 'github.com']}))
            remote = [{'allow_hosts': ['remote.example'], 'upstream_proxy_env': 'TEAM_PROXY'},
                      {'direct_hosts': ['team.example'], 'allow_hosts': ['team.example']}]
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                    patch.object(native, 'urlopen', return_value=io.BytesIO(json.dumps(remote).encode())) as fetch, \
                    patch.object(native, 'prepare_resolvers', return_value=[]), patch.object(native, 'configure_aws'):
                native.init([self.preset, str(local), 'https://config.example/team.json'])
            fetch.assert_called_once_with('https://config.example/team.json', timeout=30)
            root = Path(temporary) / 'enclave'
            config = json.loads((root / 'config.json').read_text())
            network = json.loads((root / 'session-settings.json').read_text())
            self.assertIn('service.example', config['allow_domains'])
            self.assertIn('remote.example', config['allow_domains'])
            self.assertEqual(config['allow_domains'].count('github.com'), 1)
            self.assertIn('team.example', network['direct_hosts'])
            self.assertIn('service.example', network['direct_hosts'])
            self.assertEqual(network['upstream_proxy_env'], 'TEAM_PROXY')

    def test_invalid_presets_fail_before_writing_configuration(self):
        invalid = [[], [42], {'allow_hosts': 'example.com'}, {'direct_hosts': ['missing.example']},
                   {'upstream_proxy_env': False}, {'unknown': []}, '{invalid json',
                   {'aws_sso': {'start_url': 'http://example.test'}},
                   {'github_token_env': 'PATH'}, {'extensions': []},
                   {'host_credentials': {'gateway': {}}},
                   {'host_credentials': {'feature_auth': [{'kind': 'file', 'feature': 'team'}]}},
                   {'host_credentials': {'feature_auth': [{'kind': 'aws_sso_cache', 'feature': 'team'}]}}]
        with tempfile.TemporaryDirectory() as temporary:
            for data in invalid:
                body = data if isinstance(data, str) else json.dumps(data)
                with self.subTest(data=data), patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                        patch.object(native, 'urlopen', return_value=io.BytesIO(body.encode())):
                    with self.assertRaises(ValueError):
                        native.init('https://config.example/invalid.json')
                    self.assertFalse((Path(temporary) / 'enclave').exists())
            with patch.object(native, 'urlopen', side_effect=URLError('offline')):
                with self.assertRaisesRegex(ValueError, 'Cannot load preset'):
                    native.load_presets('https://config.example/team.json')

    def test_aws_sso_cache_import_accepts_aws_sso_from_any_merged_preset(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / 'cache.json'
            cache.write_text(json.dumps({'host_credentials': {'feature_auth': [
                {'kind': 'aws_sso_cache', 'feature': 'team'}]}}))
            settings = native.load_presets([str(cache), self.preset])
            self.assertEqual(settings['host_credentials']['feature_auth'][0]['kind'], 'aws_sso_cache')

    def test_url_presets_follow_only_https_redirects(self):
        from urllib.request import Request
        handler = native.HttpsOnlyRedirects()
        request = Request('https://presets.example/team.json')
        for target in ('http://presets.example/team.json', 'ftp://presets.example/team.json'):
            with self.subTest(target=target), self.assertRaisesRegex(URLError, 'non-HTTPS'):
                handler.redirect_request(request, None, 302, 'Found', {}, target)
        moved = handler.redirect_request(request, None, 301, 'Moved', {}, 'https://mirror.example/team.json')
        self.assertEqual(moved.full_url, 'https://mirror.example/team.json')

    def test_url_presets_require_https_and_a_bounded_size(self):
        with patch.object(native, 'urlopen') as fetch:
            with self.assertRaisesRegex(ValueError, 'must use https'):
                native.load_presets('http://config.example/team.json')
            fetch.assert_not_called()
        oversized = b'{"organization": "' + b'x' * native.MAX_URL_PRESET + b'"}'
        with patch.object(native, 'urlopen', return_value=io.BytesIO(oversized)):
            with self.assertRaisesRegex(ValueError, 'exceeds 1 MiB'):
                native.load_presets('https://config.example/team.json')

    def test_preset_hosts_are_normalized_to_lowercase(self):
        with tempfile.TemporaryDirectory() as temporary:
            preset = Path(temporary) / 'team.json'
            preset.write_text(json.dumps({'allow_hosts': ['Repo.Example'], 'direct_hosts': ['REPO.example']}))
            settings = native.load_presets(str(preset))
        self.assertIn('repo.example', settings['allow_hosts'])
        self.assertEqual(settings['direct_hosts'], ['repo.example'])

    def test_cli_accepts_lists_and_repeated_preset_flags_in_order(self):
        with patch('sys.argv', ['launcher', 'init', '--preset', 'DEFAULT', 'team.json',
                                '--preset', 'https://config.example/extra.json']), \
                patch.object(native, 'init') as initialize:
            self.assertEqual(native.main(), 0)
        initialize.assert_called_once_with(['DEFAULT', 'team.json', 'https://config.example/extra.json'], dev_profile=None,
                                           refresh_sources=['DEFAULT', 'team.json', 'https://config.example/extra.json'])

    def test_repeated_setup_preserves_user_settings_and_uses_native_secrets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'enclave'
            root.mkdir()
            (root/'config.json').write_text(json.dumps(dict(tool='claude', features=['python-dev'],
                allow_domains=['existing.example'], custom_setting=True)))
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary),                     patch.object(native, 'configure_gateway'):
                native.init(self.preset)
                native.init(self.preset)
            config = json.loads((root/'config.json').read_text())
            self.assertEqual(config['tool'], 'claude')
            self.assertTrue(config['custom_setting'])
            self.assertEqual(config['features'], ['python-dev', 'team', 'agent-support', 'dev-tools', 'nested-podman'])
            nested = root / 'extensions/features/nested-podman'
            self.assertIn('defaultEnabled: true', (nested / 'spec.yaml').read_text())
            self.assertTrue((nested / 'runner.py').is_file())
            self.assertFalse((nested / 'smoke/target').exists())
            self.assertIn('existing.example', config['allow_domains'])
            self.assertEqual(config['auth_scope'], 'shared')
            self.assertEqual(config['backend'], 'podman')
            spec = (root/'extensions/features/team/spec.yaml').read_text()
            self.assertIn('name: team', spec)
            opencode = root / 'extensions/tools/opencode'
            self.assertIn('@opencode/cli@2.4.1', (opencode / 'install.sh').read_text())
            self.assertNotIn('experimental', json.loads((opencode / 'templates/settings.json').read_text()))
            self.assertTrue((root / 'tools/opencode/jeap-aws-config').is_file())

    def test_opencode_pin_is_identical_in_scripts_and_readme(self):
        import re
        here = Path(native.__file__).parent
        pins = {path.name: set(re.findall(r'@opencode/cli@([0-9][^ `]*)', path.read_text()))
                for path in (here / 'opencode/install.sh', here / 'opencode/check-update.sh', here / 'README.md')}
        self.assertEqual(len(set.union(*pins.values())), 1, pins)
        self.assertTrue(all(pins.values()), pins)

    def test_init_retires_old_clipboard_feature_without_changing_other_features(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'enclave'
            retired = root / 'extensions/features/clipboard'
            retired.mkdir(parents=True)
            (retired / 'spec.yaml').write_text('name: clipboard\n')
            native.write_json(root / 'config.json', {'features': ['+clipboard', '+custom']})
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), patch.object(native, 'configure_gateway'):
                native.init('DEFAULT')
            self.assertFalse(retired.exists())
            features = native.read_json(root / 'config.json')['features']
            self.assertNotIn('+clipboard', features)
            self.assertIn('+custom', features)

    def test_selected_ca_bundle_is_staged_without_private_keys_or_stale_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            bundle = root / 'trust.pem'
            bundle.write_text(PEM_KEY + PEM_CERTIFICATE)
            for settings in ({'host_ca_bundle': str(bundle)}, {}):
                with self.subTest(settings=settings), patch.object(native, 'HERE', root), \
                        patch.object(native, 'read_json', return_value=settings), \
                        patch.dict(os.environ, JEAP_HOST_CA_BUNDLE='/stale.pem', XDG_STATE_HOME=temporary), \
                        patch.object(native, 'import_plugins'), patch.object(native, 'configure_build_proxy'), \
                        patch.object(native, 'configure_gateway'), \
                        patch.object(native.foreground, 'call', return_value=0) as call:
                    native.run('codex', ['--mount-workspace', '--no-banner'])
                staged = call.call_args.kwargs['env'].get('JEAP_HOST_CA_BUNDLE')
                if settings:
                    self.assertTrue(staged.startswith(str(root / 'jeap-agent-sandbox/ca/')))
                    self.assertEqual(Path(staged).read_text(), PEM_CERTIFICATE)
                else:
                    self.assertIsNone(staged)

    def test_ca_bundle_without_certificates_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            key = Path(temporary) / 'id_rsa'
            key.write_text(PEM_KEY)
            with self.assertRaisesRegex(ValueError, 'no PEM certificates'):
                docker_build.stage_ca_bundle(str(key), Path(temporary) / 'ca')
            with self.assertRaisesRegex(ValueError, 'readable PEM file'):
                docker_build.stage_ca_bundle(str(Path(temporary) / 'missing.pem'), Path(temporary) / 'ca')

    def test_agent_arguments_after_double_dash_are_not_launcher_flags(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            with patch.object(native, 'HERE', root), patch.object(native, 'read_json', return_value={}), \
                    patch.object(native, 'import_plugins'), patch.object(native, 'configure_build_proxy'), \
                    patch.object(native, 'create_workspace') as workspace, \
                    patch.object(native.foreground, 'call', return_value=0) as call:
                native.run('codex', ['--mount-workspace', '--no-banner', '--', '--no-banner', '--mount-workspace'])
            workspace.assert_not_called()
            self.assertEqual(call.call_args.args[0][-3:], ['--', '--no-banner', '--mount-workspace'])

    def test_alias_forwards_native_arguments_and_current_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'enclave-runtime').write_bytes(b'\x7fELFfixture')
            with patch.object(native, 'HERE', root),                     patch.object(native, 'read_json', return_value={}),                     patch.object(native, 'configure_build_proxy'), patch.object(native, 'import_plugins'),                     patch.object(native.foreground, 'call', return_value=0) as call:
                native.run('claude', ['config'])
            command = call.call_args.args[0]
            self.assertEqual(command[1:], ['--tool', 'claude', 'config'])
            self.assertIsNone(call.call_args.kwargs['cwd'])
            self.assertEqual(call.call_args.kwargs['env']['HOME'], os.environ['HOME'])

    def test_workspace_mount_is_explicit_for_all_agents(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'enclave-runtime').write_bytes(b'\x7fELFfixture')
            for agent in native.AGENTS:
                with self.subTest(agent=agent), patch.object(native, 'HERE', root), \
                        patch.object(native, 'read_json', return_value={}), \
                        patch.object(native, 'configure_build_proxy'), patch.object(native, 'import_plugins'), \
                        patch.object(native, 'create_workspace') as create, \
                        patch.object(native.foreground, 'call', return_value=0) as call:
                    native.run(agent, ['--mount-workspace', '-p', 'config'])
                    create.assert_not_called()
                    self.assertEqual(call.call_args.args[0][1:], ['--tool', agent, '--backend', 'podman', '-p', 'config'])
                    self.assertIsNone(call.call_args.kwargs['cwd'])

    def test_default_agents_use_snapshot_even_when_prompt_is_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'enclave-runtime').write_bytes(b'\x7fELFfixture')
            work, control = root/'workspace', root/'control'
            for agent in native.AGENTS:
                with self.subTest(agent=agent), patch.object(native, 'HERE', root), \
                        patch.object(native, 'read_json', return_value={}), \
                        patch.object(native, 'configure_build_proxy'), patch.object(native, 'import_plugins'), \
                        patch.object(native, 'create_workspace', return_value=(work,control)), \
                        patch.object(native, 'export_changes', return_value=root/'changes.patch') as export, \
                        patch.object(native.foreground, 'call', return_value=0) as call:
                    native.run(agent, ['-p', 'config'])
                    self.assertEqual(call.call_args.kwargs['cwd'], work)
                    self.assertEqual(call.call_args.args[0][1:5],
                                     ['--tool', agent, '--add-sensitive-dir', str(work)])
                    export.assert_called_once_with(work, control)

    def test_setup_reuses_auth_for_all_agents_without_selecting_login_method(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'enclave'
            root.mkdir()
            (root / 'config.json').write_text(json.dumps(dict(
                auth_scope='project', ephemeral=True,
                tool_overrides={'codex': {'no_api_key': True, 'custom': 'keep'}})))
            (root / 'preset-state.json').write_text('{}')  # pre-release installation
            full = root / 'tools/codex/config.toml'
            full.parent.mkdir(parents=True)
            full.write_text('model = "test-model"\nforced_login_method = "chatgpt"\n'
                            'cli_auth_credentials_store = "file"\n')
            auth_patch = root / 'patches/codex/config.toml'
            auth_patch.parent.mkdir(parents=True)
            auth_patch.write_text('forced_login_method = "chatgpt"\n'
                                  'cli_auth_credentials_store = "file"\n')
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                    patch.object(native, 'configure_gateway'), \
                    patch.object(native, 'configure_aws'):
                native.init(self.preset)
                native.init(self.preset)
            config = json.loads((root / 'config.json').read_text())
            self.assertEqual(config['auth_scope'], 'project')
            self.assertTrue(config['ephemeral'])
            self.assertEqual(config['tool_overrides']['codex'], {'custom': 'keep'})
            self.assertEqual(native.read_config(full, toml=True), {'model': 'test-model'})
            self.assertFalse(auth_patch.exists())

    def test_codex_auth_cleanup_runs_once_and_never_on_new_installations(self):
        values = 'forced_login_method = "chatgpt"\ncli_auth_credentials_store = "file"\n'
        for prior_state in (None, {'migrations': ['codex-auth-defaults']}):
            with self.subTest(prior_state=prior_state), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / 'enclave'
                root.mkdir()
                (root / 'config.json').write_text(json.dumps({'tool_overrides': {'codex': {'no_api_key': True}}}))
                if prior_state is not None:
                    (root / 'preset-state.json').write_text(json.dumps(prior_state))
                user = root / 'patches/codex/config.toml'
                user.parent.mkdir(parents=True)
                user.write_text(values)
                with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                        patch.object(native, 'configure_gateway'), patch.object(native, 'configure_aws'):
                    native.init(self.preset)
                    native.init(self.preset)
                self.assertEqual(user.read_text(), values)
                config = json.loads((root / 'config.json').read_text())
                self.assertEqual(config['tool_overrides']['codex'], {'no_api_key': True})
                state = json.loads((root / 'preset-state.json').read_text())
                self.assertEqual(state['migrations'], ['codex-auth-defaults'])

    def test_failed_codex_auth_cleanup_is_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'enclave'
            root.mkdir()
            (root / 'preset-state.json').write_text('{}')
            user = root / 'patches/codex/config.toml'
            user.parent.mkdir(parents=True)
            user.write_text('forced_login_method = "chatgpt"\ninvalid toml\n')
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                    patch.object(native, 'configure_gateway'), patch.object(native, 'configure_aws'):
                with self.assertRaises(ValueError):
                    native.init(self.preset)
                self.assertNotIn('migrations', json.loads((root / 'preset-state.json').read_text()))
                user.write_text('model = "m"\nforced_login_method = "chatgpt"\n')
                native.init(self.preset)
            self.assertEqual(user.read_text(), 'model = "m"\n')

    def test_failed_codex_config_write_is_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'enclave'
            root.mkdir()
            (root / 'preset-state.json').write_text('{}')
            (root / 'config.json').write_text(json.dumps({'tool_overrides': {'codex': {'no_api_key': True}}}))
            write = native.write_json

            def fail_config(path, data):
                if path.name == 'config.json':
                    raise OSError('disk full')
                write(path, data)
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                    patch.object(native, 'configure_gateway'), patch.object(native, 'configure_aws'):
                with patch.object(native, 'write_json', side_effect=fail_config), self.assertRaises(OSError):
                    native.init(self.preset)
                self.assertNotIn('migrations', json.loads((root / 'preset-state.json').read_text()))
                native.init(self.preset)
            config = json.loads((root / 'config.json').read_text())
            self.assertNotIn('no_api_key', config['tool_overrides']['codex'])

    def test_auth_cleanup_preserves_different_user_choices(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / 'patches/codex/config.toml'
            config.parent.mkdir(parents=True)
            contents = 'forced_login_method = "api"\ncli_auth_credentials_store = "keyring"\n'
            config.write_text(contents)
            native.remove_legacy_codex_auth_defaults(root)
            self.assertEqual(config.read_text(), contents)

    def test_auth_cleanup_keeps_comments_and_table_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / 'tools/codex/config.toml'
            config.parent.mkdir(parents=True)
            config.write_text('# my model choice\nmodel = "m"\nforced_login_method = "chatgpt"  # old\n'
                              '[profiles.x]\nforced_login_method = "chatgpt"\n')
            native.remove_legacy_codex_auth_defaults(root)
            self.assertEqual(config.read_text(), '# my model choice\nmodel = "m"\n'
                                                 '[profiles.x]\nforced_login_method = "chatgpt"\n')

    def test_fresh_setup_does_not_create_codex_auth_overrides(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, XDG_CONFIG_HOME=temporary), \
                    patch.object(native, 'configure_gateway'), \
                    patch.object(native, 'configure_aws'):
                native.init(self.preset)
            root = Path(temporary) / 'enclave'
            config = json.loads((root / 'config.json').read_text())
            self.assertNotIn('tool_overrides', config)
            self.assertEqual(config['auth_scope'], 'shared')
            self.assertFalse(config['ephemeral'])
            self.assertFalse((root / 'patches/codex/config.toml').exists())

    def test_version_does_not_prepare_network_or_pass_tool_flag(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            with patch.object(native, 'HERE', root), \
                    patch.object(native, 'read_json', return_value={}), \
                    patch.object(native, 'configure_build_proxy') as proxy, \
                    patch.object(native.foreground, 'call', return_value=0) as call:
                native.run('codex', ['version'])
            self.assertEqual(call.call_args.args[0], [str(root / 'enclave-runtime'), 'version'])
            proxy.assert_not_called()

    def test_version_reports_installed_release_or_source_checkout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertIn('development (source checkout)', native.version_text(root))
            (root / 'RELEASE.json').write_text(json.dumps({'version': '1.2.3', 'enclave_revision': 'abc'}))
            self.assertEqual(native.version_text(root), 'jeap-agent-sandbox 1.2.3 (Enclave revision abc)')

    def test_export_writes_patch_only_for_session_directories(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.dict(os.environ, XDG_STATE_HOME=str(Path(temporary) / 'state')):
            source = Path(temporary) / 'source'
            source.mkdir()
            workspace, control = native.create_workspace(source)
            (workspace / 'result.txt').write_text('background result\n')
            with patch('sys.stdout', io.StringIO()), patch('sys.stderr', io.StringIO()) as note:
                self.assertEqual(native.export_session([str(workspace)]), 0)
            self.assertIn('incomplete if the session is still running', note.getvalue())
            self.assertIn('+background result', (control.parent / 'changes.patch').read_text())
            for invalid in ([str(source)], [str(workspace.parent / 'control')], []):
                with self.subTest(arguments=invalid), self.assertRaises(ValueError):
                    native.export_session(invalid)

    def test_accepted_update_reloads_policy_and_ca_before_starting_session(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            old_bundle, new_bundle = root / 'old.pem', root / 'new.pem'
            old_bundle.write_text(PEM_CERTIFICATE)
            new_bundle.write_text(PEM_CERTIFICATE.replace('MIIB', 'MIIC'))
            settings = {'host_ca_bundle': str(old_bundle)}
            config = {'allow_domains': ['old.example']}

            def read(path):
                return dict(settings if path.name == 'session-settings.json' else config)

            def update(_root, apply):
                self.assertIs(apply, native.init)
                settings['host_ca_bundle'] = str(new_bundle)
                config['allow_domains'] = ['new.example']
                return True

            def gateway(profile, staging, env):
                self.assertEqual(json.loads(profile.read_text())['allow_hosts'], ['new.example'])

            with patch.object(native, 'HERE', root), patch.object(native, 'read_json', side_effect=read), \
                    patch.dict(os.environ, XDG_STATE_HOME=temporary), \
                    patch.object(native, 'offer_updates', side_effect=update), \
                    patch.object(native, 'import_plugins'), patch.object(native, 'configure_build_proxy'), \
                    patch.object(native, 'configure_gateway', side_effect=gateway), \
                    patch.object(native.foreground, 'call', return_value=0) as launch:
                native.run('codex', ['--mount-workspace', '--no-banner', '--no-rebuild'])
            self.assertIn('MIIC', Path(launch.call_args.kwargs['env']['JEAP_HOST_CA_BUNDLE']).read_text())
            self.assertNotIn('--no-rebuild', launch.call_args.args[0])

    def test_update_failure_prevents_session_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            with patch.object(native, 'HERE', root), patch.object(native, 'read_json', return_value={}), \
                    patch.object(native, 'offer_updates', side_effect=ValueError('Update failed')), \
                    patch.object(native.foreground, 'call') as launch:
                with self.assertRaisesRegex(ValueError, 'Update failed'):
                    native.run('codex', ['--no-banner'])
                launch.assert_not_called()


class ForegroundChild(unittest.TestCase):
    CHILD = ("import os, pathlib, signal, sys, time\n"
             "count = []\n"
             "def stop(*_):\n"
             "    count.append(1)\n"
             "    if len(count) > 1: return\n"
             "    time.sleep(0.5); pathlib.Path(sys.argv[1]).write_text(str(len(count))); sys.exit(7)\n"
             "signal.signal(signal.SIGINT, stop)\npathlib.Path(sys.argv[2]).write_text(str(os.getpid()))\n"
             "while True: time.sleep(0.05)\n")

    def launcher(self, directory):
        marker, ready = Path(directory) / 'cleaned', Path(directory) / 'ready'
        code = ('import sys, foreground; '
                f'sys.exit(foreground.call([sys.executable, "-c", {self.CHILD!r}, {str(marker)!r}, {str(ready)!r}]))')
        return marker, ready, [sys.executable, '-c', code]

    @staticmethod
    def wait_for(path):
        deadline = time.monotonic() + 10
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)

    def test_terminal_signals_reach_the_child_once_and_it_cleans_up(self):
        import pty
        for delivery in ('ctrl-c', 'launcher-pid', 'launcher-group', 'foreground-group', 'stop-resume'):
            with self.subTest(delivery=delivery), tempfile.TemporaryDirectory() as temporary:
                marker, ready, command = self.launcher(temporary)
                pid, terminal = pty.fork()
                if pid == 0:
                    os.chdir(Path(native.__file__).parent)
                    os.execv(command[0], command)
                reaped = False
                try:
                    self.wait_for(ready)
                    self.assertTrue(ready.exists())
                    if delivery == 'ctrl-c':
                        os.write(terminal, b'\x03')
                    elif delivery == 'launcher-pid':
                        os.kill(pid, signal.SIGINT)
                    elif delivery == 'launcher-group':
                        os.killpg(pid, signal.SIGINT)
                    elif delivery == 'stop-resume':
                        os.write(terminal, b'\x1a')  # Ctrl-Z stops the foreground child.
                        deadline = time.monotonic() + 10
                        stopped = False
                        while time.monotonic() < deadline:
                            waited, status = os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
                            if waited:
                                stopped = os.WIFSTOPPED(status)
                                break
                            time.sleep(0.05)
                        self.assertTrue(stopped, 'launcher did not follow the suspended child')
                        self.assertEqual(os.tcgetpgrp(terminal), pid)
                        os.kill(pid, signal.SIGCONT)
                        os.kill(pid, signal.SIGINT)
                    else:
                        os.killpg(os.tcgetpgrp(terminal), signal.SIGINT)
                    self.wait_for(marker)
                    self.assertTrue(marker.exists(), 'SIGINT did not complete child cleanup')
                    _, status = os.waitpid(pid, 0)
                    reaped = True
                    self.assertEqual(marker.read_text(), '1')
                    self.assertEqual(os.waitstatus_to_exitcode(status), 7)
                finally:
                    if not reaped:
                        if ready.exists() and ready.read_text():
                            try:
                                os.killpg(int(ready.read_text()), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        os.killpg(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)
                    os.close(terminal)

    def test_nonterminal_signals_reach_the_child_once(self):
        for delivery in (os.kill, os.killpg):
            with self.subTest(delivery=delivery.__name__), tempfile.TemporaryDirectory() as temporary:
                marker, ready, command = self.launcher(temporary)
                process = subprocess.Popen(command, cwd=Path(native.__file__).parent,
                                           start_new_session=True, stderr=subprocess.PIPE)
                try:
                    self.wait_for(ready)
                    self.assertTrue(ready.exists())
                    delivery(process.pid, signal.SIGINT)
                    _, error = process.communicate(timeout=10)
                finally:
                    if process.poll() is None:
                        if ready.exists() and ready.read_text():
                            try:
                                os.killpg(int(ready.read_text()), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()
                self.assertEqual(marker.read_text(), '1')
                self.assertEqual(process.returncode, 7)
                self.assertNotIn(b'KeyboardInterrupt', error)

    def test_shell_bg_and_fg_recheck_terminal_ownership(self):
        import pty
        import select
        import shlex

        for background in (True, False):
            with self.subTest(background=background), tempfile.TemporaryDirectory() as temporary:
                ready = Path(temporary) / 'ready'
                restored = Path(temporary) / 'restored'
                started = Path(temporary) / 'started'
                child = ("import os, pathlib; "
                         f"pathlib.Path({str(ready)!r}).write_text(str(os.getpid())); "
                         "assert input() == 'hello'")
                launcher = ("import os, pathlib, sys, foreground; "
                            f"pathlib.Path({str(started)!r}).write_text(str(os.getpid())); "
                            f"assert foreground.call([sys.executable, '-c', {child!r}]) == 0; "
                            "assert os.tcgetpgrp(0) == os.getpgrp(); "
                            f"pathlib.Path({str(restored)!r}).touch()")
                command = shlex.join([sys.executable, '-c', launcher])
                pid, terminal = pty.fork()
                if pid == 0:
                    os.chdir(Path(native.__file__).parent)
                    os.execv('/bin/bash', ['bash', '--noprofile', '--norc', '-i'])

                def expect_line(expected):
                    output = b''
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        if select.select([terminal], [], [], 0.1)[0]:
                            output += os.read(terminal, 4096)
                            if expected in output.replace(b'\r', b'').split(b'\n'):
                                return
                    self.fail(f'Shell did not report {expected!r}: {output!r}')

                try:
                    os.write(terminal, (command + (' &\n' if background else '\n')).encode())
                    self.wait_for(ready)
                    self.assertTrue(ready.exists())
                    if not background:
                        os.write(terminal, b'\x1a')
                        deadline = time.monotonic() + 10
                        while os.tcgetpgrp(terminal) != pid and time.monotonic() < deadline:
                            time.sleep(0.05)
                        self.assertEqual(os.tcgetpgrp(terminal), pid)
                    os.write(terminal, b"wait %1; printf '\\nSTOPPED\\n'\n")
                    expect_line(b'STOPPED')
                    self.assertEqual(os.tcgetpgrp(terminal), pid)
                    # bg must leave the shell in control; the reader stops again.
                    os.write(terminal, b"bg %1; wait %1; printf '\\nBACKGROUND\\n'\n")
                    expect_line(b'BACKGROUND')
                    self.assertEqual(os.tcgetpgrp(terminal), pid)
                    os.write(terminal, b"fg %1; printf '\\nFINISHED\\n'\nhello\n")
                    expect_line(b'FINISHED')
                    self.assertTrue(restored.exists(), 'launcher did not recover terminal ownership')
                    self.assertEqual(os.tcgetpgrp(terminal), pid)
                finally:
                    # Clean up even if a regression leaves the job suspended.
                    for pid_file in (ready, started):
                        if pid_file.exists() and pid_file.read_text():
                            try:
                                os.killpg(int(pid_file.read_text()), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                    os.close(terminal)

    def test_terminal_input_and_foreground_ownership_are_restored(self):
        import pty
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / 'result'
            child = "import os; assert os.tcgetpgrp(0) == os.getpgrp(); assert input() == 'hello'"
            code = ("import os, pathlib, sys, foreground; "
                    "group = os.tcgetpgrp(0); "
                    f"result = foreground.call([sys.executable, '-c', {child!r}]); "
                    "assert result == 0; assert os.tcgetpgrp(0) == group; "
                    f"pathlib.Path({str(marker)!r}).touch()")
            pid, terminal = pty.fork()
            if pid == 0:
                os.chdir(Path(native.__file__).parent)
                os.execv(sys.executable, [sys.executable, '-c', code])
            reaped = False
            try:
                os.write(terminal, b'hello\n')
                self.wait_for(marker)
                self.assertTrue(marker.exists())
                _, status = os.waitpid(pid, 0)
                reaped = True
                self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            finally:
                if not reaped:
                    group = os.tcgetpgrp(terminal)
                    if group > 0 and group != pid:
                        os.killpg(group, signal.SIGKILL)
                    os.killpg(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                os.close(terminal)


class CommandLine(unittest.TestCase):
    def test_agent_arguments_bypass_the_launcher_parser(self):
        for arguments in (['--help'], ['-h'], ['--he'], ['--', '--no-banner'], ['exec', '--', '-h']):
            with self.subTest(arguments=arguments), patch('sys.argv', ['launcher', 'codex', *arguments]), \
                    patch.object(native, 'run', return_value=0) as run:
                lock = object()
                self.assertEqual(native.main(lock), 0)
                run.assert_called_once_with('codex', arguments, lock)

    def test_help_uses_the_installed_command_name(self):
        for arguments, expected in ((['--help'], 'usage: jeap-agent-sandbox [-h] COMMAND'),
                                    (['export', '--help'], 'Usage: jeap-agent-sandbox export SESSION_DIRECTORY')):
            with self.subTest(arguments=arguments), patch('sys.argv', ['launcher', *arguments]), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                try:
                    native.main()
                except SystemExit as exit_status:
                    self.assertEqual(exit_status.code, 0)
                self.assertIn(expected, output.getvalue())

    def test_example_bundle_preset_loads(self):
        preset = Path(__file__).resolve().parents[2] / 'examples/team-sandbox/presets/team.json'
        extensions = native.load_presets(['DEFAULT', str(preset)])['extensions']
        self.assertEqual(Path(extensions['team-tools']), (preset.parent / '../features/team-tools').resolve())
        self.assertTrue((Path(extensions['team-tools']) / 'spec.yaml').is_file())
