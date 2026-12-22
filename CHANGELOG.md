# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.6.1] - 2026-12-22

### Fixed

- AWS SSO logins inside the sandbox no longer fail with "connection refused"
  after the browser sign-in. At each Claude start, a plain `aws sso login`
  command in Claude Code's `awsAuthRefresh` setting gets `--use-device-code`
  in the sandbox's copy of the settings; the host settings stay unchanged.
- The runtime agent instructions tell agents to run `aws sso login` with
  `--use-device-code`. The [AWS SSO login](docs/enclave.md#aws-sso-login)
  section describes the device-code flow.

## [0.6.0] - 2026-12-18

### Added

- Standard GitHub installations check for stable sandbox releases at interactive
  startup at most once a day. Press Enter to skip or type `y` to install the
  update and resume your command. Git presets have a separate prompt.
- `jeap-agent-sandbox doctor --local` repeats the installer's host checks using
  local Podman, even when a remote connection is selected.
- The [README quick start](README.md#get-started) covers installation, launching
  an agent and updating from earlier versions.

### Changed

- `jeap-agent-sandbox check-updates` now also checks for sandbox releases.
  Set `JEAP_CHECK_UPDATES=0` to disable automatic sandbox and preset checks.
- Startup updates preserve saved presets and the development profile. The
  resumed command ignores `--no-rebuild` and `ENCLAVE_NO_REBUILD` so updated
  features can rebuild the image.
- The installer checks for active sessions on the original Docker and Podman
  connections, including detached sessions. Other launches wait during
  installation. If setup fails after changes begin, rerun the installer
  successfully before starting another session.

### Security

- `init` and updates preserve explicit `auth_scope` and `ephemeral` settings.
  Credential imports respect session overrides.
- The launcher, update bootstrap and container engine helpers use isolated
  Python interpreters. Custom runtimes and download policies may require a
  [manual update](docs/sandbox-howto.md#8-update-and-configure).

## [0.5.0] - 2026-12-15

### Breaking changes

- Private Podman sessions use Overlay to avoid copying parent layers for each
  image layer. Container tests require read/write access to `/dev/fuse`.
  After upgrading, run `jeap-agent-sandbox <agent> --rebuild` (for example,
  `jeap-agent-sandbox codex --rebuild`) to install `fuse-overlayfs`. Hosts without
  usable FUSE can still run ordinary agent sessions.

### Changed

- `jeap-agent-sandbox doctor` exits with status 1 when `/dev/fuse` is not
  accessible. The installer still completes, and ordinary agent sessions remain
  available.
- The session seccomp profile allows `chroot` for the existing `CAP_SYS_CHROOT`
  capability, which Podman's image extraction can use. The agent still runs
  with an empty capability set.

### Added

- Container clients receive an actionable error when the private engine cannot
  access `/dev/fuse` or find `fuse-overlayfs`.
- Documentation for removing superseded, tagged sandbox images from the private
  Podman store.

## [0.4.0] - 2026-12-11

### Added

- External presets can refresh validated gateway tokens, kubeconfigs and
  matching AWS SSO cache entries from the host before each session, without
  running preset commands or mounting host homes. Credentials are written only
  into Enclave's feature auth store.
- A sandbox AWS SSO login is never replaced by an imported token that expires
  earlier, and is kept when its host source disappears.
- Ambiguous or unreadable credential sources (several matching `gh` accounts or
  registry entries) are rejected; missing ones are skipped.
- Kubeconfigs with external CA file references are rejected with guidance to
  embed the CA, preventing imports that cannot work inside the sandbox.

### Changed

- Imported AWS profiles keep the host's `sso_session` name. Renew older sandbox
  logins with `aws sso login --profile PROFILE`.

## [0.3.0] - 2026-12-10

### Added

- Account-free sandbox integration tests for all four agents on GitHub-hosted
  Ubuntu VMs, covering startup, isolation and Testcontainers, with archived reports.

### Changed

- Cancel superseded PR and manual checks; limit push-triggered checks to `main`.

### Fixed

- Allow Docker Hub's S3 download redirects in DEFAULT for nested image pulls.
- Accept the stacked AppArmor label `jeap-agent-engine//&unconfined` that newer
  kernels and AppArmor 5 report for the private engine profile, so sessions and
  Testcontainers start again on hosts such as Ubuntu 26.04.
- Create `~/.config/containers/policy.json` from the bundled policy when it is
  missing: Podman ignores the private toolchain's `XDG_CONFIG_HOME` copy and
  failed on hosts without containers-common. An existing policy is kept.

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
