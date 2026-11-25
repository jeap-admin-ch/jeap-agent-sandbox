# Sandbox implementation

`jeap-agent-sandbox` starts Codex, Copilot, Claude Code or OpenCode with Eclipse
Enclave and the DEFAULT preset, with optional external organization presets. By default, the agent works in a separate copy of
Git HEAD; a patch is generated at the end for manual application.

| Document | Purpose |
|---|---|
| [Overview and operation](../docs/sandbox.md) | What the starter and Enclave each provide |
| [User how-to](../docs/sandbox-howto.md) | Installation, login, plugins, daily use and troubleshooting |
| [Architecture with Mermaid diagrams](../docs/sandbox-architecture.md) | Components, flows and trust boundaries |
| [Configuration reference](../docs/enclave.md) | Paths, credentials and overwrite rules |
| [Implementation](enclave/README.md) | Code entry points and local tests |

Host prerequisites: x86-64 Linux, rootless Podman 5+, Git, Python 3.9+ and a
verified Enclave runtime, provided by the guided installer. See the
[host setup requirements](../docs/nested-testcontainers.md) for networking and
isolation prerequisites. Python versions
before 3.11 also require `tomli`. The starter imports plugins for all four agents;
OpenCode V2 is installed inside the container.
