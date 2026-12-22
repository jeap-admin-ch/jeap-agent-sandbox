import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HOOK = Path(__file__).parent / 'agent-support/feature-entrypoint.d/zz-aws-device-code.sh'


class ClaudeAwsAuthRefresh(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.settings = self.home / '.claude/settings.json'
        self.settings.parent.mkdir()

    def run_hook(self, tool='claude', **env):
        base = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CONFIG_DIR'}
        # Source the fragment as the entrypoint does, so a failure would stop the shell.
        subprocess.run(['sh', '-ec', '. "$1"; echo sourced', 'hook', str(HOOK)],
                       env=dict(base, HOME=str(self.home), TOOL=tool, **env), check=True,
                       capture_output=True, text=True)

    def refresh(self, command, tool='claude'):
        self.settings.write_text(json.dumps({'awsAuthRefresh': command, 'model': 'kept'}))
        self.settings.chmod(0o600)
        self.run_hook(tool)
        return json.loads(self.settings.read_text())

    def test_sso_login_gets_device_code_and_other_settings_stay(self):
        data = self.refresh('aws sso login --profile team')
        self.assertEqual(data, {'awsAuthRefresh': 'aws sso login --profile team --use-device-code', 'model': 'kept'})
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)

    def test_repeated_start_adds_the_flag_once(self):
        self.refresh('aws sso login --profile team')
        self.run_hook()
        self.assertEqual(json.loads(self.settings.read_text())['awsAuthRefresh'],
                         'aws sso login --profile team --use-device-code')

    def test_other_commands_stay_unchanged(self):
        for command in ('aws sso login --profile team --use-device-code', 'my-refresh --profile team',
                        'aws sso login --profile team && aws sts get-caller-identity',
                        'aws sso login --profile "$PROFILE"', 'aws sso logout'):
            with self.subTest(command=command):
                self.assertEqual(self.refresh(command)['awsAuthRefresh'], command)

    def test_other_agents_are_ignored(self):
        self.assertEqual(self.refresh('aws sso login', tool='codex')['awsAuthRefresh'], 'aws sso login')

    def test_missing_invalid_or_linked_settings_do_not_stop_startup(self):
        self.run_hook()
        self.assertFalse(self.settings.exists())
        self.settings.write_text('{invalid')
        self.run_hook()
        self.assertEqual(self.settings.read_text(), '{invalid')
        target = self.home / 'elsewhere.json'
        target.write_text(json.dumps({'awsAuthRefresh': 'aws sso login'}))
        self.settings.unlink()
        self.settings.symlink_to(target)
        self.run_hook()
        self.assertEqual(json.loads(target.read_text())['awsAuthRefresh'], 'aws sso login')

    def test_claude_config_dir_is_respected(self):
        config = self.home / 'custom'
        config.mkdir()
        (config / 'settings.json').write_text(json.dumps({'awsAuthRefresh': 'aws sso login'}))
        self.run_hook(CLAUDE_CONFIG_DIR=str(config))
        self.assertEqual(json.loads((config / 'settings.json').read_text())['awsAuthRefresh'],
                         'aws sso login --use-device-code')


if __name__ == '__main__':
    unittest.main()
