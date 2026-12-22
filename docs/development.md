# Development tools, extensions and validation

[Overview](sandbox.md) · [Installation](sandbox-howto.md) · [Configuration reference](enclave.md)

Use the built-in profiles for language tools, external presets/features for your
own environment, and the repository checks when changing the sandbox itself.

- [Choose development tools](#development-profiles)
- [Build your own preset and feature](#build-your-own-preset-and-feature)
- [Install a preset and features from Git](#install-a-preset-and-features-from-git)
- [Add a gateway-managed service token](#optional-add-a-gateway-managed-service-token)
- [Develop and validate the sandbox](#repository-layout)

## Development profiles

| Profile | Tools |
|---|---|
| `full` (default) | Core tools + Java/Maven + Node/npm + Python/pip/venv |
| `core` | Git, Git LFS, build-essential, pkg-config, curl, wget, jq, ripgrep, zip/unzip |
| `java-25` | Core tools + Temurin JDK 25 + Maven |
| `node-24` | Core tools + Node.js 24 + its bundled npm |
| `python-3.13` | Core tools + Python 3.13 + pip/venv |

Fresh installations use `full`; subsequent setup preserves the saved profile.
Combine profiles with commas. These commands preserve the selected organization
presets (or use `DEFAULT` on a fresh installation):

```sh
./install --dev-profile java-25,node-24
jeap-agent-sandbox init --dev-profile full
```

The profile is saved for this user's sandbox installation, independently of the
preset, and preserved by subsequent installation/`init` calls unless explicitly
changed. It applies to all four agents. Existing sessions and `--no-rebuild` keep
their previous image. The bundled Java Testcontainers smoke test needs `java-25`
or `full`; the private container engine itself does not require a JDK.

Currently these are installation-level profiles, not automatic detection from
project files. Project-specific Maven/Gradle wrappers, `package.json`, lock files
and Python virtual environments still belong in the project. Arbitrary additional
language majors require a reviewed profile and lock update.

### Version policy

The reviewed Linux x86-64 artifacts are recorded in
[`versions.json`](../sandbox/enclave/development/versions.json):

| Component | Locked version |
|---|---|
| Eclipse Temurin JDK | 25.0.5.1+2 |
| Apache Maven | 3.9.12 |
| Node.js | 24.22.3 |
| npm (bundled with Node) | 11.19.1 |
| CPython | 3.13.18, python-build-standalone build 20261124 |

Downloads happen during the image build, use TLS verification, and must match the
recorded SHA-256/SHA-512 before extraction. There is no `latest` lookup during
installation and no fallback to a VM-installed tool. Verified archives are cached
in a separate build-cache mount; the cache is rechecked against the lock and is
not copied into image layers. The host CA bundle is supplied only as a build secret. The image records the selected
versions at `/opt/jeap-tools/versions.json`. Updating a patch release requires
reviewing its artifact URL and checksum in the repository and rebuilding images.
Core OS tools such as Git and GCC follow the Debian image's APT repositories;
this is not a promise of byte-identical complete OS images.

SDKMAN, NVM and pyenv are not installed. They add another mutable download and
selection layer that is unnecessary for the default workflow. To change versions,
select a reviewed profile or update the version lock. Python project packages go
in a venv; Node project packages use their project lock file. Global npm installs
default to the session user’s `~/.local` prefix, not the read-only tool directory.

Language tools are independent of organization settings. `DEFAULT` allows public
package registries; external presets add internal registries and service access.
Selecting `full` does not grant additional network permissions. Personal Maven
settings, npm configuration and VM tool installations are not imported by the
profile installer.

Gateway CA trust is configured separately for Java, Node and Python, with TLS
verification enabled. Java receives a session truststore containing its public
roots and the gateway CA. `/usr/bin/python3` remains available to container
infrastructure regardless of the selected development Python.

## Build your own preset and feature

A **preset** selects network policy, optional integrations and feature directories.
A **feature** is an Enclave mixin: it supplies packages, files, environment settings
or startup hooks inside the container. A **development profile** selects the
bundled language toolchains. You can combine all three without modifying the
sandbox launcher.

### 1. Copy the working example

After the [normal sandbox installation](sandbox-howto.md#2-install-the-starter),
copy the [example bundle](../examples/team-sandbox/) into your own repository.
Run this from the sandbox checkout:

```sh
cp -R examples/team-sandbox ../my-sandbox-config
```

The bundle has four files:

```text
my-sandbox-config/
├── presets/team.json
└── features/team-tools/
    ├── spec.yaml
    ├── install.sh
    └── scripts/team-info
```

Keep the complete bundle in version control. It is configuration consumed by the
sandbox, not an agent plugin; registering a plugin marketplace does not activate it.

### 2. Define the preset

`presets/team.json` selects the feature by name and relative path:

```json
{
  "version": "1.0.0",
  "organization": "Example team",
  "extensions": {
    "team-tools": "../features/team-tools"
  }
}
```

`organization` is a descriptive label, not a special mode. The feature path is
resolved relative to the JSON file, not the shell's working directory. The example
adds no hosts or credentials. The built-in `DEFAULT` preset is always applied first.

For a network-only preset, omit `extensions` and supply `allow_hosts` instead:

```json
{
  "allow_hosts": ["registry.example.org", "api.example.org"]
}
```

Replace these illustrative domains with your actual services. Network lists are
merged without duplicates; a later preset adds hosts rather than restricting the
earlier list. Empty lists do not clear previous entries. For a deliberately
smaller policy, supply your own complete preset list without `DEFAULT`. Native
agent-specific allow rules still apply.

Organization routing can use `upstream_proxy_env`, `direct_hosts` and `direct_ports`.
Every direct host must also be allowed; nonstandard direct ports require an
upstream proxy configuration. See the [field and merge reference](enclave.md#combine-presets-from-files-and-urls)
for constraints and the [integration settings](enclave.md#feature-bundle-format)
for optional SSO and GitHub token sources.

Keep machine-specific host paths in an organization preset or a later local
overlay. For example, a VM can select its CA bundle without modifying the launcher:

```json
{
  "host_ca_bundle": "/absolute/path/to/your/host-ca-bundle.pem"
}
```

Use a real CA bundle and select this file after the team preset with `--preset`.
If the team preset is supplied via `--preset-git`, Git presets are merged last;
a `--preset` overlay cannot override them. For such a deployment, put the host
setting in the pinned team preset or use a local preset setup. Standard sandbox
installation/cache locations and in-container paths such as `/opt/jeap-tools`
remain part of the core. Team tools such as AWS CLI belong in the optional team
feature, alongside the SSO and credential settings they need.

An organization preset may also select validated host credential imports. These
run before every session, without executing a preset-supplied command. Gateway
imports must target a variable declared as `proxyManaged` by the named feature:

```json
{
  "host_credentials": {
    "gateway": [
      {
        "kind": "json_entry",
        "feature": "team-tools",
        "variable": "TEAM_API_TOKEN",
        "path": "~/.config/team-api/logins.json",
        "origin": "https://api.example.org"
      }
    ]
  }
}
```

`json_entry` selects one list entry whose `baseUrl` has the record's scheme,
host and port, and reads `token` by default. Entries for other origins, including
plain-HTTP or unparsable URLs, path-based URLs on other hosts and entries without
`baseUrl`, are skipped without validation. Entries on the selected scheme, host
and port are validated: a path, query or fragment there, or more than one such
entry, rejects the import.
Optional `token_field`, `user_field` and `encoding: "basic"` support clients
whose private login registry stores HTTP Basic credentials. `json_map` selects
an object by `entry`. The `curlrc` provider reads one Authorization Bearer
header from its private source file. The gateway feature defines its destination.
An optional legacy `origin` on a curlrc record is accepted for compatibility.
Gateway import variable names must end in `_TOKEN`, `_PAT` or `_BASIC_AUTH`.
Only local and commit-pinned Git presets can request host credentials.
`kind: "argocd"` resolves a JSON Argo CD CLI context referenced by its registry
entry. `gh_account` obtains a token for the unique host `gh` account selected by
`suffix` or `exclude_suffix`; its `origin` must be `https://github.com`, and only
the fixed `gh auth` commands are executed. A missing or failing `gh`, no login or
no matching account is skipped; several matching accounts, or a selected account
whose token cannot be read, are errors.
Explicit environment variables take precedence over imported values. Providers for
the same variable are tried in their merged, declared order; the first one that
yields a value wins, and later ones only act as fallbacks.

Credentials that must be readable by a CLI rather than substituted by the
gateway use `feature_auth`. `kubeconfig` accepts only a private, single-context,
token-based JSON kubeconfig for the declared HTTPS origin, sanitizes it and
stores it as `kube/agents-dev.config` in that feature's private auth store.
A preset can set `filename` to a plain file name below `kube/`.
Each feature accepts one kubeconfig across all selected presets. Shared feature
imports run only in persistent sessions with shared authentication.
Custom CAs must be embedded as `certificate-authority-data`; absolute and relative
`certificate-authority` file references are rejected because host files are not
available in the sandbox.
`aws_sso_cache` copies only cache entries matching the preset's `aws_sso`
portal into Enclave's native feature auth store at
`${XDG_STATE_HOME:-~/.local/state}/enclave/features/NAME/auth` on Linux and
requires `aws_sso` in the merged presets. Relative `XDG_STATE_HOME` values use
the default home path, as in Enclave; the launcher's separate
`jeap-agent-sandbox` state directory is not used for feature credentials. An
existing entry is replaced only if it is missing or invalid, or if the host
token expires later, so a newer login made inside the sandbox is kept. Cache
files of other portals and unreadable, incomplete or symlinked files are skipped;
a matching file must be a private regular file owned by the user.
Imported profiles retain their original
SSO session names so the copied cache filenames still match. To renew one of
these sessions, use `aws sso login --profile PROFILE --use-device-code`; the preset's session
alias remains available for separate sandbox logins:

```json
{
  "host_credentials": {
    "feature_auth": [
      {
        "kind": "kubeconfig",
        "feature": "team-tools",
        "path": "~/.kube/team-agent.config",
        "origin": "https://api.example.org:6443"
      },
      {
        "kind": "aws_sso_cache",
        "feature": "team-tools"
      }
    ]
  }
}
```

Missing optional sources or entries in valid registries leave existing sandbox
logins untouched. Empty JSON maps/lists are valid unconfigured registries;
malformed registries, duplicate matching entries and invalid selected credentials
are errors.
Malformed, broad-permission, symlinked or foreign-owned sources fail closed.
Destinations are written below Enclave's state directory
(`$XDG_STATE_HOME/enclave`, default `~/.local/state/enclave`). Symlinks above
that directory are resolved once; directories below it are opened without
following symlinks. Writes use those pinned directories.
Cache files whose host source disappeared are retained, because a sandbox login
may have renewed their contents since the import. Removing a host cache entry
therefore does not log the sandbox out; manage that session explicitly inside
the sandbox. No import inventory is kept; a `.host-sso-imports.json` file left by
an earlier version is ignored and left untouched.
Feature-auth imports contain real credentials readable inside the sandbox; use
them only for dedicated, least-privilege sessions.

### 3. Define the container feature

`features/team-tools/spec.yaml` declares the feature and a non-secret environment
variable:

```yaml
schemaVersion: "1"
kind: mixin
name: team-tools
displayName: Team tools
description: Minimal external feature with a team-info command
needsRoot: true
failOnInstallError: true
environment:
  variables:
    TEAM_DISPLAY_NAME: Example team
```

The name must match the `extensions` key. Use lowercase names starting with a
letter and containing only letters, digits or hyphens. Built-in feature names
cannot be replaced, and feature directories cannot contain symlinks.

`install.sh` installs the bundled command during the **container image build**:

```sh
#!/bin/sh
set -eu
install -m 755 "$(dirname "$0")/scripts/team-info" /usr/local/bin/team-info
```

`scripts/team-info` runs as the ordinary agent user:

```sh
#!/bin/sh
set -eu
printf 'Team: %s\n' "${TEAM_DISPLAY_NAME:-Not configured}"
```

Keep both scripts executable (`chmod +x`). `needsRoot` is for feature installation
inside the image build; it does not grant host root or runtime capabilities to the
agent. `failOnInstallError` makes a failed installation fail the build.

For OS packages, add `aptPackages` to the feature spec instead of scripting a
second package-manager setup. For session initialization, add shell hooks under
`feature-entrypoint.d/`; the existing
[agent-support hooks](../sandbox/enclave/agent-support/feature-entrypoint.d/) show
that structure. Keep image installation in `install.sh` and user/session setup in
hooks. Pin downloaded tool versions and verify their checksums.

### 4. Select and try the bundle

From the sandbox checkout, configure an already installed launcher:

```sh
jeap-agent-sandbox preset add ../my-sandbox-config/presets/team.json
jeap-agent-sandbox copilot shell
```

Inside the sandbox shell:

```sh
team-info
# Expected: Team: Example team
```

Codex, Claude and OpenCode use the same feature; replace `copilot` with the desired
agent. On a fresh installation, select it directly:

```sh
./install \
  --preset ../my-sandbox-config/presets/team.json
```

`init` validates and copies the bundle to
`~/.config/enclave/extensions/features/team-tools/`, enables it, and saves the
absolute preset path. It does not build or execute `install.sh` on the host.
The next agent start builds the feature into its image. Do not use `--no-rebuild`
when checking feature changes. Explicit `-team-tools` selections remain disabled
until you remove that opt-out from the native feature configuration.

### 5. Update, share or disable it

Edit files in your bundle repository, then run:

```sh
jeap-agent-sandbox init
```

This rereads saved preset sources and replaces installed copies of selected
features, including removing obsolete hooks. Start a new session to use the
updated image; existing sessions are unchanged. Editing generated files under
`~/.config/enclave/extensions/` is temporary and will be overwritten.

Share the repository and ask users to select their own local checkout explicitly.
For local development, select the checkout path; if it moves, select the new path
again. For distribution, use a [pinned Git source](#install-a-preset-and-features-from-git).
Raw JSON URLs can also declare pinned Git features, but cannot resolve relative
feature directories next to the URL. Sources are fetched at `init`, not at session start.

To remove this preset while keeping other selections:

```sh
jeap-agent-sandbox preset remove ../my-sandbox-config/presets/team.json
```

This removes its managed feature selections and hosts unless another selected
preset still supplies them, preserving unrelated user additions. Inactive feature files and auth stores are retained. A previously
selected development profile is also retained; use `--dev-profile full` to reset it.

## Install a preset and features from Git

Commit and publish the complete bundle before using this form. Both `./install`
and `jeap-agent-sandbox init` accept repeatable
`--preset-git REPOSITORY VERSION_OR_COMMIT PATH` options:

```sh
./install \
  --preset-git https://git.example.org/team/sandbox-config.git \
  v1.0.0 presets/team.json
```

Use a published semantic version tag such as `1.0.0`, `v1.0.0` or
`sandbox-v1.0.0`, or a full
40-character commit SHA. Branches and abbreviated SHAs are rejected. Annotated
and lightweight tags are supported. Prerelease tags such as `v2.0.0-rc.1` must
be selected explicitly. HTTPS/SSH clone URLs and local Git repository paths are
supported; local Git sources still read committed files, not working-tree edits.
Unauthenticated `http://` and `git://` remotes are rejected, because a tag
resolved over them could be redirected to another commit. Git runs with
`GIT_ALLOW_PROTOCOL=https:ssh:file`, so an HTTPS remote cannot redirect to
plain HTTP either.
A relative `extensions` path in that preset resolves inside the same repository
and commit. No changes to the existing local-preset format are required.

The launcher reads only the preset JSON through a temporary Git fetch, without
checking out or executing repository scripts. It delegates each feature to the
installed Enclave runtime's `features add --path ... --ref ...` command. Enclave
owns feature fetching, validation, atomic replacement and `.enclave-source.json`
provenance. A dry-run checks the feature name and commit first. Explicit preset
selection passes `--yes` to Enclave; its capability summary remains visible.
The launcher never passes `--force` or installs unrelated features from the repo.

The built-in `DEFAULT` is always applied first, followed by `--preset` sources,
then Git presets in the order of their `--preset-git` options. An explicit
selection replaces the saved external source list; it does not remove `DEFAULT`.
Explicit `--preset DEFAULT` is still accepted, without applying it twice.

Tags are resolved once to a commit. Saved sources include the repository, full
commit, selected tag and preset path. Repeating `init` keeps that commit even
if the tag moves. Reselecting a moved tag is rejected; publish a new version.
To update, repeat the setup command with the new tag or commit. Use this combined command rather than repinning an individual
feature separately, which would leave the preset on a different version.
Private repositories use host Git authentication (credential helper or SSH).
Do not embed tokens in repository URLs. The server must permit fetching the
selected commit; unavailable commits or failed authentication stop setup.

### Release versions and update notices

Release a preset and its bundled features together with one repository tag.
Use semantic versioning: increment MAJOR for incompatible changes, MINOR for
backward-compatible additions and PATCH for compatible fixes. Do not move or
reuse published tags. Review changes to network policy and credential access
before installing a new version, regardless of its version number.

Git tags and the changelog identify and document each bundle release. Git tag
resolution and the saved commit pin control installation for both the preset
and its features. The optional `version` label in the
[example preset](../examples/team-sandbox/presets/team.json) is informational;
it does not control installation or update detection.
Commit the complete bundle and create an annotated tag for that commit in its
own repository, for example `git tag -a v1.0.0 -m "Release 1.0.0"`.
Publish the commit and tag through your normal release process.
The examples do not imply that a release has already been published.

The [sandbox update](sandbox-howto.md#8-update-and-configure) uses the GitHub
latest release API and the installed bootstrap script. The installer checks the
archive checksum and compares its release metadata with the approved tag before
running the bundled installer. The following checks apply to presets and features.

Interactive session starts check remote Git tags at most once every 24 hours.
The check has a five-second total time budget, uses host Git authentication and
only discovers releases. Discovery failures are cached and do not prevent
sessions from starting. Set `JEAP_CHECK_UPDATES=0` to disable automatic checks. Noninteractive
starts do not check or prompt. When a saved Git preset has a newer stable release,
the interactive start shows the version change and asks:

```text
Ready to update: presets/team.json -> v1.1.0
Update these presets and their bundled features now? [y/N]
```

Enter `y` or `yes` to accept. Enter, `n`, an unrecognized response or end-of-input
keeps the installed versions. The prompt covers all listed Git preset updates;
other saved sources and their order are preserved and reread during setup.
The selected development profile is retained. Before applying the update, the
launcher verifies that the displayed tags still point to the advertised commits.
It then reloads session settings and allows image rebuilding, removing an explicit
`--no-rebuild` for this start. Running sessions remain unchanged. If an accepted
update fails, startup stops and reports the error; it does not launch using a
potentially partially updated configuration. Resolve the error and rerun `init`.

Separately declared Git features still produce notices, but their version must
be changed in the owning preset explicitly. The prompt does not edit source
JSON files or repin bundled features independently.

Run an immediate, check-only command (no prompt), including connectivity errors, with:

```sh
jeap-agent-sandbox check-updates
```

This command bypasses the cache, with a 30-second total time budget. It reports
newer stable releases in semantic version order (including major versions),
and moved or missing selected tags. Build metadata does not affect ordering.
Updates stay in the selected namespace: `sandbox-v1.0.0` only tracks
`sandbox-*` releases, while `v1.0.0` and `1.0.0` track ordinary version tags.
This keeps sandbox bundle releases separate from plugin releases in the same
repository. Select `sandbox-v1.0.0` explicitly with `preset add --git` to switch
an existing `v1.0.0` selection to the sandbox release namespace.
Presets and their bundled features produce one notice. Separately declared Git
features are also checked. Plain commit pins can be compared when the commit
has semantic version tags in exactly one namespace. If both namespaces tag the
same commit, explicitly select a tag before tracking updates; otherwise the
command reports that no release
version can be inferred. Local paths and raw JSON URLs have no Git release
tracking; reread them explicitly with `init`.

To install an available release while retaining other selected presets:

```sh
jeap-agent-sandbox preset add --git https://git.example.org/team/sandbox-config.git \
  v1.1.0 presets/team.json
```

The matching Git preset is updated in place. Start a new session
to build/use the changed feature image; do not pass `--no-rebuild`. Existing
sessions are unchanged. To roll back, select a previous published tag explicitly.
Enclave's protection for local edits still applies.

### Existing local feature copies

A feature previously copied from a local directory has no Enclave provenance.
Enclave refuses to overwrite it automatically, just as it protects hand-edited
managed features. After reviewing/backing up those files, explicitly adopt the
Git version with Enclave, then repeat the combined preset command:

```sh
enclave features add https://git.example.org/team/sandbox-config.git \
  --path features/team-tools --ref FULL_40_CHARACTER_COMMIT_SHA --force
```

This native command shows the capability summary and asks for confirmation. Going back to a local
copy likewise requires explicitly removing the managed feature first with
`enclave features remove NAME`; persistent auth stores are retained.

## Optional: add a gateway-managed service token

Add the real API hostname to `allow_hosts`. In the feature's `spec.yaml`, extend
`environment` and add the credential declaration and target mapping:

```yaml
credentials:
  sources:
    team-api-token:
      env: [TEAM_API_TOKEN]
      file: {path: "~/.config/team-api/token"}
environment:
  variables:
    TEAM_DISPLAY_NAME: Example team
  proxyManaged: [TEAM_API_TOKEN]
network:
  serviceAuth:
    team-api-token:
      headerName: authorization
      valueFormat: "Bearer %s"
      hosts: [api.example.org]
```

Use one `environment` section, not duplicate YAML keys. Store the real token on
the host in the configured source with restrictive permissions; never put its
value in the preset, feature, image or repository. After reinitializing and
starting a new session, a request inside the sandbox can use the placeholder:

```sh
curl -fsS -H "Authorization: Bearer $TEAM_API_TOKEN" https://api.example.org/status
```

Adapt the endpoint to the actual service. The gateway replaces the placeholder
for the configured destination. Do not mount the host token file into the agent
or copy real secrets in `install.sh`/startup hooks. Domain access alone does not
provide authentication. See [credential storage](enclave.md#where-credentials-are-stored)
for the distinction between service tokens, agent logins and AWS credentials.

## Check your extension changes

Before starting an image build, check the JSON and shell syntax from your bundle:

```sh
python3 -m json.tool presets/team.json >/dev/null
sh -n features/team-tools/install.sh
sh -n features/team-tools/scripts/team-info
```

Then run `init` and verify the actual command in a new sandbox session. JSON/shell
checks and the launcher validate only part of the contract; the Enclave build and
runtime are needed to validate the complete feature spec and hooks. Check allowed
and denied network access and placeholder-based authentication when adding services.
Use synthetic credentials in automated tests.

## Repository layout

| Path | Contents |
|---|---|
| `install` | Public installation entry point (`./install --help`) |
| `sandbox/enclave/` | CLI, installer, configuration helpers and tests |
| `sandbox/enclave/agent-support/` | Shared plugin and certificate hooks |
| `sandbox/enclave/opencode/` | OpenCode installation and settings |
| `sandbox/enclave/presets/` | Bundled network presets |
| `git_presets.py`, `preset_extensions.py` under `sandbox/enclave/` | Read pinned preset JSON and delegate Git features to Enclave |
| `sandbox/enclave/nested-podman/` | Private session engine, security policies and Java smoke project |
| `research/nested-podman/` | Historical namespace probes and profiles; not installed or released |
| `examples/team-sandbox/` | Copyable external preset and feature bundle |
| `docs/` | User guides, architecture and operational references |

## Local validation

Run these commands from the repository root:

```sh
python3 -m pip install -r sandbox/enclave/requirements.txt
python3 -m unittest discover -s sandbox/enclave -q
python3 -m unittest discover -s research/nested-podman -q
python3 -m pip install pyflakes  # and install shellcheck with your package manager
scripts/lint.sh
git diff --check
```

`scripts/lint.sh` runs `pyflakes` on all Python sources and `shellcheck` on all
shell scripts, including the POSIX `sh` fragments in `feature-entrypoint.d`.

To additionally test the native Git installer against a verified Enclave binary:

```sh
ENCLAVE_TEST_RUNTIME=/path/to/verified/enclave \
  python3 -m unittest discover -s sandbox/enclave -p 'test_git_presets.py' -q
```

This check creates a temporary local Git repository and isolated Enclave config,
installs and repins a feature, and verifies local-edit protection. It does not
contact a remote repository or change the user's installed features.

Python tests use temporary fixtures and local hooks. No agent accounts are
required for these checks. CI runs them on Linux with Python 3.9 and 3.13.

## Integration validation

The Go adapter and its tests belong to the pinned Enclave `mitm` package and
depend on upstream helpers such as `hostAllowed`. They cannot be compiled as
a standalone Go package in this repository. The `gateway` CI job checks out the
Enclave revision from `runtime-lock.json`, applies `patch_gateway`, and runs
`gofmt`, `go vet` and `go test` on the patched package. To do the same locally,
from `sandbox/enclave` with a checkout of that revision in `$ENCLAVE_SRC`:

```sh
python3 -c "from pathlib import Path; import docker_build; docker_build.patch_gateway(Path('$ENCLAVE_SRC'))"
cp gateway_upstream_test.go "$ENCLAVE_SRC/internal/gateway/mitm/"
(cd "$ENCLAVE_SRC" && test -z "$(gofmt -l internal/gateway/mitm)" \
  && go vet ./internal/gateway/mitm/ && go test ./internal/gateway/mitm/)
```

Use a disposable checkout: `patch_gateway` modifies it in place.

Authenticated agent/MCP tests and Docker integration require a separately configured
environment; follow the [user guide](sandbox-howto.md). Reinstall the starter after
source changes to update the installed copy.

The standard [private Testcontainers engine](nested-testcontainers.md) has
additional Python supervisor tests and a Java smoke project. Compile the latter
without starting any containers:

```sh
mvn -B -f sandbox/enclave/nested-podman/smoke/pom.xml test-compile
```

Only run its integration test inside the sandbox through `jeap-testcontainers smoke`.
Do not run `mvn test` for this project directly on the host: that would test the
host engine rather than the required nested sandbox boundary.

## Preparing a release

Record changes under `Unreleased` in [CHANGELOG.md](../CHANGELOG.md). When preparing
a release, replace that heading with the actual version and date. Set
`softwareVersion` and `releaseDate` in [publiccode.yml](../publiccode.yml) to the
same version and date; the first release adds both fields. Version the sandbox and
document the supported Enclave revision and agent versions for that release.

The public installer requires a complete release bundle, not a source archive.
Prepare it using the reviewed native binary whose SHA-256 matches
`sandbox/enclave/runtime-lock.json`:

```sh
python3 scripts/package_release.py --version v1.0.0 \
  --runtime /path/to/reviewed/enclave --output dist
```

This creates `install.sh`, `jeap-agent-sandbox-linux-amd64.tar.gz`, its `.sha256`
file and `enclave-linux-amd64`. The archive contains the runtime, launcher,
configuration, documentation and third-party license notices. The packager uses
an explicit source allowlist limited to files tracked by Git (commit or stage new
files first), excludes caches/build outputs and rejects symlinks.
It verifies the runtime checksum and does not create tags or publish anything.

Pushing a `v*` tag runs the release workflow (`.github/workflows/release.yml`):
it runs the same checks as `checks.yml` (tests, lint and gateway), downloads
the runtime from the URL in `runtime-lock.json`, packages the bundle,
attests the build provenance of all four artifacts and creates a **draft**
release. Test the draft's artifacts, then publish it. Users can verify any
downloaded artifact with:

```sh
gh attestation verify jeap-agent-sandbox-linux-amd64.tar.gz --repo jeap-admin-ch/jeap-agent-sandbox
```

Test the bundle and publish all four artifacts together on the matching sandbox
release. The bootstrap's default endpoint is the GitHub latest release assets
for `jeap-admin-ch/jeap-agent-sandbox`; an HTTPS mirror may expose the same files.
Do not advertise the remote installation command before those assets exist.
Also publish `enclave-linux-amd64` once at the immutable URL recorded in
`runtime-lock.json` (currently the `runtime-<full-Enclave-revision>` release).
Keep this runtime-only release marked as a prerelease so it never replaces the
latest sandbox bundle. Publish it **before** pushing the first tag for that
revision; otherwise the release workflow fails. Check it with
`curl -fsSIL "$(python3 -c 'import json; print(json.load(open("sandbox/enclave/runtime-lock.json"))["url"])')" -o /dev/null`. Retain that asset unchanged for older source checkouts.
For a new Enclave revision, review and test the binary first, then update its
revision, checksum and immutable download URL together in `runtime-lock.json`
and package that exact binary. Never replace a published runtime asset with a
new build; use a new runtime release URL if the binary checksum changes. Keep its
license notice in `third_party/enclave/` with the distribution.

See [CONTRIBUTING.md](../CONTRIBUTING.md) for the project's contribution policy.

## Development profile maintenance

Language archives are pinned in `sandbox/enclave/development/versions.json`.
Update the artifact URL, exact version and upstream checksum together, retain
license notices, and run a real image build plus version/compile/venv and Java
gateway-TLS checks. `development_setup.py` owns profile selection; external organization features must
not acquire VM-tool discovery or language installation again. See
[profile contract](#development-profiles) for the public contract.

## Full sandbox integration on GitHub Actions

The `sandbox` job in `.github/workflows/checks.yml` runs on a fresh
`ubuntu-24.04` x86-64 VM, directly as the runner user. Checks run on pull
requests, pushes to `main` and manual dispatch; the release workflow also
requires this job.

Development takes place directly in
[jeap-admin-ch/jeap-agent-sandbox](https://github.com/jeap-admin-ch/jeap-agent-sandbox).
Open development pull requests against `main`.

`scripts/setup_gha_host.sh` prepares only GitHub-hosted runners. It installs
system prerequisites and the checksum-pinned Podman toolchain from
`install_container_tools.py`, then uses `setup_host.py` to allocate subordinate
IDs and load the normal sandbox AppArmor profile. Two additional host AppArmor
profiles permit user-namespace creation by the pinned Podman executable and
`unshare` on Ubuntu 24.04. The global user-namespace restriction and the inner
sandbox policy remain enabled. No outer job container is used.

This validates a CI-specific host setup, not the normal installation on a fresh
Ubuntu 24.04 user host. CI places the raw Podman binary under `/opt/jeap-ci-podman`
instead of using the managed toolchain wrapper, installs the sandbox with
`--skip-host-setup`, and loads two additional `unconfined` host profiles with
`userns` permission. The normal `setup_host.py` does not install those host-tool
profiles. With `apparmor_restrict_unprivileged_userns` enabled, namespace creation
on a user host can therefore still fail. Coverage of the normal installation
and a reviewed solution for that host restriction remain outstanding; the CI
profiles are not instructions for preparing a user host.

The prerequisite probe must pass before `agent_integration.py --agent all`
installs the sandbox once with the `java-25` development profile and runs six
checks for each of the four agents (26 test cases including install and cleanup):

- Rebuild the agent image and run `--version`, then run `--help`.
- Verify snapshot isolation, non-root execution and patch export.
- Reach allowed Maven Central over HTTPS and require DNS name denial for
  non-allowlisted `example.com`. Temporary resolver failures do not count as
  policy enforcement. Send HTTPS requests to `1.1.1.1` both without SNI and
  with non-allowlisted SNI (`one.one.one.one`, pinned with `--resolve`). Require
  a TLS/receive rejection without an HTTP response or an explicit gateway
  HTTP 403 denial; any public endpoint response fails. These negative probes
  bypass curl configuration and explicit proxies and deliberately disable
  certificate verification so a certificate error cannot hide an egress leak.
  The allowed Maven request still verifies certificates. The transparent
  gateway may accept TCP on port 443 before rejecting TLS, so TCP connect alone
  is not evidence of a bypass. Separately require TCP to `1.1.1.1:853` and
  `[2606:4700:4700::1111]:853`, outside the reserved gateway ports, to time out
  or fail with a routing/permission error; for IPv6, a missing IPv6 address or
  address family also counts as blocked. These probes do not cover every
  possible egress route.
- Check empty effective/bounding capabilities, seccomp, no-new-privileges, the
  enforcing `jeap-agent-engine` AppArmor profile (also when stacked with
  `unconfined`), absence of a host sentinel and host engine sockets, denied write
  access to the trusted supervisor and denied access to the private engine runtime.
- Run `jeap-testcontainers smoke` inside the sandbox: start PostgreSQL through
  the private engine API, connect over a dynamic local JDBC port, execute
  `SELECT 42` and close the container.

These checks need no subscription. They do not cover login/TUI flows, model
requests, every network bypass, or all possible sandbox escapes.
Tests use fresh temporary homes and private Podman storage, with no
agent accounts, model calls or shared image cache. The job has a 120-minute
limit. Setup logs, probe diagnostics and JUnit XML are uploaded even after a
failure as `sandbox-integration-results`, retained for 14 days. The prerequisite
summary is also shown in the workflow summary.

For local validation, run the harness unit tests with:

```sh
python3 -m unittest discover -s tests/integration -v
```

On a disposable Linux host with working rootless Podman and user namespaces
(see the Ubuntu 24.04 coverage limitation above), run the same full suite with:

```sh
python3 scripts/podman_container_probe.py --output target/agent-integration/probe
python3 scripts/agent_integration.py --agent all --output target/agent-integration/sandbox
```

The local diagnostic tool `scripts/agent_cli_integration.py --agent claude --output target/agent-integration/cli/claude`
checks fresh CLI installation and startup without inner containers. It is not
run as a CI integration job and does not validate sandbox isolation. Its harness
unit tests run in CI; actual CLI startup is covered by the full sandbox job.

**Warning:** The local CLI diagnostic runs upstream installers, npm packages and
agent executables directly on the host with your user permissions. Its temporary
HOME does not isolate host files or processes. Run it only on a disposable host.
