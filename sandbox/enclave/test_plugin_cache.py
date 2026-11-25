import csv
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from docker_build import add_plugin_cache
import native


class PluginCache(unittest.TestCase):
    def test_new_snapshots_share_cache_only_for_same_source_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'enclave-runtime').write_bytes(b'\x7fELFfixture')
            cache_paths = []
            for index, project in enumerate(('project-a', 'project-a', 'project-b')):
                work, control = root / f'snapshot-{index}', root / f'control-{index}'
                with patch.object(native, 'HERE', root), \
                        patch.object(native.Path, 'cwd', return_value=root / project), \
                        patch.dict(os.environ, XDG_CACHE_HOME=str(root / 'cache')), \
                        patch.object(native, 'read_json', return_value={}), \
                        patch.object(native, 'import_plugins'), \
                        patch.object(native, 'configure_build_proxy'), \
                        patch.object(native, 'create_workspace', return_value=(work, control)), \
                        patch.object(native, 'export_changes', return_value=root / 'changes.patch'), \
                        patch.object(native.foreground, 'call', return_value=0) as call:
                    native.run('opencode', [])
                    cache_paths.append(call.call_args.kwargs['env']['JEAP_OPENCODE_PLUGIN_CACHE'])
                    self.assertEqual(call.call_args.kwargs['cwd'], work)
            self.assertEqual(cache_paths[0], cache_paths[1])
            self.assertNotEqual(cache_paths[0], cache_paths[2])
            self.assertTrue(Path(cache_paths[0]).is_relative_to(root / 'cache'))

    def test_mount_reuses_packages_and_preserves_other_mounts(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / 'cache with,comma'
            for flag, value in (('--mount', 'type=bind,src=/session/npm,target=/home/agent/.npm'),
                                ('-v', '/session/npm:/home/agent/.npm')):
                command = ['run', flag, value, 'enclave-opencode:custom-test-latest']
                result = add_plugin_cache(command, str(cache))
                mount = dict(field.split('=', 1) for field in next(csv.reader([result[2]])))
                self.assertEqual(mount, {'type': 'bind', 'src': str(cache),
                                        'dst': '/home/agent/.cache/opencode'})
                self.assertEqual(result[3:], command[1:])
                (cache / 'npm').mkdir(exist_ok=True)
                (cache / 'npm/cached-package').write_text('installed')
                (cache / 'bin').mkdir(exist_ok=True)
                (cache / 'bin/tool').write_text('downloaded')
                self.assertEqual(add_plugin_cache(command, str(cache)), result)
                self.assertEqual((cache / 'npm/cached-package').read_text(), 'installed')
                self.assertEqual((cache / 'bin/tool').read_text(), 'downloaded')

    def test_no_cache_other_agents_and_gateway_do_not_receive_plugin_mount(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / 'unused'
            for command in (
                ['run', 'enclave-opencode:latest'],
                ['run', '-v', '/cache:/home/agent/.npm', 'enclave-codex:latest'],
                ['run', '-v', '/cache:/home/agent/.npm', 'enclave-gateway-opencode:latest'],
                ['build', '-t', 'enclave-opencode:latest', '.'],
            ):
                self.assertEqual(add_plugin_cache(command, str(cache)), command)
            self.assertFalse(cache.exists())

    def test_existing_native_plugin_mount_is_not_duplicated(self):
        command = ['create', '--mount=type=bind,src=/cache/npm,dst=/home/agent/.npm',
                   '--mount', 'type=bind,src=/cache/plugins,dst=/home/agent/.cache/opencode',
                   'enclave-opencode:latest']
        self.assertEqual(add_plugin_cache(command, '/unused'), command)
