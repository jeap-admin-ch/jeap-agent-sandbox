import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import nested_setup
from nested_setup import adapt_session, validate_host, identity_maps, is_session


class HostRequirements(unittest.TestCase):
    def setUp(self):
        self.info = {'version': {'Version': '5.4.2'}, 'host': {
            'arch': 'amd64', 'security': {'rootless': True}, 'networkBackend': 'netavark',
            'idMappings': {'uidmap': [{'size': 131073}], 'gidmap': [{'size': 131073}]},
            'networkBackendInfo': {'version': 'netavark 1.14.0'}}}

    def test_accepts_local_rootless_modern_networking(self):
        validate_host(self.info)

    def test_rejects_unsupported_host_instead_of_weakening_policy(self):
        for field, value in [('security', {'rootless': False}), ('serviceIsRemote', True),
                             ('networkBackend', 'cni'), ('arch', 'arm64'),
                             ('networkBackendInfo', {'version': 'netavark 1.4.0'})]:
            with self.subTest(field=field):
                info = copy.deepcopy(self.info)
                info['host'][field] = value
                with self.assertRaises(ValueError):
                    validate_host(info)
        self.info['version']['Version'] = '3.4.4'
        with self.assertRaisesRegex(ValueError, 'Podman 5'):
            validate_host(self.info)


class PrivateToolchainSelection(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.managed = Path(temporary.name) / 'bin/podman'
        managed = patch('install_container_tools.podman', return_value=self.managed)
        managed.start()
        self.addCleanup(managed.stop)
        self.info = {'version': {'Version': '5.4.2'}, 'host': {
            'arch': 'amd64', 'security': {'rootless': True}, 'networkBackend': 'netavark',
            'idMappings': {'uidmap': [], 'gidmap': []}, 'networkBackendInfo': {'version': 'netavark 1.14.0'}}}

    def select(self, system=None):
        output = json.dumps(system) if system else ''
        with patch('shutil.which', return_value='/usr/bin/podman' if system else None), \
                patch('subprocess.check_output', return_value=output):
            return nested_setup.needs_private_toolchain()

    def test_existing_toolchain_is_always_refreshed_so_pin_changes_apply(self):
        self.managed.parent.mkdir()
        self.managed.touch()
        self.assertTrue(self.select(self.info))

    def test_suitable_system_podman_is_kept_despite_missing_id_mappings(self):
        self.assertFalse(self.select(self.info))

    def test_missing_or_outdated_system_podman_installs_toolchain(self):
        self.assertTrue(self.select())
        self.info['version']['Version'] = '4.9.3'
        self.assertTrue(self.select(self.info))


class SessionAdapter(unittest.TestCase):
    def args(self, agent='codex'):
        return ['run', '--label', 'enclave.session=fixture', '--label', 'enclave.agent=' + agent,
                '--network', 'container:fixture-gateway', '--userns', 'container:fixture-gateway',
                '--user', '1000:1000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--env', 'HOME=/home/agent', 'enclave-' + agent + ':fixture', 'sh', '-c', 'echo hello']

    def test_all_agents_keep_gateway_network_but_separate_userns(self):
        for agent in ('codex', 'claude', 'copilot', 'opencode'):
            with self.subTest(agent=agent):
                result = adapt_session(self.args(agent), {'Entrypoint': ['/entrypoint.sh']}, 1000, 1000)
                self.assertIn('container:fixture-gateway', result)
                self.assertIn('--uidmap=0:1:1000', result)
                self.assertEqual(result.count('container:fixture-gateway'), 1)
                self.assertIn('--user=0:0', result)
                self.assertIn('jeap-agent-engine', result)
                self.assertEqual(result[-4:], ['/entrypoint.sh', 'sh', '-c', 'echo hello'][-5:])

    def test_gateway_identities_cannot_be_selected_by_engine(self):
        def mapped_ids(gateway):
            ids = set()
            for item in identity_maps(1000, 1000, gateway=gateway):
                if item.startswith('--uidmap='):
                    inside, start, count = map(int, item.split('=')[1].split(':'))
                    ids.update(range(start, start + count))
            return ids
        self.assertEqual(mapped_ids(False) & mapped_ids(True), {0})
        self.assertEqual(len(mapped_ids(False)), 65537)
        self.assertEqual(len(mapped_ids(True)), 65537)

    def test_never_changes_gateway_or_warmup(self):
        for args in (['run', '--label', 'enclave.gateway=true', 'gateway:latest'],
                     ['create', '--entrypoint', 'true', 'enclave-codex:fixture']):
            self.assertEqual(adapt_session(args, {}, 1000, 1000), args)

    def test_rejects_missing_gateway_privileged_and_conflicting_profiles(self):
        for change in ('network', 'privileged', 'profile'):
            args = self.args()
            if change == 'network':
                args[args.index('--network') + 1] = 'host'
            elif change == 'privileged':
                args.insert(1, '--privileged')
            else:
                args.insert(1, '--security-opt=apparmor=unconfined')
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapt_session(args, {'Entrypoint': ['/entrypoint.sh']}, 1000, 1000)


class ActualSessionLabels(unittest.TestCase):
    def test_unnamed_native_sessions_are_adapted(self):
        self.assertTrue(is_session(['run', '--label', 'enclave.agent=copilot',
                                    '--label', 'enclave.hash=abc']))
        self.assertFalse(is_session(['run', '--label', 'enclave.agent=copilot']))


class HostAllocation(unittest.TestCase):
    def test_preserves_existing_ranges_and_avoids_other_users(self):
        import tempfile
        from pathlib import Path
        from setup_host import allocation
        with tempfile.TemporaryDirectory() as directory:
            uid, gid = Path(directory) / 'subuid', Path(directory) / 'subgid'
            uid.write_text('agent:100000:65536\nother:300000:65536\n')
            gid.write_text('1000:100000:65536\nother:500000:65536\n')
            self.assertEqual(allocation([uid, gid], 'agent', 1000), (565536, 631071))
            uid.write_text(uid.read_text() + 'agent:565536:65536\n')
            gid.write_text(gid.read_text() + 'agent:565536:65536\n')
            self.assertIsNone(allocation([uid, gid], 'agent', 1000))
            uid.unlink()
            self.assertEqual(allocation([uid, gid], 'agent', 1000), (631072, 762143))
            uid.write_text('agent:100000\n')
            with self.assertRaisesRegex(ValueError, 'Malformed entry 1 in .*subuid'):
                allocation([uid, gid], 'agent', 1000)
