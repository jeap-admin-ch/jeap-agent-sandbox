import base64
import configparser
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess

import host_credentials as credentials
from aws_setup import configure_aws


class HostCredentials(unittest.TestCase):
    def test_mutable_url_preset_cannot_request_host_credentials(self):
        import io
        import native
        source = io.BytesIO(b'{"host_credentials":{"gateway":[]}}')
        with patch.object(native, 'urlopen', return_value=source):
            with self.assertRaisesRegex(ValueError, 'commit-pinned'):
                native.load_presets('https://example.org/preset.json')

    def test_session_overrides_control_feature_auth_only_before_agent_separator(self):
        import native
        for config, args, expected in [
                ({}, ['--auth-scope=project'], False), ({}, ['--ephemeral'], False),
                ({'ephemeral': True}, [], False), ({'auth_scope': 'project'}, [], False),
                ({'ephemeral': True}, ['--ephemeral=false'], True),
                ({'ephemeral': True}, ['--ephemeral', '--ephemeral=0'], True),
                ({'ephemeral': True}, ['--', '--ephemeral=false'], False),
                ({}, ['--ephemeral=false', '--ephemeral=T'], False),
                ({}, ['--name', '--ephemeral'], True),
                ({'auth_scope': 'project'}, ['--auth-scope', 'shared'], True),
                ({}, ['--', '--ephemeral'], True)]:
            with self.subTest(args=args, config=config):
                self.assertEqual(native.shared_feature_auth(config, native.launcher_part(args)), expected)

    def test_explicit_account_without_match_disables_generic_fallback(self):
        import native
        settings = {'github_token_env': 'GH_TOKEN', 'host_credentials': {
            'gateway': [self.gh_record(suffix='_missing')]}}
        with patch.object(native, 'import_plugins'), patch.object(native, 'prepare_host_credentials'), \
                patch.object(native, 'configure_service_credentials') as fallback:
            native.prepare_agent(None, 'codex', {}, settings)
        fallback.assert_not_called()

    def test_cache_read_failure_prevents_replacement(self):
        with patch.object(credentials.os, 'open', side_effect=PermissionError(13, 'denied')):
            with self.assertRaises(PermissionError):
                credentials.cached_entry(5, 'entry.json')

    def test_ipv6_origin_and_gateway_names(self):
        target = credentials.origin('https://[::1]:8443')
        self.assertTrue(credentials.same_origin('https://[::1]:8443', target))
        record = self.gh_record(suffix='_team')
        with self.assertRaises(ValueError):
            credentials.validate({'gateway': [{**record, 'variable': 'LD_PRELOAD'}]})

    def test_kubeconfig_filename_is_a_leaf_and_duplicate_features_are_rejected(self):
        import native
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.private_json(root / 'input', self.kubeconfig_data())
            record = {'kind': 'kubeconfig', 'feature': 'team', 'origin': 'https://api.example.org:6443',
                      'path': str(source), 'filename': 'team.config'}
            imports = credentials.validate({'feature_auth': [record]})
            settings = {'host_credentials': imports}
            credentials.prepare(root, root / 'state', {}, settings)
            self.assertTrue((root / 'state/features/team/auth/kube/team.config').is_file())
            with self.assertRaises(ValueError):
                credentials.validate({'feature_auth': [{**record, 'filename': '../outside'}]})
            preset = root / 'preset.json'
            preset.write_text(json.dumps(settings))
            with self.assertRaisesRegex(ValueError, 'one kubeconfig'):
                native.load_presets([str(preset), str(preset)])

    def test_missing_optional_registry_selections_are_skipped(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'registry.json'
            record = {'path': str(path), 'entry': 'jira', 'origin': 'https://api.example.org'}
            for data in ({}, {'bitbucket': {'baseUrl': 'https://other.example.org', 'token': 'fixture'}}):
                with self.subTest(data=data):
                    self.private_json(path, data)
                    self.assertIsNone(credentials.json_map(record))
            for resolver in (credentials.json_entry, credentials.argocd_token):
                for data in ([], [{'baseUrl': 'https://other.example.org', 'token': 'fixture'}]):
                    with self.subTest(resolver=resolver.__name__, data=data):
                        self.private_json(path, data)
                        self.assertIsNone(resolver(record))

    def test_present_invalid_map_entries_still_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'registry.json'
            record = {'path': str(path), 'entry': 'jira', 'origin': 'https://api.example.org'}
            invalid = [None, [], 'invalid', {'jira': None}, {'jira': {}},
                       {'jira': {'baseUrl': 'https://other.example.org', 'token': 'fixture'}},
                       {'jira': {'baseUrl': record['origin'], 'token': 'invalid token'}},
                       {'jira': {'baseUrl': record['origin'], 'token': ''}}]
            for data in invalid:
                with self.subTest(data=data):
                    self.private_json(path, data)
                    with self.assertRaises(ValueError):
                        credentials.json_map(record)

    def test_malformed_ambiguous_or_invalid_list_entries_still_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'registry.json'
            record = {'path': str(path), 'origin': 'https://api.example.org'}
            valid = {'baseUrl': record['origin'], 'token': 'fixture'}
            invalid = [None, {}, 'invalid', [42], [valid, valid],
                       [{'baseUrl': record['origin'], 'token': ''}],
                       [{'baseUrl': record['origin'], 'token': 'invalid token'}],
                       [{'baseUrl': 'https://api.example.org/jenkins', 'token': 'fixture'}],
                       [{'baseUrl': 'https://user@api.example.org', 'token': 'fixture'}],
                       [valid, {'baseUrl': 'https://API.example.org:443/', 'token': 'fixture'}]]
            for resolver in (credentials.json_entry, credentials.argocd_token):
                for data in invalid:
                    with self.subTest(resolver=resolver.__name__, data=data):
                        self.private_json(path, data)
                        with self.assertRaises(ValueError):
                            resolver(record)

    def test_unrelated_list_entries_are_skipped_without_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'registry.json'
            record = {'path': str(path), 'origin': 'https://api.example.org'}
            unrelated = [{'baseUrl': 'https://ci.example.org/jenkins', 'token': 'other'},
                         {'baseUrl': 'http://api.example.org', 'token': 'other'},
                         {'baseUrl': 'https://api.example.org:8443', 'token': 'other'},
                         {'baseUrl': 'https://api.example.org:invalid', 'token': 'other'},
                         {'baseUrl': 42}, {'token': 'other'}, {}]
            for resolver in (credentials.json_entry, credentials.argocd_token):
                with self.subTest(resolver=resolver.__name__):
                    self.private_json(path, unrelated + [{'baseUrl': 'https://api.example.org/', 'token': 'fixture'}])
                    self.assertEqual(resolver(record), 'fixture')
                    self.private_json(path, unrelated)
                    self.assertIsNone(resolver(record))

    def test_agent_preparation_accepts_partial_credentials_and_preserves_existing_logins(self):
        import native
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            root, state = home / 'config', home / 'state/enclave'
            self.feature(root, ['BITBUCKET_PAT', 'JIRA_PAT', 'CONFLUENCE_PAT'])
            path = self.private_json(home / 'registry.json', {
                'bitbucket': {'baseUrl': 'https://bitbucket.example.org', 'token': 'fixture'}})
            stored = self.private_json(state / 'features/team/auth/existing.json', {'login': 'keep'})
            before = stored.read_bytes()
            settings = {'host_credentials': {'gateway': [
                {'kind': 'json_map', 'feature': 'team', 'variable': product.upper() + '_PAT',
                 'entry': product, 'path': str(path), 'origin': f'https://{product}.example.org'}
                for product in ('bitbucket', 'jira', 'confluence')]}}
            env = {'HOME': str(home), 'XDG_STATE_HOME': str(home / 'state')}
            with patch.object(native, 'import_plugins'):
                native.prepare_agent(root, 'codex', env, settings)
            self.assertEqual(env['BITBUCKET_PAT'], 'fixture')
            self.assertNotIn('JIRA_PAT', env)
            self.assertNotIn('CONFLUENCE_PAT', env)
            self.assertEqual(stored.read_bytes(), before)

    def test_agent_imports_credentials_into_the_native_enclave_mount_source(self):
        import native
        for selected in (None, '', 'relative-state', 'absolute'):
            with self.subTest(xdg=selected), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                xdg = str(home / 'custom-state') if selected == 'absolute' else selected
                env = {'HOME': str(home)}
                if xdg is not None:
                    env['XDG_STATE_HOME'] = xdg
                # The exact pinned Enclave runtime maps StoreKindFeatureAuth to
                # <absolute XDG_STATE_HOME or HOME/.local/state>/enclave/features/NAME/auth.
                base = home / 'custom-state' if selected == 'absolute' else home / '.local/state'
                native_auth = base / 'enclave/features/team/auth'
                source = self.private_json(home / 'source-kubeconfig.json', {
                    'current-context': 'selected',
                    'contexts': [{'name': 'selected', 'context': {'cluster': 'cluster', 'user': 'user'}}],
                    'clusters': [{'name': 'cluster', 'cluster': {'server': 'https://api.example.org'}}],
                    'users': [{'name': 'user', 'user': {'token': 'kube-fixture'}}],
                })
                cache_name = hashlib.sha1(b'host-session').hexdigest() + '.json'
                self.private_json(home / '.aws/sso/cache' / cache_name,
                                  {'startUrl': 'https://login.example/start', 'accessToken': 'sso-fixture'})
                settings = {
                    'aws_sso': {'start_url': 'https://login.example/start', 'region': 'eu-west-1', 'session': 'team'},
                    'host_credentials': {'feature_auth': [
                        {'kind': 'kubeconfig', 'feature': 'team', 'path': str(source),
                         'origin': 'https://api.example.org'},
                        {'kind': 'aws_sso_cache', 'feature': 'team'},
                    ]},
                }
                with patch.dict(os.environ, env, clear=True), patch.object(native, 'import_plugins'):
                    native.prepare_agent(home / 'config', 'codex', env, settings)
                kube = json.loads((native_auth / 'kube/agents-dev.config').read_text())
                sso = json.loads((native_auth / 'sso/cache' / cache_name).read_text())
                self.assertEqual(kube['users'][0]['user']['token'], 'kube-fixture')
                self.assertEqual(sso['accessToken'], 'sso-fixture')
                self.assertFalse((base / 'jeap-agent-sandbox/features').exists())

    def kubeconfig_data(self):
        return {
            'apiVersion': 'v1', 'kind': 'Config', 'current-context': 'selected',
            'contexts': [{'name': 'selected', 'context': {
                'cluster': 'cluster', 'user': 'user', 'namespace': 'team'}}],
            'clusters': [{'name': 'cluster', 'cluster': {
                'server': 'https://api.example.org:6443',
                'certificate-authority-data': 'fixture'}}],
            'users': [{'name': 'user', 'user': {'token': 'kube-token'}}],
            'preferences': {'unrelated': 'discarded'},
        }

    def private_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        return path

    def feature(self, root, variables):
        path = root / 'extensions/features/team/spec.yaml'
        path.parent.mkdir(parents=True)
        path.write_text('environment:\n  proxyManaged: [' + ', '.join(variables) + ']\n')

    def test_gateway_entries_and_argocd_cli_sessions_are_resolved_without_files_in_the_container(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            root, state = home / 'config', home / 'state'
            self.feature(root, ['TEAM_BASIC', 'TEAM_ARGO'])
            jenkins = self.private_json(home / 'jenkins.json', [
                {'baseUrl': 'https://ci.example.org', 'user': 'alice', 'token': 'jenkins-token'}])
            session = self.private_json(home / 'argocd-session.json', {
                'contexts': [{'name': 'team', 'server': 'argo.example.org', 'user': 'alice'}],
                'servers': [{'server': 'argo.example.org'}],
                'users': [{'name': 'alice', 'auth-token': 'argocd-token'}],
            })
            registry = self.private_json(home / 'argocd.json', [
                {'baseUrl': 'https://argo.example.org', 'cliContext': 'team', 'cliConfig': str(session)}])
            settings = {'host_credentials': {'gateway': [
                {'kind': 'json_entry', 'feature': 'team', 'variable': 'TEAM_BASIC',
                 'path': str(jenkins), 'origin': 'https://ci.example.org',
                 'user_field': 'user', 'encoding': 'basic'},
                {'kind': 'argocd', 'feature': 'team', 'variable': 'TEAM_ARGO',
                 'path': str(registry), 'origin': 'https://argo.example.org'},
            ], 'feature_auth': []}}
            env = {}
            credentials.prepare(root, state, env, settings)
            self.assertEqual(base64.b64decode(env['TEAM_BASIC']), b'alice:jenkins-token')
            self.assertEqual(env['TEAM_ARGO'], 'argocd-token')
            self.assertFalse(state.exists())

    def test_gateway_variable_must_be_proxy_managed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.feature(root, [])
            source = self.private_json(root / 'token.json', [
                {'baseUrl': 'https://api.example.org', 'token': 'secret'}])
            settings = {'host_credentials': {'gateway': [{
                'kind': 'json_entry', 'feature': 'team', 'variable': 'TEAM_TOKEN',
                'path': str(source), 'origin': 'https://api.example.org'}], 'feature_auth': []}}
            with self.assertRaisesRegex(ValueError, 'not proxyManaged'):
                credentials.prepare(root, root / 'state', {}, settings)

    def test_proxy_managed_reads_yaml_list_spellings_only_under_environment(self):
        specs = {
            'same-indent block list': 'environment:\n  proxyManaged:\n  - A\n  - "B"\n  other: x\n',
            'nested block list with comments': 'environment:\n  proxyManaged:  # tokens\n    # first\n    - \'A\'\n    - B  # second\n',
            'multi-line flow list': 'environment:\n  proxyManaged: [A,\n    "B"]\n',
            'outside environment': 'network:\n  proxyManaged: [C]\nenvironment:\n  proxyManaged: [A, B]\n',
        }
        for name, spec in specs.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / 'extensions/features/team/spec.yaml'
                path.parent.mkdir(parents=True)
                path.write_text(spec)
                self.assertEqual(credentials.proxy_managed(Path(temporary), 'team'), {'A', 'B'})

    def test_map_curlrc_and_named_gh_accounts_are_supported(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            root = home / 'config'
            self.feature(root, ['MAP_TOKEN', 'CURL_TOKEN', 'GH_TOKEN'])
            mapped = self.private_json(home / 'mapped.json', {
                'service': {'baseUrl': 'https://map.example.org', 'token': 'mapped-token'}})
            curlrc = home / 'support-curlrc'
            curlrc.write_text('header = "Authorization: Bearer curl-token"\n')
            curlrc.chmod(0o600)
            settings = {'host_credentials': {'gateway': [
                {'kind': 'json_map', 'feature': 'team', 'variable': 'MAP_TOKEN',
                 'path': str(mapped), 'origin': 'https://map.example.org', 'entry': 'service'},
                {'kind': 'curlrc', 'feature': 'team', 'variable': 'CURL_TOKEN',
                 'path': str(curlrc), 'origin': 'https://curl.example.org'},
                {'kind': 'gh_account', 'feature': 'team', 'variable': 'GH_TOKEN',
                 'origin': 'https://github.com', 'suffix': '_team'},
            ], 'feature_auth': []}}
            calls = [
                subprocess.CompletedProcess([], 0, '', 'Logged in to github.com account alice_team\n'),
                subprocess.CompletedProcess([], 0, 'github-token\n', ''),
            ]
            with patch.object(credentials.shutil, 'which', return_value='/usr/bin/gh'), \
                    patch.object(credentials.subprocess, 'run', side_effect=calls):
                env = {'PATH': '/usr/bin'}
                credentials.prepare(root, home / 'state', env, settings)
            self.assertEqual(env['MAP_TOKEN'], 'mapped-token')
            self.assertEqual(env['CURL_TOKEN'], 'curl-token')
            self.assertEqual(env['GH_TOKEN'], 'github-token')

    def gh_record(self, **selector):
        return {'kind': 'gh_account', 'feature': 'team', 'variable': 'GH_TOKEN',
                'origin': 'https://github.com', **selector}

    def test_gh_account_selection_is_optional_but_must_be_unique_and_readable(self):
        status = 'Logged in to github.com account alice_team\nLogged in to github.com account bob_team\n'
        cases = {
            'no match': ({'suffix': '_other'}, [subprocess.CompletedProcess([], 0, '', status)], None),
            'not logged in': ({'suffix': '_team'}, [subprocess.CompletedProcess([], 1, '', 'not logged in')], None),
            'gh fails': ({'suffix': '_team'}, [OSError()], None),
            'ambiguous': ({'suffix': '_team'}, [subprocess.CompletedProcess([], 0, '', status)], 'Several'),
            'ambiguous exclusion': ({'exclude_suffix': '_other'},
                                    [subprocess.CompletedProcess([], 0, '', status)], 'Several'),
            'token fails': ({'suffix': 'alice_team'}, [subprocess.CompletedProcess([], 0, '', status),
                                                       subprocess.CompletedProcess([], 1, '', 'keyring')],
                            'Cannot read'),
        }
        for case, (selector, calls, error) in cases.items():
            with self.subTest(case=case), \
                    patch.object(credentials.shutil, 'which', return_value='/usr/bin/gh'), \
                    patch.object(credentials.subprocess, 'run', side_effect=calls):
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        credentials.gh_account(self.gh_record(**selector), {'PATH': '/usr/bin'})
                else:
                    self.assertIsNone(credentials.gh_account(self.gh_record(**selector), {'PATH': '/usr/bin'}))
        with patch.object(credentials.shutil, 'which', return_value=None):
            self.assertIsNone(credentials.gh_account(self.gh_record(suffix='_team'), {}))

    def test_gh_account_origin_must_be_github(self):
        credentials.validate({'gateway': [self.gh_record(suffix='_team')]})
        with self.assertRaisesRegex(ValueError, 'https://github.com'):
            credentials.validate({'gateway': [{**self.gh_record(suffix='_team'), 'origin': 'https://git.example.org'}]})

    def test_non_string_fields_are_rejected_with_value_error(self):
        gateway = self.gh_record(suffix='_team')
        for settings in (
                {'gateway': [{**gateway, 'feature': 42}]},
                {'gateway': [{**gateway, 'variable': ['TOKEN']}]},
                {'gateway': [{**gateway, 'origin': 42}]},
                {'gateway': [{**gateway, 'kind': []}]},
                {'gateway': [{**gateway, 'kind': {}}]},
                {'feature_auth': [{'kind': 'aws_sso_cache', 'feature': 42}]}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                credentials.validate(settings)

    def test_kubeconfig_is_sanitized_into_feature_auth(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_config = self.kubeconfig_data()
            input_config['clusters'][0]['cluster']['proxy-url'] = 'https://proxy.example.org'
            source = self.private_json(root / 'kubeconfig', input_config)
            settings = {'host_credentials': {'gateway': [], 'feature_auth': [{
                'kind': 'kubeconfig', 'feature': 'team', 'path': str(source),
                'origin': 'https://api.example.org:6443'}]}}
            state = root / 'state'
            credentials.prepare(root, state, {}, settings)
            target = state / 'features/team/auth/kube/agents-dev.config'
            data = json.loads(target.read_text())
            self.assertNotIn('preferences', data)
            self.assertNotIn('proxy-url', data['clusters'][0]['cluster'])
            self.assertEqual(data['users'][0]['user'], {'token': 'kube-token'})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_kubeconfig_rejects_external_ca_without_replacing_existing_import(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'kubeconfig'
            state = root / 'state'
            settings = {'host_credentials': {'gateway': [], 'feature_auth': [{
                'kind': 'kubeconfig', 'feature': 'team', 'path': str(source),
                'origin': 'https://api.example.org:6443'}]}}
            self.private_json(source, self.kubeconfig_data())
            credentials.prepare(root, state, {}, settings)
            target = state / 'features/team/auth/kube/agents-dev.config'
            original = target.read_bytes()
            for ca in ('/home/example/team-ca.crt', 'team-ca.crt'):
                with self.subTest(ca=ca):
                    data = self.kubeconfig_data()
                    cluster = data['clusters'][0]['cluster']
                    cluster.pop('certificate-authority-data')
                    cluster['certificate-authority'] = ca
                    self.private_json(source, data)
                    with self.assertRaisesRegex(ValueError, 'embedded certificate-authority-data'):
                        credentials.prepare(root, state, {}, settings)
                    self.assertEqual(target.read_bytes(), original)

    def test_matching_aws_sso_cache_is_imported_without_other_portals(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            cache = home / '.aws/sso/cache'
            matching = self.private_json(cache / ('a' * 40 + '.json'),
                                         {'startUrl': 'https://login.example/start/#/', 'accessToken': 'one'})
            self.private_json(cache / ('b' * 40 + '.json'),
                              {'startUrl': 'https://other.example/start', 'accessToken': 'two'})
            state = home / 'state'
            settings = {
                'aws_sso': {'start_url': 'https://login.example/start', 'region': 'eu-west-1', 'session': 'team'},
                'host_credentials': {'gateway': [], 'feature_auth': [
                    {'kind': 'aws_sso_cache', 'feature': 'team'}]},
            }
            with patch.object(Path, 'home', return_value=home):
                credentials.prepare(home / 'config', state, {}, settings)
            target = state / 'features/team/auth/sso/cache'
            self.assertTrue((target / matching.name).is_file())
            self.assertFalse((target / ('b' * 40 + '.json')).exists())
            self.assertEqual(sorted(path.name for path in target.parent.iterdir()), ['cache'])

    def test_aws_import_keeps_newer_sandbox_logins_and_replaces_older_or_invalid_entries(self):
        url = 'https://login.example/start'
        host = {'startUrl': url, 'accessToken': 'host', 'expiresAt': '2026-12-11T12:00:00Z'}
        cases = {
            'newer': ({'startUrl': url, 'accessToken': 'sandbox', 'expiresAt': '2026-12-11T13:00:00Z'}, 'sandbox'),
            'equal': ({'startUrl': url, 'accessToken': 'sandbox', 'expiresAt': '2026-12-11T12:00:00UTC'}, 'sandbox'),
            'older': ({'startUrl': url, 'accessToken': 'sandbox', 'expiresAt': '2026-12-11T11:00:00Z'}, 'host'),
            'no expiry': ({'startUrl': url, 'accessToken': 'sandbox'}, 'host'),
            'invalid': ('{invalid', 'host'),
        }
        for case, (existing, expected) in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                name = 'a' * 40 + '.json'
                self.private_json(home / '.aws/sso/cache' / name, host)
                destination = home / 'auth/sso/cache'
                target = destination / name
                if isinstance(existing, str):
                    target.parent.mkdir(parents=True)
                    target.write_text(existing)
                else:
                    self.private_json(target, existing)
                with patch.object(Path, 'home', return_value=home):
                    credentials.import_aws_cache(destination, url, home)
                self.assertEqual(json.loads(target.read_text())['accessToken'], expected)

    def test_aws_import_replaces_symlinked_cache_entry_without_reading_its_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            url = 'https://login.example/start'
            name = 'a' * 40 + '.json'
            self.private_json(home / '.aws/sso/cache' / name,
                              {'startUrl': url, 'accessToken': 'host', 'expiresAt': '2026-12-11T12:00:00Z'})
            victim = self.private_json(home / 'victim.json',
                                       {'startUrl': url, 'accessToken': 'victim', 'expiresAt': '2099-01-01T00:00:00Z'})
            destination = home / 'auth/sso/cache'
            destination.mkdir(parents=True)
            (destination / name).symlink_to(victim)
            with patch.object(Path, 'home', return_value=home):
                credentials.import_aws_cache(destination, url, home)
            self.assertFalse((destination / name).is_symlink())
            self.assertEqual(json.loads((destination / name).read_text())['accessToken'], 'host')
            self.assertEqual(json.loads(victim.read_text())['accessToken'], 'victim')

    def test_aws_import_skips_foreign_or_unreadable_cache_files_but_rejects_a_broad_portal_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            url = 'https://login.example/start'
            cache = home / '.aws/sso/cache'
            own = 'a' * 40 + '.json'
            self.private_json(cache / own, {'startUrl': url, 'accessToken': 'host'})
            (cache / ('b' * 40 + '.json')).write_text(
                json.dumps({'startUrl': 'https://other.example/start', 'accessToken': 'x'}))
            (cache / ('b' * 40 + '.json')).chmod(0o644)
            (cache / ('c' * 40 + '.json')).write_text('{"startUrl": "https://login.exa')
            (cache / ('d' * 40 + '.json')).write_text(json.dumps({'startUrl': 42}))
            (cache / ('e' * 40 + '.json')).symlink_to(cache / own)
            destination = home / 'auth/sso/cache'
            with patch.object(Path, 'home', return_value=home):
                credentials.import_aws_cache(destination, url, home)
                self.assertEqual([path.name for path in destination.iterdir()], [own])
                (cache / own).chmod(0o644)
                with self.assertRaises(ValueError):
                    credentials.import_aws_cache(destination, url, home)

    def test_aws_sso_cache_requires_aws_sso_settings(self):
        settings = {'host_credentials': {'gateway': [], 'feature_auth': [
            {'kind': 'aws_sso_cache', 'feature': 'team'}]}}
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, 'requires aws_sso'):
                credentials.prepare(Path(temporary), Path(temporary) / 'state', {}, settings)

    def test_symlinked_state_base_is_followed_but_links_inside_the_store_are_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'var/home').mkdir(parents=True)
            (root / 'home').symlink_to('var/home', target_is_directory=True)
            state = root / 'home/user/.local/state/enclave'
            credentials.atomic_write(state / 'features/team/auth/kube/config', b'fixture', state)
            self.assertEqual(
                (root / 'var/home/user/.local/state/enclave/features/team/auth/kube/config').read_bytes(),
                b'fixture')
            outside = root / 'outside'
            outside.mkdir()
            (state / 'features/other').symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'credential destination'):
                credentials.atomic_write(state / 'features/other/auth/token', b'fixture', state)
            self.assertEqual(list(outside.iterdir()), [])

    def test_destination_outside_base_or_inaccessible_base_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(ValueError, 'must be below'):
                credentials.atomic_write(root / 'other/token', b'fixture', root / 'state')
            (root / 'file').write_text('')
            with self.assertRaisesRegex(ValueError, 'credential destination'):
                credentials.atomic_write(root / 'file/state/token', b'fixture', root / 'file/state')

    def test_sources_must_be_private_regular_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'token.json'
            source.write_text('[]')
            source.chmod(0o644)
            with self.assertRaisesRegex(ValueError, 'private regular file'):
                credentials.json_data(source)

    def test_import_rejects_symlinked_auth_directories(self):
        for relative in ('kube', 'sso', 'sso/cache'):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                outside = home / 'outside'
                outside.mkdir()
                link = home / 'auth' / relative
                link.parent.mkdir(parents=True)
                link.symlink_to(outside, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, 'credential destination'):
                    credentials.atomic_write(home / 'auth' / relative / 'token', b'fixture', home)
                self.assertEqual(list(outside.iterdir()), [])

    def test_open_directory_remains_pinned_if_path_is_replaced_by_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory, moved, outside = root / 'auth/kube', root / 'auth/moved', root / 'outside'
            outside.mkdir()
            with credentials.private_directory(directory, root) as descriptor:
                directory.rename(moved)
                directory.symlink_to(outside, target_is_directory=True)
                credentials.atomic_write_at(descriptor, 'config', b'fixture')
            self.assertEqual(list(outside.iterdir()), [])
            self.assertEqual((moved / 'config').read_bytes(), b'fixture')

    def test_final_symlink_is_replaced_without_touching_its_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            victim = root / 'victim'
            victim.write_text('untouched')
            target = root / 'token'
            target.symlink_to(victim)
            credentials.atomic_write(target, b'fixture', root)
            self.assertEqual(victim.read_text(), 'untouched')
            self.assertFalse(target.is_symlink())
            self.assertEqual(target.read_bytes(), b'fixture')
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_inventory_left_by_earlier_versions_is_ignored(self):
        for leftover in ('invalid', 'symlink', 'broad'):
            with self.subTest(leftover=leftover), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                destination = home / 'auth/sso/cache'
                name = 'a' * 40 + '.json'
                self.private_json(home / '.aws/sso/cache' / name,
                                  {'startUrl': 'https://login.example/start', 'accessToken': 'fixture'})
                destination.mkdir(parents=True)
                inventory = destination.parent / '.host-sso-imports.json'
                foreign = self.private_json(home / 'foreign', ['../victim'])
                if leftover == 'symlink':
                    inventory.symlink_to(foreign)
                else:
                    inventory.write_text('{invalid' if leftover == 'invalid' else '[]')
                    inventory.chmod(0o644)
                before = inventory.read_bytes()
                with patch.object(Path, 'home', return_value=home):
                    credentials.import_aws_cache(destination, 'https://login.example/start', home)
                self.assertEqual(json.loads((destination / name).read_text())['accessToken'], 'fixture')
                self.assertEqual(inventory.read_bytes(), before)
                self.assertEqual(json.loads(foreign.read_text()), ['../victim'])

    def test_removed_host_entry_does_not_delete_a_renewed_sandbox_login(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            source, destination = home / '.aws/sso/cache', home / 'auth/sso/cache'
            first, second = 'a' * 40 + '.json', 'b' * 40 + '.json'
            url = 'https://login.example/start'
            for name in (first, second):
                self.private_json(source / name,
                                  {'startUrl': url, 'accessToken': 'host-fixture',
                                   'expiresAt': '2030-01-01T12:00:00Z'})
            with patch.object(Path, 'home', return_value=home):
                credentials.import_aws_cache(destination, url, home)
                renewed = {'startUrl': url, 'accessToken': 'renewed-sandbox-fixture',
                           'expiresAt': '2030-01-01T18:00:00Z'}
                self.private_json(destination / first, renewed)
                (source / first).unlink()
                credentials.import_aws_cache(destination, url, home)
                self.assertEqual(json.loads((destination / first).read_text()), renewed)
                self.assertTrue((destination / second).is_file())
                # Subsequent starts and a completely empty host cache also keep the login.
                credentials.import_aws_cache(destination, url, home)
                (source / second).unlink()
                credentials.import_aws_cache(destination, url, home)
                self.assertEqual(json.loads((destination / first).read_text()), renewed)

    def test_imported_profiles_resolve_cache_for_distinct_host_session_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            config_file = home / '.aws/config'
            config_file.parent.mkdir()
            config_file.write_text(''.join(
                f'[sso-session {session}]\nsso_start_url=https://login.example/start\n'
                f'sso_region=eu-west-1\n[profile {session}]\nsso_session={session}\n'
                for session in ('corporate', 'other-session')))
            for session in ('corporate', 'other-session'):
                key = hashlib.sha1(session.encode()).hexdigest() + '.json'
                self.private_json(home / '.aws/sso/cache' / key,
                                  {'startUrl': 'https://login.example/start', 'accessToken': session})
            settings = {'start_url': 'https://login.example/start', 'region': 'eu-west-1', 'session': 'team'}
            with patch.dict(os.environ, AWS_CONFIG_FILE=str(config_file)), patch.object(Path, 'home', return_value=home):
                configure_aws(home / 'config', home, ('codex',), settings, preserve_sessions=True)
                credentials.import_aws_cache(home / 'auth/sso/cache', settings['start_url'], home)
            imported = configparser.RawConfigParser()
            imported.read(home / 'config/tools/codex/jeap-aws-config')
            for profile in ('corporate', 'other-session'):
                session = imported['profile ' + profile]['sso_session']
                key = hashlib.sha1(session.encode()).hexdigest() + '.json'
                data = json.loads((home / 'auth/sso/cache' / key).read_text())
                self.assertEqual(data['accessToken'], profile)
