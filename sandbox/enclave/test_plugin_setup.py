import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from plugin_setup import import_plugins, copy_tree
from config_io import read_config


class PluginImport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.host, self.root, self.container, self.project = [self.base / x for x in ('host', 'root', 'container', 'project')]
        self.project.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_PLUGIN_CACHE_DIR', 'XDG_CONFIG_HOME', 'OPENCODE_CONFIG_DIR', 'OPENCODE_CONFIG')}
        self.env = patch.dict(os.environ, env, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def asset(self, path, text='plugin asset'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def enter(self, agent):
        target = self.container / ('.config/opencode' if agent == 'opencode' else '.' + agent)
        if (target / 'jeap-plugins').exists():
            shutil.rmtree(target / 'jeap-plugins')
        shutil.copytree(self.root / 'tools' / agent, target, dirs_exist_ok=True)
        subprocess.run(['bash', str(Path(__file__).parent / 'agent-support/feature-entrypoint.d/zz-agent-plugins.sh')],
                       env=dict(os.environ, HOME=str(self.container), TOOL=agent, PROJECT_DIR=str(self.project)), cwd=self.container, check=True)
        return target

    def test_codex_cache_marketplace_and_disabled_config_survive_without_login(self):
        source = self.host / '.codex'
        relative = 'plugins/cache/team/demo/1/skills/test/SKILL.md'
        self.asset(source / relative)
        self.asset(source / '.tmp/marketplaces/team/.agents/plugins/marketplace.json', '{}')
        self.asset(source / 'auth.json', 'HOST_SECRET')
        self.asset(source / 'config.toml', '[plugins."demo@team"]\nenabled = false\n')
        import_plugins(self.root, self.host, 'codex', self.project)
        self.asset(self.container / '.codex/config.toml', (source / 'config.toml').read_text())
        self.asset(self.container / '.codex/auth.json', 'SAVED_LOGIN')
        target = self.enter('codex')
        self.assertTrue((target / relative).is_file())
        self.assertTrue((target / '.tmp/marketplaces/team/.agents/plugins/marketplace.json').is_file())
        self.assertIn('enabled = false', (target / 'config.toml').read_text())
        self.assertEqual((target / 'auth.json').read_text(), 'SAVED_LOGIN')
        self.asset(target / 'plugins/cache/container-only/demo/file', 'keep')
        shutil.rmtree(source / 'plugins')
        import_plugins(self.root, self.host, 'codex', self.project)
        self.enter('codex')
        self.assertFalse((target / relative).exists())
        self.assertTrue((target / 'plugins/cache/container-only/demo/file').exists())

    def test_imported_file_replaces_directory_from_previous_plugin_version(self):
        relative = 'plugins/cache/team/demo/1/skills/test'
        self.asset(self.host / '.codex' / relative / 'SKILL.md')
        import_plugins(self.root, self.host, 'codex', self.project)
        target = self.enter('codex')
        shutil.rmtree(self.host / '.codex' / relative)
        self.asset(self.host / '.codex' / relative, 'now a file')
        import_plugins(self.root, self.host, 'codex', self.project)
        self.enter('codex')
        self.assertEqual((target / relative).read_text(), 'now a file')

    def test_claude_registry_rebases_project_paths_and_preserves_auth_and_settings(self):
        source = self.host / '.claude'
        plugin = source / 'plugins/cache/team/demo/1'
        self.asset(plugin / '.claude-plugin/plugin.json', '{"name":"demo"}')
        self.asset(plugin / '.mcp.json', '{"mcpServers":{}}')
        record = dict(scope='project', projectPath=str(self.project), installPath=str(plugin), version='1')
        other = dict(record, projectPath=str(self.base / 'other'))
        self.asset(source / 'plugins/installed_plugins.json', json.dumps(dict(version=2, plugins={'demo@team': [record], 'other@team': [other]})))
        self.asset(source / '.credentials.json', 'HOST_SECRET')
        import_plugins(self.root, self.host, 'claude', self.project)
        self.asset(self.container / '.claude/.credentials.json', 'SAVED_LOGIN')
        settings = '{"enabledPlugins":{"demo@team":false}}'
        self.asset(self.container / '.claude/settings.json', settings)
        target = self.enter('claude')
        data = json.loads((target / 'plugins/installed_plugins.json').read_text())
        self.assertNotIn('other@team', data['plugins'])
        imported = data['plugins']['demo@team'][0]
        self.assertEqual(imported['projectPath'], str(self.project))
        self.assertTrue((Path(imported['installPath']) / '.mcp.json').exists())
        self.assertEqual((target / '.credentials.json').read_text(), 'SAVED_LOGIN')
        self.assertEqual((target / 'settings.json').read_text(), settings)
        self.asset(source / 'plugins/installed_plugins.json', '{"version":2,"plugins":{}}')
        import_plugins(self.root, self.host, 'claude', self.project)
        self.enter('claude')
        self.assertEqual(json.loads((target / 'plugins/installed_plugins.json').read_text())['plugins'], {})
        self.assertFalse((Path(imported['installPath']) / '.mcp.json').exists())

    def test_claude_hook_runs_after_import_and_keeps_its_gate(self):
        source = self.host / '.claude'
        script = source / 'hooks/sonar-commit-gate.py'
        self.asset(script, 'import json, sys\n'
                   'command = json.load(sys.stdin)["tool_input"]["command"]\n'
                   'sys.exit(2 if command.startswith("git commit") else 0)\n')
        script.chmod(0o755)
        settings = {'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [{
            'type': 'command',
            'command': 'python3 "$HOME/.claude/hooks/sonar-commit-gate.py"'}]}]}}
        self.asset(self.container / '.claude/settings.json', json.dumps(settings))
        import_plugins(self.root, self.host, 'claude', self.project)
        target = self.enter('claude')
        self.assertEqual(json.loads((target / 'settings.json').read_text()), settings)
        self.assertTrue(os.access(target / 'hooks/sonar-commit-gate.py', os.X_OK))
        hook = settings['hooks']['PreToolUse'][0]['hooks'][0]['command']
        for command, expected in (('echo hello', 0), ('git commit -m test', 2)):
            result = subprocess.run(['sh', '-c', hook],
                                    env=dict(os.environ, HOME=str(self.container)),
                                    input=json.dumps({'tool_input': {'command': command}}),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, expected, result.stderr)
        self.asset(target / 'hooks/container-only.py', 'keep')
        script.unlink()
        import_plugins(self.root, self.host, 'claude', self.project)
        self.enter('claude')
        self.assertFalse((target / 'hooks/sonar-commit-gate.py').exists())
        self.assertTrue((target / 'hooks/container-only.py').exists())

    def test_claude_hooks_follow_config_directory_and_reject_external_links(self):
        source = self.host / 'custom-claude'
        self.asset(source / 'hooks/gate.py', 'pass')
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(source)):
            import_plugins(self.root, self.host, 'claude', self.project)
            target = self.enter('claude')
            self.assertEqual((target / 'hooks/gate.py').read_text(), 'pass')
            self.asset(self.host / 'outside', 'not a hook')
            (source / 'hooks/escape').symlink_to(self.host / 'outside')
            with self.assertRaisesRegex(ValueError, 'Claude hooks import failed .*leaves imported tree'):
                import_plugins(self.root, self.host, 'claude', self.project)
            self.assertEqual((target / 'hooks/gate.py').read_text(), 'pass')

    def test_claude_invalid_hook_entries_explain_remedy_and_preserve_previous_import(self):
        source = self.host / '.claude/hooks'
        self.asset(source / 'gate.py', 'original gate')
        import_plugins(self.root, self.host, 'claude', self.project)
        staged = self.root / 'tools/claude/jeap-plugins/payload/hooks'
        self.asset(source / 'gate.py', 'changed gate')
        for kind in ('external', 'dangling', 'fifo'):
            with self.subTest(kind=kind):
                invalid = source / 'invalid'
                if kind == 'fifo':
                    os.mkfifo(invalid)
                else:
                    target = self.host / 'outside'
                    if kind == 'external':
                        self.asset(target)
                    elif target.exists():
                        target.unlink()
                    invalid.symlink_to(target)
                try:
                    with self.assertRaises(ValueError) as raised:
                        import_plugins(self.root, self.host, 'claude', self.project)
                    message = str(raised.exception)
                    self.assertIn('Claude hooks import failed', message)
                    self.assertIn(str(invalid), message)
                    self.assertIn('Replace external or dangling symlinks with copies', message)
                    self.assertIn('Remove unsupported entries', message)
                    self.assertEqual((staged / 'gate.py').read_text(), 'original gate')
                    self.assertFalse((staged / 'invalid').exists())
                finally:
                    invalid.unlink()

    def test_claude_mouse_default_preserves_explicit_environment(self):
        script = Path(__file__).parent / 'agent-support/feature-entrypoint.d/zz-agent-plugins.sh'
        for agent, explicit, expected in (('claude', None, '1'), ('claude', '0', '0'),
                                          ('claude', '1', '1'), ('codex', None, 'unset')):
            with self.subTest(agent=agent, explicit=explicit):
                env = dict(os.environ, HOME=str(self.container), TOOL=agent)
                env.pop('CLAUDE_CODE_DISABLE_MOUSE', None)
                if explicit is not None:
                    env['CLAUDE_CODE_DISABLE_MOUSE'] = explicit
                result = subprocess.check_output([
                    'sh', '-c', '. "$1"; printf "%s" "${CLAUDE_CODE_DISABLE_MOUSE-unset}"',
                    'test', str(script)], env=env, text=True)
                self.assertEqual(result, expected)

    def test_local_codex_marketplace_is_copied_and_rebased(self):
        local = self.base / 'local-marketplace'
        self.asset(local / '.agents/plugins/marketplace.json', '{}')
        config = '[marketplaces.demo]\nsource_type = "local"\nsource = ' + json.dumps(str(local)) + '\n'
        self.asset(self.host / '.codex/config.toml', config)
        self.asset(self.container / '.codex/config.toml', config)
        import_plugins(self.root, self.host, 'codex', self.project)
        target = self.enter('codex')
        self.assertNotIn(str(local), (target / 'config.toml').read_text())
        self.assertEqual(len(list((target / 'jeap-local-marketplaces').glob('*/.agents/plugins/marketplace.json'))), 1)

    def test_malformed_plugin_records_name_the_file(self):
        self.asset(self.host / '.codex/config.toml', '[marketplaces.demo]\nsource_type = "local"\n')
        with self.assertRaisesRegex(ValueError, 'marketplace demo .*config.toml'):
            import_plugins(self.root, self.host, 'codex', self.project)
        for plugins in ({'demo@team': [{'scope': 'user'}]}, {'demo@team': {}}):
            with self.subTest(plugins=plugins):
                self.asset(self.host / '.claude/plugins/installed_plugins.json',
                           json.dumps({'version': 2, 'plugins': plugins}))
                with self.assertRaisesRegex(ValueError, 'installed_plugins.json'):
                    import_plugins(self.root, self.host, 'claude', self.project)

    def test_plugin_symlinks_are_portable_but_cannot_import_external_files(self):
        source, target = self.base / 'source', self.base / 'target'
        self.asset(source / 'file')
        (source / 'link').symlink_to(source / 'file')
        copy_tree(source, target)
        self.assertEqual(os.readlink(target / 'link'), 'file')
        self.asset(self.base / 'secret', 'SECRET')
        (source / 'escape').symlink_to(self.base / 'secret')
        with self.assertRaisesRegex(ValueError, 'leaves imported tree'):
            copy_tree(source, self.base / 'rejected')

    def test_relative_and_tilde_codex_marketplace_sources_are_rebased(self):
        for source, local in (('./market', self.host / '.codex/market'),
                              ('~/market', self.host / 'market')):
            with self.subTest(source=source), patch.dict(os.environ, HOME=str(self.host)):
                self.asset(local / '.agents/plugins/marketplace.json', '{}')
                config = '[marketplaces.demo]\nsource_type = "local"\nsource = ' + json.dumps(source) + '\n'
                self.asset(self.host / '.codex/config.toml', config)
                self.asset(self.container / '.codex/config.toml', config)
                import_plugins(self.root, self.host, 'codex', self.project)
                target = self.enter('codex')
                imported = read_config(target / 'config.toml', toml=True)['marketplaces']['demo']['source']
                self.assertTrue((Path(imported) / '.agents/plugins/marketplace.json').is_file())
                self.assertTrue(Path(imported).is_relative_to(target / 'jeap-local-marketplaces'))

    def test_opencode_imports_local_plugins_and_preserves_npm_options_and_login(self):
        source = self.host / '.config/opencode'
        local = self.base / 'custom plugin'
        self.asset(local / 'package.json', '{"name":"demo","exports":"./index.ts"}')
        self.asset(local / 'index.ts', 'export default {}')
        self.asset(local / 'node_modules/host-native/file', 'HOST_BINARY')
        self.asset(local / '.npmrc', 'HOST_SECRET')
        self.asset(source / 'plugins/auto.ts', 'export default {}')
        self.asset(source / 'package.json', '{"dependencies":{"dependency":"1.0.0"}}')
        self.asset(source / '.npmrc', '//registry.npmjs.org/:_authToken=HOST_SECRET')
        self.asset(source / 'auth.json', 'HOST_SECRET')
        self.asset(source / 'opencode.db', 'HOST_HISTORY')
        entries = ['@jeap/jeap-opencode-plugin@0.12.0',
                   {'package': local.as_uri(), 'options': {'demo': True}}, '-demo']
        config = '{// comment\n"plugins":' + json.dumps(entries) + ',"model":"existing",}'
        self.asset(source / 'opencode.jsonc', config)
        self.asset(self.container / '.config/opencode/opencode.jsonc', config)
        self.asset(self.container / '.config/opencode/auth.json', 'SAVED_LOGIN')
        import_plugins(self.root, self.host, 'opencode', self.project)
        target = self.enter('opencode')
        data = json.loads((target / 'opencode.jsonc').read_text())
        self.assertEqual(data['plugins'][0], entries[0])
        self.assertEqual(data['plugins'][2], '-demo')
        self.assertEqual(data['plugins'][1]['options'], {'demo': True})
        self.assertEqual(data['model'], 'existing')
        copied = Path(data['plugins'][1]['package'])
        self.assertTrue((copied / 'index.ts').exists())
        self.assertFalse((copied / 'node_modules').exists())
        self.assertFalse((copied / '.npmrc').exists())
        self.assertTrue((target / 'plugins/auto.ts').exists())
        self.assertEqual((target / 'auth.json').read_text(), 'SAVED_LOGIN')
        self.assertFalse((target / '.npmrc').exists())
        self.assertFalse((target / 'opencode.db').exists())
        self.assertTrue((target / 'package.json').exists())
        # Native config passthrough refreshes config each session; our assets follow it.
        (source / 'plugins/auto.ts').unlink()
        self.asset(source / 'opencode.jsonc', '{"plugins":[]}')
        self.asset(target / 'opencode.jsonc', '{"plugins":[]}')
        import_plugins(self.root, self.host, 'opencode', self.project)
        self.enter('opencode')
        self.assertFalse((target / 'plugins/auto.ts').exists())
        self.assertFalse((copied / 'index.ts').exists())

    def test_opencode_custom_config_and_relative_path_keep_explicit_override(self):
        source = self.base / 'custom-config'
        self.asset(source / 'plugin/package.json', '{"name":"demo"}')
        self.asset(source / 'custom.json', '{"plugins":["./plugin"]}')
        with patch.dict(os.environ, OPENCODE_CONFIG=str(source / 'custom.json')):
            import_plugins(self.root, self.host, 'opencode', self.project)
        target = self.enter('opencode')
        data = json.loads((target / 'opencode.json').read_text())
        self.assertTrue((Path(data['plugins'][0]) / 'package.json').exists())
        self.asset(target / 'opencode.json', '{"plugins":[],"model":"override"}')
        self.enter('opencode')
        self.assertEqual(json.loads((target / 'opencode.json').read_text()), {'plugins': [], 'model': 'override'})

    def test_opencode_imports_global_extensions_and_refreshes_only_imported_files(self):
        source = self.base / 'custom-opencode'
        assets = ('skills/demo/SKILL.md', 'agents/review.md', 'commands/check.md',
                  'tools/check.ts', 'themes/team.json', 'AGENTS.md')
        for relative in assets:
            self.asset(source / relative, 'host extension')
        self.asset(source / 'skills/demo/node_modules/host/file', 'HOST_BINARY')
        self.asset(source / 'skills/demo/.npmrc', 'HOST_SECRET')
        with patch.dict(os.environ, OPENCODE_CONFIG_DIR=str(source)):
            import_plugins(self.root, self.host, 'opencode', self.project)
            target = self.enter('opencode')
            for relative in assets:
                self.assertEqual((target / relative).read_text(), 'host extension')
            self.assertFalse((target / 'skills/demo/node_modules').exists())
            self.assertFalse((target / 'skills/demo/.npmrc').exists())
            self.asset(target / 'skills/container-only/SKILL.md', 'keep')
            (source / 'skills/demo/SKILL.md').unlink()
            self.asset(source / 'agents/review.md', 'updated')
            import_plugins(self.root, self.host, 'opencode', self.project)
            self.enter('opencode')
            self.assertFalse((target / 'skills/demo/SKILL.md').exists())
            self.assertEqual((target / 'skills/container-only/SKILL.md').read_text(), 'keep')
            self.assertEqual((target / 'agents/review.md').read_text(), 'updated')

    def test_opencode_custom_settings_include_mcp_and_preserve_native_overrides(self):
        source = self.base / 'custom.jsonc'
        host_config = {'model': 'host-model', 'mcp': {
            'team': {'url': 'https://mcp.example', 'enabled': True},
            'other': {'url': 'https://other.example'}}, 'plugins': ['team-plugin']}
        self.asset(source, json.dumps(host_config))
        self.asset(self.container / '.config/opencode/opencode.json', json.dumps({
            'model': 'sandbox-model', 'mcp': {'team': {'enabled': False}}}))
        with patch.dict(os.environ, OPENCODE_CONFIG=str(source)):
            import_plugins(self.root, self.host, 'opencode', self.project)
            target = self.enter('opencode')
            config = target / 'opencode.json'
            data = json.loads(config.read_text())
            self.assertEqual(data['model'], 'sandbox-model')
            self.assertEqual(data['plugins'], ['team-plugin'])
            self.assertEqual(data['mcp']['team'], {'url': 'https://mcp.example', 'enabled': False})
            host_config['mcp']['team']['url'] = 'https://updated.example'
            host_config['plugins'] = ['updated-plugin']
            del host_config['mcp']['other']
            self.asset(source, json.dumps(host_config))
            import_plugins(self.root, self.host, 'opencode', self.project)
            self.enter('opencode')
            data = json.loads(config.read_text())
            self.assertEqual(data['mcp'], {'team': {'url': 'https://updated.example', 'enabled': False}})
            self.assertEqual(data['model'], 'sandbox-model')
            self.assertEqual(data['plugins'], ['updated-plugin'])

    def test_opencode_v1_plugin_setting_is_not_silently_ignored(self):
        self.asset(self.host / '.config/opencode/opencode.json', '{"plugin":["old-plugin"]}')
        with self.assertRaisesRegex(ValueError, 'V1 plugin configuration'):
            import_plugins(self.root, self.host, 'opencode', self.project)

    def test_opencode_imports_registry_routes_without_npm_credentials(self):
        npmrc = self.host / '.npmrc'
        self.asset(npmrc, 'registry=https://repo.example/npm/\n'
                   '@example:registry=https://nexus.example/plugins/\n'
                   '//nexus.example/:_authToken=HOST_SECRET\n_auth=OTHER_SECRET\n')
        self.asset(self.container / '.npmrc', '# keep\n@custom:registry=https://custom.example/\n')
        import_plugins(self.root, self.host, 'opencode', self.project)
        registry = (self.root / 'tools/opencode/jeap-plugins/registry.json').read_text()
        self.assertNotIn('SECRET', registry)
        self.enter('opencode')
        imported = (self.container / '.config/opencode/jeap-npmrc').read_text()
        self.assertIn('@example:registry=https://nexus.example/plugins/', imported)
        self.assertIn('registry=https://repo.example/npm/', imported)
        self.assertIn('@custom:registry=https://custom.example/', imported)
        self.assertNotIn('SECRET', imported)
        self.asset(npmrc, '@example:registry=https://updated.example/\n')
        import_plugins(self.root, self.host, 'opencode', self.project)
        self.enter('opencode')
        imported = (self.container / '.config/opencode/jeap-npmrc').read_text()
        self.assertIn('@example:registry=https://updated.example/', imported)
        self.assertNotIn('repo.example', imported)
        self.assertIn('@custom:registry=https://custom.example/', imported)

    def test_opencode_leaves_mounted_npmrc_untouched_and_exports_effective_config(self):
        self.asset(self.host / '.npmrc', '@example:registry=https://nexus.example/plugins/\n')
        mounted = self.container / '.npmrc'
        self.asset(mounted, '# native configuration\n')
        inode = mounted.stat().st_ino
        mounted.chmod(0o444)
        import_plugins(self.root, self.host, 'opencode', self.project)
        target = self.enter('opencode')
        hook = Path(__file__).parent / 'agent-support/feature-entrypoint.d/zz-agent-plugins.sh'
        result = subprocess.run(['bash', '-ec', '. "$1"; printf "%s\\n%s\\n" "$NPM_CONFIG_USERCONFIG" "$npm_config_userconfig"',
                                 'test-hook', str(hook)],
                                env=dict(os.environ, HOME=str(self.container), TOOL='opencode'),
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [str(target / 'jeap-npmrc')] * 2)
        self.assertEqual(mounted.stat().st_ino, inode)
        self.assertEqual(mounted.read_text(), '# native configuration\n')
        self.assertIn('@example:registry=https://nexus.example/plugins/', (target / 'jeap-npmrc').read_text())

    def test_opencode_rejects_credentials_embedded_in_registry_urls(self):
        self.asset(self.host / '.npmrc', '@example:registry=https://user:SECRET@nexus.example/\n')
        with self.assertRaisesRegex(ValueError, 'without credentials') as error:
            import_plugins(self.root, self.host, 'opencode', self.project)
        self.assertNotIn('SECRET', str(error.exception))

    def test_opencode_removed_host_config_prunes_only_imported_package_entries(self):
        source = self.host / '.config/opencode/opencode.json'
        self.asset(source, '{"plugins":["host-package"]}')
        self.asset(self.container / '.config/opencode/opencode.json', '{"plugins":["host-package","container-only"]}')
        import_plugins(self.root, self.host, 'opencode', self.project)
        target = self.enter('opencode')
        source.unlink()
        import_plugins(self.root, self.host, 'opencode', self.project)
        self.enter('opencode')
        self.assertEqual(json.loads((target / 'opencode.json').read_text())['plugins'], ['container-only'])

    def test_imported_file_directory_type_changes_update_index(self):
        relative = 'plugins/cache/team/demo/1/content'
        source = self.host / '.codex' / relative
        self.asset(source, 'first file')
        import_plugins(self.root, self.host, 'codex', self.project)
        target = self.enter('codex')
        self.assertTrue((target / relative).is_file())
        source.unlink()
        self.asset(source / 'nested/item.txt', 'directory content')
        import_plugins(self.root, self.host, 'codex', self.project)
        self.enter('codex')
        self.assertEqual((target / relative / 'nested/item.txt').read_text(), 'directory content')
        index = json.loads((target / '.jeap-plugin-import.json').read_text())
        self.assertIn(relative + '/nested/item.txt', index['files'])
        self.assertNotIn(relative, index['files'])
        shutil.rmtree(source)
        self.asset(source, 'replacement file')
        import_plugins(self.root, self.host, 'codex', self.project)
        self.enter('codex')
        self.assertEqual((target / relative).read_text(), 'replacement file')
        index = json.loads((target / '.jeap-plugin-import.json').read_text())
        self.assertIn(relative, index['files'])
        self.assertNotIn(relative + '/nested/item.txt', index['files'])
