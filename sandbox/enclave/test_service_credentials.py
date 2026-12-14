import contextlib
import io
import subprocess
import unittest
from unittest.mock import patch

import native


class ServiceCredentials(unittest.TestCase):
    def test_host_gh_token_is_passed_only_to_enclave_environment(self):
        env = {'PATH':'/bin'}
        with patch.object(native.shutil, 'which', return_value='/host/gh'), patch.object(native.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'synthetic-token\n','')) as run:
            native.configure_service_credentials(env, "SERVICE_GITHUB_TOKEN")
        self.assertEqual(env['SERVICE_GITHUB_TOKEN'],'synthetic-token')
        self.assertNotIn('GH_TOKEN',env)
        self.assertEqual(run.call_args.args[0],['/host/gh','auth','token','--hostname','github.com'])
        self.assertTrue(run.call_args.kwargs['capture_output'])

    def test_failed_lookup_does_not_print_command_output(self):
        with patch.object(native.shutil,'which',return_value='/host/gh'), patch.object(native.subprocess,'run',return_value=subprocess.CompletedProcess([],1,'secret','secret')), contextlib.redirect_stderr(io.StringIO()) as output:
            env={}
            native.configure_service_credentials(env, "SERVICE_GITHUB_TOKEN")
        self.assertNotIn('secret',output.getvalue())
        self.assertNotIn('SERVICE_GITHUB_TOKEN',env)

    def test_host_credential_selection_wins_over_the_active_gh_login(self):
        def select_account(root, state, env, settings):
            env['SERVICE_GITHUB_TOKEN'] = 'selected-account'
        env = {'PATH': '/bin'}
        with patch.object(native, 'import_plugins'), patch.object(native, 'enclave_state_root'), \
                patch.object(native, 'prepare_host_credentials', side_effect=select_account), \
                patch.object(native.subprocess, 'run') as run:
            native.prepare_agent(None, 'codex', env, {'github_token_env': 'SERVICE_GITHUB_TOKEN'})
        self.assertEqual(env['SERVICE_GITHUB_TOKEN'], 'selected-account')
        run.assert_not_called()
