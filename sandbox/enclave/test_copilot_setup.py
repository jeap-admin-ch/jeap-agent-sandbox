import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from copilot_setup import import_plugins
from docker_build import repair_auth_sync


class CopilotSetup(unittest.TestCase):
    def test_plugins_register_without_importing_host_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host, root, container = base/'host', base/'enclave', base/'container'
            plugin = host/'.copilot/installed-plugins/example/demo'
            plugin.mkdir(parents=True)
            (plugin/'.mcp.json').write_text('{"mcpServers":{"demo":{"url":"https://example.org"}}}')
            (host/'.copilot/config.json').write_text(json.dumps(dict(
                authTokens={'secret':'HOST_TOKEN'}, installedPlugins=[dict(name='demo',marketplace='example',cache_path=str(plugin))])))
            import_plugins(root, host)
            copied = root/'tools/copilot/jeap-plugins'
            self.assertNotIn('HOST_TOKEN', (copied/'registry.json').read_text())
            import shutil
            shutil.copytree(root/'tools/copilot', container/'.copilot')
            auth = base/'auth.json'
            auth.write_text('{"authTokens":{"secret":"SAVED_TOKEN"}}')
            (container/'.copilot/config.json').symlink_to(auth)
            script = Path(__file__).parent/'agent-support/feature-entrypoint.d/zz-copilot-plugins.sh'
            subprocess.run(['bash',str(script)],env=dict(os.environ,HOME=str(container)),check=True)
            data = json.loads((container/'.copilot/config.json').read_text())
            self.assertEqual(data['authTokens']['secret'],'SAVED_TOKEN')
            self.assertFalse(data['mouse'])
            actual = Path(data['installedPlugins'][0]['cache_path'])
            self.assertTrue((actual/'.mcp.json').exists())
            self.assertFalse((container/'.copilot/config.json').is_symlink())
            self.assertNotIn('installedPlugins', json.loads(auth.read_text()))
            data['mouse'] = True
            (container/'.copilot/config.json').write_text(json.dumps(data))
            subprocess.run(['bash',str(script)],env=dict(os.environ,HOME=str(container)),check=True)
            self.assertTrue(json.loads((container/'.copilot/config.json').read_text())['mouse'])

    def test_auth_fix_is_scoped_to_reconcile_script(self):
        ordinary = 'echo hello'
        self.assertEqual(repair_auth_sync(ordinary), ordinary)
        script = '''enclave_sync_shared_auth() {
if false; then :
elif [ "$tool" = "mistral-vibe" ] && [ "$auth_file" = ".env" ]; then
    echo newest
else
    echo additive
fi
}
enclave_sync_shared_auth
'''
        for tool, file, expected in [('copilot','config.json','newest'),('codex','auth.json','additive'),('mistral-vibe','.env','newest')]:
            result = subprocess.check_output(['sh','-c',repair_auth_sync(script)],env=dict(os.environ,tool=tool,auth_file=file),text=True)
            self.assertEqual(result.strip(),expected)
        self.assertEqual(repair_auth_sync(repair_auth_sync(script)), repair_auth_sync(script))
        with self.assertRaisesRegex(RuntimeError, 'shared-auth sync'):
            repair_auth_sync('enclave_sync_shared_auth() { :; }')

    def test_malformed_plugin_entries_are_reported_without_traceback(self):
        for plugins in ('demo', ['demo'], [dict(name='demo', cache_path=7)]):
            with self.subTest(plugins=plugins), tempfile.TemporaryDirectory() as tmp:
                host = Path(tmp)/'host'
                (host/'.copilot').mkdir(parents=True)
                (host/'.copilot/config.json').write_text(json.dumps(dict(installedPlugins=plugins)))
                with self.assertRaisesRegex(ValueError, 'installedPlugins'):
                    import_plugins(Path(tmp)/'enclave', host)
