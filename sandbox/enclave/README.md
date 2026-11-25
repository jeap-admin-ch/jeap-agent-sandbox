# jEAP Agent Sandbox implementation

`jeap-agent-sandbox` extends Enclave for Codex, Copilot, Claude Code and OpenCode:
Configurable networking and external service integration, plugin imports, AWS SSO metadata and the
snapshot/patch workflow. Native login persistence is enabled for all agents;
the login method is left to the respective agent.

- [Development tools and custom extensions](../../docs/development.md)
- [User how-to](../../docs/sandbox-howto.md)
- [Overview](../../docs/sandbox.md)
- [Architecture with Mermaid diagrams](../../docs/sandbox-architecture.md)
- [Configuration and operations reference](../../docs/enclave.md)
- [File operations and plugin caches](../../docs/sandbox-file-operations.md)
- [Private nested Testcontainers](../../docs/nested-testcontainers.md)

## Versions and entry points

Target Enclave revision: `e8ce58acf4f92794e0948deb7feb0730c047c56f`.
OpenCode: `@opencode/cli@2.4.1` through the native tool override in `opencode/`.
The version is pinned in `opencode/install.sh` and `opencode/check-update.sh`;
a unit test keeps both scripts and this line in sync.

| File/directory | Purpose |
|---|---|
| [`/install`](../../install), `install.py`, `runtime.py` | Public installation entry point, installer and runtime format validation |
| `native.py`, `jeap-agent-sandbox`, `foreground.py` | CLI, session lifecycle and Ctrl-C handling for child processes |
| `workspace.py` | Git HEAD copy and independent patch export |
| `plugin_setup.py`, `copilot_setup.py` | Plugin imports |
| `aws_setup.py` | Configured-portal SSO metadata |
| `network_setup.py`, `docker_build.py`, `gateway_upstream.go` | Shared network setup, Docker adapter and gateway routing for all agents |
| `development/`, `development_setup.py` | Independent pinned tool profiles, installation and gateway trust |
| `agent-support/` | Shared plugin and certificate hooks |
| `git_presets.py`, `preset_extensions.py` | Pinned preset reader, local bundles and native Enclave Git feature installation |
| `opencode/` | OpenCode V2 installation and settings template |
| `nested-podman/` | Default-installed, on-demand rootless Testcontainers runner, prerequisite checks and PostgreSQL smoke test |
| `installer_setup.py`, `runtime-lock.json` | Guided host setup, diagnostics and the reviewed runtime checksum |
| `presets/DEFAULT.json` | Public development services; organization integrations live in external repositories |

The installer copies these files into the local installation and runs `init`.
Repository changes take effect only after reinstalling. The `enclave` command remains the native runtime; use the starter for the
sandbox workflow.

## Local validation

Run the full validation from the repository root as listed in
[Local validation](../../docs/development.md#local-validation): unit tests, research tests, `scripts/lint.sh`
and `git diff --check`.

The tests use local fixtures and execute hooks without model accounts.
Authenticated agent/MCP tests must be run separately using the how-to.
