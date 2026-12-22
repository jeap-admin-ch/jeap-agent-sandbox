# Configuration and operations reference

[Overview](sandbox.md) · [User how-to](sandbox-howto.md) · [Architecture](sandbox-architecture.md)

This reference describes jEAP Agent Sandbox configuration, service access,
persistent state and operational behavior. For installation and a first session,
start with the [user guide](sandbox-howto.md).

Supported agents are `codex`, `claude`, `copilot` and `opencode`.
`DEFAULT` is organization-independent; integrations are opt-in external presets.

The implementation targets Enclave revision
`acd2dbde019cc8ff646be9638e9e2057fc3b3865`. Our compatibility adjustments have
been checked against this version; upgrading Enclave requires another review.

## In this reference

- [Installation and presets](#installation-and-first-start)
- [External organization presets](#external-organization-presets)
- [Credential storage](#where-credentials-are-stored)
- [Working directory and sessions](#working-directory-and-session-lifecycle)
- [Files, lifetime and overwrite rules](#files-creation-lifetime-and-editing)
- [Custom configuration](#making-your-own-changes)
- [Plugins and MCPs](#agents-skills-plugins-and-mcps)
- [Validation and source locations](#validation-and-implementation-locations)

## Responsibilities: Enclave and jEAP Agent Sandbox

| Area | Eclipse Enclave | jEAP Agent Sandbox |
|---|---|---|
| Agents | Selection through `--tool`, image installation/startup, agent-specific configuration paths and network rules | Short commands such as `jeap-agent-sandbox copilot` |
| Isolation | Agent container, file mounts and protection against sensitive host mounts | A separate Git HEAD copy by default instead of mounting the original; alternatively `--mount-workspace` |
| Network | DNS gateway, allow/deny rules, HTTPS proxy and certificates for inspected connections | Configurable routing through an upstream proxy, direct internal hosts and organization certificates during builds and inside the container |
| Secrets | Credential sources, random placeholders and HTTP header substitution for matching target hosts | Explicit external features declare services; optional host `gh` token lookup |
| Authentication | Persistent agent and feature auth stores on the host | Shared login persistence by default for all agents; compatibility fix for Copilot login synchronization |
| Skills/MCPs | Selected host configuration, overrides, patches and skill assembly | Automatic import of installed plugins for Codex, Copilot, Claude and OpenCode with container paths |
| AWS | Shared feature auth store as the storage mechanism | Optional metadata import for a configured SSO portal; external features supply AWS CLI and caches |
| Changes | Agent works in the mounted project | Separate trusted Git baseline and patch export after the session |

Enclave provides the secret proxy and credential substitution. The sandbox
adapts its gateway build context for configured proxy/direct routing.

```mermaid
flowchart LR
    User[Host: user and configuration] --> CLI[jeap-agent-sandbox]
    CLI --> E[Enclave on the host]
    E --> A[Agent container with working copy]
    E --> G[Enclave gateway with real service tokens]
    A -->|HTTPS and optional placeholders| G
    G -->|Internal hosts directly| Services[Organization services]
    G --> P[Upstream proxy]
    P --> Remote[GitHub, model providers, AWS]
```

AWS requests pass through the same network layer but are signed locally by AWS
CLI; the gateway does not substitute AWS credentials.

The **upstream proxy** is a separate service outside Enclave. The starter uses
rootless Podman by default and exposes only a private, session-local API to the
agent. [Testcontainers](nested-testcontainers.md) is available without an opt-in
flag. Its engine and the gateway use disjoint subordinate IDs; the agent runs
without Linux capabilities. No host Docker or Podman socket is mounted.

## Installation and first start

Use the [guided installation](sandbox-howto.md#2-install-the-starter) for a
release download, checksum-verified Enclave runtime, optional private Podman,
reviewed host setup and final diagnostics. Installation is user-local; required
system changes are approved separately through `sudo`.

From a source checkout:

```sh
./install
```

`--runtime /path/to/verified/enclave` overrides automatic runtime provisioning.
The supplied file must be a native Linux binary, not a shell wrapper; verify its
origin and checksum yourself. The automatic path enforces `runtime-lock.json`.
Use `--skip-host-setup` for an administrator-prepared host or `--yes` to explicitly
approve required host and PATH changes. Enclave installs agent CLIs and feature
tools in the container image, not as host CLIs.

`DEFAULT` is the automatic organization-independent base; specify only the external preset path for organization integration. Run `./install --help` for options. From your project
directory, choose one agent:

```sh
jeap-agent-sandbox codex
jeap-agent-sandbox copilot
jeap-agent-sandbox claude
jeap-agent-sandbox opencode
```

The installer copies the starter, helpers, preset, feature files and runtime into
`~/.local/lib/jeap-agent-sandbox/sandbox/`, creates two symlinks in `~/.local/bin/` and
runs `init` with the selected preset (`DEFAULT` when omitted). It does not replace unrelated existing commands without
review; it can update existing symlinks belonging to this installation. Each
installation replaces the whole installed tree, so files dropped by a release do
not remain. A pre-release installation in `~/.local/lib/jeap-enclave/sandbox/`
is removed after its command links were moved.

To reapply the installed defaults later:

```sh
jeap-agent-sandbox init --preset DEFAULT
```

### Add or remove a preset

Use `preset add` to retain the existing selection and append an external preset:

```sh
jeap-agent-sandbox preset add /path/to/team.json
jeap-agent-sandbox preset add https://config.example.org/team.json
jeap-agent-sandbox preset add --git https://git.example.org/team/config.git v1.0.0 presets/team.json
```

Remove a selection by its file path, exact URL, or Git repository and preset path:

```sh
jeap-agent-sandbox preset remove /path/to/team.json
jeap-agent-sandbox preset remove https://config.example.org/team.json
jeap-agent-sandbox preset remove --git https://git.example.org/team/config.git presets/team.json
```

Both commands immediately reapply the resulting configuration through `init`.
`DEFAULT` is always retained and cannot be removed. Other selected presets keep
their order and Git pins. Adding an already selected path/URL reapplies it without
duplicating or moving it. Adding the same Git repository and preset path with a
new tag explicitly changes its version in place.

Local paths are matched as absolute paths, including when the file was deleted.
Git removal does not fetch the removed repository or require its version. The
remaining sources are reread, so they must still be available. Git repository URLs
must match the selected clone URL (HTTPS and SSH URLs are different identities).
An unknown removal target is an error; it does not change the configuration.

Removing a preset drops its managed hosts/features unless another selected preset
still supplies them. Unrelated user settings, inactive feature files and auth
stores are retained. The selected development profile is retained too. Changes
apply to new sessions; do not use `--no-rebuild` when checking feature changes.

Use `init` without options to refresh the entire saved selection. Explicit
`init --preset ...` or `init --preset-git ...` replaces the external selection;
use `preset add` when you want to keep other presets.

### Combine presets from files and URLs

Both `init` and the installer accept a list after `--preset`; the option can also
be repeated. Sources may be installed names such as `DEFAULT`, local JSON files
(including `~/` paths), or HTTPS URLs (`http://` is rejected):

```sh
jeap-agent-sandbox init --preset https://config.example.org/team.json ./local.json
./install \
  --preset https://config.example.org/team.json
```

Each source contains a JSON object or a non-empty list of preset objects, for example:

```json
[
  {"allow_hosts": ["team.example.org"]},
  {"allow_hosts": ["internal.example.org"], "direct_hosts": ["internal.example.org"]}
]
```

The built-in `DEFAULT` is always applied first; external sources and objects
are then merged in the given order. `allow_hosts`, `direct_hosts`,
`direct_ports` and both `host_credentials` lists are combined; host lists remove
duplicates, while credential providers retain their declared order. For the same
variable, gateway providers are tried in that order: the first one that yields a
value wins, and later ones only act as fallbacks. The last specified `upstream_proxy_env`,
`organization` (a descriptive string), `development_profile`, `host_ca_bundle`, `aws_sso` and
`github_token_env` win. `extensions` merges by feature name; the last path wins.
An empty proxy variable name disables the upstream proxy. Omitted fields preserve
earlier values; empty host lists do not remove earlier entries. After merging,
every direct host must also appear in `allow_hosts`. `direct_ports` lists
`HOST:PORT` entries for direct hosts that need a port other than 443, for example
`["registry.example.org:8444"]`. Each host must be a lowercase entry of `direct_hosts`;
ports 53, 80, 443, 15080 and 15443 are reserved, and `upstream_proxy_env` is required.
Host names are normalized to lowercase. Unknown fields, invalid JSON
and download failures stop initialization. URL presets must use `https://`, also for
redirects, and are limited to 1 MiB. Downloads use the host's proxy and
certificate configuration and a 30-second socket timeout.

URLs are fetched on each `init`, and the merged settings are saved locally.
Agent starts and inspection commands do not fetch presets. `config`, `features`,
`tools` and help skip session network setup, so they also work without the upstream
proxy or DNS. Use trusted preset sources: their host lists control network access.
On a fresh installation, the installer defaults to `DEFAULT` when `--preset` is omitted; an explicit list
includes organization settings only if it explicitly selects their source.

**The `enclave` command remains the unchanged upstream binary.** Invoking it does
not activate our snapshot or temporary Docker adapter. Use `jeap-agent-sandbox`
for the sandbox workflow.

## External organization presets

`DEFAULT` supplies public development-service hosts. The sandbox always installs
`agent-support` (plugin and certificate hooks), `dev-tools`, the private container
engine and the OpenCode V2 tool override. Organization integrations are separate,
explicitly selected local or pinned Git features. `organization` is a descriptive label only.

Keep internal registry endpoints, service-token mappings and SSO configuration
in an external organization repository.
With adjacent checkouts, from the sandbox repository:

```sh
./install \
  --preset ../team-sandbox/presets/team.json
```

For a complete copyable example, follow
[Build your own preset and feature](development.md#build-your-own-preset-and-feature).

### Feature bundle format

A local organization preset can contain an optional semantic `version` label:

```json
{
  "version": "1.0.0",
  "organization": "Example organization",
  "allow_hosts": ["registry.example.org"],
  "extensions": {"example": "../features/example"},
  "aws_sso": {
    "start_url": "https://example.awsapps.com/start",
    "region": "eu-central-1",
    "session": "example"
  },
  "github_token_env": "EXAMPLE_GITHUB_TOKEN"
}
```

For local paths, `extensions` maps feature names to directories containing an Enclave
`spec.yaml` with the same name. Relative paths resolve against the preset file.
Directories must not contain symlinks or replace the built-in `agent-support`,
`dev-tools` or `nested-podman` features (the retired name `clipboard` is also reserved). Selected bundles are copied
to `~/.config/enclave/extensions/features/NAME/` and enabled, preserving explicit
`-NAME` opt-outs. Updating replaces each selected bundle, including removing
obsolete hooks; maintain changes in its source repository.

Feature files can install packages and run code inside the container. Select
trusted bundles deliberately. Remote JSON presets cannot reference local directories. They may declare pinned
Git feature sources using objects instead of directory strings:

```json
{
  "extensions": {
    "team-tools": {
      "git": "https://git.example.org/team/sandbox-config.git",
      "ref": "0123456789abcdef0123456789abcdef01234567",
      "path": "features/team-tools"
    }
  }
}
```

The SHA above is illustrative; use an existing full commit or semantic version tag
such as `v1.0.0`. Tags are resolved to commits during initialization. The Git path is relative
to the repository root. Enclave installs these features and protects local edits;
local-copy replacement rules do not apply. For Git features declared in a local
or HTTP preset, ordinary `init` reuses the saved commit when the feature name,
repository, path and declared tag are unchanged. Adding or removing another
preset also preserves that pin. Explicitly reselecting the owning preset with
`init --preset ...` or `preset add ...` resolves its tags again; missing or moved
tags fail rather than silently changing an installed release. Editing the feature
declaration to select a different tag, repository or path resolves a new pin. For a preset and all its features from
the same commit, use [the combined Git setup](development.md#install-a-preset-and-features-from-git)
with `--preset-git REPOSITORY VERSION_OR_COMMIT PATH`. Its preset uses relative feature strings
and cannot redirect features to another repository or commit. Registering an agent plugin marketplace
never selects a sandbox preset or grants network/credential access.

`host_ca_bundle` optionally selects an absolute host CA-file path (or `~/...`).
Use it in the organization/VM preset for custom trust stores. Without it, the
adapter discovers the platform's default CA bundle through Python's SSL settings.
At session start, only the PEM `CERTIFICATE` blocks of the selected file (up to
4 MiB) are copied to `~/.local/state/jeap-agent-sandbox/ca/`; that copy, never the
original file, becomes the build secret and the read-only runtime mount. Files
without certificates, such as private keys, are rejected. Missing explicit files
fail instead of disabling TLS verification. Configure VM-specific paths in the external preset.

`aws_sso` enables metadata-only import for the specified HTTPS portal; host SSO
token caches are copied only when `host_credentials.feature_auth` selects
`aws_sso_cache`. With cache import, profiles keep the host's `sso_session` name.
Renew them with `aws sso login --profile PROFILE --use-device-code`
([AWS SSO login](#aws-sso-login)). Metadata-only imports keep
the preset's session alias. The feature supplies the AWS CLI. Cache imports
create the required directories in its shared auth store.
`github_token_env` enables fallback from host `gh auth token --hostname github.com`
into the named `*_TOKEN` or `*_PAT` variable, when it remains unset.
A configured `gh_account` selector for that variable disables this fallback. The feature must
declare that variable as a gateway-managed credential; the launcher does not
make it a container environment variable automatically. Never store token values
in presets.

Local and commit-pinned Git presets can select `host_credentials`. Gateway
imports run before each session. Feature-auth imports require shared auth scope
and a persistent session.
Gateway providers can read private JSON login registries, one-token curl
configuration or a named host `gh` account, but only into a variable declared
`proxyManaged` by the selected feature. Feature-auth providers can sanitize a
dedicated token kubeconfig or copy AWS SSO cache entries for the configured
portal into that feature's private auth store. Missing sources, entries and
`gh` accounts preserve existing sandbox logins, and unrelated list entries are ignored.
A named map entry must match its configured origin; malformed or broadly readable sources and ambiguous or
invalid selections fail closed. These imports
never run commands supplied by the preset. See
[Validated host credential imports](development.md#2-define-the-preset) for the
formats and examples.

### Reconfiguration

`init` stores absolute local preset paths or pinned Git source objects and the managed domains/features in
`preset-state.json`; runtime settings go to `session-settings.json`. Subsequent
`init`/installer calls without `--preset` reuse the previous sources. Session
starts use the installed feature snapshot and saved settings. Git sources remain
pinned until explicitly reselected with a different version tag or commit.
See [release versions and update notices](development.md#release-versions-and-update-notices)
for tag selection, cached checks and the `check-updates` command.

Selecting `DEFAULT` removes previously preset-managed domains and feature
selections while preserving unrelated user additions. Inactive feature files and
auth stores are retained. Development profiles, shared login defaults and native
configuration overrides keep their existing behavior.

## Where credentials are stored

| Credential | Source and visibility |
|---|---|
| Gateway-managed service token | Selected feature declares host sources and header/host mappings. The gateway holds the value; the agent receives a placeholder. |
| Agent login | Native Enclave auth store; real login data can be readable in the agent container. |
| Optional AWS SSO credentials | Feature-managed store populated by AWS CLI inside the sandbox; real credentials are readable by the agent. The generic importer copies only selected SSO metadata. |

`init` does not create tokens or sign anyone in. Domain allowlisting does not
authenticate requests. Service permissions follow the supplied token's scope.
Enclave may persist real service tokens in its host environment store; include
that store when rotating or revoking credentials. Consult the external feature’s documentation for source paths and usage.

## First login and daily use

```sh
jeap-agent-sandbox codex
jeap-agent-sandbox claude
jeap-agent-sandbox copilot
jeap-agent-sandbox opencode
```

Enclave manages login persistence for Codex, Copilot, Claude and OpenCode. With
the shared defaults, each agent's login is reused across sessions and projects.
The starter does not force OAuth, API keys or a particular credential storage
backend. Explicit auth overrides, `--ephemeral`, logout or revoked credentials
may require signing in again.

For Codex login through ChatGPT, Enclave supports callback port 1455; subsequent
logins may require explicitly publishing it with `-p 1455`.

Copilot's device-code login is the most reliable option inside the container:

```sh
jeap-agent-sandbox copilot shell
# Inside the sandbox:
copilot login --device-code
exit
# Back on the host:
jeap-agent-sandbox copilot
```

Exit the session normally so Enclave can synchronize login files. For the pinned
version, the Docker adapter corrects the case where Copilot atomically replaces
`config.json` and the shared store would otherwise fail to retain the new login.
Claude and OpenCode use their native Enclave login flows; the starter does not
automatically sign them in.

### AWS SSO login

Inside the sandbox, sign in to AWS SSO with the device-code flow:

```sh
aws sso login --profile PROFILE --use-device-code
```

Open the printed URL in any browser and confirm the code. Without
`--use-device-code`, the AWS CLI waits for a browser callback on `127.0.0.1` inside
the container. The browser on the host cannot reach it and shows "connection
refused".

The runtime agent instructions tell agents to use the flag. Claude Code also runs
the `awsAuthRefresh` command from its settings itself, for example for Bedrock
credentials. At each Claude start, the
[`zz-aws-device-code.sh`](../sandbox/enclave/agent-support/feature-entrypoint.d/zz-aws-device-code.sh)
hook adds `--use-device-code` to that command in the sandbox's copy of
`settings.json` if it is a plain `aws sso login` command without the flag. Other
commands, and the host's `settings.json`, stay unchanged.

Organization service and AWS login instructions belong to the selected feature's
README. They are not prerequisites for the default sandbox.

## Working directory and session lifecycle

1. The starter reads native Enclave configuration and `session-settings.json`. It
   refreshes filtered AWS metadata for the selected agent and resolves the host
   GitHub credential. It also imports the respective plugin files for all four agents.
2. Inside a Git repository, it exports the **latest commit of the entire repository**
   into `~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-*/workspace`
   (the `sessions/` directory and each session are private, mode `0700`). Uncommitted changes and untracked
   files are not included. Outside Git, it creates an empty working directory.
   A Git repository without an initial commit stops with a request to commit
   first or to use `--mount-workspace`. Snapshots containing submodules or
   tracked symlinks also fail. Git LFS files are exported as
   pointer files; the starter prints a warning, and `--mount-workspace` gives
   the agent their content.
3. Unless `--without-testcontainers` is set, the starter writes runtime agent
   instructions (see [Runtime agent instructions](#runtime-agent-instructions))
   to `control/instructions/` and creates empty mount points for them.
   A new `.git` baseline is then created in the copy. A second Git state under
   `control/git`, which is not mounted into the container, is used for patch export.
4. The starter creates temporary Docker/network adapter files. Enclave builds
   images if needed, prepares the stores and starts the agent and gateway.
5. Inside the sandbox, feature hooks create placeholder files, register plugins,
   and configure AWS settings and cache links.
6. After a foreground session, the starter writes `changes.patch` next to the
   working copy. It includes agent commits and uncommitted changes, but not newly
   created ignored files. The original remains unchanged.

To apply the patch manually in the original repository:

```sh
git apply --check ~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-EXAMPLE/changes.patch
git apply ~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-EXAMPLE/changes.patch
```

Your local changes may cause conflicts. The working copy, control Git repository
and patch survive reboots and remain until you remove them. To delete sessions
older than 30 days:

```sh
find "${XDG_STATE_HOME:-$HOME/.local/state}/jeap-agent-sandbox/sessions" \
  -mindepth 1 -maxdepth 1 -name 'jeap-agent-session-*' -mtime +30 -exec rm -rf {} +
```

`--background` does not generate an automatic final patch. After the session has
ended (check with `enclave ps`), write `changes.patch` with
`jeap-agent-sandbox export SESSION_DIRECTORY`. Exporting a running session
produces an incomplete patch.
The export uses the protected control repository, never the agent-writable `.git`.

`--mount-workspace` mounts the current directory directly
instead. Changes immediately affect host files; no snapshot or patch is created.
Enclave's protection against sensitive mounts remains active, particularly against
mounting the entire home directory. Explicit additional Enclave mounts also apply
in snapshot mode.
The launcher permits only its generated snapshot workspace under `~/.local/state`
with `--add-sensitive-dir`; it does not permit other sensitive host paths.

### Runtime agent instructions

Codex, Copilot, Claude Code and OpenCode all learn how to use the private
Testcontainers engine (`podman --remote --url "$DOCKER_HOST"`) from a shared
template, `sandbox/enclave/instructions/AGENTS.md`. Each snapshot session gets
read-only files in the workspace root:

| File | Content | Read by |
|---|---|---|
| `AGENTS.md` | Runtime template, then the project's `AGENTS.md`, or its `CLAUDE.md` if no `AGENTS.md` exists | Codex, Copilot, OpenCode, Claude Code |
| `CLAUDE.md` | `@AGENTS.md` import, then the project's `CLAUDE.md` unless already included in `AGENTS.md` | Claude Code |
| `AGENTS.override.md` | Runtime template, then the project's override; only if the project has one | Codex |

Existing project rules are kept beneath the runtime section. The original
checkout is not changed, and the files are excluded from `changes.patch`.
Project instruction files must be regular files. The Docker adapter mounts the
files only into agent containers, never into the gateway. `--mount-workspace`
and `--without-testcontainers` sessions do not receive runtime instructions.

**New snapshot paths produce new Enclave project keys.** Agent configuration,
history and project-specific settings are therefore not automatically the same
on the next start or in the original checkout. Shared agent logins and optional feature
AWS auth store remain persistent independently of those paths. Use global
overrides/patches for permanent settings. Project-specific Enclave files refer
to the actual working directory path passed to Enclave.

## Files: creation, lifetime and editing

For a step-by-step inventory of the starter's reads, copies, writes, mounts and
deletions, see [File operations and plugin caches](sandbox-file-operations.md).

The following host paths use Linux defaults. Enclave configuration and state
respect `XDG_CONFIG_HOME` and `XDG_STATE_HOME`, respectively; the starter installation
itself remains under `~/.local/lib` and `~/.local/bin`. Credential source files use
the `~` paths declared in the feature spec.

### Installation and persistent inputs

| File/directory | When and by whom? | Edit directly? |
|---|---|---|
| `~/.local/bin/jeap-agent-sandbox` | Installer creates a symlink to the installed starter | Update the installation through the installer |
| `~/.local/bin/enclave` | Installer links to the launcher, which locks the installation and runs `enclave-runtime` | Raw upstream command without the session adapter |
| `~/.local/lib/jeap-agent-sandbox/sandbox/` | Installer copies code, runtime, `enclave/presets/`, `enclave/agent-support/` and `enclave/opencode/` | No; the next installation replaces the whole directory. For team changes, edit the repository and reinstall |
| `~/.config/enclave/config.json` | `init` adds native defaults | Yes; see the merge/overwrite rules above |
| `~/.config/enclave/session-settings.json` | Generated from the installed preset on every `init` | Yes, for local proxy/direct routing; the next `init` overwrites the file |
| `~/.config/enclave/network.jsonc` | `init` sets `advanced.resolvers` from host DNS; other fields are preserved | Yes, native network policy; `init` resets the resolvers |
| `~/.config/enclave/extensions/features/NAME/` | `init` installs explicitly selected external feature bundles | Edit the source bundle; local copies are replaced at `init`, Git features follow Enclave provenance/local-edit protection |
| `~/.config/enclave/extensions/tools/opencode/` | `init` copies the V2 installation script, update check and settings template | Maintain team changes in `sandbox/enclave/opencode/`; the next `init` replaces the directory |
| `~/.config/enclave/extensions/features/nested-podman/` | `init` copies and enables the rootless Testcontainers tooling for all agents | The private engine starts on the first Docker API request; `--without-testcontainers` opts out; see host prerequisites |
| `~/.config/enclave/tools/AGENT/` | Native full configuration overrides | Yes; maintain your own files, except for the generated subpaths listed below |
| `~/.config/enclave/patches/AGENT/` | User-provided native JSON/TOML patches | Yes; do not create both a full override and a patch for the same file at the same level |
| `~/.config/enclave/skills/` | Optionally created by the user | Yes; shared skills for agents that support them |
| `~/.config/enclave/projects/<hash>/...` | Optional native project configuration | Yes, but in snapshot mode the hash belongs to the new working copy |

Named `DEFAULT` reads the installed copy. Explicit local files and URLs are read
again on each `init`; local feature bundles are refreshed then as well. Reinstall
for changes to the core sandbox; run `init` after updating an external bundle.

### Generated configuration and special overwrite rules

| File | Creation/use | Where to make changes |
|---|---|---|
| `patches/codex/config.toml`, `tools/codex/config.toml` | One-time migration of pre-release installations: the first `init` removes the top-level lines `forced_login_method = "chatgpt"` and `cli_auth_credentials_store = "file"`; files that become empty are removed | Comments, other values and settings are preserved. New installations and later runs keep these values; `preset-state.json` records the completed migration |
| `config.json`: `tool_overrides.codex.no_api_key` | The same one-time migration removes the value `true`; `false` is always preserved | Set it again after the migration if you want it |
| `tools/AGENT/jeap-aws-config` | `init`: all four agents; startup: the selected agent | Do not maintain it here. The source is `$AWS_CONFIG_FILE` or `~/.aws/config`; the next start regenerates the file |
| `tools/AGENT/jeap-plugins/` | Regenerated from host plugins before each agent start; contains plugin files and import registration | Generated files; manage plugins on the host. The next start picks up changes and removes previously imported entries that have since been removed |

The AWS import allows only configured-portal SSO metadata: session, start URL, SSO region,
registration scopes, account ID, role name, region and output format. Static keys,
`credential_process`, other SSO portals and host `~/.aws/credentials` are not copied.
Host SSO caches are copied only when `host_credentials.feature_auth` selects
`aws_sso_cache`, and then only the entries of the configured portal. If no matching SSO session exists, only the configured session
template is generated; the account and role still need to be selected.

### Runtime and persistent state

| Path | Contents and timing | Lifetime / editing |
|---|---|---|
| `~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-*/workspace/`, `control/git/`, `changes.patch` | Working copy/baseline at startup, patch at foreground session exit | Retained; use workspace/patch to review results, do not modify `control/git` |
| `~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-*/control/instructions/` | Read-only runtime `AGENTS.md`/`CLAUDE.md` (and `AGENTS.override.md`), mounted over the workspace files | Generated per session; edit `sandbox/enclave/instructions/` and reinstall instead |
| `/tmp/enclave-network-*/build-bin/docker`, `network.json`, `routes.json`, `config/enclave/network.jsonc` | Docker adapter and routing data per invocation; proxy credentials are never written here | Removed after the Enclave process returns; generated outputs, not configuration inputs |
| `~/.local/state/jeap-agent-sandbox/ca/<sha256>.pem` | Certificates extracted from `host_ca_bundle` at session start | Content-addressed copy; safe to delete when no session runs |
| `~/.local/state/enclave/projects/<hash>/<agent>/gateway-config/` with `jeap-gateway-routes.json` and policy files | Adapter adds routes matching the effective policy when the gateway starts | Runtime path provided by Enclave; do not edit as a permanent input |
| `~/.local/state/enclave/projects/<hash>/<agent>/config-generated/` | Enclave assembles host configuration, overrides, patches and skills at startup | Generated source; changes are replaced on the next assembly |
| `~/.local/state/enclave/projects/<hash>/<agent>/config-store/<key>/` | Enclave configuration, agent state and possibly history | Native runtime files; prefer `tools/`/`patches/` for permanent settings |
| `~/.local/state/enclave/projects/<hash>/<agent>/env/` | Real secret/pass-env values persisted by Enclave | Host only; do not commit or edit as a normal configuration template |
| `~/.local/state/enclave/tools/<agent>/auth/default/` | Shared agent logins; different identity with `--auth-name` | Manage through normal agent login/logout, not by manually editing during active sessions |
| `~/.local/state/enclave/features/NAME/auth/` | Shared AWS configuration, `sso/cache/`, `cli/cache/`, `host-config.sha256`, `setup.lock`, an imported `kube/agents-dev.config` | Shared across agents/projects with `auth_scope: shared` and without `--ephemeral`; do not manually edit token or management files |
| Container: `~/.aws/config`, `~/.aws/sso`, `~/.aws/cli` | Optional feature-store links; local files without a shared store | Change profiles through `aws configure` or host metadata. Use AWS CLI for SSO login/logout |
| Container: PAT placeholder files, `~/.cache/jeap-host-ca.pem` | Feature hooks create them at startup; CA includes Enclave and host trust | Session files; always change real PATs at the host source |
| `~/.cache/jeap-agent-sandbox/opencode-plugins/<source-key>/` | Docker adapter mounts this as the OpenCode package cache | Reused for starts from the same original directory, including new snapshots; respects `XDG_CACHE_HOME` and native `--no-cache` |

Enclave creates the required stores when the corresponding session starts. Agents
write their authentication files on login; the existence of a store directory
does not imply successful authentication. Images and build caches also reside
in Docker storage, while native package caches are under `~/.cache/enclave/`
(or `XDG_CACHE_HOME`). Image changes do not replace persistent configuration files.

The AWS hash prevents unchanged host metadata from overwriting custom sandbox
settings on every start. If the imported content changes, its profile/session
sections are set again; additional sections created inside the sandbox are
preserved. Removed host sections are not currently deleted automatically from
the shared store. Concurrent setup steps are coordinated by a lock. AWS CLI
manages and refreshes its own tokens.

With `--ephemeral` or project-scoped auth, the shared feature auth store is not provided;
AWS caches then remain local to the session. The starter does not automatically
clean up old snapshot directories or the Enclave project stores created for them.

## Making your own changes

### Hosts, proxy and direct connections

Add extra hosts to `allow_domains` in `~/.config/enclave/config.json`. Keep existing
entries; examples are **additions**, not replacements for the entire file. An
additional directly reachable internal host must appear both in `config.json`
under `allow_domains` and in `session-settings.json` under `direct_hosts`. The starter
checks this relationship.

For example, `session-settings.json` contains:

```json
{
  "upstream_proxy_env": "https_proxy",
  "direct_hosts": ["registry.example.org"],
  "direct_ports": ["registry.example.org:8444"]
}
```

Set the actual proxy URL on the host in the named environment variable. The
adapters currently support an HTTP CONNECT upstream proxy. Changes take effect
on the next start; running containers do not receive them retroactively. For
permanent team rules, edit the repository preset and reinstall.

Removing preset hosts from `config.json` lasts only until the next `init`.
Permanent blocks belong in Enclave's native deny policy in `network.jsonc` or in
a customized preset version. For temporary additions, Enclave supports options
such as `--allow-domain +service.example.org`; follow its native list semantics.
Allowing a host does not grant account or repository permissions.

### Agents, skills, plugins and MCPs

For small changes, maintain a patch under `patches/AGENT/`; for a completely custom
file, use `tools/AGENT/`. Relative paths match the agent's native configuration
directory. For example: Copilot MCPs in `tools/copilot/mcp-config.json`, Claude
settings in `patches/claude/settings.json`, and Codex configuration in
`tools/codex/config.toml`. Do not embed secrets in these override files; they are
copied into the container.

Native assembly proceeds from lower to higher priority:

1. Enclave/tool/feature defaults.
2. Allowed host configuration with `host_config: passthrough`.
3. Global shared skills and global tool overrides/patches.
4. Project-specific skills and project overrides/patches.

Passthrough copies only Enclave's allowed agent paths, not the entire home
directory. Before each start, the starter automatically adds plugin files for
the selected agent.

| Agent | Host source | Addition inside the container |
|---|---|---|
| Codex | `~/.codex/plugins/cache/`, `.tmp/marketplaces/` and local marketplace sources from `config.toml`; respects `CODEX_HOME` | Native cache/marketplace paths; local marketplace paths are adjusted. Activation remains in configuration imported by Enclave |
| Copilot | `~/.copilot/config.json`: `installedPlugins` and referenced files under `installed-plugins/` | Plugin copies and registration with container paths; login fields are preserved |
| Claude | `~/.claude/hooks/`, `plugins/installed_plugins.json` (version 2) and referenced plugin directories; respects `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_PLUGIN_CACHE_DIR` | User hook scripts and native installation registry with container paths. Project/local installations are imported only for the project being started and mapped to the working copy |
| OpenCode V2 | `~/.config/opencode/`: plugins, skills, agents, commands, tools, themes, `AGENTS.md`, JSON/JSONC settings and dependency manifests; respects `XDG_CONFIG_HOME`, `OPENCODE_CONFIG_DIR` and `OPENCODE_CONFIG` | Global extension files, settings (including MCPs) and adjusted plugin paths; npm/Git package references, options and disabled entries are preserved. OpenCode resolves packages inside the container |

Skills, hooks and MCP declarations within a plugin are copied with its files.
Disabled plugins remain disabled: imports do not replace agent settings. Project
files still come from the Git HEAD snapshot, so uncommitted project-specific
settings are not imported. Login/session files outside plugin directories are
not imported. Symlinks within an imported directory are made portable; links
pointing outside produce an error instead of an incomplete import. Git metadata
is not copied.

Claude's user hooks are copied to `~/.claude/hooks/` on every start, even when
`settings.json` references no hooks. All files below the host hooks directory
(except `.git` and `__pycache__`) are copied and readable by the agent, including
helper files, state and logs. Do not store secrets such as tokens or private
webhook URLs there, including inside scripts, state or logs.
The import keeps commands such as
`python3 "$HOME/.claude/hooks/sonar-commit-gate.py"` working. The hook
configuration and gates remain enabled. Referenced helpers must be included in
that directory or supplied separately inside the sandbox; arbitrary absolute
host paths and host-installed programs are not made portable. Deleted host hook
files are removed on the next import; container-only hook files remain.
External or dangling symlinks and unsupported entries stop startup with a
`Claude hooks import failed` error. Replace such links with copies, or move
their targets into the hooks directory and update the links; remove unsupported
entries. This also applies to symlinks in a virtualenv stored under `hooks/`.

Additional OpenCode behavior: `plugins` is the V2 schema; V1 `plugin` is rejected.
Local references may be absolute/relative directory paths or `file://` URLs. The
import handles `config.json`, `opencode.json(c)`, `cli.json(c)` and `tui.json(c)`.
Settings from a separate `OPENCODE_CONFIG` file are imported as defaults into
`opencode.json`, including MCP declarations and model settings. Values written
directly into these settings, including tokens in `provider.*.options.apiKey` or
MCP `headers` and `environment`, are imported as they are and are readable by the
agent inside the sandbox. Prefer `{env:…}` references or gateway-mediated service
credentials for secrets. Missing nested
settings are filled in; effective Enclave settings retain precedence. Previously
imported defaults are refreshed or removed on subsequent starts if their values
have not been changed in the container. External host paths in MCP commands or
other settings are not automatically made portable: their programs/files must
also exist inside the container. If plugin lists are missing in the effective
configuration, the imported lists are inserted; explicit lists, including `[]`,
retain precedence. JSONC files are rewritten as JSON during path adjustment;
comments in the container copy are lost, while host files remain unchanged.

Global `skills/`, `agents/`, `commands/`, `tools/`, `themes/` and `AGENTS.md` are
also copied, including legacy singular `skill/`, `agent/`, `command/` and `tool/`
directories. Removed host extension files are pruned on the next import;
container-only files remain. Files inside these imported directories are copied
as supplied, so referenced resources should be included with the extension.

`package.json`, `package-lock.json`, `bun.lock` and `bun.lockb` from the global
OpenCode configuration directory are included. This import does not copy host
`node_modules`, complete `.npmrc` files, auth files or session databases.
Only `registry` and `@scope:registry` HTTP(S) addresses from the host user npmrc
(respecting `NPM_CONFIG_USERCONFIG`/`npm_config_userconfig`) and the OpenCode
configuration directory's `.npmrc` are added to a generated
`~/.config/opencode/jeap-npmrc`, based on the container's existing `~/.npmrc`.
Both `NPM_CONFIG_USERCONFIG` and `npm_config_userconfig` point to this file;
the native bind-mounted `~/.npmrc` remains unchanged.
Existing container registry settings take precedence. Host tokens and other npm
settings are excluded; registry URLs containing credentials or variables are rejected.
This preserves explicitly configured private package routing.
Package resolution
requires appropriate network permissions; private registry authentication and
local plugin dependencies must be available inside the container. Without version
pinning, the resolved package version may differ from the existing host installation.
Project-local plugins come through Git HEAD; external absolute plugin paths in
project configuration are not adjusted automatically.

### Persistent OpenCode plugin cache

For Docker sessions using the generated `enclave-opencode` image, the starter
mounts `~/.cache/jeap-agent-sandbox/opencode-plugins/<source-key>/` at
`/home/agent/.cache/opencode`. Mounting the whole directory keeps both `npm/`
and `bin/` writable. `XDG_CACHE_HOME` changes the host cache root.
The key is the first 24 hexadecimal characters of SHA-256 over the resolved
original working directory path, before snapshot creation. New snapshots from
that directory therefore reuse installed packages. Other source directories get
separate caches; session configuration, credentials and history are not included.

The mount is added only when Enclave supplies its normal npm cache mount, so
`--no-cache` (or the equivalent native configuration) disables it. Existing native
mounts at the plugin-cache destination are preserved. The first run populates
the cache; OpenCode may still contact registries to check versions. No host
OpenCode package cache is imported.

To reset it, stop sessions using that source directory and remove only its
`<source-key>` directory. The starter recreates it on the next cached start.
Native `enclave cleanup` does not manage this separate starter cache.
Codex and Copilot currently reuse host-installed plugin files through the import
process; the persistent container package cache applies only to OpenCode.

Generated imports are managed by the starter. On subsequent starts, it removes
old imported files/registrations; plugins installed separately inside the container
are preserved. Host plugin changes take effect only in new sessions. Copying a
plugin does not automatically provide cloud/app connections, local host programs
or credentials. Importing a plugin also grants no additional network permissions.

Enclave startup option precedence is: CLI flags, tool overrides, project
configuration, global configuration, then defaults. A global tool override can
therefore override a general project value too. To inspect configuration:

```sh
jeap-agent-sandbox codex config --view source
jeap-agent-sandbox copilot config --view source
jeap-agent-sandbox claude config --view source
jeap-agent-sandbox opencode config --view source
```

This inspection command does not create a snapshot session and considers the
current host directory. In snapshot mode, the same project overrides do not
necessarily apply to the new project path used later.

### Feature tools and credentials

The selected `extensions/features/NAME/spec.yaml` contains credential sources and
header/host mappings. You can edit it directly; `init` restores the supplied version.
For team changes, edit the repository spec and corresponding tests. Additional
custom features are better suited to independently maintained tools than changes
to generated runtime files.

Change PATs in their existing source files with restrictive file permissions or
set the appropriate host environment variable. Manage host GitHub logins through
`gh`; do not store a new PAT in the repository. Change AWS role profiles in the
host `~/.aws/config` and restart, or maintain them inside the sandbox using
`aws configure`; their credentials are explicitly not replaced by the secret gateway.

## Validation and implementation locations

Run the full validation from the repository root as listed in
[Local validation](development.md#local-validation): unit tests, research tests, `scripts/lint.sh`
and `git diff --check`.

Unit tests cover snapshot/patch isolation, credential handoff, placeholder files,
plugin imports, SSO profile filtering and cache persistence, among other things.
They do not replace login or network tests in the target organization network. For integration,
start with read-only APIs and check that unrelated target hosts receive no token.

| Implementation | Purpose |
|---|---|
| [`install.py`](../sandbox/enclave/install.py) | Installation followed by `init` |
| [`native.py`](../sandbox/enclave/native.py) | CLI, setup, host `gh` source and startup lifecycle |
| [`workspace.py`](../sandbox/enclave/workspace.py) | Isolated working copy and patch |
| [`plugin_setup.py`](../sandbox/enclave/plugin_setup.py) | Plugin files for Codex/Claude/OpenCode and dispatch for all four agents |
| [`copilot_setup.py`](../sandbox/enclave/copilot_setup.py) | Plugin import; one-time auth recovery helper, not run automatically at every start |
| [`opencode/`](../sandbox/enclave/opencode/) | Native Enclave tool overrides for OpenCode V2 |
| [`aws_setup.py`](../sandbox/enclave/aws_setup.py) | Filtered AWS SSO metadata import |
| [`docker_build.py`](../sandbox/enclave/docker_build.py), [`gateway_upstream.go`](../sandbox/enclave/gateway_upstream.go) | Docker compatibility adapter and upstream proxy routing |
| [`network_setup.py`](../sandbox/enclave/network_setup.py) | Shared build-proxy and gateway setup for all agents |
| [`agent-support/feature-entrypoint.d/`](../sandbox/enclave/agent-support/feature-entrypoint.d/) | Certificates, plugin registration and the Claude AWS device-code login; organization hooks live in external features |
