# jEAP Agent Sandbox overview

`jeap-agent-sandbox` starts **Codex, Copilot, Claude Code or OpenCode** in an
Enclave sandbox with organization-independent defaults. By default, the agent works on a separate
copy of the latest Git commit. At the end, you receive a patch to review and
apply yourself.

## Who is it for?

The sandbox is for developers who want coding agents to work on a separate
project copy with controlled network access and familiar plugins. External organization presets add upstream proxy routes and service credentials.
Organization integrations are maintained in separate repositories.

The host runs x86-64 Linux and rootless Podman. Eclipse Enclave supplies the container
runtime and gateway; jEAP Agent Sandbox supplies the CLI and development workflow.

## Choose a working mode

| Mode | Agent workspace | Result |
|---|---|---|
| Default | Copy of the latest Git commit | Patch for review and manual application after the foreground session |
| `--mount-workspace` | Original working directory | Changes take effect directly; no automatic patch |

Default mode requires a committed repository to include project files. Outside a
repository it starts with an empty workspace. Uncommitted and untracked files are
not included; tracked symlinks and submodules are currently rejected, and Git
LFS files appear as pointer files.

## Which guide do I need?

| Document | Contents |
|---|---|
| [User how-to](sandbox-howto.md) | Prerequisites, installation, first login, daily use, plugins, updates and troubleshooting |
| [How the sandbox works](#how-the-sandbox-works) | A short overview of responsibilities and data flow |
| [Architecture and isolation](nested-testcontainers.md) | Podman diagram, gateway credentials, access boundaries and remaining risks |
| [Launcher architecture](sandbox-architecture.md) | Components, session workflow, plugin data flow and persistence |
| [Configuration reference](enclave.md) | Exact paths, credentials, network rules, overwrite behavior and implementation locations |
| [File operations](sandbox-file-operations.md) | What is copied, written, retained or removed on the host and in the container |
| [Container tests](nested-testcontainers.md#use-it) | Run tests, prepare the host and diagnose the private engine |
| [Development and extensions](development.md) | Tool profiles, custom presets/features, validation and release preparation |

## How the sandbox works

1. **The starter prepares the session.** It reads the selected presets, imports plugins
   for the selected agent and prepares AWS SSO metadata.
2. **The working copy is created from Git HEAD.** Uncommitted changes and untracked
   files are not included. Outside a repository, the session starts in an empty
   working directory.
3. **Enclave starts the containers.** It provides the agent image, network gateway,
   selected host configuration and persistent login stores.
4. **The agent works in the copy.** Network access follows Enclave's allow rules.
   Configured service tokens are substituted for placeholders at the gateway.
5. **The starter exports changes.** After the foreground session, a `changes.patch`
   file is available next to the working copy. The starter does not apply it automatically.

## Who provides what?

| Task | Responsible component |
|---|---|
| Containers, network filtering, secret gateway, native configuration assembly and auth stores | Enclave |
| Organization tools, service tokens and internal hosts | Explicitly selected external feature bundles |
| Working copy and patch export | jEAP Agent Sandbox |
| Shared logins across projects | Enclave's auth store; the default configuration sets `auth_scope: shared` and `ephemeral: false` |
| Importing selected settings, skills and MCP files | Enclave with `host_config: passthrough` |
| Additional plugin imports and container path adjustments | jEAP Agent Sandbox and startup hooks |
| Choosing a login method and signing in | The respective agent and the user |

A new sandbox does not necessarily require a new login. Logins are reused per
agent while credentials remain valid and no different auth option is selected.
Login persistence does not imply sharing all session history: each new snapshot
working copy has a new project key.

## What is imported?

- **Codex:** Plugin cache and marketplace files in addition to native configuration.
- **Copilot:** Installed plugin directories and their registration.
- **Claude:** Installed plugins and registration with adjusted project and file paths.
- **OpenCode V2:** Local plugins and configured package references. npm packages and
  dependencies are resolved inside the container; the OpenCode importer does not
  copy the host package cache or host `node_modules`.

Plugin skills and MCP declarations are part of the imported plugin files.
This does not make external accounts, host programs or arbitrary host paths
available inside the container. See the
[plugin reference](enclave.md#agents-skills-plugins-and-mcps) for details.

## Important limitations

- **Container tests:** [Testcontainers](nested-testcontainers.md) uses a private
  engine by default. Image registries must be permitted by the gateway policy.
  There is no host engine socket; arbitrary privileged container workflows and
  a Docker Compose CLI are not provided automatically.
- **Credentials:** Service PATs pass through the gateway. Agent logins and
  AWS SSO credentials, however, may be readable inside the container.
- **Working directly:** `--mount-workspace` edits the original directory; there
  is no snapshot or automatic patch in this mode.
- **Status:** In development (pre-1.0), for Linux and the documented Enclave revision. Helper
  tests do not replace authenticated tests with every agent.
