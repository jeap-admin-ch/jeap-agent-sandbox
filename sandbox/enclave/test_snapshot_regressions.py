import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from workspace import snapshot, initialize_snapshot_git, export_changes

class SnapshotRegressions(unittest.TestCase):
    def test_exact_snapshot_and_ignored_tracked_patch_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / 'repo'
            session = root / 'session'
            workspace = session / 'workspace'
            repo.mkdir()
            workspace.mkdir(parents=True)
            (session / 'home').mkdir()
            env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')

            def git(directory, *args, **kwargs):
                return subprocess.run(['git', '-C', str(directory), *args], env=env,
                                      check=True, **kwargs)

            git(repo, 'init', '-q')
            contents = {'.gitignore': b'*.jar\n',
                        '.gitattributes': b'tests export-ignore\nversion export-subst\n',
                        'tests/test.txt': b'committed test\n',
                        'version': b'$Format:%H$\n',
                        'wrapper.jar': b'\x00original\xff',
                        'deleted.jar': b'\x00delete me',
                        'executable': b'#!/bin/sh\n',
                        'odd\tname\n': b'odd path\n'}
            for name, content in contents.items():
                target = repo / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(content)
            (repo / 'executable').chmod(0o755)
            git(repo, 'add', '-f', '.')
            git(repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                'commit', '-qm', 'fixture')
            snapshot(repo, workspace)
            for name, content in contents.items():
                self.assertEqual((workspace / name).read_bytes(), content)
            self.assertTrue((workspace / 'executable').stat().st_mode & 0o111)

            initialize_snapshot_git(workspace, shutil.which('git'), env)
            control = session / 'control'
            control.mkdir()
            shutil.copytree(workspace / '.git', control / 'git')
            (workspace / 'wrapper.jar').write_bytes(b'\x00changed\xff')
            (workspace / 'deleted.jar').unlink()
            (workspace / 'version').write_text('new version\n')
            (workspace / 'tests/test.txt').write_text('updated test\n')
            (workspace / 'new-ignored.jar').write_bytes(b'not exported')
            changes = export_changes(workspace, control)
            git(repo, 'apply', '--check', str(changes))
            git(repo, 'apply', str(changes))
            self.assertEqual((repo / 'wrapper.jar').read_bytes(), b'\x00changed\xff')
            self.assertFalse((repo / 'deleted.jar').exists())
            self.assertEqual((repo / 'version').read_text(), 'new version\n')
            self.assertEqual((repo / 'tests/test.txt').read_text(), 'updated test\n')
            self.assertFalse((repo / 'new-ignored.jar').exists())

    def test_working_tree_encodings_preserve_baseline_and_patch(self):
        for encoding, codec, eol in (('UTF-16', 'utf-16', 'lf'),
                                     ('UTF-16LE', 'utf-16-le', 'crlf'),
                                     ('ISO-8859-1', 'latin-1', 'lf')):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                repo, workspace = root / 'repo', root / 'workspace'
                repo.mkdir()
                workspace.mkdir()
                home = root / 'home'
                home.mkdir()
                env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home),
                           GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')

                def git(directory, *args, **kwargs):
                    return subprocess.run(['git', '-C', str(directory), *args],
                                          env=env, check=True, **kwargs)

                git(repo, 'init', '-q')
                (repo / '.gitattributes').write_text('[attr]script text working-tree-encoding=' + encoding +
                                                   ' eol=' + eol + '\n')
                (repo / 'nested').mkdir()
                (repo / 'nested/.gitattributes').write_text('*.ps1 script\n')
                name = 'nested/odd name.ps1'
                newline = '\r\n' if eol == 'crlf' else '\n'
                original = ('echo café' + newline).encode(codec)
                changed = ('echo changé' + newline).encode(codec)
                (repo / name).write_bytes(original)
                git(repo, 'add', '.')
                git(repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'encoded fixture')
                snapshot(repo, workspace)
                self.assertEqual((workspace / name).read_bytes(), 'echo café\n'.encode())
                initialize_snapshot_git(workspace, shutil.which('git'), env)
                self.assertEqual((workspace / name).read_bytes(), original)
                source_tree = git(repo, 'rev-parse', 'HEAD^{tree}', stdout=subprocess.PIPE).stdout
                self.assertEqual(git(workspace, 'rev-parse', 'HEAD^{tree}',
                                     stdout=subprocess.PIPE).stdout, source_tree)
                self.assertEqual(git(workspace, 'status', '--porcelain',
                                     stdout=subprocess.PIPE).stdout, b'')
                control = root / 'control'
                control.mkdir()
                shutil.copytree(workspace / '.git', control / 'git')
                changes = export_changes(workspace, control)
                self.assertEqual(changes.read_bytes(), b'')
                (workspace / name).write_bytes(changed)
                export_changes(workspace, control)
                git(repo, 'apply', '--check', str(changes))
                git(repo, 'apply', str(changes))
                self.assertEqual((repo / name).read_bytes(), changed)

    def test_unknown_working_tree_encoding_fails_before_baseline_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / '.gitattributes').write_text('*.txt working-tree-encoding=NOT-AN-ENCODING\n')
            (workspace / 'example.txt').write_text('example\n')
            env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
            with self.assertRaisesRegex(ValueError, 'Cannot materialize snapshot'):
                initialize_snapshot_git(workspace, shutil.which('git'), env)
            result = subprocess.run(['git', '-C', str(workspace), 'rev-parse', '--verify', 'HEAD'],
                                    env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)

