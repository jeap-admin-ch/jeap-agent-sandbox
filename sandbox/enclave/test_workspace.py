import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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


class SnapshotIsolation(unittest.TestCase):
    def test_sessions_are_private_and_outside_shared_temporary_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            subprocess.run(['git', 'init', '-q', source], check=True)
            (source / 'file').write_text('committed\n')
            subprocess.run(['git', '-C', source, 'add', '.'], check=True)
            subprocess.run(['git', '-C', source, '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                            'commit', '-qm', 'baseline'], check=True)
            work, control = create_workspace(source)
            try:
                sessions = Path(_state.name) / 'jeap-agent-sandbox/sessions'
                self.assertEqual(work.parent.parent, sessions)
                self.assertEqual(work.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(sessions.stat().st_mode & 0o777, 0o700)
            finally:
                shutil.rmtree(work.parent)

    def commit(self, source, files):
        subprocess.run(['git', 'init', '-q', source], check=True)
        for name, content in files.items():
            (source / name).write_bytes(content)
        subprocess.run(['git', '-C', source, 'add', '.'], check=True)
        subprocess.run(['git', '-C', source, '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                        'commit', '-qm', 'baseline'], check=True)

    def test_failed_snapshot_removes_partial_session(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            self.commit(source, {'file': b'committed\n'})
            os.symlink('file', source / 'link')
            subprocess.run(['git', '-C', source, 'add', 'link'], check=True)
            subprocess.run(['git', '-C', source, '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                            'commit', '-qm', 'link'], check=True)
            sessions = Path(_state.name) / 'jeap-agent-sandbox/sessions'
            before = set(sessions.iterdir()) if sessions.exists() else set()
            with self.assertRaisesRegex(ValueError, 'Snapshot mode does not support symlinks'):
                create_workspace(source)
            self.assertEqual(set(sessions.iterdir()), before)

    def test_repository_without_commit_gets_a_clear_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            subprocess.run(['git', 'init', '-q', source], check=True)
            (source / 'file').write_text('uncommitted\n')
            with self.assertRaisesRegex(ValueError, 'commit at least once or use --mount-workspace'):
                create_workspace(source)

    def test_lfs_pointers_are_reported(self):
        pointer = b'version https://git-lfs.github.com/spec/v1\noid sha256:' + b'0' * 64 + b'\nsize 9\n'
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            self.commit(source, {'model.bin': pointer, 'file': b'plain\n'})
            with patch('sys.stderr', new_callable=io.StringIO) as error:
                work, _ = create_workspace(source)
            try:
                self.assertIn('1 Git LFS file(s)', error.getvalue())
                self.assertIn('model.bin', error.getvalue())
                self.assertEqual((work / 'model.bin').read_bytes(), pointer)
            finally:
                shutil.rmtree(work.parent)

    def test_snapshot_and_patch_do_not_touch_original_or_run_agent_hooks(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            subprocess.run(['git','init','-q',source],check=True)
            (source/'file').write_text('committed\n')
            (source/'.gitignore').write_text('tracked.jar\n')
            (source/'tracked.jar').write_bytes(b'original\x00')
            subprocess.run(['git','-C',source,'add','-f','.'],check=True)
            subprocess.run(['git','-C',source,'-c','user.name=Test','-c','user.email=test@example.org',
                            'commit','-qm','baseline'],check=True)
            (source/'file').write_text('local edit\n')
            (source/'private').write_text('untracked')
            work, control = create_workspace(source)
            try:
                self.assertEqual((work/'file').read_text(),'committed\n')
                self.assertFalse((work/'private').exists())
                (work/'file').write_text('agent edit\n')
                (work/'tracked.jar').unlink()
                (work/'new').write_text('new file\n')
                hook=work/'.git/hooks/pre-commit'
                hook.parent.mkdir(exist_ok=True)
                hook.write_text('#!/bin/sh\ntouch '+str(source/'hook-ran')+'\n')
                hook.chmod(0o755)
                # Agent commits must not redefine the export baseline.
                subprocess.run(['git','-C',work,'-c','core.hooksPath=/dev/null','add','-A'],check=True)
                subprocess.run(['git','-C',work,'-c','core.hooksPath=/dev/null','-c','user.name=Agent',
                                '-c','user.email=agent@example.org','commit','-qm','agent changes'],check=True)
                patch = export_changes(work,control).read_bytes()
                self.assertIn(b'agent edit',patch)
                self.assertIn(b'tracked.jar',patch)
                self.assertIn(b'new file',patch)
                self.assertEqual((source/'file').read_text(),'local edit\n')
                self.assertTrue((source/'tracked.jar').exists())
                self.assertFalse((source/'new').exists())
                self.assertFalse((source/'hook-ran').exists())
            finally:
                shutil.rmtree(work.parent)

    def test_nested_repositories_in_export_are_reported(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            self.commit(source, {'file': b'plain\n'})
            work, control = create_workspace(source)
            try:
                self.commit(work / 'cloned', {'inner': b'inner\n'})
                with patch('sys.stderr', new_callable=io.StringIO) as error:
                    export_changes(work, control)
                self.assertIn('nested Git repositories', error.getvalue())
                self.assertIn('cloned', error.getvalue())
            finally:
                shutil.rmtree(work.parent)

    def test_non_repository_creates_empty_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            source=Path(temporary)
            (source/'private').write_text('must stay on host')
            work,control=create_workspace(source)
            try:
                self.assertEqual([p.name for p in work.iterdir()],['.git'])
                self.assertEqual(export_changes(work,control).read_bytes(),b'')
            finally:
                shutil.rmtree(work.parent)
