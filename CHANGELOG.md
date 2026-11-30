# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Private Podman uses its packaged registry configuration and signature policy
  without requiring `/etc/containers` on the host.
- Agent installation steps receive the host CA build secret for curl and Node.js,
  including multiline Dockerfile instructions with npm cache mounts.

### Added

- Isolated Linux sessions for Codex, GitHub Copilot, Claude Code and OpenCode,
  with Git snapshot workspaces and patch export.
- Guided installation with pinned runtimes, host setup and diagnostics.
- Extensible presets and features from local paths, HTTPS and Git, with version
  pinning and optional update prompts.
- Private rootless Podman engines for Testcontainers, development profiles,
  agent plugins and persistent logins.
- Gateway networking with proxy, custom CA and service credential support.
- CI checks, reproducible releases with provenance attestations, and installation,
  architecture and extension documentation.

### Security

- Namespace isolation, AppArmor, seccomp and gateway network policies.
- Validated CA bundles, gateway-managed credentials, HTTPS-only URL presets,
  authenticated Git transports and checksum-pinned downloads.
