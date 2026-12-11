import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from install_container_tools import extract


class ToolchainArchive(unittest.TestCase):
    def archive(self, path, name, mode=0o6755):
        with tarfile.open(path, 'w') as archive:
            member = tarfile.TarInfo(name)
            member.mode = mode
            member.size = 4
            archive.addfile(member, io.BytesIO(b'test'))

    def test_rejects_paths_outside_installation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ('/tmp/escape', 'podman-linux-amd64/../../escape', 'other/bin/tool'):
                with self.subTest(name=name):
                    self.archive(root / 'archive.tar', name)
                    with self.assertRaises(ValueError):
                        extract(root / 'archive.tar', root / 'install')
                    self.assertFalse((root / 'escape').exists())

    def test_does_not_install_setuid_or_setgid_bits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.archive(root / 'archive.tar', 'podman-linux-amd64/usr/local/bin/tool')
            extract(root / 'archive.tar', root / 'install')
            installed = root / 'install/usr/local/bin/tool'
            self.assertEqual(installed.read_bytes(), b'test')
            self.assertEqual(installed.stat().st_mode & 0o7777, 0o755)

    def test_present_version_is_reused_and_older_versions_are_removed(self):
        import install_container_tools as tools
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / tools.VERSION / 'etc/containers').mkdir(parents=True)
            (root / tools.VERSION / 'etc/containers/policy.json').write_text('{}')
            (root / 'v0.0.1/usr').mkdir(parents=True)
            (root / 'storage').mkdir()
            with patch.object(tools, 'location', return_value=root), \
                    patch.object(tools, 'user_policy', return_value=self.home() / 'policy.json'), \
                    patch.object(tools.platform, 'machine', return_value='x86_64'), \
                    patch.object(tools.os, 'getuid', return_value=1000), \
                    patch.object(tools, 'urlopen', side_effect=AssertionError('downloaded')), \
                    patch('sys.stdout', new_callable=io.StringIO):
                tools.install()
            self.assertEqual(sorted(p.name for p in root.iterdir() if p.is_dir()),
                             sorted(['bin', 'config', 'storage', tools.VERSION]))

    def test_wrapper_uses_packaged_registry_and_signature_policy_without_host_config(self):
        import json
        import os
        import subprocess
        import install_container_tools as tools
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix='private tools ') as tmp:
            root = Path(tmp)
            package = root / tools.VERSION
            (package / 'etc/containers').mkdir(parents=True)
            (package / 'etc/containers/policy.json').write_text('{"default": []}')
            binary = package / 'usr/local/bin/podman'
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/usr/bin/env python3\nimport os,sys,json\n'
                              'print(json.dumps([os.environ["CONTAINERS_REGISTRIES_CONF"], os.environ["XDG_CONFIG_HOME"], sys.argv[1:]]))\n')
            binary.chmod(0o755)
            with patch.object(tools, 'location', return_value=root), \
                    patch.object(tools, 'user_policy', return_value=self.home() / 'policy.json'), \
                    patch.object(tools.platform, 'machine', return_value='x86_64'), \
                    patch.object(tools.os, 'getuid', return_value=1000), \
                    patch('sys.stdout', new_callable=io.StringIO):
                wrapper = tools.install()
            output = subprocess.check_output([str(wrapper), 'build', '-f', 'file with spaces'], text=True,
                                             env=dict(os.environ, CONTAINERS_REGISTRIES_CONF='/wrong'))
            registry, config, args = json.loads(output)
            self.assertEqual((Path(config) / "containers/policy.json").read_text(), '{"default": []}')
            self.assertEqual(registry, str(package / 'etc/containers/registries.conf'))
            self.assertEqual(args, ['build', '-f', 'file with spaces'])

    def test_user_policy_is_created_when_missing(self):
        import install_container_tools as tools
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'source.json').write_text('{"default": []}')
            target = root / 'home/.config/containers/policy.json'
            with patch.object(tools, 'user_policy', return_value=target), \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertTrue(tools.provide_user_policy(root / 'source.json'))
            self.assertEqual(target.read_text(), '{"default": []}')
            self.assertEqual(target.stat().st_mode & 0o777, 0o644 & ~self.umask())

    def test_existing_user_policy_is_kept(self):
        import install_container_tools as tools
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'source.json').write_text('{"default": []}')
            target = root / 'policy.json'
            target.write_text('{"custom": true}')
            with patch.object(tools, 'user_policy', return_value=target):
                self.assertFalse(tools.provide_user_policy(root / 'source.json'))
            self.assertEqual(target.read_text(), '{"custom": true}')

    def home(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    @staticmethod
    def umask():
        import os
        current = os.umask(0)
        os.umask(current)
        return current
