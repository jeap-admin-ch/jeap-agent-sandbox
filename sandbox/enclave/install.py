#!/usr/bin/env python3
"""Install jEAP Agent Sandbox and initialize its configuration for the current user."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess

from runtime import validate_runtime, obtain_runtime
from installer_setup import prepare_host, choose_preset, configure_path, diagnose, require_platform
from git_presets import git_source
from config_io import IGNORED, install_root, replace_tree


def legacy_root():
    # Location used by pre-release installations only; remove this migration after 1.0.
    return Path.home() / ".local/lib/jeap-enclave/sandbox"


def install_files(source, runtime, destination):
    """Stage the complete release-owned tree, then swap it in; nothing stale survives."""
    def populate(staging):
        # Keep notices available after the downloaded staging directory is removed.
        for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
            shutil.copy2(source.parents[1] / name, staging / name)
        shutil.copytree(source.parents[1] / 'third_party', staging / 'third_party')
        # Release archives carry RELEASE.json; source checkouts have no release version.
        release = source.parents[1] / 'RELEASE.json'
        if release.is_file():
            shutil.copy2(release, staging / 'RELEASE.json')
        enclave = staging / "enclave"
        enclave.mkdir()
        # Install every runtime module, so new helpers cannot be forgotten.
        files = [path.name for path in source.glob("*.py") if not path.name.startswith("test_")]
        files += ["gateway_upstream.go", "jeap-agent-sandbox", "requirements.txt", "runtime-lock.json"]
        for name in files:
            shutil.copy2(source / name, enclave / name)
        for name in ("development", "agent-support", "presets", "opencode", "nested-podman", "instructions"):
            shutil.copytree(source / name, enclave / name, ignore=IGNORED)
        # Running sessions keep the replaced runtime inode; new sessions use this copy.
        shutil.copy2(runtime, enclave / "enclave-runtime")
        (enclave / "enclave-runtime").chmod(0o755)
    replace_tree(None, destination, populate=populate)


def owned_link(link, roots):
    target = Path(os.path.realpath(link))
    return link.is_symlink() and any(Path(os.path.realpath(root)) in target.parents for root in roots)


def retire_legacy_root():
    """Remove the installation root used before 1.0 once the new one is active."""
    legacy = legacy_root()
    if legacy.is_dir() and not legacy.is_symlink():
        shutil.rmtree(legacy)
        try:
            legacy.parent.rmdir()
        except OSError:
            pass

def main():
    parser = argparse.ArgumentParser(prog="./install", description=__doc__,
                                     epilog="Example: ./install --runtime /path/to/verified/enclave")
    parser.add_argument("--runtime", type=Path,
                        help="Use an explicitly supplied verified Enclave binary instead of the bundled/downloaded runtime")
    parser.add_argument("--yes", action="store_true", help="Approve required host changes and PATH setup; use DEFAULT unless preset options are supplied")
    parser.add_argument("--skip-host-setup", action="store_true", help="Do not change system packages, AppArmor or UID/GID mappings (administrator-managed hosts)")
    parser.add_argument("--preset", nargs="+", action="extend",
                        help="External presets layered over DEFAULT (existing selection is preserved when omitted)")
    parser.add_argument("--preset-git", nargs=3, action="append", metavar=("REPOSITORY", "VERSION_OR_COMMIT", "PATH"),
                        help="Select a version tag (vX.Y.Z or sandbox-vX.Y.Z) or full commit for the preset and its features")
    parser.add_argument("--dev-profile", help="full (default), core, java-25, node-24, python-3.13 or comma-separated")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    require_platform()
    if args.runtime is None:
        args.runtime = obtain_runtime(source)
    try:
        for values in args.preset_git or []:
            git_source(dict(zip(("git", "ref", "path"), values)))
        validate_runtime(args.runtime)
    except ValueError as error:
        parser.error(str(error))
    bindir = Path.home() / ".local/bin"
    destination = install_root() / "sandbox"
    launcher = bindir / "jeap-agent-sandbox"
    # Replace only links belonging to this or the previous installation root.
    roots = (destination, legacy_root())
    if (launcher.exists() or launcher.is_symlink()) and not owned_link(launcher, roots):
        raise SystemExit(f"Existing command requires manual review: {launcher}")
    choose_preset(args, Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'enclave')
    prepare_host(source, yes=args.yes, skip=args.skip_host_setup)
    from install_container_tools import install as install_tools
    from nested_setup import needs_private_toolchain
    if needs_private_toolchain():
        # The isolated toolchain never migrates the user's existing Podman store.
        install_tools()
    install_files(source, args.runtime, destination)
    runtime = destination / "enclave/enclave-runtime"
    bindir.mkdir(parents=True, exist_ok=True)
    links = {"jeap-agent-sandbox": destination / "enclave/jeap-agent-sandbox", "enclave": runtime}
    foreign = {name for name in links if ((bindir / name).exists() or (bindir / name).is_symlink())
               and not owned_link(bindir / name, roots)}
    for name, target in links.items():
        link = bindir / name
        if name in foreign:
            # The launcher runs its own enclave-runtime; an existing Enclave installation stays in place.
            print(f"Keeping your existing {link}; jeap-agent-sandbox uses its bundled runtime {target}.")
            continue
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target)
    retire_legacy_root()
    command = [str(bindir / "jeap-agent-sandbox"), "init"]
    if args.preset:
        command += ["--preset", *args.preset]
    for values in args.preset_git or []:
        command += ['--preset-git', *values]
    if args.dev_profile:
        command += ["--dev-profile", args.dev_profile]
    subprocess.run(command, check=True)

    if not diagnose(runtime, require_fuse=False):
        raise ValueError('Launcher installed, but host setup is incomplete. Resolve the diagnostic above and run jeap-agent-sandbox doctor.')
    configure_path(yes=args.yes)
    print('Installation complete. Change to your project directory and start your preferred agent:')
    for agent in ('claude', 'codex', 'copilot', 'opencode'):
        print('  ' + str(bindir / 'jeap-agent-sandbox') + ' ' + agent)
    print('The first session builds images and may ask you to sign in to your agent.')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None
