# Launcher architecture and data flow

[Overview](sandbox.md) · [User how-to](sandbox-howto.md) · [Configuration reference](enclave.md)

## Goals and scope

A common entry point for Codex, Copilot, Claude Code and OpenCode provides configurable
network access, plugin imports and reusable logins. The default working copy
protects the original checkout from direct changes. Eclipse Enclave and its
rootless Podman backend, together with the private-engine policies, provide isolation.

The implementation targets Enclave revision
`acd2dbde019cc8ff646be9638e9e2057fc3b3865`. OpenCode V2 (`@opencode/cli`) is
installed through a native tool file override; the pinned version is listed in the
[launcher README](../sandbox/enclave/README.md). The other agents use
the installation provided by the pinned Enclave version.

The standard deployment is **Podman-in-Podman**: rootless host Podman starts
sibling gateway and session containers, and a private inner Podman serves
Testcontainers on demand. Docker compatibility describes the API protocol.
See [Architecture and isolation](nested-testcontainers.md#architecture) for the
coloured deployment diagram, namespace assignments, security controls and risks.
Enclave is a Linux isolation boundary, not a separate VM or kernel.

## Reading this page

This page covers launcher responsibilities, workspace/patch flow, plugin imports
and persistent state. For the container layout, gateway, credentials and security
boundaries, use [Podman architecture and isolation](nested-testcontainers.md).

- [Components](#components-and-responsibilities)
- [Session workflow](#foreground-session-lifecycle)
- [Configuration and plugins](#configuration-and-plugin-data-flow)
- [Authentication and persistence](#authentication-and-persistence)
- [Limitations and validation](#known-limitations-and-validation)

## Components and responsibilities

| Component | Responsibility |
|---|---|
| `install.py`, `runtime.py` | Validate the runtime format, install code/runtime, create symlinks, run setup and replace the runtime atomically |
| `native.py` | Select the agent, set native Enclave defaults, trigger imports and manage the session lifecycle |
| `foreground.py` | Run Enclave and engine commands so Ctrl-C reaches them directly and their own cleanup completes; forward a `SIGINT` sent only to the launcher |
| `workspace.py` | Export raw Git HEAD data, create an independent baseline and export changes as a binary patch |
| `plugin_setup.py`, `copilot_setup.py` | Transfer agent-specific host plugins into generated Enclave overrides |
| `aws_setup.py` | Import metadata only for the explicitly configured SSO portal |
| `network_setup.py` | Shared build-proxy and gateway setup for all agents |
| `docker_build.py`, `gateway_upstream.go` | Extend Docker calls, provide the organization CA, adapt gateway routing and Copilot auth synchronization |
| `agent-support/` | Register plugins and session certificate trust independently of organization |
| `preset_extensions.py` | Validate and install explicitly selected local feature bundles |
| `opencode/` | Override Enclave's OpenCode installation script and settings template for V2 |
| Enclave | Images, containers, network policy, credential substitution, configuration assembly and persistent stores |

The starter has no separate login store or second secret gateway. Gateway changes
are applied to its temporary build context; the installed Enclave binary is not
patched in the process.

## Foreground session lifecycle

```mermaid
%%{init: {"theme":"base","themeVariables":{"darkMode":false,"background":"#ffffff","primaryColor":"#eff6ff","primaryTextColor":"#000000","primaryBorderColor":"#2563eb","secondaryColor":"#ede9fe","secondaryTextColor":"#000000","tertiaryColor":"#f1f5f9","tertiaryTextColor":"#000000","textColor":"#000000","lineColor":"#64748b","clusterBkg":"#f1f5f9","clusterBorder":"#64748b","edgeLabelBackground":"#ffffff","actorBkg":"#eff6ff","actorBorder":"#2563eb","actorTextColor":"#000000","signalColor":"#64748b","signalTextColor":"#000000","labelBoxBkgColor":"#ffffff","labelTextColor":"#000000","noteBkgColor":"#fef3c7","noteTextColor":"#000000"}}}%%
sequenceDiagram
    actor User
    participant Starter
    participant Host as Host files
    participant Enclave
    participant Agent as Agent container
    participant Gateway

    User->>Starter: jeap-agent-sandbox AGENT
    Starter->>Host: Read Enclave configuration
    Starter->>Host: Prepare plugin assets and AWS metadata
    Starter->>Host: Export Git HEAD into a new workspace
    Starter->>Host: Create a separate control Git repository
    Starter->>Starter: Generate temporary Docker/proxy adapter
    Starter->>Enclave: Start the selected agent in the workspace
    Enclave->>Host: Resolve settings, overrides, skills and auth stores
    Enclave->>Gateway: Provide policy, certificates and service credentials
    Enclave->>Agent: Build image if needed and start session
    Agent->>Agent: Set up plugins and selected feature hooks
    User->>Agent: Sign in if needed and submit a task
    Agent->>Gateway: HTTPS with credential placeholder where applicable
    Gateway-->>Agent: Response from the allowed service
    Agent-->>Enclave: Normal session exit
    Enclave->>Host: Synchronize authentication state
    Enclave-->>Starter: Exit code
    Starter->>Host: Export changes against the control Git repository
    Starter-->>User: Exit code and patch path
```

A failure may leave a partial patch. An existing patch therefore does not prove
that the task succeeded or tests passed. `--mount-workspace` skips the snapshot
and export; `--background` skips automatic final export.

## Configuration and plugin data flow

```mermaid
%%{init: {"theme":"base","themeVariables":{"darkMode":false,"background":"#ffffff","primaryColor":"#eff6ff","primaryTextColor":"#000000","primaryBorderColor":"#2563eb","secondaryColor":"#ede9fe","secondaryTextColor":"#000000","tertiaryColor":"#f1f5f9","tertiaryTextColor":"#000000","textColor":"#000000","lineColor":"#64748b","clusterBkg":"#f1f5f9","clusterBorder":"#64748b","edgeLabelBackground":"#ffffff","actorBkg":"#eff6ff","actorBorder":"#2563eb","actorTextColor":"#000000","signalColor":"#64748b","signalTextColor":"#000000","labelBoxBkgColor":"#ffffff","labelTextColor":"#000000","noteBkgColor":"#fef3c7","noteTextColor":"#000000"}}}%%
flowchart LR
    Defaults["Enclave and feature defaults"] --> Merge["Native configuration assembly"]
    Host["Allowed host settings and skills"] --> Merge
    Global["Global overrides, patches and skills"] --> Merge
    Project["Project overrides and skills"] --> Merge
    Plugins["Host plugins for the selected agent"] --> Import["Starter generates jeap-plugins"]
    Import --> Global
    Merge --> Generated["config-generated"]
    Generated --> Store["Container configuration / config-store"]
    Store --> Hook["Startup hook adjusts plugin paths and registration"]
    Hook --> CLI["Agent loads settings, plugins, skills and MCPs"]
    classDef default fill:#dbeafe,stroke:#475569,color:#000000
    classDef inputs fill:#ddd6fe,stroke:#7c3aed,color:#000000
    classDef processing fill:#fed7aa,stroke:#d97706,color:#000000
    classDef outputs fill:#bbf7d0,stroke:#16a34a,color:#000000
    class Defaults,Host,Global,Project,Plugins inputs
    class Merge,Import,Hook processing
    class Generated,Store,CLI outputs
```

Native configuration is assembled from lower to higher priority: defaults,
host passthrough, global overrides/patches and project overrides/patches.
Startup options can override native configuration defaults. The starter manages
its own `tools/AGENT/jeap-plugins` and `tools/AGENT/jeap-aws-config` subdirectories
and regenerates them.

| Agent | Addition to native passthrough |
|---|---|
| Codex | Cache and marketplace checkouts; local marketplace paths are adjusted |
| Copilot | Plugin files and `installedPlugins`; existing auth fields are preserved |
| Claude | Plugin files and V2 installation registry; matching project registrations point to the container workspace |
| OpenCode V2 | Global local plugin files, plugin references and dependency manifests; paths are rewritten and OpenCode resolves npm packages itself |

Activation state and options remain in native configuration. OpenCode uses
`plugins` arrays, preserving their order and disabled entries. Explicit empty
plugin lists in Enclave overrides are not populated by the importer.
Host `node_modules` are excluded from OpenCode imports to avoid transferring
platform-specific host binaries. The container needs a suitable installation
mechanism for package resolution and local dependencies.

Imports copy plugin code, not automatically the accounts/connections of a desktop
app. A plugin may require its own external programs, network permissions or
credentials. In snapshot mode, project-local files follow Git HEAD; external
absolute plugin paths in project files are not part of the global import.

## Authentication and persistence

| Data type | Mechanism | Visibility |
|---|---|---|
| Bitbucket/Jira/Confluence/GitHub service token | Enclave reads the host source and substitutes matching header placeholders at the gateway | Real values on host/gateway; placeholders in the agent |
| Agent login | Native auth files under `tools/AGENT/auth/IDENTITY` | Real login data may be readable inside the agent container |
| AWS SSO and temporary AWS credentials | Optional external feature auth store; AWS CLI manages tokens and signatures | Readable inside the agent container |
| History and project configuration | Project-specific Enclave stores | New snapshot paths produce new project keys |
| OpenCode plugin packages | Starter-managed Docker bind mount of `.cache/opencode` | Shared across snapshots from the same original directory; separate from host OpenCode and session state |

`init` fills in missing settings with `auth_scope: shared` and `ephemeral: false`. It does not force a
login method. `--auth-scope project`, `--ephemeral`, different identities and
explicit tool overrides can change persistence behavior. Normal session exit is
important for synchronization. The Copilot fix handles atomically replaced
`config.json` files that would otherwise bypass the original auth symlink.

An enabled AWS feature may share its auth store across agents. A hash prevents repeated overwrites
of unchanged SSO metadata, and a lock coordinates imports. Plugin staging
directories, however, are per agent rather than per session. Concurrent starts
of the same agent can collide while rebuilding these directories; their imports
are not currently protected by an agent-wide lock.

## Known limitations and validation

- No snapshots of uncommitted files, submodules or tracked symlinks.
- Git LFS files appear as pointer files in snapshots (with a warning).
- No automatic cleanup of old snapshot directories and project stores.
- Plugin symlinks pointing outside the copied tree are rejected.
- No import of personal npm credentials; no guarantee that every plugin works
  without additional runtime dependencies.
- OpenCode requires V2 configuration and V2-compatible plugins. V1 `plugin` entries
  in imported global files are rejected with an explanatory message.
- Authenticated live tests, network availability and model access must be checked
  separately from unit tests. There is no completed live verification for all four agents.

The Python suite checks snapshot/patch round trips, credential boundaries,
AWS persistence and plugin hooks, among other things. Run it together with the other checks from the repository root as listed in
[Local validation](development.md#local-validation): unit tests, research tests, `scripts/lint.sh`
and `git diff --check`.

For manual acceptance testing of each agent: start it, request a model response,
exit normally, then restart in the same and another project. Next, check plugin/MCP
status and patch application. See the [user how-to](sandbox-howto.md) for the procedure.

## Sources and version scope

- [Pinned Enclave source](https://github.com/eclipse-enclave/enclave/tree/acd2dbde019cc8ff646be9638e9e2057fc3b3865): the basis for native stores, tool files and compatibility adjustments.
- [Enclave configuration](https://enclave.eclipse.dev/docs/configuration/): native options; if it differs, the pinned source is authoritative for this project.
- [OpenCode plugins](https://opencode.ai/docs/plugins/) and [plugin structure](https://opencode.ai/docs/build/plugins/): V2 package references, local directories and activation rules.
- [OpenCode CLI](https://www.npmjs.com/package/@opencode/cli): the package used by the tool override.
