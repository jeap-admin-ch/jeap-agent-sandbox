#!/usr/bin/env bash
# Download a complete sandbox release; all subsequent actions run as the user.
set -euo pipefail
unset PYTHONPATH PYTHONHOME

for argument in "$@"; do
  if [[ "$argument" == --help || "$argument" == -h ]]; then
    cat <<'HELP'
Usage: install.sh [--yes] [--skip-host-setup] [--runtime PATH]
                  [--confirm-sessions-stopped]
                  [--preset DEFAULT PATH_OR_URL ...]
                  [--preset-git REPOSITORY VERSION_OR_COMMIT PATH]
                  [--dev-profile PROFILE]

Install jEAP Agent Sandbox for the current user on x86-64 Linux.
The release includes a checksum-pinned Enclave runtime. Guided setup offers
missing system packages, host isolation setup, preset selection and PATH setup.
--yes approves required host/PATH changes; use explicit presets for automation.
--confirm-sessions-stopped allows recovery after independently verifying all sessions ended.
--skip-host-setup leaves system packages and isolation configuration to an administrator.
JEAP_SANDBOX_RELEASE_URL may select a tagged release or an HTTPS mirror.
HELP
    exit 0
  fi
done

if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
  echo 'jEAP Agent Sandbox requires x86-64 Linux.' >&2
  exit 1
fi
if [[ "$(id -u)" == 0 ]]; then
  echo 'Run this installer without sudo; it requests administrator access when needed.' >&2
  exit 1
fi
for command in curl sha256sum; do
  command -v "$command" >/dev/null || { echo "Install $command and rerun this installer." >&2; exit 1; }
done
python=python3
if [ -n "${JEAP_INSTALL_LOCK_FD:-}" ] && [ -n "${JEAP_INSTALL_PYTHON:-}" ]; then
  python=$JEAP_INSTALL_PYTHON
  if [ ! -x "$python" ]; then
    echo 'The installed Python interpreter is unavailable. Rerun the installer manually.' >&2
    exit 1
  fi
fi
if ! command -v "$python" >/dev/null; then
  for argument in "$@"; do
    if [[ "$argument" == --skip-host-setup ]]; then
      echo 'Python 3.9+ is required; install it before using --skip-host-setup.' >&2
      exit 1
    fi
  done
  echo 'Python 3 is required. This step installs python3 using sudo and apt-get.' >&2
  approved=false
  for argument in "$@"; do [[ "$argument" == --yes ]] && approved=true; done
  if [[ "$approved" != true ]]; then
    read -r -p 'Install Python 3 now? [y/N] ' answer < /dev/tty
    [[ "$answer" == y || "$answer" == Y || "$answer" == yes ]] || exit 1
  fi
  if ! command -v apt-get >/dev/null || ! command -v sudo >/dev/null; then
    echo 'Install Python 3.9+ using your package manager and rerun the installer.' >&2; exit 1
  fi
  sudo apt-get update
  sudo apt-get install -y python3
fi
"$python" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "Python 3.9 or later is required")'

# Operators may host the same release artifacts on an HTTPS mirror.
releases=https://github.com/jeap-admin-ch/jeap-agent-sandbox/releases
base=${JEAP_SANDBOX_RELEASE_URL:-$releases/latest/download}
unset JEAP_SANDBOX_UPDATE_CHANNEL
if [[ -z "${JEAP_SANDBOX_RELEASE_URL:-}" ]] ||
   [[ -n "${JEAP_EXPECTED_SANDBOX_VERSION:-}" && "$base" == "$releases/download/$JEAP_EXPECTED_SANDBOX_VERSION" ]]; then
  export JEAP_SANDBOX_UPDATE_CHANNEL=github
fi
[[ "$base" == https://* ]] || { echo 'The release URL must use HTTPS.' >&2; exit 1; }
archive=jeap-agent-sandbox-linux-amd64.tar.gz
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
printf 'Downloading jEAP Agent Sandbox...\n'
# Bound connection setup and stalled transfers while the installation lock is held.
download_release_file() {
  local -a curl_options=()
  if [[ -n "${JEAP_INSTALL_LOCK_FD:-}" ]]; then
    curl_options=(-q --max-time "$3")
  fi
  curl "${curl_options[@]}" --fail --show-error --silent --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 15 --speed-limit 1024 --speed-time 60 "$1" -o "$2" || {
      local status=$?
      if [[ -n "${JEAP_INSTALL_LOCK_FD:-}" ]]; then
        echo 'Sandbox update deferred. Download failed.' >&2
        return 75
      fi
      return "$status"
    }
}
download_release_file "$base/$archive" "$staging/$archive" 300
download_release_file "$base/$archive.sha256" "$staging/checksum" 60
# Parse only the archive's checksum; never accept paths supplied by a checksum file.
expected=$(awk -v name="$archive" '$2 == name && length($1) == 64 {print $1}' "$staging/checksum")
[[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] || { echo 'Invalid release checksum.' >&2; exit 1; }
printf '%s  %s\n' "$expected" "$staging/$archive" | sha256sum --check --status || {
  echo 'Release checksum verification failed.' >&2; exit 1;
}
"$python" -I - "$staging/$archive" "$staging/package" <<'PY'
from pathlib import Path, PurePosixPath
import json
import os
import shutil
import sys
import tarfile
archive, destination = sys.argv[1:]
with tarfile.open(archive) as source:
    for member in source.getmembers():
        path = PurePosixPath(member.name)
        if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != 'jeap-agent-sandbox':
            raise SystemExit('Unsafe path in release archive')
        if not member.isdir() and not member.isfile():
            raise SystemExit('Release archive must contain regular files and directories only')
    for member in source.getmembers():
        target = Path(destination) / member.name
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as incoming, target.open('wb') as output:
                shutil.copyfileobj(incoming, output)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)
expected = os.environ.get('JEAP_EXPECTED_SANDBOX_VERSION')
if expected:
    metadata = Path(destination) / 'jeap-agent-sandbox/RELEASE.json'
    if json.loads(metadata.read_text()).get('version') != expected:
        raise SystemExit('Release version does not match the approved update')
PY
"$staging/package/jeap-agent-sandbox/install" "$@"
