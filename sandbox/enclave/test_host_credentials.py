import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess

import host_credentials as credentials


class HostCredentials(unittest.TestCase):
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

    def test_kubeconfig_is_sanitized_into_feature_auth(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.private_json(root / 'kubeconfig', {
                'apiVersion': 'v1', 'kind': 'Config', 'current-context': 'selected',
                'contexts': [{'name': 'selected', 'context': {
                    'cluster': 'cluster', 'user': 'user', 'namespace': 'team'}}],
                'clusters': [{'name': 'cluster', 'cluster': {
                    'server': 'https://api.example.org:6443',
                    'certificate-authority-data': 'fixture'}}],
                'users': [{'name': 'user', 'user': {'token': 'kube-token'}}],
                'preferences': {'unrelated': 'discarded'},
            })
            settings = {'host_credentials': {'gateway': [], 'feature_auth': [{
                'kind': 'kubeconfig', 'feature': 'team', 'path': str(source),
                'origin': 'https://api.example.org:6443'}]}}
            state = root / 'state'
            credentials.prepare(root, state, {}, settings)
            target = state / 'features/team/auth/kube/agents-dev.config'
            data = json.loads(target.read_text())
            self.assertNotIn('preferences', data)
            self.assertEqual(data['users'][0]['user'], {'token': 'kube-token'})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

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
            self.assertNotIn('one', (target.parent / '.host-sso-imports.json').read_text())

    def test_sources_must_be_private_regular_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'token.json'
            source.write_text('[]')
            source.chmod(0o644)
            with self.assertRaisesRegex(ValueError, 'private regular file'):
                credentials.json_data(source)
