# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Per-agent runtime checks for network allowlist enforcement, file and privilege
  boundaries, and nested PostgreSQL with Testcontainers and JDBC.
- Full sandbox integration on GitHub-hosted Ubuntu VMs with pinned Podman,
  explicit host preparation and archived test reports for all four agents.
- Account-free agent installation, CLI startup and snapshot-isolation tests,
  with prerequisite diagnostics and JUnit reports.

### Changed

- Cancel superseded pull-request and manual check runs per source branch;
  manual runs do not cancel pull-request checks. Running `main` checks are not
  cancelled; only the newest pending run is retained.
- Skip dependent integration probes after an agent image build/start failure.
- Run checks on pull requests and main-branch pushes without duplicate
  feature-branch push runs.

### Fixed

- Allow Docker Hub's S3 image-download host in DEFAULT so nested container
  image pulls can follow redirects to that endpoint.
- Check HTTPS policy rejection after transparent proxy interception instead
  of treating a successful TCP connection on port 443 as an egress leak;
  also check direct TCP blocking on port 853 over IPv4 and IPv6.
- Terminate remaining child processes after integration-command timeouts,
  including when the parent has already exited.
- Attribute shared installation and cleanup results to the complete test suite.

## [0.2.4] - 2026-12-08

### Fixed

- Import Claude's user hook scripts alongside its settings, preserving hook gates
  and refreshing previously imported files on subsequent starts.
- Explain Claude hook import failures and remedies for external/dangling symlinks
  and unsupported entries, which stop startup even without configured hooks;
  document that all imported hook files are readable by the agent and must not
  contain secrets.
- Default Claude to terminal-native mouse selection, preserving explicit mouse
  settings.
- Allow the Confluent Maven repository in DEFAULT so Kafka serializer dependencies
  can be resolved by messaging projects.

### Added

- Document inspection and targeted cleanup of dangling images in the private
  Podman store, without resetting the sandbox or deleting shared build caches.

## [0.2.3] - 2026-12-08

### Fixed

- Show start commands for Claude, Codex, Copilot and OpenCode equally, in
  alphabetical order, after installation so users can choose their preferred agent.
- Make the temporary build CA bundle readable by non-root agent and feature
  installers, fixing curl error 77 during Claude installation while preserving
  TLS verification and keeping the bundle out of image layers.

## [0.2.2] - 2026-12-08

### Fixed

- Supply the host CA bundle as a temporary build secret to external feature
  installation steps, including Margun CLI downloads behind the corporate proxy.
  Preserve existing cache mounts and TLS verification.

## [0.2.1] - 2026-12-07

### Fixed

- Capture diagnostics from the optional system Podman probe and select the
  private toolchain when it reports problems, including lock errors with a
  successful exit status. Existing private installations skip this probe.

## [0.2.0] - 2026-12-07

### Added

- Accept `sandbox-vX.Y.Z` tags for Git presets and features, including installer
  selection and `preset add --git`. Update checks and confirmed updates stay
  within the selected release namespace, separate from ordinary plugin tags.

## [0.1.0] - 2026-12-07

### Fixed

- Pin the Python CI runner to Ubuntu 24.04 so Python 3.9 remains available,
  and run matrix jobs independently when one fails.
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

### Changed

- Update the pinned Enclave runtime to `acd2dbde019cc8ff646be9638e9e2057fc3b3865`,
  including fixes for Docker DNS rules, SSH key persistence, strict feature
  installation and OAuth callback port checks.

### Security

- Namespace isolation, AppArmor, seccomp and gateway network policies.
- Validated CA bundles, gateway-managed credentials, HTTPS-only URL presets,
  authenticated Git transports and checksum-pinned downloads.
