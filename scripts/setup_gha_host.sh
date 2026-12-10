#!/usr/bin/env bash
# Prepare only a disposable GitHub-hosted Ubuntu VM for the account-free ITs.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted || "$(id -u)" == 0 ]]; then
    echo 'Run this setup as the ordinary user on a GitHub-hosted runner.' >&2
    exit 1
fi
: "${RUNNER_TEMP:?}" "${GITHUB_PATH:?}" "${GITHUB_ENV:?}"

sudo apt-get update
sudo apt-get install -y --no-install-recommends uidmap slirp4netns fuse-overlayfs iptables apparmor apparmor-utils

# Use the production download, checksum verification and safe archive extraction.
# Install the raw binary, not the private wrapper which overrides test storage.
python3 - "$RUNNER_TEMP/jeap-ci-toolchain" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, 'sandbox/enclave')
from install_container_tools import unpack
root = Path(sys.argv[1])
root.mkdir(parents=True, exist_ok=True)
unpack(root / 'payload', root, None)
PY
sudo mkdir -p /opt/jeap-ci-podman /etc/containers
sudo cp -a "$RUNNER_TEMP/jeap-ci-toolchain/payload/." /opt/jeap-ci-podman/
sudo ln -sf /opt/jeap-ci-podman/usr/local/bin/podman /usr/local/bin/podman
for config in policy.json registries.conf; do
    sudo install -m 644 "/opt/jeap-ci-podman/etc/containers/$config" "/etc/containers/$config"
done
sudo tee /etc/containers/containers.conf >/dev/null <<'CONFIG'
[containers]
seccomp_profile="/opt/jeap-ci-podman/etc/containers/seccomp.json"
[network]
network_backend="netavark"
default_rootless_network_cmd="slirp4netns"
[engine]
cgroup_manager="cgroupfs"
events_logger="file"
runtime="crun"
lock_type="file"
helper_binaries_dir=["/opt/jeap-ci-podman/usr/local/bin", "/opt/jeap-ci-podman/usr/local/lib/podman", "/opt/jeap-ci-podman/usr/local/libexec/podman"]
conmon_path=["/opt/jeap-ci-podman/usr/local/lib/podman/conmon"]
init_path="/opt/jeap-ci-podman/usr/local/lib/podman/catatonit"
[engine.runtimes]
crun=["/opt/jeap-ci-podman/usr/local/bin/crun"]
CONFIG

sudo python3 sandbox/enclave/setup_host.py --user "$(id -un)" --apply
# Ubuntu 24.04 restricts unprivileged user namespaces with AppArmor. Allow
# namespace creation for these two host tools without disabling the restriction
# globally or relaxing the inner jeap-agent-engine profile.
sudo tee /etc/apparmor.d/jeap-ci-host-tools >/dev/null <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>
profile jeap-ci-podman /opt/jeap-ci-podman/usr/local/bin/podman flags=(unconfined) {
  userns,
}
profile jeap-ci-unshare /usr/bin/unshare flags=(unconfined) {
  userns,
}
PROFILE
sudo apparmor_parser -r /etc/apparmor.d/jeap-ci-host-tools
sudo modprobe tun
sudo modprobe fuse
runtime_dir="/run/user/$(id -u)"
sudo install -d -m 700 -o "$(id -u)" -g "$(id -g)" "$runtime_dir"
printf '%s\n' '/usr/local/bin' >> "$GITHUB_PATH"
printf 'XDG_RUNTIME_DIR=%s\n' "$runtime_dir" >> "$GITHUB_ENV"
/usr/local/bin/podman --version
df -h / /tmp
