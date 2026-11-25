import os
import csv
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agent_instructions import add_mounts, prepare
from workspace import create_workspace, export_changes

_environment = patch.dict(os.environ)

_state = None


def setUpModule():
    """Keep session directories out of the developer's real state directory."""
    global _state
    _state = tempfile.TemporaryDirectory()
    _environment.start()
    os.environ['XDG_STATE_HOME'] = _state.name


def tearDownModule():
    _environment.stop()
    _state.cleanup()


class RuntimeInstructions(unittest.TestCase):
    def test_preserves_project_rules_and_codex_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work, control = root / 'work', root / 'control'
            work.mkdir(); control.mkdir()
            originals = {'AGENTS.md': '# Project rules\nUse pytest.\n',
                         'CLAUDE.md': '# Claude rules\n@docs/style.md\n',
                         'AGENTS.override.md': '# Local override\n'}
            for name, content in originals.items():
                (work / name).write_text(content)
            output = prepare(work, control)
            for name, content in originals.items():
                self.assertEqual((work / name).read_text(), content)
                self.assertIn(content, (output / name).read_text())
                self.assertEqual((output / name).stat().st_mode & 0o777, 0o444)
            self.assertTrue((output / 'CLAUDE.md').read_text().startswith('@AGENTS.md\n'))
            self.assertIn('podman --remote --url', (output / 'AGENTS.override.md').read_text())

    def test_claude_fallback_remains_visible_to_opencode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work, control = root / 'work', root / 'control'
            work.mkdir(); control.mkdir()
            (work / 'CLAUDE.md').write_text('Existing fallback rules')
            output = prepare(work, control)
            self.assertIn('Existing fallback rules', (output / 'AGENTS.md').read_text())
            self.assertNotIn('Existing fallback rules', (output / 'CLAUDE.md').read_text())

    def test_instructions_do_not_leak_into_patch_or_original_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            subprocess.run(['git', 'init', '-q', source], check=True)
            (source / 'AGENTS.md').write_text('Original project rules\n')
            subprocess.run(['git', '-C', source, 'add', '.'], check=True)
            subprocess.run(['git', '-C', source, '-c', 'user.name=Test', '-c',
                            'user.email=test@example.org', 'commit', '-qm', 'baseline'], check=True)
            work, control = create_workspace(source, runtime_instructions=True)
            try:
                self.assertEqual(export_changes(work, control).read_bytes(), b'')
                (work / 'changed.txt').write_text('agent change')
                patch = export_changes(work, control).read_text()
                self.assertIn('changed.txt', patch)
                self.assertNotIn('CLAUDE.md', patch)
                self.assertNotIn('AGENTS.md', patch)
                self.assertEqual((source / 'AGENTS.md').read_text(), 'Original project rules\n')
                self.assertFalse((source / 'CLAUDE.md').exists())
            finally:
                shutil.rmtree(work.parent)

    def test_mounts_are_read_only_and_scoped_to_session_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work, control = root / 'work', root / 'control'
            work.mkdir(); control.mkdir()
            directory = prepare(work, control)
            # Same field order as the native Enclave runtime emits.
            args = ['run', '--label', 'enclave.agent=codex', '--label', 'enclave.session=test',
                    '--mount', f'source={work},target=/workspace,type=bind', 'enclave-codex:test']
            result = add_mounts(args, str(work), str(directory))
            self.assertEqual(result[-len(args)+1:], args[1:])
            for value in (result[2], result[4]):
                fields = next(csv.reader([value]))
                self.assertIn('readonly', fields)
                self.assertTrue(any(x.startswith('dst=/workspace/') for x in fields))
            gateway = args + ['--label', 'enclave.gateway=codex']
            self.assertEqual(add_mounts(gateway, str(work), str(directory)), gateway)
            with self.assertRaises(ValueError):
                add_mounts(args, '/different/workspace', str(directory))
