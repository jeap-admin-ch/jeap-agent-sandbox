import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import sys

SOURCE = Path(__file__).parent / 'namespace_probe.py'
spec = importlib.util.spec_from_file_location('namespace_probe', SOURCE)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
sys.modules['namespace_probe'] = probe
premapped_spec = importlib.util.spec_from_file_location('premapped_probe', SOURCE.with_name('premapped_probe.py'))
premapped = importlib.util.module_from_spec(premapped_spec)
premapped_spec.loader.exec_module(premapped)


class NamespaceProbe(unittest.TestCase):
    def test_namespace_capabilities_do_not_activate_broad_baseline_exceptions(self):
        baseline = {'defaultAction': 'SCMP_ACT_ERRNO', 'syscalls': [
            {'names': ['bpf', 'unshare'], 'action': 'SCMP_ACT_ALLOW',
             'includes': {'caps': ['CAP_SYS_ADMIN']}},
            {'names': ['clone'], 'action': 'SCMP_ACT_ALLOW',
             'args': [{'index': 0, 'value': 17, 'op': 'SCMP_CMP_EQ'}],
             'excludes': {'caps': ['CAP_SYS_ADMIN'], 'arches': ['s390']}}]}
        original = json.dumps(baseline)
        result = premapped.engine_profile(baseline)
        self.assertEqual(json.dumps(baseline), original)
        self.assertNotIn('bpf', json.dumps(result))
        self.assertEqual(result['syscalls'][0]['excludes'], {'arches': ['s390']})
        for rule in result['syscalls']:
            if set(rule['names']) & {'clone', 'unshare'}:
                self.assertTrue(rule['args'], 'No unrestricted namespace operation')
        self.assertEqual(result['defaultAction'], 'SCMP_ACT_ERRNO')

    def test_premapped_profile_enables_modern_mounts_without_enosys_conflict(self):
        result = premapped.engine_profile({'defaultAction': 'SCMP_ACT_ERRNO', 'syscalls': []})
        for syscall in ('open_tree', 'mount_setattr', 'move_mount'):
            rules = [rule for rule in result['syscalls'] if syscall in rule['names']]
            self.assertEqual([rule['action'] for rule in rules], ['SCMP_ACT_ALLOW'])
        unshare = [rule['args'][0]['value'] for rule in result['syscalls'] if rule['names'] == ['unshare']]
        self.assertIn(0x40000000, unshare)
        self.assertNotIn(0x08000000, unshare)

    def test_profile_retains_baseline_and_only_adds_explicit_operations(self):
        baseline = {'defaultAction': 'SCMP_ACT_ERRNO', 'syscalls': [
            {'names': ['ptrace'], 'action': 'SCMP_ACT_ERRNO'}]}
        result = probe.seccomp_profile(baseline)
        self.assertEqual(result['syscalls'][0], baseline['syscalls'][0])
        self.assertEqual(len(baseline['syscalls']), 1)
        namespace_rules = [r for r in result['syscalls'] if r['names'] == ['unshare']]
        self.assertEqual({r['args'][0]['value'] for r in namespace_rules},
                         {probe.USER_NS, probe.MOUNT_NS})
        self.assertTrue(all(r['args'][0]['op'] == 'SCMP_CMP_EQ' for r in namespace_rules))
        self.assertNotIn('setns', json.dumps(result))

    def test_allow_by_default_baseline_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'deny-by-default'):
            probe.seccomp_profile({'defaultAction': 'SCMP_ACT_ALLOW', 'syscalls': []})

    def test_mapping_only_uses_callers_authorized_range(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'subuid'
            path.write_text('other:100000:65536\nagent:200000:65536\n')
            self.assertEqual(probe.subordinate_range(path, 'agent', 1000), (200000, 65536))
            for contents in ('other:100000:65536\n', 'agent:100000:1024\n', 'agent:1000:65536\n'):
                path.write_text(contents)
                with self.assertRaises(ValueError):
                    probe.subordinate_range(path, 'agent', 1000)
