#!/bin/bash
set -euo pipefail
# Create the mount's parent as the image's agent user. Otherwise Docker creates
# it as root when mounting the npm cache, preventing OpenCode from creating bin/.
mkdir -p "$HOME/.cache/opencode/npm" "$HOME/.cache/opencode/bin"
# The pinned Enclave installs opencode-ai (V1); imported V2 plugins require OpenCode V2.
# Prefer only the working platform binary selected by upstream postinstall.
# Keep this pin in sync with check-update.sh (enforced by test_native.py).
enclave-install-npm-tool --omit=optional @opencode/cli@2.4.1 opencode OpenCode
opencode --version

# Some npm versions still materialize optional platform packages in global mode.
# In the pinned version the launcher is a standalone native binary; postinstall already
# hard-links/copies the selected binary into bin/opencode.exe. Keep that binary,
# but discard its now-unused platform-package inputs before committing the layer.
package_dir="${npm_config_prefix:-$HOME/.local}/lib/node_modules/@opencode/cli"
test -x "$package_dir/bin/opencode.exe"
rm -rf "$package_dir/node_modules/@opencode"
opencode --version
