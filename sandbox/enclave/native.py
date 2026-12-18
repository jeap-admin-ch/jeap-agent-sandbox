#!/usr/bin/env python3
"""Thin agent aliases and organization setup for native Enclave."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import NamedTuple
import shutil
import subprocess
import sys
import tempfile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from network_setup import HERE, configure_build_proxy, configure_gateway
from config_io import enclave_command, enclave_options, require_complete, read_config, replace_tree, state_root, enclave_state_root, filter_root_toml_lines
from plugin_setup import import_plugins
from aws_setup import configure_aws, render_aws, write_aws, validate_sso
from preset_extensions import resolve_extensions, install_extensions
from git_presets import git_source, read_git_preset, resolve_source, semver, notify_updates, offer_updates
from workspace import create_workspace, export_changes
from runtime import validate_runtime
from host_credentials import host_path, prepare as prepare_host_credentials, validate as validate_host_credentials
import foreground
import release_updates

AGENTS = ("codex", "claude", "copilot", "opencode")
MAX_URL_PRESET = 1024 * 1024


class HttpsOnlyRedirects(HTTPRedirectHandler):
    """Keep the HTTPS-only rule for URL presets across redirects."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise URLError("redirect to a non-HTTPS location: " + newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urlopen(url, timeout):
    return build_opener(HttpsOnlyRedirects).open(url, timeout=timeout)


def config_root():
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "enclave"


def read_json(path):
    return read_config(path) if path.exists() else {}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        try:
            json.dump(data, f, indent=2)
            f.write("\n")
        except BaseException:
            os.unlink(f.name)
            raise
    try:
        os.replace(f.name, path)
    except BaseException:
        os.unlink(f.name)
        raise


def preset_sources(presets):
    """Always use the built-in DEFAULT once, before external overlays."""
    values = [presets] if isinstance(presets, str) else presets
    return ['DEFAULT', *(value for value in values
                         if not (isinstance(value, str) and value.upper() == 'DEFAULT'))]


def load_presets(presets, saved_features=None, refresh_sources=()):
    """Merge network presets in order; host lists accumulate, scalars override."""
    presets = preset_sources(presets)
    refreshed = {preset_key(source) for source in refresh_sources}
    settings = {"allow_hosts": [], "direct_hosts": [], "direct_ports": [], "extensions": {},
                "host_credentials": {"gateway": [], "feature_auth": []}}
    for preset in presets:
        base = None
        try:
            if isinstance(preset, dict):
                data = read_git_preset(preset)
            elif preset.startswith("http://"):
                raise ValueError("URL presets must use https://")
            elif preset.startswith("https://"):
                with urlopen(preset, timeout=30) as response:
                    body = response.read(MAX_URL_PRESET + 1)
                if len(body) > MAX_URL_PRESET:
                    raise ValueError("URL preset exceeds 1 MiB")
                data = json.loads(body)
            else:
                source = HERE / "presets/DEFAULT.json" if preset == "DEFAULT" else Path(preset).expanduser()
                if not source.is_file():
                    source = HERE / "presets" / (preset.upper() + ".json")
                data = json.loads(source.read_text())
                base = source.resolve().parent
        except (OSError, ValueError, URLError, subprocess.SubprocessError) as error:
            label = preset.get("path", "Git preset") if isinstance(preset, dict) else preset
            raise ValueError(f"Cannot load preset {label}: {error}") from error
        records = data if isinstance(data, list) else [data]
        if not records:
            raise ValueError(f"Preset list must not be empty: {preset}")
        for record in records:
            if not isinstance(record, dict):
                raise ValueError(f"Preset must be an object or a list of objects: {preset}")
            for key, value in record.items():
                if key in ("allow_hosts", "direct_hosts", "direct_ports"):
                    if not isinstance(value, list) or any(not isinstance(host, str) or not host for host in value):
                        raise ValueError(f"{key} must be a list of non-empty strings: {preset}")
                    # DNS names are case-insensitive; one spelling keeps policy checks exact.
                    settings[key] = list(dict.fromkeys(settings[key] + [host.lower() for host in value]))
                elif key == "version":
                    if not semver(value):
                        raise ValueError("Preset version must be a semantic version")
                elif key in ("organization", "development_profile"):
                    if not isinstance(value, str):
                        raise ValueError(f"Invalid {key}: {preset}")
                    settings[key] = value
                elif key == "extensions":
                    settings["extensions"].update(resolve_extensions(
                        value, base, None if preset_key(preset) in refreshed else saved_features))
                elif key == "aws_sso":
                    validate_sso(value)
                    settings[key] = value
                elif key == "github_token_env":
                    if not isinstance(value, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]*_(TOKEN|PAT)', value):
                        raise ValueError('github_token_env must name a *_TOKEN or *_PAT variable')
                    settings[key] = value
                elif key == "host_ca_bundle":
                    host_path(value)
                    settings[key] = value
                elif key == "host_credentials":
                    if isinstance(preset, str) and preset.startswith('https://'):
                        raise ValueError('Host credentials require a local or commit-pinned Git preset')
                    validate_host_credentials(value)
                    for kind in ('gateway', 'feature_auth'):
                        settings['host_credentials'][kind].extend(value.get(kind, []))
                elif key == "upstream_proxy_env":
                    if not isinstance(value, str):
                        raise ValueError(f"upstream_proxy_env must be a string: {preset}")
                    settings[key] = value
                else:
                    raise ValueError(f"Unknown preset setting {key}: {preset}")
    kube_features = [item['feature'] for item in settings['host_credentials']['feature_auth']
                     if item['kind'] == 'kubeconfig']
    if len(set(kube_features)) != len(kube_features):
        raise ValueError('Only one kubeconfig import per feature is supported')
    if not set(settings["direct_hosts"]).issubset(settings["allow_hosts"]):
        raise ValueError("direct_hosts must be included in allow_hosts")
    if not settings.get("aws_sso") and any(
            record["kind"] == "aws_sso_cache" for record in settings["host_credentials"]["feature_auth"]):
        raise ValueError("host_credentials aws_sso_cache imports require aws_sso in the merged presets")
    from network_setup import parse_direct_ports
    parse_direct_ports(settings["direct_ports"], settings["direct_hosts"])
    if settings["direct_ports"] and not settings.get("upstream_proxy_env"):
        raise ValueError("direct_ports requires upstream_proxy_env")
    return settings


def canonical_sources(presets):
    """Persist local sources independently of the next invocation's directory."""
    values = preset_sources(presets)
    return [git_source(value) if isinstance(value, dict) else "DEFAULT" if value == "DEFAULT" else
            str(Path(value).expanduser().resolve()) if Path(value).expanduser().is_file()
            else value for value in values]


def reject_moved_tags(previous, preset, settings):
    """A release tag must keep pointing at the commit that was reviewed before."""
    old_sources = [value for value in previous.get("sources", []) if isinstance(value, dict)]
    old_sources += list(previous.get("git_features", {}).values())
    new_sources = [value for value in preset if isinstance(value, dict)]
    new_sources += [value for value in settings["extensions"].values() if isinstance(value, dict)]
    for old in old_sources:
        for new in new_sources:
            if (old.get("tag") and (old["git"], old["tag"]) == (new["git"], new.get("tag"))
                    and old["ref"] != new["ref"]):
                raise ValueError(f"Release tag {old['tag']} moved; publish and select a new version instead")


def install_bundled_features(root):
    replace_tree(HERE / "agent-support", root / "extensions/features/agent-support")
    replace_tree(HERE / "opencode", root / "extensions/tools/opencode")
    # Shared tooling for every agent; the nested engine starts only on demand.
    replace_tree(HERE / "nested-podman", root / "extensions/features/nested-podman")
    # Retire the clipboard feature of pre-release installations; remove after 1.0.
    retired = root / 'extensions/features/clipboard'
    if retired.is_symlink():
        retired.unlink()
    elif retired.exists():
        shutil.rmtree(retired)


def merge_features(features, previous_extensions, extensions):
    """Drop features of deselected presets, keep user choices and add required ones."""
    stale = (set(previous_extensions) - set(extensions)) | {'clipboard'}
    result = [item for item in features if str(item).lstrip('+-') not in stale]
    # Enclave treats +/- entries as changes to its defaults; keep the user's style.
    prefix = '+' if any(str(item).startswith(('+', '-')) for item in result) else ''
    for name in [*extensions, 'agent-support', 'dev-tools', 'nested-podman']:
        if not any(str(item).lstrip('+-') == name for item in result):
            result.append(prefix + name)
    return result


def prepare_resolvers(settings):
    if not settings.get("upstream_proxy_env"):
        return []
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        (staging / "config/enclave").mkdir(parents=True)
        settings_file = staging / "settings.json"
        write_json(settings_file, settings)
        configure_gateway(settings_file, staging, {})
        generated = staging / "config/enclave/network.jsonc"
        return read_json(generated)["advanced"]["resolvers"]


class Initialization(NamedTuple):
    root: Path
    preset: list
    previous: dict
    settings: dict
    profile: str
    aws_config: str
    resolvers: list
    git_checked: bool = False


def prepare_init(root, preset, dev_profile=None, refresh_sources=(), *, require_saved=False):
    from development_setup import resolve
    previous = read_json(root / "preset-state.json")
    for key in ('extensions', 'allow_hosts', 'migrations'):
        values = previous.get(key, [])
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f'preset-state.json requires a list of strings for {key}')
    if not isinstance(previous.get('git_features', {}), dict) or not isinstance(previous.get('sources', []), list):
        raise ValueError('Invalid Git features or sources in preset-state.json')
    if require_saved:
        dev_profile = read_json(root / "development.json").get("profile")
        if not previous.get('sources') or not isinstance(dev_profile, str) or not dev_profile:
            raise ValueError('Missing saved preset selection or development profile')
    if preset is None:
        preset = previous.get("sources") or ["DEFAULT"]
        for source in preset:
            if not isinstance(source, str):
                git_source(source)
        for feature in previous.get('git_features', {}).values():
            git_source(feature)
    preset = [resolve_source(value) if isinstance(value, dict) else value
              for value in preset_sources(preset)]
    settings = load_presets(preset, previous.get('git_features', {}), refresh_sources)
    reject_moved_tags(previous, preset, settings)
    profile = dev_profile or read_json(root / "development.json").get("profile") or settings.get("development_profile", "full")
    resolve(profile)  # Validate before writing any configuration.
    aws_config = ''
    if settings.get('aws_sso'):
        aws_config = render_aws(Path.home(), settings['aws_sso'], preserve_sessions=uses_aws_cache(settings))
    validated_agent_config(root)
    if settings.get('upstream_proxy_env') and not isinstance(read_json(root / 'network.jsonc').get('advanced', {}), dict):
        raise ValueError('Invalid advanced settings in network.jsonc')
    if CODEX_AUTH_MIGRATION not in previous.get('migrations', []) and (root / 'preset-state.json').exists():
        for path in (root / 'tools/codex/config.toml', root / 'patches/codex/config.toml'):
            if path.exists():
                read_config(path, toml=True)
    return Initialization(root, preset, previous, settings, profile, aws_config, prepare_resolvers(settings))


def validated_agent_config(root):
    config = read_json(root / "config.json")
    for name in ('features', 'allow_domains'):
        entries = config.get(name, [])
        if not isinstance(entries, list) or not all(isinstance(value, str) for value in entries):
            raise ValueError(f'config.json requires a list of strings for {name}')
    overrides = config.get('tool_overrides', {})
    if not isinstance(overrides, dict) or not isinstance(overrides.get('codex', {}), dict):
        raise ValueError('Invalid tool_overrides in config.json')
    return config


def init(preset, dev_profile=None, refresh_sources=()):
    plan = prepare_init(config_root(), preset, dev_profile, refresh_sources)
    apply_init(plan, HERE / 'enclave-runtime')


def apply_init(plan, runtime, *, staged_extensions=None):
    from development_setup import configure as configure_development
    root, preset, previous, settings, profile, aws_config, resolvers, git_checked = plan
    extensions = settings['extensions'] if staged_extensions is None else staged_extensions
    install_extensions(root, extensions, runtime, git_checked=git_checked)
    install_bundled_features(root)
    configure_development(root, profile)
    # Feature installation can be slow. Merge against the latest user edits.
    config = validated_agent_config(root)
    config["features"] = merge_features(config.get('features', []), previous.get('extensions', []),
                                        settings['extensions'])
    owned_hosts = previous.get("allow_hosts", [])
    config["allow_domains"] = sorted((set(config.get("allow_domains", [])) - set(owned_hosts)) | set(settings["allow_hosts"]))
    # Pre-release installations carried Codex login defaults. Remove them once for
    # such installations only; new installations and later inits keep user values.
    migrations = [value for value in previous.get("migrations", []) if isinstance(value, str)]
    migrate_codex = (root / "preset-state.json").exists() and CODEX_AUTH_MIGRATION not in migrations
    if migrate_codex:
        # Finish the file cleanups before recording them, so a failure is retried.
        remove_legacy_codex_auth_defaults(root)
    if config.get('backend', 'auto') in ('auto', 'docker'):
        config['backend'] = 'podman'
    config.setdefault("auth_scope", "shared")
    config.setdefault("host_config", "passthrough")
    config.setdefault("ephemeral", False)
    config.setdefault("tool", "codex")
    codex = config.get("tool_overrides", {}).get("codex", {})
    if migrate_codex and codex.get("no_api_key") is True:
        del codex["no_api_key"]
    # Write every migrated file before preset-state.json records the migration.
    write_json(root / "config.json", config)
    write_json(root / "preset-state.json", {"allow_hosts": settings["allow_hosts"], "organization": settings.get("organization", ""),
                                           "migrations": sorted({*migrations, CODEX_AUTH_MIGRATION}),
                                           "extensions": list(settings["extensions"]),
                                           "sources": canonical_sources(preset),
                                           "git_features": {name: value for name, value in settings["extensions"].items()
                                                            if isinstance(value, dict)}})
    write_json(root / "session-settings.json", {k: v for k, v in settings.items() if k != "allow_hosts"})
    if resolvers:
        policy = read_json(root / "network.jsonc")
        policy.setdefault("advanced", {})["resolvers"] = resolvers
        write_json(root / "network.jsonc", policy)
    if aws_config:
        write_aws(root, AGENTS, aws_config)
    print(f"Configured {', '.join(str(source) for source in preset)} in {root}")


CODEX_AUTH_MIGRATION = "codex-auth-defaults"


def remove_legacy_codex_auth_defaults(root):
    """Remove the old preset's exact top-level auth lines; keep comments and other settings."""
    legacy = re.compile(r'\s*(?:cli_auth_credentials_store\s*=\s*"file"|forced_login_method\s*=\s*"chatgpt")'
                        r'\s*(?:#.*)?')
    for relative in ("tools/codex/config.toml", "patches/codex/config.toml"):
        path = root / relative
        if not path.exists():
            continue
        read_config(path, toml=True)  # Fail on invalid TOML instead of editing it.
        original = path.read_text()
        kept = filter_root_toml_lines(original, legacy)
        if kept == original:
            continue
        if kept.strip():
            path.write_text(kept)
        else:
            path.unlink()


def configure_service_credentials(env, variable):
    """Resolve the host gh login; only Enclave receives the real credential."""
    if env.get(variable):
        return
    gh = shutil.which("gh", path=env.get("PATH"))
    if gh:
        result = subprocess.run([gh, "auth", "token", "--hostname", "github.com"],
                                env=env, capture_output=True, text=True, timeout=15)
        if result.returncode == 0 and result.stdout.strip():
            env[variable] = result.stdout.strip()
            return
    print("GitHub gateway: no host gh login found; run gh auth login on the host.", file=sys.stderr)


def launcher_part(extra):
    """Launcher and Enclave options end at `--`; later arguments belong to the agent."""
    return extra[:extra.index('--')] if '--' in extra else extra


def take_flag(extra, flag):
    """Remove a launcher-only flag without touching arguments after `--`."""
    remove = {i for i in enclave_options(extra) if extra[i] == flag}
    return bool(remove), [arg for i, arg in enumerate(extra) if i not in remove]


def option(args, key):
    for i in reversed(list(enclave_options(args))):
        if args[i] == key:
            if i + 1 == len(args):
                raise ValueError('Missing option value: ' + key)
            return args[i + 1]
        if args[i].startswith(key + '='):
            return args[i].partition('=')[2]
    return None


def set_host_ca(env, settings):
    """Expose only a sanitized, private copy of a preset-selected CA bundle."""
    env.pop('JEAP_HOST_CA_BUNDLE', None)
    if settings.get('host_ca_bundle'):
        from docker_build import stage_ca_bundle
        env['JEAP_HOST_CA_BUNDLE'] = str(stage_ca_bundle(settings['host_ca_bundle'], state_root() / 'ca'))


def session_settings(root):
    settings = read_json(root / "session-settings.json")
    if settings:
        settings["allow_hosts"] = read_json(root / "config.json").get("allow_domains", [])
    return settings


def feature_list(root, features=None):
    return features.split(',') if features else read_json(root / 'config.json').get('features', [])


def select_features(root, extra, env):
    """Enable the private Testcontainers engine unless the session opts out."""
    features = option(launcher_part(extra), '--features')
    without_testcontainers, extra = take_flag(extra, '--without-testcontainers')
    selected_features = feature_list(root, features)
    without_nested = without_testcontainers or '-nested-podman' in selected_features
    env.pop('JEAP_NESTED_DEFAULT', None)
    if without_nested:
        return extra, True
    if features and not any(item.lstrip('+-') == 'nested-podman' for item in selected_features):
        added = '+nested-podman' if any(item.startswith(('+', '-')) for item in selected_features) else 'nested-podman'
        value = features + ',' + added
        for i in reversed(list(enclave_options(extra))):
            arg = extra[i]
            if arg == '--features':
                extra[i + 1] = value
                break
            if arg.startswith('--features='):
                extra[i] = '--features=' + value
                break
    selected = option(launcher_part(extra), '--backend')
    if selected and selected != 'podman':
        raise ValueError('Standard Testcontainers requires --backend podman. '
                         'Use --without-testcontainers for a legacy Docker session.')
    if not selected:
        extra = ['--backend', 'podman', *extra]
    env['JEAP_NESTED_DEFAULT'] = '1'
    return extra, False


def shared_feature_auth(config, options):
    scope = option(options, '--auth-scope') or config.get('auth_scope', 'shared')
    return scope == 'shared' and not boolean_option(options, '--ephemeral', config.get('ephemeral', False))


def uses_aws_cache(settings):
    return any(record['kind'] == 'aws_sso_cache'
               for record in settings.get('host_credentials', {}).get('feature_auth', []))


def prepare_agent(root, agent, env, settings):
    """Import host agent settings and credentials the session may use."""
    env.pop("JEAP_OPENCODE_PLUGIN_CACHE", None)
    if agent == "opencode":
        # Snapshot paths change every session; the original project identifies
        # reusable packages without sharing configuration, login or history.
        project_key = hashlib.sha256(os.fsencode(Path.cwd().resolve())).hexdigest()[:24]
        cache_root = Path(env.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        env["JEAP_OPENCODE_PLUGIN_CACHE"] = str(
            cache_root / "jeap-agent-sandbox/opencode-plugins" / project_key)
    import_plugins(root, Path.home(), agent, Path.cwd())
    if settings.get("aws_sso"):
        configure_aws(root, Path.home(), (agent,), settings["aws_sso"],
                      preserve_sessions=uses_aws_cache(settings))
    # Explicit host_credentials selectors (e.g. gh_account) win over the active gh login fallback.
    prepare_host_credentials(root, enclave_state_root(env), env, settings)
    fallback = settings.get('github_token_env')
    selectors = settings.get('host_credentials', {}).get('gateway', [])
    if fallback and not any(r['kind'] == 'gh_account' and r['variable'] == fallback for r in selectors):
        configure_service_credentials(env, fallback)


def boolean_option(args, key, default=False):
    """Match Enclave's boolean flag syntax and last-value-wins behavior."""
    for i in reversed(list(enclave_options(args))):
        if args[i] == key:
            return True
        if args[i].startswith(key + '='):
            value = args[i].partition('=')[2]
            if value in ('true', 'True', 'TRUE', 't', 'T', '1'):
                return True
            if value in ('false', 'False', 'FALSE', 'f', 'F', '0'):
                return False
            raise ValueError('Invalid boolean value for ' + key)
    return default


def is_background(extra):
    return boolean_option(extra, '--background')


def start_session(binary, agent, extra, env, settings, snapshot, instructions, lock=None):
    """Run Enclave in a snapshot (or the mounted directory) and export the patch."""
    background = is_background(extra)
    tracking_root = HERE.parent if lock is not None else None
    workspace = control = None
    env.pop('JEAP_INSTRUCTIONS_WORKSPACE', None)
    env.pop('JEAP_INSTRUCTIONS_DIR', None)
    if snapshot:
        workspace, control = create_workspace(Path.cwd(), runtime_instructions=instructions)
        if instructions:
            env['JEAP_INSTRUCTIONS_WORKSPACE'] = str(workspace)
            env['JEAP_INSTRUCTIONS_DIR'] = str(control / 'instructions')
        print(f"Session workspace: {workspace}", flush=True)
    # Native Enclave owns authentication and the session lifecycle.
    with tempfile.TemporaryDirectory(prefix="enclave-network-") as temp:
        staging = Path(temp)
        configure_build_proxy(staging, env, tracking_root=tracking_root)
        if settings:
            (staging / "config/enclave").mkdir(parents=True)
            profile = staging / "network.json"
            write_json(profile, settings)
            configure_gateway(profile, staging, env)
            env["JEAP_NATIVE_POLICY"] = "1"
        try:
            command = [str(binary), "--tool", agent]
            if workspace is not None:
                # The private snapshot lives below ~/.local/state, which Enclave
                # treats as sensitive. Allow only this generated project directory.
                command += ["--add-sensitive-dir", str(workspace)]
            # Enclave has its own process group and can survive a killed launcher.
            inherited = {'pass_fds': (lock.fileno(),)} if lock is not None else {}
            return foreground.call([*command, *extra], env=env, cwd=workspace, **inherited)
        finally:
            if workspace is not None and not background:
                destination = export_changes(workspace, control)
                print(f"Changes patch: {destination}", flush=True)


def run(agent, extra, lock=None):
    no_banner, extra = take_flag(extra, '--no-banner')
    mount_workspace, extra = take_flag(extra, '--mount-workspace')
    root = config_root()
    binary = HERE / "enclave-runtime"
    if not binary.exists():
        raise ValueError("Install the Enclave runtime alongside this launcher first")
    validate_runtime(binary)
    env = dict(os.environ)
    env.pop('JEAP_HOST_CA_BUNDLE', None)
    legacy, inspection = take_flag(extra, '--without-testcontainers')
    command = enclave_command(inspection)
    inherited = {'pass_fds': (lock.fileno(),)} if lock is not None else {}
    if command in ('version', '--version', '-v', 'commands', 'completion', 'help', 'validate-extensions'):
        return foreground.call([str(binary), *inspection], env=env, **inherited)
    # Inspection subcommands keep native behavior and need no session setup.
    if command in ('ps', 'stop', 'info'):
        # Inspect the same store without requiring build or host preparation.
        from install_container_tools import podman
        managed = podman()
        if managed.is_file():
            env['PATH'] = str(managed.parent) + os.pathsep + env.get('PATH', os.defpath)
        if command == 'info':
            inspection, _ = select_features(root, extra, env)
        else:
            args = launcher_part(inspection)
            features = option(args, '--features')
            remove = set()
            for i in enclave_options(args):
                if args[i] == '--features':
                    remove.update((i, i + 1))
                elif args[i].startswith('--features='):
                    remove.add(i)
            inspection = [arg for i, arg in enumerate(inspection) if i not in remove]
            if not legacy and not option(args, '--backend') and '-nested-podman' not in feature_list(root, features):
                inspection = ['--backend', 'podman', *inspection]
    if command in ('config', '--help', '-h', 'features', 'tools', 'ps', 'stop', 'info'):
        return foreground.call([str(binary), "--tool", agent, *inspection], env=env, cwd=None, **inherited)
    if command in ('attach', 'auth', 'cleanup', 'devcontainer', 'exec', 'img', 'network',
                   'self-update', 'theia', 'theia-next', 'update'):
        require_complete(HERE.parent)
        return launch(root, agent, extra, binary, env, no_banner, mount_workspace, lock, check_presets=False)
    with release_updates.session(HERE.parent, lock) as session_lock:
        return launch(root, agent, extra, binary, env, no_banner, mount_workspace, session_lock)


def launch(root, agent, extra, binary, env, no_banner, mount_workspace, lock, *, check_presets=True):
    if check_presets and offer_updates(root, init):
        _, extra = take_flag(extra, '--no-rebuild')
    settings = session_settings(root)
    set_host_ca(env, settings)
    if not no_banner:
        from banner import show
        show(extra)
    extra, without_nested = select_features(root, extra, env)
    if settings.get('host_credentials', {}).get('feature_auth'):
        config = read_json(root / 'config.json')
        if not shared_feature_auth(config, launcher_part(extra)):
            imports = {**settings['host_credentials'], 'feature_auth': []}
            settings = {**settings, 'host_credentials': imports}
    prepare_agent(root, agent, env, settings)
    return start_session(binary, agent, extra, env, settings, snapshot=not mount_workspace,
                         instructions=not without_nested, lock=lock)



def preset_key(source):
    """Identify a selection without fetching it or requiring its files to exist."""
    if isinstance(source, dict):
        remote = source['git']
        if '://' not in remote and not re.fullmatch(r'[^/@:]+@[^/:]+:.+', remote):
            remote = str(Path(remote).expanduser().resolve())
        return ('git', remote, str(PurePosixPath(source['path'])))
    if source.upper() == 'DEFAULT':
        return ('default',)
    if source.startswith(('http://', 'https://')):
        return ('url', source)
    return ('file', str(Path(source).expanduser().resolve()))


def change_preset(action, source):
    """Reapply an additive/removal selection through the normal init checks."""
    sources = preset_sources(read_json(config_root() / 'preset-state.json').get('sources') or [])
    key = preset_key(source)
    if action == 'remove':
        if key == ('default',):
            raise ValueError('DEFAULT is always included and cannot be removed')
        remaining = [value for value in sources if preset_key(value) != key]
        if len(remaining) == len(sources):
            raise ValueError('Preset is not selected; use its saved file path, URL or Git repository and preset path')
    else:
        # Same Git repository/path means an explicit version change, in place.
        # Preserve merge precedence and collapse any previous duplicate entries.
        remaining = []
        replaced = False
        for value in sources:
            if preset_key(value) == key:
                if not replaced:
                    remaining.append(source)
                    replaced = True
            else:
                remaining.append(value)
        if not replaced:
            remaining.append(source)
    if action == 'add':
        init(remaining, refresh_sources=[source])
    else:
        init(remaining)


def preset_command(arguments):
    parser = argparse.ArgumentParser(prog='jeap-agent-sandbox preset',
                                     description='Add or remove external presets while retaining other selections and DEFAULT.')
    commands = parser.add_subparsers(dest='action', required=True)
    for action in ('add', 'remove'):
        command = commands.add_parser(action)
        selection = command.add_mutually_exclusive_group(required=True)
        selection.add_argument('source', nargs='?', help='Local preset path or HTTPS URL')
        if action == 'add':
            selection.add_argument('--git', '--preset-git', nargs=3,
                                   metavar=('REPOSITORY', 'VERSION_OR_COMMIT', 'PATH'),
                                   help='Add a Git preset or change its pinned version in place')
        else:
            selection.add_argument('--git', nargs=2, metavar=('REPOSITORY', 'PATH'),
                                   help='Remove a selected Git preset without fetching it')
    options = parser.parse_args(arguments)
    source = options.source
    if options.git:
        if options.action == 'add':
            source = git_source(dict(zip(('git', 'ref', 'path'), options.git)))
        else:
            source = dict(zip(('git', 'path'), options.git))
    change_preset(options.action, source)
    return 0


def version_text(root=HERE.parent):
    release = read_json(root / "RELEASE.json")
    lock = read_json(HERE / "runtime-lock.json")
    version = release.get("version") or "development (source checkout)"
    revision = release.get("enclave_revision") or lock.get("revision", "unknown")
    return f"jeap-agent-sandbox {version} (Enclave revision {revision})"


def export_session(arguments):
    """Write changes.patch for a finished session, e.g. one started with --background."""
    usage = "Usage: jeap-agent-sandbox export SESSION_DIRECTORY (after the session has ended)"
    if arguments in (["-h"], ["--help"]):
        print(usage)
        return 0
    if len(arguments) != 1:
        raise ValueError(usage)
    sessions = (state_root() / "sessions").resolve()
    session = Path(arguments[0]).expanduser().resolve()
    if session.name == "workspace":
        session = session.parent
    if session.parent != sessions or not (session / "control/git").is_dir() or not (session / "workspace").is_dir():
        raise ValueError(f"Not a sandbox session directory below {sessions}: {arguments[0]}")
    destination = export_changes(session / "workspace", session / "control")
    print(f"Changes patch: {destination}", flush=True)
    # The launcher cannot reliably tell whether a background container still uses this workspace.
    print("Note: the patch reflects the workspace now; it is incomplete if the session is still running.",
          file=sys.stderr, flush=True)
    return 0


COMMANDS = '''commands:
  codex, claude, copilot, opencode
                 start a sandboxed agent session; arguments after the agent are
                 passed to Enclave and, after --, to the agent
  init           select presets and the development profile
  preset         add or remove an external preset
  check-updates  check the sandbox, Git presets and features for newer releases
  doctor         check host readiness (--local repeats the installer check)
  export         write changes.patch for a finished session directory
  version        print the sandbox release and Enclave revision

Interactive sessions show the jEAP banner; use AGENT --no-banner to hide it.'''


def main(lock=None):
    # Agent arguments, including --help and --, belong to Enclave and the agent.
    if sys.argv[1:2] and sys.argv[1] in AGENTS:
        return run(sys.argv[1], sys.argv[2:], lock)
    parser = argparse.ArgumentParser(prog='jeap-agent-sandbox', description=__doc__,
                                     add_help=sys.argv[1:2] not in (['init'], ['preset'], ['export']),
                                     epilog=COMMANDS, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", metavar="COMMAND",
                        choices=("init", "preset", "check-updates", "doctor", "export", "version") + AGENTS)
    if sys.argv[1:] == ["--version"]:
        print(version_text())
        return 0
    args, extra = parser.parse_known_args()
    if args.command == "version":
        if extra:
            parser.error("version takes no arguments")
        print(version_text())
        return 0
    if args.command == "export":
        return export_session(extra)
    if args.command == "preset":
        return preset_command(extra)
    if args.command == "doctor":
        if extra and extra != ["--local"]:
            parser.error("doctor accepts only --local")
        from installer_setup import diagnose
        print(version_text())
        local = bool(extra)
        return 0 if diagnose(HERE / 'enclave-runtime', local=local, require_fuse=not local) else 1
    if args.command == "check-updates":
        if extra:
            parser.error("check-updates takes no arguments")
        release_updates.check(HERE.parent, force=True)
        notify_updates(config_root(), force=True)
        return 0
    if args.command == "init":
        setup = argparse.ArgumentParser(prog='jeap-agent-sandbox init')
        setup.add_argument("--preset", nargs="+", action="extend",
                           help="External presets layered over DEFAULT; JSON paths or HTTPS URLs (repeatable)")
        setup.add_argument("--preset-git", nargs=3, action="append", metavar=("REPOSITORY", "VERSION_OR_COMMIT", "PATH"),
                           help="Select a version tag (vX.Y.Z or sandbox-vX.Y.Z) or full commit; preset and features share a saved commit pin")
        setup.add_argument("--dev-profile", help="full, core, java-25, node-24, python-3.13 or comma-separated")
        options = setup.parse_args(extra)
        previous = read_json(config_root() / "preset-state.json")
        defaults = previous.get("sources") or ["DEFAULT"]
        sources = options.preset or ([] if options.preset_git else defaults)
        if options.preset_git:
            sources += [git_source(dict(zip(('git', 'ref', 'path'), values))) for values in options.preset_git]
        if options.preset or options.preset_git:
            init(sources, dev_profile=options.dev_profile, refresh_sources=sources)
        else:
            init(sources, dev_profile=options.dev_profile)
        return 0
    return run(args.command, extra, lock)


def cli(lock=None):
    try:
        sys.exit(main(lock))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    cli()
