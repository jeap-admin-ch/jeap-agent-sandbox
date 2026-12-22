# Installation and daily use

This guide covers the organization-independent `jeap-agent-sandbox` and the agents
`codex`, `copilot`, `claude` and `opencode`.

[Overview](sandbox.md) · [Configuration reference](enclave.md) · [Architecture](sandbox-architecture.md)

## Find your task

- **First session:** [Prerequisites](#1-check-prerequisites), [installation](#2-install-the-starter) and [agent login](#3-start-an-agent-and-sign-in).
- **Daily work:** [Review and apply changes](#5-review-and-apply-changes), [plugins and MCPs](#6-use-plugins-skills-and-mcps), [organization services](#7-use-organization-services).
- **Maintenance:** [Update and configure](#8-update-and-configure), [troubleshooting](#9-troubleshooting), [uninstall](#10-uninstall).

## 1. Check prerequisites

The sandbox requires x86-64 Linux with rootless containers, AppArmor and
`/dev/net/tun`. Container tests inside a session also need read and write
access to `/dev/fuse`; `jeap-agent-sandbox doctor` reports it. Start from an
ordinary user account, not root. The remote installer needs `curl`, `sha256sum`
and HTTPS access. It offers to install Python 3.9+ if missing on Debian/Ubuntu,
then guides the remaining setup. Administrator access
through `sudo` is needed only for missing system packages and host isolation setup.

The guided setup checks Git, `uidmap`, `slirp4netns`, `iptables`, AppArmor and
certificate support. Python before 3.11 also requires `tomli` in the active
interpreter in isolated mode (`python3 -I`). User-site packages are excluded. On Debian/Ubuntu, setup can install `python3-tomli` for the system
`/usr/bin/python3` and then verifies that it can be imported. A virtual environment
or custom Python without `tomli` stops before host changes and prints the command
to install it for that interpreter (or use Python 3.11+). `--skip-host-setup` does
not skip this interpreter check. The installer shows required packages and asks
before installing them. On other
Linux distributions, install equivalent packages with your package manager and
rerun setup. A missing or disabled kernel capability must be resolved by your
administrator; the installer does not weaken isolation settings.

For networks with internal services, establish network access, proxy configuration,
CA trust and repository access before downloading. Follow your external preset's
instructions for service credentials. The installer cannot create credentials
or grant access to an organization.

## 2. Install the starter

Run as your ordinary user:

```sh
curl -fsSL https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases/latest/download/install.sh | bash
```

The bootstrap downloads a release archive and verifies its SHA-256 before
extracting it. The archive includes the reviewed Enclave runtime; its separate
checksum is pinned in `sandbox/enclave/runtime-lock.json`. It does not use an
unverified upstream rolling binary. Release files and checksums are delivered over
HTTPS; checksums detect corruption but are not detached publisher signatures.
The endpoint requires a published release. Before the first release is published,
use a source checkout and an explicitly supplied verified runtime.

The guided flow is:

1. Choose public defaults, an external preset file/URL, or a Git preset release.
   Existing installations retain their saved selection unless you supply options.
2. Review and approve required host changes. Setup installs missing packages,
   loads the persistent AppArmor profile and allocates subordinate UID/GID ranges.
3. Install private Podman if a compatible host engine is unavailable, copy the
   launcher/runtime, and initialize the selected preset and its features.
4. Check host readiness, optionally add `~/.local/bin` to your shell configuration,
   and print the command for your first session.

The installer is user-local; do not run the entire command with `sudo`. Declining
required host changes stops setup. `--yes` explicitly approves host/PATH changes
and uses public defaults on fresh installations unless preset options are supplied.
It does not supply a sudo password or bypass system permissions.

You can pass options without answering the preset-selection prompt:

```sh
curl -fsSL https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases/latest/download/install.sh \
  | bash -s -- --preset-git https://git.example.org/team/sandbox-config.git \
      v1.0.0 presets/team.json
```

For a reviewed release or HTTPS mirror, download `install.sh` from that endpoint
and set `JEAP_SANDBOX_RELEASE_URL` to the directory containing its archive and
checksum when running it. The default follows the latest published sandbox release.

For source checkouts, Python must already be available:

```sh
./install
# Optional: supply a separately verified native binary.
./install --runtime /path/to/verified/enclave
```

A source checkout first tries the bundled or already installed runtime matching
its checksum, then downloads the pinned binary from the immutable runtime-release
URL in `runtime-lock.json`. This URL does not follow the latest sandbox release,
so older checkouts keep using their reviewed binary. The runtime asset must have
been published; otherwise use the matching release bundle or `--runtime`.
The currently reviewed revision is
`acd2dbde019cc8ff646be9638e9e2057fc3b3865`.

On an administrator-managed machine, `--skip-host-setup` skips system changes;
final diagnostics still require the host to be ready. `--help` lists all options.

```sh
jeap-agent-sandbox doctor
jeap-agent-sandbox codex version
```

`jeap-agent-sandbox version` prints the installed sandbox release and the pinned
Enclave revision; source checkouts report `development`. `doctor` checks the runtime file and rootless Podman prerequisites; it does not
build images or test organization service credentials. Run `doctor --local` to repeat
the installer check. It uses local Podman even when a remote connection is selected
and treats missing FUSE access as a warning. Without read/write access
to `/dev/fuse`, `doctor` reports that the host is not ready for container tests
and exits with status 1; ordinary agent sessions still work. If existing Podman namespaces
use older UID/GID mappings, stop the affected sandbox sessions and follow the
[namespace refresh instructions](nested-testcontainers.md#one-time-installation).
The installer does not reset existing container stores.

Installation writes `~/.local/lib/jeap-agent-sandbox/` and command links in
`~/.local/bin/`, then runs `init`. An existing `~/.local/bin/enclave` from your own
Enclave installation is kept; jeap-agent-sandbox always uses its bundled runtime.
An existing, unrelated `~/.local/bin/jeap-agent-sandbox` stops the installation
before any host, file or command link changes; remove or rename it and run the installer again. If PATH was updated, open a new terminal or run
the printed `export PATH=...` line in your current terminal. Agent logins and
external credentials are configured separately. Agents and feature packages are
installed inside container images on first start.

## 3. Start an agent and sign in

Change to your project directory. Choose **one** of these commands:

```sh
jeap-agent-sandbox codex
jeap-agent-sandbox copilot
jeap-agent-sandbox claude
jeap-agent-sandbox opencode
```

For OpenCode, configured plugin packages are downloaded on first use, and later
sessions from the same project directory can reuse the package cache.

The first start may take longer while images and packages are built. To see more
build output, choose the matching command:

```sh
jeap-agent-sandbox codex --progress verbose
jeap-agent-sandbox copilot --progress verbose
jeap-agent-sandbox claude --progress verbose
jeap-agent-sandbox opencode --progress verbose
```

Follow the selected agent's login flow. The starter does not require OAuth or
API-key authentication. Codex may need `-p 1455` for a browser callback. For Copilot,
you can start a device-code login from a sandbox shell:

```sh
jeap-agent-sandbox copilot shell
```

Inside that shell:

```sh
copilot login --device-code
exit
```

Then run `jeap-agent-sandbox copilot` again on the host. For AWS SSO, use
`aws sso login --profile PROFILE --use-device-code` inside the sandbox; the
browser callback of a plain `aws sso login` cannot reach the container
([AWS SSO login](enclave.md#aws-sso-login)). In OpenCode, connect your
chosen provider through the interface; authentication and available models depend
on the provider.

### Copy and paste

For text, use your terminal's **Ctrl+Shift+C** (copy) and **Ctrl+Shift+V** (paste)
on Linux, or its context menu. Ctrl+C remains
the agent's interrupt/cancel key. Copilot and Claude default to terminal text selection
unless you explicitly enable their mouse handling. For Claude the entrypoint
defaults `CLAUDE_CODE_DISABLE_MOUSE=1`; set it to `0` in the `env` section of
your Claude settings to restore in-app mouse controls. This uses Claude's
[documented mouse setting](https://code.claude.com/docs/en/env-vars), not a sandbox
security restriction. Hold **Shift** while selecting
text with the mouse or using the terminal's context menu when the agent captures
mouse input.

## 4. Test login persistence

1. Request a short model response, for example, "Reply with OK".
2. Exit the agent and, if applicable, the sandbox shell normally.
3. Start the same agent again and request another response.
4. Repeat from a different project.

You should not need to sign in again. Run this test separately for each agent you
use. `--ephemeral`, `--reset-auth`, a different `--auth-name`, project-scoped auth
overrides and expired/revoked credentials can change the result. The existence of
store directories alone does not prove that login works.

## 5. Review and apply changes

The default mode copies the **latest commit of the entire repository**.
Uncommitted changes, new untracked files and ignored build outputs are not included.
A repository needs at least one commit. Snapshots containing submodules or tracked
symlinks are currently rejected. Git LFS files are exported as pointer files; the
starter warns about them. Use `--mount-workspace` if the agent needs their content.
Repositories that the agent clones into the workspace are exported only as commit
pointers, without their files; the starter warns about them as well.

The starter prints output such as:

```text
Session workspace: /home/you/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-…/workspace
Changes patch: /home/you/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-…/changes.patch
```

Review the patch and test results. Then, in the original repository, use the
printed patch path:

```sh
PATCH_FILE="$HOME/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-YOUR-ID/changes.patch"
git apply --stat "$PATCH_FILE"
git apply --check "$PATCH_FILE"
git apply "$PATCH_FILE"
```

If conflicts occur, reconcile the patch with your local changes first. The
starter does not create a commit or push anything. The working copy and patch
remain in `${XDG_STATE_HOME:-~/.local/state}/jeap-agent-sandbox/sessions/` until
you remove them; see [the session lifecycle](enclave.md#working-directory-and-session-lifecycle) for a
cleanup command. `--background` does not produce an automatic final patch. After
such a session has ended, export it with the session directory that was printed
at startup (the parent of `Session workspace`):

```sh
jeap-agent-sandbox export ~/.local/state/jeap-agent-sandbox/sessions/jeap-agent-session-EXAMPLE
```

To let an agent work directly in the current directory, choose one command:

```sh
jeap-agent-sandbox codex --mount-workspace
jeap-agent-sandbox copilot --mount-workspace
jeap-agent-sandbox claude --mount-workspace
jeap-agent-sandbox opencode --mount-workspace
```

Changes then affect the original files immediately; no snapshot or patch is created.

## 6. Use plugins, skills and MCPs

Manage plugins as usual in the corresponding host agent, then start a new sandbox.
Enclave imports selected native settings and skills; the starter adds plugin files.
Disabled plugins and plugin options retain their settings.

| Agent | What to check inside the sandbox |
|---|---|
| Codex | Check the agent's plugin view and MCP status |
| Copilot | Check `/mcp` and the available plugin skills |
| Claude | Check `/plugin` and `/mcp` |
| OpenCode | Run `opencode plugin list` in a sandbox shell and check `/mcp` in the interface |

OpenCode plugins can be configured as npm packages or local directories.
Example in `~/.config/opencode/opencode.jsonc`:

```jsonc
{
  "plugins": [
    "@jeap/jeap-opencode-plugin@0.12.0",
    { "package": "/absolute/path/to/your-plugin", "options": {} },
    "-a-disabled-plugin"
  ]
}
```

Replace the example local path before using it, or remove that entry.
The starter copies global local plugins and adjusts their paths. Package names
and version constraints are preserved; OpenCode resolves npm packages inside the
container. Their package sources must therefore be reachable. Private npm credentials
from the host `.npmrc` are not imported automatically. The OpenCode importer does
not transfer host `node_modules`; local plugins must be able to provide/install
their dependencies for the container.

Project-local plugins and settings must be committed when using snapshot mode.
External absolute plugin paths in project configuration are not rewritten
automatically; use relative paths within the repository or a global plugin reference.
An imported MCP entry still requires reachable services, appropriate credentials
and, for local MCPs, the necessary programs inside the container.

## 7. Use organization services

Select a trusted [external preset](enclave.md#external-organization-presets) to
add organization hosts, service credentials and tools. Follow the preset provider’s setup instructions. For example, with
adjacent checkouts:

```sh
jeap-agent-sandbox init --preset ../team-sandbox/presets/team.json
```

Service tokens configured through the gateway reach the agent as placeholders.
Agent logins and optional AWS credentials use different mechanisms; see
[credential storage](enclave.md#where-credentials-are-stored).

## 8. Update and configure

The standard GitHub installation checks for a newer stable sandbox release at
interactive startup at most once every 24 hours. Type `y` or `yes` to install
the displayed version and resume the original command. Press Enter to skip.
The installer keeps your preset selection and development profile. The resumed
command drops `--no-rebuild` and `ENCLAVE_NO_REBUILD` so updated features can rebuild the image. Git preset
updates have a [separate prompt](development.md#release-versions-and-update-notices).

Shell background jobs (started with `&`) skip both update prompts. Other foreground
sessions delay the check. Running Enclave containers or an unavailable session
engine defer installation. The launcher checks the original Podman and Docker
connections, including the Podman store and Docker daemon ID. If a saved
connection is unavailable or its target has changed, restore the original connection.
If that is impossible, independently verify all sessions have ended before passing
`--confirm-sessions-stopped` to the manual installer. The flag cannot override a
detected running session. Network failures during discovery do not block startup.

If installation fails after changes begin, waiting and new sessions stop until
you resolve the reported error and rerun the installer successfully.

Run `jeap-agent-sandbox check-updates` to check now without installing anything.
Set `JEAP_CHECK_UPDATES=0` to disable automatic checks for both sandbox and presets.
Source checkouts and custom release URLs use manual sandbox updates.
If you selected an Enclave binary with `--runtime PATH`, rerun the installer
with that option to keep your selection when updating.
With `CURL_CA_BUNDLE`, `SSL_CERT_FILE` or `SSL_CERT_DIR` set, the launcher skips
GitHub release checks. The same applies when curl has a configuration file
such as `~/.curlrc` or a custom TLS policy such as `OPENSSL_CONF` is set.
Run the installer manually to use your download settings.


Add or remove one preset without replacing the others:

```sh
jeap-agent-sandbox preset add /path/to/team.json
jeap-agent-sandbox preset remove /path/to/team.json
```

Git presets use `preset add --git REPOSITORY TAG PATH` and
`preset remove --git REPOSITORY PATH`. See the
[preset command reference](enclave.md#add-or-remove-a-preset) for matching rules.


The DEFAULT network preset includes `packages.confluent.io` for Confluent Maven
dependencies such as `kafka-avro-serializer`. After upgrading from an older
release, `init` refreshes this policy; start a new session to use it. External
presets can add other repositories with `allow_hosts` without replacing Maven
repositories or disabling TLS verification.

For a manual update, rerun the remote installer. When upgrading from a release
without session tracking or after using the raw `enclave` command to launch containers,
confirm that all pending starts and sessions on all connections have ended.
Confirmation is also required for custom engine wrappers, remote Podman sessions and connections
whose identity could not be inspected at startup. These unattended upgrades require `--confirm-sessions-stopped` in
addition to `--yes`. From a
source checkout, run `./install` after updating the checkout. A matching verified
runtime is reused automatically. Saved preset selection is retained unless you
supply explicit preset options.

End all running sandbox sessions, including `--background` sessions, before you
upgrade. Running sessions call launcher code from the installation directory and
would otherwise mix old and new versions. Every installation refreshes an
existing private Podman toolchain: the archive is downloaded only when the release
pins a new version, and older toolchain versions are then removed. Without a
private toolchain, the installer adds one only when the system Podman is missing
or does not meet the version, Netavark or architecture requirements.

`jeap-agent-sandbox init` reapplies the installed core configuration and rereads
the previously selected external preset sources. Updating a local organization
checkout requires another `init`; it does not require reinstalling the core.
New feature/tool files may trigger an image rebuild. See the
[overwrite rules](enclave.md#generated-configuration-and-special-overwrite-rules).

### Roll back to the previous launcher layout

Releases before 0.6.0 cannot replace the new command links. Choose a previous
[published release](https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases)
with an installer and Linux archive. First stop pending launches and check **every** Docker context and Podman
connection you used, including remote hosts. Run `enclave ps` and stop sessions
with `enclave stop`. Verify that `docker ps -q --filter label=enclave.agent`
and the equivalent `podman ps` command return no IDs on the respective engines.
Also check local system Podman with `podman --remote=false ps -q --filter label=enclave.agent`
after unsetting `CONTAINER_HOST`, `CONTAINER_CONNECTION` and `CONTAINER_SSHKEY`
in a separate shell.
If any target reports diagnostics, times out or cannot be verified, stop here.

For the private local Podman store, use the agent launcher from the project.
Replace `codex` with the agent you used and `CONTAINER` with its container name.

```bash
(
  unset CONTAINER_HOST CONTAINER_CONNECTION CONTAINER_SSHKEY
  jeap-agent-sandbox codex ps --backend podman
  jeap-agent-sandbox codex stop --backend podman CONTAINER
)
```

Keep other terminals idle until installation finishes. From a trusted directory,
download the pinned installer before moving either link. The following Bash
commands back up only links owned by this installation, leaving any separate
Enclave installation in place.

```bash
(
  set -eu
  base=$(realpath "$HOME/.local/lib/jeap-agent-sandbox")
  backup=$(mktemp -d "$base/rollback.XXXXXXXX")
  echo "Rollback files in $backup"
  read -r -p "Published sandbox tag to restore: " tag
  [[ "$tag" =~ ^v[0-9]+[.][0-9]+[.][0-9]+$ ]] || exit 1
  export JEAP_SANDBOX_RELEASE_URL="https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases/download/$tag"
  curl -fsSL "$JEAP_SANDBOX_RELEASE_URL/install.sh" -o "$backup/install.sh"
  exec 9>>"$base/.sessions.lock"
  flock -n 9 || { echo "Close all sandbox sessions first."; exit 1; }
  managed="$base/container-tools/bin/podman"
  if [[ -e "$managed" || -L "$managed" ]]; then
    diagnostics="$backup/podman.log"
    check_managed_sessions() {
      sessions=$("$@" ps -q --filter label=enclave.agent 2>"$diagnostics") || { cat "$diagnostics" >&2; exit 1; }
      [[ ! -s "$diagnostics" ]] || { cat "$diagnostics" >&2; exit 1; }
      [[ -z "$sessions" ]] || { echo "Stop managed Podman sessions first."; exit 1; }
    }
    check_managed_sessions env -u CONTAINER_HOST -u CONTAINER_CONNECTION -u CONTAINER_SSHKEY "$managed" --remote=false
    check_managed_sessions "$managed"
  fi
  for name in jeap-agent-sandbox enclave; do
    link="$HOME/.local/bin/$name"
    if [[ -L "$link" ]]; then
      case "$(realpath -m "$link")" in
        "$base/launcher"|"$base/.upgrade-guard") mv "$link" "$backup/$name" ;;
      esac
    fi
  done
  bash "$backup/install.sh"
)
```

Append `--skip-host-setup` to the Bash installer command on managed hosts.
If installation fails, keep sessions stopped and rerun the pinned installer
with the same release URL or reinstall the current release. Avoid restoring
old links over a partially replaced installation. Run
`jeap-agent-sandbox doctor` before launching.

### Inspect and reclaim image storage

Build layers and download caches are reused between sessions. The installer does
not automatically delete them: builds happen on agent startup, and intermediate
layers can still be required by the finished image. Stop all sandbox sessions
and builds before maintenance.

For the default private Podman installation, inspect usage and prune dangling
images with:

```sh
~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman system df
~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman images --filter dangling=true
~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman image prune
```

Use the wrapper under your configured installation root if it differs. The
wrapper selects the dedicated sandbox store; an unrelated `docker` or `podman`
command may target a different store. `image prune` prompts before deleting
dangling images and retains tagged images, including finished `enclave-*` images.
It does not remove layers still needed by other images or persistent build-cache
mounts. See [Podman's prune documentation](https://docs.podman.io/en/latest/markdown/podman-image-prune.1.html).

Each configuration change that affects an agent image produces a new
`enclave-<agent>:custom-<hash>-latest` tag. The previous image stays tagged, so
`image prune` keeps it. List the tagged images in the private store:

```sh
sandbox_podman=~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman
"$sandbox_podman" images --filter 'reference=localhost/enclave-*' --sort created
```

The creation date does not show which tag is current: returning to an earlier
configuration reuses its older image. To find the tag your current
configuration uses, start a session for the agent and, while it runs, list the
images of the running containers:

```sh
"$sandbox_podman" ps --filter label=enclave.agent --format '{{.Image}}'
```

The `enclave-<agent>:custom-<hash>-latest` entry is the current image; keep it
and the tags of other configurations you still use. To remove a superseded image,
copy its exact repository and tag from the list and run
`"$sandbox_podman" image rm REPOSITORY:TAG`. Omit `--force` so Podman can
protect images referenced by containers. Returning to a removed configuration
requires an image rebuild.

Do not use `system reset` for routine cleanup: it removes the store's containers,
images and volumes. Do not delete `/var/tmp/buildah-cache-UID` directly: it can
contain persistent caches used by other builds. Discarding caches also means
future builds need to download and build them again. Keep enough free space for
both the retained images and a new build; past image sizes are not an upper bound.

### Adjust configuration

To combine public defaults with team settings, use
`jeap-agent-sandbox init --preset https://config.example.org/team.json ./local.json`.
See [preset merge rules](enclave.md#combine-presets-from-files-and-urls).

Keep your permanent settings in `~/.config/enclave/tools/AGENT/` or
`patches/AGENT/`, and shared skills in `~/.config/enclave/skills/`.
`jeap-plugins/` and `jeap-aws-config` are generated and refreshed automatically.
Additional hosts are allowed through `allow_domains`; direct internal connections
also require `direct_hosts`. See the
[configuration reference](enclave.md#making-your-own-changes) for details.

## 9. Troubleshooting

| Symptom | Check / solution |
|---|---|
| `./install: No such file or directory` | Change to the root of the sandbox checkout in your terminal |
| `--runtime: command not found` | Run the installation command on one line; do not put spaces after `\` |
| Runtime is a script or startup hangs immediately | Use a native Enclave binary and check `enclave version`; scripts are not supported as runtime binaries |
| Long wait after `Session workspace` | Start with `--progress verbose`; check proxy/DNS and Docker availability |
| `Missing upstream proxy environment variable` | Set the preset's `https_proxy` variable in the calling terminal |
| TLS errors | Check the organization CA in the host trust store or `host_ca_bundle` and proxy availability |
| Repeated login prompts | Exit normally; check `auth_scope`, `ephemeral`, `auth_name` and credential validity |
| Plugin missing | Check the host installation, import paths, activation state and a fresh sandbox start; OpenCode requires V2 |
| `Claude hooks import failed` on startup | All files under the Claude configuration's `hooks/` directory are imported, even without configured hooks. Replace external or dangling symlinks with copies, or move their targets into this directory and update the links (also check virtualenv links). Remove unsupported entries such as sockets or FIFOs. See [hook import details](enclave.md#agents-skills-plugins-and-mcps). |
| OpenCode reports V1 configuration | `plugin` belongs to the V1 schema; V2 uses `plugins`. Other settings and plugins must also be compatible with V2 |
| OpenCode package installation fails | Check the registry/Git host, proxy, version constraint and any required private registry authentication |
| Host MCP command not found inside the container | Install the referenced program in the image; host file paths are not available automatically |
| `no space left on device` while committing an image | Check free space on the container-store filesystem (`df -h`) and backend cache usage. Builds need temporary space in addition to the final image, especially when assembling language-tool layers. Remove selected unused build caches; do not reset stores or delete session patches. The reported host-network retry does not fix a full disk. |
| Local changes missing | The snapshot comes from Git HEAD; commit the changes or deliberately use `--mount-workspace` |
| Testcontainers or Compose does not work | Host Docker access is never provided; both use the private engine. Check its prerequisites and current limits in the [nested Testcontainers guide](nested-testcontainers.md) |

When reporting a problem, include the agent, startup command, the output of
`jeap-agent-sandbox version` and the latest error message. Do not send credential files or tokens.

## 10. Uninstall

Exit all sessions first. Copy any session patches you still need, then remove
the starter, its commands and its state:

```sh
CONTAINER_TOOLS="$HOME/.local/lib/jeap-agent-sandbox/container-tools"
# Rootless image layers may belong to subordinate IDs; remove them in the user namespace.
[ -x "$CONTAINER_TOOLS/bin/podman" ] && "$CONTAINER_TOOLS/bin/podman" unshare rm -rf "$CONTAINER_TOOLS/storage"
rm -f ~/.local/bin/jeap-agent-sandbox
# Keep an enclave command that belongs to your own Enclave installation.
case "$(readlink ~/.local/bin/enclave)" in "$HOME/.local/lib/jeap-"*) rm -f ~/.local/bin/enclave ;; esac
rm -rf ~/.local/lib/jeap-agent-sandbox
rm -rf "${XDG_STATE_HOME:-$HOME/.local/state}/jeap-agent-sandbox" \
  "${XDG_CACHE_HOME:-$HOME/.cache}/jeap-agent-sandbox"
```

The following directories also hold agent logins, plugin imports and your own
Enclave settings. Remove them only if you no longer use Enclave at all:

```sh
rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/enclave" "${XDG_STATE_HOME:-$HOME/.local/state}/enclave"
```

Finally, remove the `export PATH="$HOME/.local/bin:$PATH"` line from your shell
startup file if the installer added it and nothing else needs it. Host packages,
the AppArmor profile `/etc/apparmor.d/jeap-agent-engine` and subordinate UID/GID
ranges installed during the optional host setup are left in place; remove them
with your administrator's tools if required.


## Development tools

The default `full` profile includes Git, build tools, Java 25/Maven, Node.js 24/npm
and Python 3.13/pip/venv. Versions are pinned in the repository and never copied
from the VM. Use `--dev-profile java-25,node-24` for a smaller selection, or keep
the default to have everything available. See [development profiles](development.md#development-profiles)
for commands, exact versions and the separation of core tools and organization features.
