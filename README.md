# jEAP Agent Sandbox

Run **Codex, GitHub Copilot, Claude Code or OpenCode** in a containerized development
workspace on Linux. jEAP Agent Sandbox combines Eclipse Enclave isolation with
configurable network access, plugin imports and a reviewable Git workflow.

By default, the agent works on a copy of your latest commit. At the end of a
session, you receive a patch to review, test and apply to your project.

## What you get

| Capability | What it does |
|---|---|
| Familiar development tools | Git plus pinned Java/Maven, Node/npm and Python/pip; available immediately with the full profile |
| Four coding agents | Start your preferred agent through one CLI |
| Separate working copy | Keep the original checkout unchanged during a default session |
| Network and service access | Configure allowed hosts, an upstream proxy and gateway-mediated service credentials through external features |
| Plugins, skills and MCP configuration | Import installed host plugins and selected agent settings |
| Reusable authentication | Retain agent logins and sandbox AWS SSO caches across sessions |
| Reviewable results | Export a Git patch after a foreground session |
| Testcontainers | Private engine per session, started on demand behind the gateway |

The project is in development (pre-1.0) and targets a pinned Enclave revision. It requires
x86-64 Linux. Organization integrations are selected separately.

## Get started

On an x86-64 Linux machine, run the guided installer as your ordinary user:

```sh
curl -fsSL https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases/latest/download/install.sh | bash
```

It installs the launcher and a checksum-pinned Enclave runtime, provisions private
Podman when needed, offers required host setup through `sudo`, and lets you choose
public defaults or an external preset. Debian/Ubuntu system packages can be
installed with your approval. It also offers PATH setup and checks host readiness.
You need `curl`, HTTPS access to the release server and administrator assistance
when host prerequisites are missing. No separate runtime download or clone is needed.
The remote command requires a published sandbox release; see
[release preparation](docs/development.md#preparing-a-release) before first publication.
To inspect the installer before running it, download `install.sh` and verify its
build provenance with `gh attestation verify install.sh --repo jeap-admin-ch/jeap-agent-sandbox`.

From a source checkout, use `./install`; `--runtime /path/to/verified/enclave`
remains available for development and offline runtime provisioning. See the
[installation guide](docs/sandbox-howto.md#2-install-the-starter) for options.

`DEFAULT` is always applied as the public base and includes the full development profile. You only need to specify external presets. Organization-specific configuration comes from an external preset; all presets share the same language tools. See [development profiles](docs/development.md#development-profiles)
for smaller bundles. [Versioned Git presets](docs/development.md#install-a-preset-and-features-from-git)
load a preset and its features from a release tag or commit without a manual checkout.
[Update notices](docs/development.md#release-versions-and-update-notices) report newer releases and offer an explicit `[y/N]` update during interactive starts. Installation runs as your own user.

Then change to your project directory and choose one agent:

```sh
jeap-agent-sandbox codex
jeap-agent-sandbox copilot
jeap-agent-sandbox claude
jeap-agent-sandbox opencode
```

Follow the [installation and user guide](docs/sandbox-howto.md) for network
prerequisites, credentials, first login and patch application.

## Your session workflow

1. **Prepare:** Commit the files the agent should work with. The default snapshot
   contains Git HEAD; uncommitted and untracked files are not copied.
2. **Work:** Start an agent from your project directory and complete your task
   inside its sandbox workspace.
3. **Review:** Exit the foreground session and inspect the printed `changes.patch`
   path. Test and apply the changes in your original project when ready.

Use `--mount-workspace` when you want the agent to edit the original directory
directly. That mode creates neither a snapshot nor an automatic patch.

## Documentation

| If you want to… | Read |
|---|---|
| Understand the product and its boundaries | [Product overview](docs/sandbox.md) |
| Install, sign in and work on a project | [Installation and daily use](docs/sandbox-howto.md) |
| Configure networks, services, agents and plugins | [Configuration and operations](docs/enclave.md) |
| Understand Podman, gateway credentials and security boundaries | [Architecture and isolation](docs/nested-testcontainers.md) |
| Inspect file changes, persistence and caches | [File operations](docs/sandbox-file-operations.md) |
| Run container tests | [Testcontainers usage](docs/nested-testcontainers.md#use-it) |
| Understand launcher components and data flow | [Launcher architecture](docs/sandbox-architecture.md) |
| Choose tools or build your own presets/features | [Development and extensions](docs/development.md) |
| Check product changes | [Changelog](CHANGELOG.md) |

## Scope and boundaries

Service PATs are substituted by the Enclave gateway. Agent login and AWS SSO
credentials may be readable inside the container. The host Docker socket is
never exposed; Testcontainers uses a private, rootless engine per session
instead. A Docker Compose CLI is not provided.
See the [architecture](docs/sandbox-architecture.md) for the trust boundaries and
validation limits.

Configure organization-specific network and service access through
[presets and overrides](docs/enclave.md#combine-presets-from-files-and-urls).

## License and project policies

Released under the [Apache License 2.0](LICENSE). See
[third-party notices](THIRD_PARTY_NOTICES.md),
[contribution policy](CONTRIBUTING.md) and [security reporting](SECURITY.md).
External code contributions are currently not accepted under the jEAP
contribution policy.

Interactive agent sessions show the jEAP startup banner with sun and cactus.
Use `jeap-agent-sandbox opencode --no-banner` (or another agent) to hide it.
Inspection commands, background sessions and redirected output omit the banner.
