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
            (root / tools.VERSION).mkdir()
            (root / 'v0.0.1/usr').mkdir(parents=True)
            (root / 'storage').mkdir()
            with patch.object(tools, 'location', return_value=root), \
                    patch.object(tools.platform, 'machine', return_value='x86_64'), \
                    patch.object(tools.os, 'getuid', return_value=1000), \
                    patch.object(tools, 'urlopen', side_effect=AssertionError('downloaded')), \
                    patch('sys.stdout', new_callable=io.StringIO):
                tools.install()
            self.assertEqual(sorted(p.name for p in root.iterdir() if p.is_dir()),
                             sorted(['bin', 'storage', tools.VERSION]))
