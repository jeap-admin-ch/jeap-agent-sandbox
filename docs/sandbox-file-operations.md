# File operations and plugin caches

This inventory describes which files jEAP Agent Sandbox reads, copies, creates,
replaces, mounts and deletes. It is based on the code in
[`sandbox/enclave/`](../sandbox/enclave/README.md). The integration with the
native Enclave runtime targets revision
`acd2dbde019cc8ff646be9638e9e2057fc3b3865`.

The scope covers explicit starter file operations and the associated Enclave
stores. It does not enumerate every internal file created by package managers,
plugins or agents: those programs can create additional files while running.
The existing [configuration reference](enclave.md#files-creation-lifetime-and-editing)
provides settings, precedence and overwrite rules.

## 1. What happens to my plugins?

The starter creates an additional copy of selected host files under
`~/.config/enclave/tools/AGENT/jeap-plugins/`. It does not modify the original
plugin installation, for example under `~/.codex`.
This directory is an **import staging area**, not a download cache.

```mermaid
flowchart TD
    Host["Host: installed plugins and agent configuration"]
    Import["Starter: tools/AGENT/jeap-plugins"]
    Native["Enclave: config-generated and config-store"]
    Hook["Container startup hook: copy files and register paths"]
    Agent["Agent: load plugins"]
    Cache["Separate OpenCode package cache on the host"]
    Host -->|"Read and copy"| Import
    Import -->|"Native configuration assembly"| Native
    Native --> Hook
    Hook --> Agent
    Agent <-->|"Read and write packages"| Cache
```

Before each agent start, the starter rebuilds that agent's staging area. Enclave
then imports it as a tool override. Inside the container, our startup hooks
adjust local paths and plugin registrations. The same plugin files may therefore
exist in the original host installation, the staging area and Enclave's project
stores.

For OpenCode, npm package names such as `@example/opencode` are initially imported
as configuration. OpenCode installs those packages inside the container. The
persistent package cache in section 8 supports this installation process.

## 2. Paths and ownership

In the following tables, `~` refers to the **host home directory** unless a path
is explicitly described as a container path. The container home is normally
`/home/agent`.

| Alias | Default Linux path | Owner and purpose |
|---|---|---|
| `INSTALL` | `~/.local/lib/jeap-agent-sandbox/sandbox/enclave` | Installed starter files and Enclave runtime binary |
| `CONFIG` | `~/.config/enclave` | Enclave settings, overrides and generated import files |
| `STATE` | `~/.local/state/enclave` | Native Enclave project, login and feature stores |
| `CACHE` | `~/.cache` | Enclave caches and the separate starter plugin cache |
| `SESSION` | `~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-<random>` | Working copy, trusted Git baseline and output patch (mode `0700`) |
| `NETWORK` | `/tmp/enclave-network-<random>` | Temporary Docker and gateway configuration |

`CONFIG`, `STATE` and `CACHE` respect `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and
`XDG_CACHE_HOME`, respectively; `SESSION` also follows `XDG_STATE_HOME`. The installation remains under `~/.local`.
Temporary directories follow Python's temporary-directory selection, including
`TMPDIR` when set, rather than always using `/tmp`.

There are two distinct identifiers:

- **Enclave project key:** derived from the working directory passed to Enclave.
  Each new snapshot has a different path.
- **Starter cache key:** derived from the resolved original working directory
  before snapshot creation. Starts from the same directory reuse the key.
  Different subdirectories receive different keys.

## 3. Installer and `init`

Entry point: [`install`](../install). Implementation: [`install.py`](../sandbox/enclave/install.py),
[`native.py`](../sandbox/enclave/native.py),
[`aws_setup.py`](../sandbox/enclave/aws_setup.py).

### 3.1 Installation

| Source | Destination | Operation and repeated installation |
|---|---|---|
| Release or repository tree and the verified runtime | `INSTALL/..` (`~/.local/lib/jeap-agent-sandbox/sandbox`) | Stage the complete tree next to the target: `enclave/` with the runtime modules, directories and `enclave-runtime` (made executable), plus `LICENSE`, `THIRD_PARTY_NOTICES.md`, `third_party/` and, for release archives, `RELEASE.json`. Then swap it in by rename, so files dropped by a release are removed. Running sessions keep the replaced runtime |
| Installed executables | `~/.local/bin/jeap-agent-sandbox`, `~/.local/bin/enclave` | Create symlinks; replace existing links owned by this installation; keep an unrelated `enclave` command; an unrelated `jeap-agent-sandbox` stops the installation before any change |
| Pre-release installation | `~/.local/lib/jeap-enclave/sandbox` | Removed once, after the command links point to the new installation |

The installer copies every Python module of `sandbox/enclave/` except `test_*.py`,
plus `gateway_upstream.go`, `jeap-agent-sandbox`, `requirements.txt`,
`runtime-lock.json` and the `development/`, `agent-support/`, `presets/`,
`opencode/`, `nested-podman/` and `instructions/` directories. Tests and
documentation are not installed.

The installer then invokes `init` with the selected presets. This does not yet
build a container image.

### 3.2 Initialization

| Read | Written or changed | Purpose |
|---|---|---|
| Named installed presets, explicit JSON files or URLs | Initially memory only | Merge presets in order; no separate URL download cache |
| `INSTALL/agent-support/` | `CONFIG/extensions/features/agent-support/` | Replace with the shared plugin and certificate hooks, removing files dropped by a release |
| Pinned Git preset | Temporary Git object database | Read only the preset JSON at the requested commit; removed after loading |
| Pinned Git feature sources | `CONFIG/extensions/features/NAME/` | Enclave validates/installs and writes `.enclave-source.json`; local edits block replacement |
| Explicit local preset extension directories | `CONFIG/extensions/features/NAME/` | Replace selected feature bundles, removing obsolete files; preserve explicit feature opt-outs |
| `INSTALL/opencode/` | `CONFIG/extensions/tools/opencode/` | Replace with the V2 installation script, update check and settings template |
| `INSTALL/nested-podman/` | `CONFIG/extensions/features/nested-podman/` | Replace with the Testcontainers feature, excluding build/Python cache directories |
| Existing `CONFIG/config.json` and presets | `CONFIG/config.json` | Configure agent-support, dev-tools, nested-podman and explicitly selected external features (preserve explicit nested-podman opt-out) and allowed hosts; apply defaults for missing authentication settings; replace JSON atomically |
| Merged presets | `CONFIG/session-settings.json` | Save network options, selected credential sources and other runtime settings excluding `allow_hosts` |
| Proxy environment, host DNS and `/etc/resolv.conf` | Temporary gateway files, then `CONFIG/network.jsonc` | Update `advanced.resolvers`, preserve other existing policy fields and remove temporary files afterward |
| `CONFIG/tools/codex/config.toml`, `CONFIG/patches/codex/config.toml` | The same files | Pre-release installations only, once: remove top-level `forced_login_method = "chatgpt"` and `cli_auth_credentials_store = "file"` lines and `tool_overrides.codex.no_api_key: true`; keep comments and all other lines; delete files that become empty; record the migration in `CONFIG/preset-state.json` |
| Host `$AWS_CONFIG_FILE` or `~/.aws/config` | `CONFIG/tools/AGENT/jeap-aws-config` for all four agents | When `aws_sso` is selected, import only the configured portal’s metadata and set file mode `0600` |

`init` preserves explicit authentication settings. Missing values default to `auth_scope: shared` and
`ephemeral: false`. See the complete
[overwrite rules](enclave.md#generated-configuration-and-special-overwrite-rules).

## 4. Host operations before each agent start

`version`, `config`, `features`, `tools`, `--help` and `-h` skip session preparation
when recognized as the first forwarded argument. They do not create plugin
staging areas, working copies or gateway configuration. The following operations
apply to normal agent starts.

### 4.1 Common import sequence

Code: [`plugin_setup.py`](../sandbox/enclave/plugin_setup.py),
[`copilot_setup.py`](../sandbox/enclave/copilot_setup.py).

1. Create `CONFIG/tools/AGENT/` if missing.
2. Create a temporary `.jeap-plugins-<random>/` directory below it.
3. Copy plugin files into that directory and write `registry.json`.
4. Recursively delete the previous `CONFIG/tools/AGENT/jeap-plugins/` directory.
5. Rename the prepared directory to `jeap-plugins/`.

Files are copied again even when their contents have not changed. The directory
replacement is not an uninterrupted atomic exchange because the old destination
is deleted first. Concurrent starts of the same agent can collide in this shared
staging area.

Recursive plugin copies exclude `.git` and `__pycache__`. Internal symlinks are
recreated relative to the copy. Links outside the copied tree cause an error.
These rules apply to our importer, not to every file copied by native Enclave.

### 4.2 Codex

Source root: `CODEX_HOME`, otherwise `~/.codex`.

| Source | Destination relative to `CONFIG/tools/codex/jeap-plugins/` | Operation |
|---|---|---|
| `plugins/cache/` | `payload/plugins/cache/` | Recursively copy existing plugin files |
| `.tmp/marketplaces/` | `payload/.tmp/marketplaces/` | Copy marketplace checkouts |
| Local `marketplaces` entries in `config.toml` | `payload/jeap-local-marketplaces/<hash>/` | Copy referenced directories; resolve relative sources from the Codex directory |
| Original marketplace sources | `registry.json` | Store mappings from the original configured source text to container destinations |

The importer copies neither `auth.json` nor the entire Codex configuration.
Enclave separately imports allowed host configuration through passthrough.

### 4.3 Copilot

Source root: `~/.copilot`.

| Source | Destination relative to `CONFIG/tools/copilot/jeap-plugins/` | Operation |
|---|---|---|
| `installedPlugins` in `config.json` | `registry.json` | Import plugin metadata and convert `cache_path` values to relative paths |
| Referenced directories below `installed-plugins/` | Matching relative paths directly below `jeap-plugins/` | Copy already installed plugin files |

Copilot does not use a `payload/` subdirectory here. The plugin importer does not
import login fields from the host `config.json`.

### 4.4 Claude Code

Source root: `CLAUDE_CONFIG_DIR`, otherwise `~/.claude`; the plugin root can be
overridden with `CLAUDE_CODE_PLUGIN_CACHE_DIR`.

| Source | Destination relative to `CONFIG/tools/claude/jeap-plugins/` | Operation |
|---|---|---|
| `plugins/installed_plugins.json`, version 2 | `registry.json` | Select user registrations and local registrations matching the project being started |
| Registered `installPath` directories | `payload/plugins/jeap-imported/<hash>/` | Copy files and rewrite installation paths |
| Matching `projectPath` | Marker in `registry.json` | Replace with the actual workspace path inside the container |

### 4.5 OpenCode

Source root: `OPENCODE_CONFIG_DIR`, otherwise `$XDG_CONFIG_HOME/opencode`,
otherwise `~/.config/opencode`.

| Source | Destination relative to `CONFIG/tools/opencode/jeap-plugins/` | Operation |
|---|---|---|
| `plugins/`, `plugin/`, `skills/`, `skill/`, `agents/`, `agent/`, `commands/`, `command/`, `tools/`, `tool/`, `themes/` | Matching directories under `payload/` | Copy extension files, additionally excluding `node_modules` and `.npmrc` |
| `package.json`, `package-lock.json`, `bun.lock`, `bun.lockb`, `AGENTS.md` | Matching files under `payload/` | Copy existing files |
| `config.json`, `opencode.json(c)`, `cli.json(c)`, `tui.json(c)` | `registry.json` | Read settings and plugin lists rather than copying complete configuration files verbatim; secrets embedded in settings are imported as well |
| File named by `OPENCODE_CONFIG` | Settings for `opencode.json` in `registry.json` | Read as an additional source; replace previously read top-level keys with the same names |
| Local paths and `file://` plugin directories in plugin lists | `payload/jeap-local-plugins/<hash>/` | Copy files without `node_modules` or `.npmrc`; record path replacements |
| User `.npmrc` and OpenCode `.npmrc` | `npm_registries` in `registry.json` | Import only `registry` and `@scope:registry`, excluding host auth tokens |

The user npmrc source respects `NPM_CONFIG_USERCONFIG` and
`npm_config_userconfig`. Registry URLs containing embedded credentials, query
strings, fragments or variables are rejected.

The importer does not copy the host cache `~/.cache/opencode/npm`, OpenCode
session databases or login files outside the selected files. Configuration is
not generally scrubbed of arbitrary inline secrets: only the npm registry import
explicitly filters the listed keys.

### 4.6 AWS metadata and working copy

When `aws_sso` is configured, `jeap-aws-config` is regenerated for the selected
agent. Host `~/.aws/credentials` is not copied. Host SSO token caches are copied
only when `host_credentials.feature_auth` selects `aws_sso_cache` (section 5).
Cache imports preserve host session names. Metadata-only imports use the preset alias.

| Selected credential source | Operation before launch |
|---|---|
| Private registry, Argo CD CLI config or curl config | Read the selected credential into the Enclave gateway environment |
| Host GitHub CLI | Run `gh auth status` and `gh auth token --user` for the selected account |
| Private kubeconfig | Validate and write the selected context into the shared feature auth store |
| Host `~/.aws/sso/cache` | Copy matching portal entries into the shared feature auth store according to expiry |

Ephemeral and project-scoped sessions skip both shared feature auth writes.

Snapshot code: [`workspace.py`](../sandbox/enclave/workspace.py).

| Source | Destination | Operation |
|---|---|---|
| Git `HEAD` of the original repository | `SESSION/workspace/` | Export tracked regular files as raw Git blobs, preserving executable modes |
| Exported files | `SESSION/workspace/.git/` | Create an independent Git repository, index files without host filters, materialize them through Git and create a baseline commit |
| New baseline `.git/` | `SESSION/control/git/` | Copy completely; this control copy is not mounted into the agent container |
| `instructions/AGENTS.md`, `instructions/CLAUDE.md` and project instruction files | `SESSION/control/instructions/` (mode `0444`), empty mount points in `SESSION/workspace/` | Before the baseline, unless `--without-testcontainers`; see [runtime agent instructions](enclave.md#runtime-agent-instructions) |

Uncommitted files, host Git configuration and hooks are not imported. Submodules
and tracked symlinks are rejected in snapshot mode. Git LFS files are exported
as pointer files, with a warning. A Git repository that the agent creates or
clones inside the workspace appears in `changes.patch` only as a commit pointer,
without its files; the starter prints a warning. Outside a Git repository,
the starter creates an empty working copy with its own baseline.
`--mount-workspace` skips these steps and passes the original directory to Enclave.

### 4.7 Temporary network files

Code: [`network_setup.py`](../sandbox/enclave/network_setup.py), which provides
shared build-proxy and gateway setup for all agents.

| Read | Written | Purpose |
|---|---|---|
| Proxy environment and host Docker path | `NETWORK/build-bin/docker` | Create a temporary executable Docker wrapper with build-proxy arguments and select it through `PATH` |
| `CONFIG/session-settings.json` and allowed domains from `CONFIG/config.json` | `NETWORK/network.json` | Combined network settings for the session |
| Proxy, resolved IP and host lists | `NETWORK/routes.json` | Routing file for the gateway adapter, without proxy credentials; these reach the gateway only as the `JEAP_GATEWAY_PROXY_USERINFO` environment variable, forwarded by name |
| `/etc/resolv.conf`, or `/run/systemd/resolve/resolv.conf` when the former lists only loopback resolvers | `NETWORK/config/enclave/network.jsonc` | Temporary policy with reachable IPv4 DNS resolvers |

After the Enclave process returns, `NETWORK` and its wrapper are removed.
`configure_service_credentials` can resolve the host GitHub login through
`gh auth token`; the starter does not write that token to a new file itself,
but passes it through the Enclave process environment.

## 5. Files and mounts managed by native Enclave

The native runtime manages most of these files, rather than the plugin importer.
See the [file reference](enclave.md#runtime-and-persistent-state) for details.

| Host path | Purpose |
|---|---|
| `CACHE/enclave/assets/<hash>/` | Build and runtime assets extracted from the runtime binary |
| `STATE/projects/<project>/<agent>/config-generated/` | Assembled templates, allowed host files, skills, overrides and patches |
| `STATE/projects/<project>/<agent>/config-store/<key>/` | Persistent configuration and agent state, used as the container's configuration directory |
| `STATE/projects/<project>/<agent>/env/` | Native persistence of selected environment values and secrets; not a normal plugin cache |
| `STATE/projects/<project>/<agent>/gateway-config/` | Effective network policy, including `domains.txt`; our adapter adds `jeap-gateway-routes.json` |
| `STATE/tools/<agent>/auth/<identity>/` | Shared agent logins with `auth_scope: shared` |
| `STATE/features/NAME/auth/` | Optional external feature authentication files |
| `CACHE/enclave/<agent>/<project>/<cache>/` | Native package caches, including npm, pip, Go, Cargo, pnpm, uv, yarn and bun |
| Docker-managed storage | Images, layers, BuildKit caches and container filesystems |

New snapshot paths produce new native project stores and package-cache paths.
The OpenCode cache in section 8 avoids this only for plugin packages. It does not
share session history or all package caches across projects.

When a preset selects `host_credentials.feature_auth`, the launcher may update
validated files below `STATE/features/NAME/auth/` before startup: the sanitized
single-context kubeconfig below `kube/` (default `agents-dev.config`) and matching AWS SSO entries
at `sso/cache/<sha1>.json`. An existing SSO entry is replaced only if it is missing or invalid, or if
the host token expires later. It never copies an arbitrary host directory. Gateway imports remain in
the Enclave process environment and native secret store rather than this auth
directory.

## 6. Docker adapter and image build

Code: [`docker_build.py`](../sandbox/enclave/docker_build.py).

| Trigger | File operation |
|---|---|
| OpenCode container `run`/`create`, with native caches | Create a separate host plugin-cache directory and add a writable bind mount; do not prepopulate it with plugin files |
| Gateway start | Read `NETWORK/routes.json` and Enclave's `gateway-config/domains.txt`; write effective routes to `gateway-config/jeap-gateway-routes.json` |
| Gateway start | Mount the routing file and host CA bundle read-only at `/run/jeap-gateway-routes.json` and `/run/jeap-gateway-ca.crt` |
| Gateway start with `direct_ports` | Append `jeap_port_<PORT>` to the matching `ipset=/HOST/…` line in Enclave's `gateway-config/dnsmasq.conf` (idempotent) and pass the ports as `JEAP_DIRECT_PORTS` |
| Agent start with configured gateway routes | Mount the host CA bundle read-only at `/run/jeap-host-ca.crt`; pass `direct_ports` as `JEAP_DIRECT_ENDPOINTS` |
| Private engine start with `JEAP_DIRECT_ENDPOINTS` | Copy `/run/jeap-host-ca.crt` to `/tmp/jeap-nested-engine/home/.config/containers/certs.d/HOST:PORT/ca.crt` |
| Agent container `run`/`create` in snapshot mode | Mount `SESSION/control/instructions/*` read-only over the instruction files in the workspace mount; abort if the workspace mount cannot be found |
| Matching gateway build | Read the Dockerfile, write a temporary adapted Dockerfile and provide the host CA bundle as a build secret; remove the temporary Dockerfile after the build |
| Gateway build with routing | Copy the Enclave-provided build context to a temporary directory, add `gateway_upstream.go` and modify `internal/gateway/mitm/proxy.go` and `gateway-entrypoint.sh` in the copy; Enclave's shared asset cache is never changed, and unexpected sources stop the build |
| Copilot authentication synchronization | Adjust the shell command passed to Docker in memory; do not create a patch file in the installed runtime |

The native Enclave binary is not patched. At runtime, `gateway_upstream.go` reads the
gateway routing file; it does not create plugin files.

During the image build, Enclave installs packages declared by the selected
features. External features own organization tools and wrappers. The core
OpenCode override installs the pinned `@opencode/cli` V2; development profiles install
language toolchains independently of organization selection.

## 7. File changes during container startup

Core hooks: [agent-support/feature-entrypoint.d](../sandbox/enclave/agent-support/feature-entrypoint.d/).
Organization hooks come from explicitly selected external bundles.

### 7.1 Plugin files and registrations

| Agent | Container file operation |
|---|---|
| Codex | Copy `~/.codex/jeap-plugins/payload/` into `~/.codex/`, removing existing file/symlink destinations first; rewrite local marketplace sources in `config.toml` to container paths |
| Claude | Copy the payload into `~/.claude/`; update `plugins/installed_plugins.json` with imported entries and container paths; map matching projects to the workspace |
| OpenCode | Copy the payload into `~/.config/opencode/`; fill missing JSON/JSONC settings with imported defaults; adjust local plugin paths |
| Codex, Claude, OpenCode | Write `.jeap-plugin-import.json` in the respective configuration directory; use this index to delete previously imported files that have since been removed; preserve additional files not tracked by the importer |
| Copilot | Use plugin files directly from `~/.copilot/jeap-plugins/`; atomically replace `~/.copilot/config.json` with updated `installedPlugins`, preserving other fields including login fields |

Files at imported payload destinations are replaced. For OpenCode, the rule
that explicit settings retain precedence applies to merged configuration values;
it is not a general guarantee that extension files with matching names inside
the container remain untouched.

OpenCode configuration adjustments write JSONC files as JSON, losing comments in
the container copy. Values previously inserted by the importer can be updated or
removed using the import index. Explicit plugin lists, including `[]`, retain
precedence; lists previously supplied entirely by the importer can be replaced
on the next start.

### 7.2 OpenCode npm configuration

The hook reads the container's existing `~/.npmrc` and the imported registry
addresses. It atomically writes `~/.config/opencode/jeap-npmrc` with private file
permissions, and points both `NPM_CONFIG_USERCONFIG` and `npm_config_userconfig`
to that file.

The original `~/.npmrc` is a native bind mount and remains unchanged. Its existing
registry settings take precedence. This separation avoids the
`Device or resource busy` error caused by replacing a mount point through rename.

### 7.3 Claude AWS refresh command

For Claude, the hook reads `settings.json` in `CLAUDE_CONFIG_DIR` or `~/.claude/`.
If `awsAuthRefresh` is a plain `aws sso login` command without
`--use-device-code`, the hook appends the flag and atomically replaces the file,
keeping its permissions and all other settings. Commands with shell operators or
expansions, other commands, and missing, invalid or symlinked files remain
unchanged. See [AWS SSO login](enclave.md#aws-sso-login).

### 7.4 Certificates and optional organization hooks

The core trust hook combines the session CA and mounted host CA into
`~/.cache/jeap-host-ca.pem` and exposes it through
CA environment variables and Wget's startup file. The Java hook merges the same
CA bundle with the session gateway CA and the JDK's public roots in a private
trust store. The Codex login hook does not write login files.

Optional organization features own service-placeholder files and AWS stores.
For exact files and credential sources, consult the external feature’s documentation. These hooks are not part of the default sandbox.

## 8. Which agents have a plugin cache?

| Agent | Host plugin import | Persistent container package cache |
|---|---|---|
| **OpenCode** | Local extensions are copied from the host; npm references are resolved inside the container | **Yes:** `CACHE/jeap-agent-sandbox/opencode-plugins/<source-key>/`, mounted at `~/.cache/opencode` (including `npm/` and `bin/`) |
| **Codex** | Host `plugins/cache/` and marketplace files are imported as existing files | **No** additional starter cache shared across new snapshots |
| **Copilot** | Already installed files from host `installed-plugins/` are imported | **No** additional shared starter cache |
| **Claude** | Registered installed plugin directories are imported | **No** additional shared starter cache |

Codex and Copilot therefore reuse existing host plugin files, but copy them again
at every start. The starter does not automatically copy plugins installed inside
the container back into the original host installation. Native persistence within
one Enclave project store is a separate mechanism; new snapshots receive new
project keys.

### OpenCode cache properties

- The source key is the first 24 hexadecimal characters of SHA-256 over the
  resolved original working-directory path.
- The Docker adapter uses the cache with generated `enclave-opencode` images.
  This integration does not automatically apply to other backends or arbitrary
  custom image names.
- It is mounted only when Enclave also mounts its regular npm cache.
  `--no-cache`, or the equivalent native setting, therefore disables it.
- An existing native mount at the plugin-cache destination is not replaced.
- The directory is created when the container is created. OpenCode fills it with
  packages and associated cache files; it is not prepopulated from the host cache.
- The first start still requires downloads. Later starts can reuse packages,
  although version checks and other network requests may still occur.
- The starter does not copy login or session files into this cache. The container
  can write to it so that OpenCode can manage the cache itself.
- This package cache does not cache the import staging area. Host plugin files
  are still prepared again before each start.

To reset the cache, stop all sessions using the source directory and remove only
its `<source-key>` directory. It will be recreated on the next cached start.
`enclave cleanup` does not manage this separate starter path.

### OpenCode cache directory ownership

The Docker adapter mounts the host-owned cache at `~/.cache/opencode`, so the
agent can create both `npm/` and `bin/`. The image installation also pre-creates
both directories. The mount keeps cache writes independent of directory ownership
in the image.

## 9. Session exit and retained files

| Path | Behavior |
|---|---|
| `SESSION/workspace/` | Retained for inspection, including the agent's changes |
| `SESSION/control/git/` | The starter indexes workspace files using this trusted Git copy, ignoring the agent-writable `.git` configuration |
| `SESSION/changes.patch` | Created/overwritten as a binary patch against the baseline when a foreground snapshot session ends or `jeap-agent-sandbox export SESSION` runs; never automatically applied to the original repository |
| `NETWORK/` | Removed automatically when the Enclave process returns |
| `CONFIG/tools/AGENT/jeap-plugins/` | Retained until the next import, which replaces it completely |
| Enclave project, authentication and feature stores | Native persistence, depending on auth scope, ephemeral options and cleanup |
| OpenCode package cache | Retained across new snapshot sessions from the same source directory |
| Outer images and build caches | Retained in the selected backend store until explicit cleanup |
| `~/.local/lib/jeap-agent-sandbox/container-tools/` | Private host toolchain, configuration and outer Podman image store; retained across sessions |
| `/tmp/jeap-nested-engine/` inside the session | Private inner API socket and Overlay store; discarded when the session ends |
| `/etc/apparmor.d/jeap-agent-engine` | Installed by host setup; retained and loaded on reboot |

`--background` skips automatic final patch export. `--mount-workspace` skips both
the snapshot and this patch export. A failed agent start can still produce a
patch; its existence does not prove that the run succeeded. Old snapshots are
not removed automatically.

## 10. Where should I make changes?

| Desired change | Appropriate location |
|---|---|
| Install/remove a plugin | Original agent installation on the host; then start a new sandbox session |
| Persistent sandbox settings | `CONFIG/tools/AGENT/` or `CONFIG/patches/AGENT/`, outside our generated subdirectories |
| Shared skills | `CONFIG/skills/` or supported host agent directories |
| Change a preset | Edit the preset source and run `init` again |
| Change starter/feature code | Edit the repository and rerun the installer |
| Reset the OpenCode package cache | Only the relevant cache subdirectory, after its sessions have stopped |

`jeap-plugins/`, `jeap-aws-config`, `registry.json`, import indexes,
`config-generated/` and temporary routing files are generated. Edits there can be
lost at the next start. Imported code is not automatically synchronized back to
the host plugin installation.

## 11. Helpers outside the normal startup path

Two existing helper functions also perform file operations when explicitly
called, but neither `init` nor normal `run` currently invokes them:

- `copilot_setup.recover_auth(state)` reads existing Copilot project stores and
  can restore a missing shared login at
  `STATE/tools/copilot/auth/default/config.json`.
- `network_setup.prepare_git_identity(session_home)` reads the effective host Git
  identity and writes `user.name` and `user.email` to `session_home/.gitconfig`.

These helpers explain additional file operations in the source code, but they
are not steps performed at every startup.

## 12. Nested Testcontainers

The [`nested-podman` feature](nested-testcontainers.md) is enabled globally
by `init` for all agents, unless explicitly disabled. The engine runs only when
`jeap-testcontainers` is invoked. Its build installs
Podman and related packages, copies `runner.py` to `/usr/local/bin/jeap-testcontainers`,
and copies the smoke POM and Java sources to `/usr/local/share/jeap-testcontainers-smoke/`.
It adds no startup hook, shared image cache or host engine mount.

| Trigger | Read/write operations inside the sandbox |
|---|---|
| `jeap-testcontainers doctor`, `run` or `smoke` | Read `/proc/self/status`, container marker files and standard engine-socket locations; probe user-namespace creation |
| Successful prerequisite checks | Create private `/tmp/jeap-tc-*/`; write `containers.conf` and `storage.conf`; create `runtime/`; Podman creates `storage/` and `runroot/` |
| Private API startup | Write `service.log` and create `runtime/podman.sock`; no TCP listener or external daemon socket |
| `smoke` | Copy the installed smoke project to the private directory; Maven creates build outputs there and uses its normal local dependency repository |
| Test command | Testcontainers creates containers/volumes in the private engine store; the test command may write its own project outputs |
| Completion/failure/handled interruption | Stop test/API processes, reset the verified private store and delete the temporary directory; report cleanup failures and retained paths |

The tested host fails the user-namespace check before engine files are created.
The runner does not modify outer security profiles or UID mappings to overcome
that failure. The separate [mapped-namespace probe](../research/nested-podman/README.md)
creates temporary host seccomp files and a host-only sentinel, invokes the existing
host UID/GID mapping helpers, and removes its disposable Docker container after the
test. Its AppArmor profiles require explicit administrator loading and remain loaded
until removed or rebooted. No global Docker profile or subordinate-ID file is changed.
See the [nested Testcontainers guide](nested-testcontainers.md) for limitations and acceptance tests.


## Development profile files

The development profile installs reviewed version-locked artifacts during image
builds. `CONFIG/development.json` stores the selected bundle; `CONFIG/preset-state.json`
tracks preset-managed domains for clean preset switching. No VM tool
directories or personal Maven/npm settings are imported.
