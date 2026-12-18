#!/usr/bin/env python3
"""Install jEAP Agent Sandbox and initialize its configuration for the current user."""
import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

from runtime import validate_runtime, obtain_runtime
from installer_setup import confirm, prepare_host, choose_preset, configure_path, diagnose, require_platform
from git_presets import git_source
from config_io import IGNORED, INSTALL_INCOMPLETE, install_root, open_session_lock, replace_tree


def legacy_root():
    # Location used by pre-release installations only; remove this migration after 1.0.
    return Path.home() / ".local/lib/jeap-enclave/sandbox"


def install_files(source, runtime, destination, *, before_changes=None):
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
            # Keep custom mirrors and explicitly pinned installations on their own channel.
            if os.environ.get('JEAP_SANDBOX_UPDATE_CHANNEL') == 'github':
                shutil.copy2(source.parents[1] / 'install.sh', staging / 'install.sh')
        enclave = staging / "enclave"
        enclave.mkdir()
        # Install every runtime module, so new helpers cannot be forgotten.
        files = [path.name for path in source.glob("*.py") if not path.name.startswith("test_")]
        files += ["gateway_upstream.go", "requirements.txt", "runtime-lock.json"]
        for name in files:
            shutil.copy2(source / name, enclave / name)
        for name in ("development", "agent-support", "presets", "opencode", "nested-podman", "instructions"):
            shutil.copytree(source / name, enclave / name, ignore=IGNORED)
        # Running sessions keep the replaced runtime inode; new sessions use this copy.
        shutil.copy2(runtime, enclave / "enclave-runtime")
        (enclave / "enclave-runtime").chmod(0o755)
        if before_changes:
            before_changes()
    replace_tree(None, destination, populate=populate)


def owned_link(link, roots):
    target = Path(os.path.realpath(link))
    base = roots[0].parent.resolve()
    return link.is_symlink() and (target in (base / '.upgrade-guard', base / 'launcher') or
                                  any(Path(os.path.realpath(root)) in target.parents for root in roots))


def replace_link(link, target):
    with tempfile.TemporaryDirectory(dir=link.parent) as tmp:
        staged = Path(tmp) / link.name
        staged.symlink_to(target)
        staged.replace(link)


@contextmanager
def guard_legacy_commands(bindir, roots):
    """Stop pre-lock launchers from entering between the idle check and tree swap."""
    base = roots[0].parent.resolve()
    guard = base / '.upgrade-guard'
    saved = {bindir / name: base / f'.pre-upgrade-{name}' for name in ('jeap-agent-sandbox', 'enclave')}
    runtime = (bindir / 'enclave').resolve()
    previous = saved[bindir / 'enclave']
    if runtime == guard and previous.is_symlink():
        runtime = (bindir / os.readlink(previous)).resolve()
    inspect = ''
    if any(runtime == (root / 'enclave/enclave-runtime').resolve() for root in roots):
        managed = base / 'container-tools/bin'
        setup = ''
        if (managed / 'podman').is_file():
            setup = f'        export PATH={shlex.quote(str(managed))}:"$PATH"\n'
        inspect = """if [ "${0##*/}" = enclave ]; then
  operand=no
  for arg do
    if [ "$operand" = yes ]; then operand=no; continue; fi
    case "$arg" in
      --backend|--tool|--name) operand=yes ;;
      --backend=*|--tool=*|--name=*|--verbose|--allow-root|--json|--all) ;;
      ps|stop)
""" + setup + (
            f'        exec flock -sn {shlex.quote(str(base / ".sessions.lock"))} '
            f'{shlex.quote(str(runtime))} "$@" ;;\n'
            '      *) break ;;\n    esac\n  done\nfi\n')
    try:
        installed = False
        for link, backup in saved.items():
            if not owned_link(link, roots):
                continue
            if link.resolve() == guard and not backup.is_symlink():
                continue
            if not installed:
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    staged = Path(tmp) / 'guard'
                    staged.write_text('#!/bin/sh\n' + inspect + 'echo "Sandbox upgrade in progress or incomplete. '
                                      'Wait for it to finish or rerun the installer." >&2\nexit 1\n')
                    staged.chmod(0o700)
                    staged.replace(guard)
                installed = True
            if link.resolve() != guard:
                # Save the exact target, including relative links, before replacement.
                replace_link(backup, os.readlink(link))
                replace_link(link, guard)
        yield
    finally:
        # A declined prompt or failed preflight has not changed the host.
        if not (base / INSTALL_INCOMPLETE).exists():
            for link, backup in saved.items():
                if backup.is_symlink():
                    if link.is_symlink() and link.resolve() == guard:
                        replace_link(link, os.readlink(backup))
                    backup.unlink()
            if not any((bindir / name).resolve() == guard for name in ('jeap-agent-sandbox', 'enclave')):
                guard.unlink(missing_ok=True)


def legacy_launch_pending(roots, bindir):
    """Older launchers can be building an image before any container exists."""
    commands = {str(bindir / 'jeap-agent-sandbox')}
    runtimes = set()
    for root in roots:
        directory = root.resolve() / 'enclave'
        commands.update(str(directory / name) for name in ('native.py', 'jeap-agent-sandbox'))
        runtimes.add(str(directory / 'enclave-runtime'))
    for process in Path('/proc').iterdir():
        if not process.name.isdigit() or int(process.name) == os.getpid():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            executable = os.readlink(process / 'exe')
            if executable in runtimes:
                return True
            # The legacy shell entry point execs python3 native.py. Inspect
            # the script operand only, not files opened by editors or tools.
            interpreter = Path(executable).name
            if not (interpreter.startswith('python') or interpreter in ('sh', 'dash', 'bash')):
                continue
            args = os.fsdecode((process / 'cmdline').read_bytes()).split('\0')
            if len(args) > 1 and args[1] in commands:
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return False


def retire_legacy_root():
    """Remove the installation root used before 1.0 once the new one is active."""
    legacy = legacy_root()
    if legacy.is_dir() and not legacy.is_symlink():
        shutil.rmtree(legacy)
        try:
            legacy.parent.rmdir()
        except OSError:
            pass

def acquire_exclusive(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError('Close running sandbox sessions before installing.') from None


def confirm_sessions(lock, destination, question):
    """Let the operator use enclave ps/stop while waiting, including on startup updates."""
    def state():
        paths = [destination, destination / '.raw-enclave', destination.parent / INSTALL_INCOMPLETE]
        paths.extend(destination.glob('.*-background'))
        return {p: (info.st_ino, info.st_mtime_ns, info.st_size)
                for p in paths if p.exists() for info in [p.stat()]}

    before = state()
    fcntl.flock(lock, fcntl.LOCK_SH)
    confirm(question, False)
    acquire_exclusive(lock)
    if state() != before:
        raise ValueError('The installation or session state changed during confirmation. Rerun the installer.')


@contextmanager
def defer_startup_checks(startup, destination):
    """Resume the old launcher only when verification stopped before any changes."""
    try:
        yield
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        if not startup or (destination.parent / INSTALL_INCOMPLETE).exists():
            raise
        print(f'Sandbox update deferred. {error}', file=sys.stderr)
        raise SystemExit(75) from None


def main():
    parser = argparse.ArgumentParser(prog="./install", description=__doc__,
                                     epilog="Example: ./install --runtime /path/to/verified/enclave")
    parser.add_argument("--runtime", type=Path,
                        help="Use an explicitly supplied verified Enclave binary instead of the bundled/downloaded runtime")
    parser.add_argument("--yes", action="store_true", help="Approve required host changes and PATH setup; use DEFAULT unless preset options are supplied")
    parser.add_argument("--confirm-sessions-stopped", action="store_true",
                        help="Recover unavailable connections only after independently verifying all sessions ended")
    parser.add_argument("--skip-host-setup", action="store_true", help="Do not change system packages, AppArmor or UID/GID mappings (administrator-managed hosts)")
    parser.add_argument("--preset", nargs="+", action="extend",
                        help="External presets layered over DEFAULT (existing selection is preserved when omitted)")
    parser.add_argument("--preset-git", nargs=3, action="append", metavar=("REPOSITORY", "VERSION_OR_COMMIT", "PATH"),
                        help="Select a version tag (vX.Y.Z or sandbox-vX.Y.Z) or full commit for the preset and its features")
    parser.add_argument("--dev-profile", help="full (default), core, java-25, node-24, python-3.13 or comma-separated")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    require_platform()
    try:
        for values in args.preset_git or []:
            git_source(dict(zip(("git", "ref", "path"), values)))
        if args.runtime is not None:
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
    # The startup updater already holds this lock. Manual installs acquire it here.
    destination.parent.mkdir(parents=True, exist_ok=True)
    path = destination.parent / '.sessions.lock'
    inherited = os.environ.pop('JEAP_INSTALL_LOCK_FD', None)
    with (os.fdopen(int(inherited), 'a') if inherited else open_session_lock(path)) as lock:
        if not os.path.samestat(os.fstat(lock.fileno()), path.stat()):
            raise ValueError('Unexpected sandbox installation lock')
        if inherited:
            os.fchmod(lock.fileno(), 0o600)
        acquire_exclusive(lock)
        from release_updates import idle, untracked_sessions
        # Older launchers did not write detached session records. Probe their
        # current engines on upgrade, without requiring Podman on a first install.
        # Detached sessions can survive removal of the runtime binary.
        upgrading = any(root.is_dir() for root in roots)
        legacy = any((root / 'enclave').is_dir() for root in roots) and not (destination / 'enclave/release_updates.py').is_file()
        untracked = legacy or (upgrading and untracked_sessions(destination))
        confirmed = args.confirm_sessions_stopped
        guard = guard_legacy_commands(bindir, roots) if legacy else nullcontext()
        with guard, defer_startup_checks(bool(inherited), destination):
            if legacy and legacy_launch_pending(roots, bindir):
                raise ValueError('Stop pending sandbox launches and running sessions before upgrading.')
            if untracked and not confirmed:
                if args.yes:
                    raise ValueError('Verify all sessions on the previous installation have ended, '
                                     'stop pending launches, then pass --confirm-sessions-stopped with --yes.')
                confirm_sessions(lock, destination, 'Some sessions may be untracked. Have you stopped all '
                                 'pending launches and Enclave sessions on every Docker and Podman connection?')

            if upgrading:
                needs_confirmation = False

                def defer_for_confirmation():
                    nonlocal needs_confirmation
                    if untracked:  # Already confirmed above, without waiving recorded probes.
                        return True
                    needs_confirmation = True
                    return False

                try:
                    ready = idle(destination, confirmed_stopped=confirmed, untracked=untracked,
                                 confirm_remote=defer_for_confirmation)
                    if needs_confirmation and not args.yes:
                        confirm_sessions(lock, destination, 'Some engine targets cannot be uniquely identified. '
                                         'Have all sessions on the original hosts ended?')
                        ready = idle(destination, untracked=untracked, probe_current=True, confirm_remote=lambda: True)
                except (OSError, subprocess.SubprocessError):
                    ready = False
                if not ready:
                    raise ValueError('Close running sessions and restore unavailable connections. '
                                     'Use --confirm-sessions-stopped only after verifying all sessions ended.')
            if legacy and legacy_launch_pending(roots, bindir):
                raise ValueError('Stop pending sandbox launches and running sessions before upgrading.')
            # Select a verified installed runtime only after the last lock conversion.
            args.explicit_runtime = args.runtime is not None
            if args.runtime is None:
                args.runtime = obtain_runtime(source)
            else:
                validate_runtime(args.runtime)
            install_locked(source, destination, args, bindir, roots, lock, startup=bool(inherited))


def stage_launcher(source, staged):
    """Use the installer's interpreter even in shells with a different PATH."""
    script = (source / 'jeap-agent-sandbox').read_text().split('\n', 1)[1]
    script = script.replace('@LAUNCHER_GENERATION@', os.urandom(16).hex())
    python = sys.executable
    header = f'#!{python} -I\n'
    if len(os.fsencode(header)) <= 127 and not any(c.isspace() for c in python):
        staged.write_text(header + script)
    else:
        # Linux shebangs cannot quote spaces or accommodate long paths.
        code = 'import sys; sys.argv.pop(0); __file__ = sys.argv[0]\n' + script
        staged.write_text(f'#!/bin/sh\nexec {shlex.quote(python)} -I -c {shlex.quote(code)} "$0" "$@"\n')
    staged.chmod(0o755)


def check_saved_presets(root, runtime):
    from native import prepare_init
    from preset_extensions import validate_extensions
    plan = prepare_init(root, None, require_saved=True)
    if plan.settings.get('aws_sso') and os.environ.get('AWS_CONFIG_FILE'):
        selected = Path(os.environ['AWS_CONFIG_FILE']).expanduser()
        if not selected.is_file() or not os.access(selected, os.R_OK):
            raise ValueError('The selected AWS configuration is unavailable')
    validate_extensions(root, plan.settings['extensions'], runtime)
    return plan._replace(git_checked=True)


def install_locked(source, destination, args, bindir, roots, lock, *, startup=False):
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'enclave'
    if not startup:
        choose_preset(args, config)
        return apply_install(source, destination, args, bindir, roots, lock, config)
    from preset_extensions import stage_local_extensions
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        try:
            plan = check_saved_presets(config, args.runtime)
            staged = stage_local_extensions(plan.settings['extensions'], Path(tmp))
        except (ValueError, OSError, subprocess.SubprocessError):
            print('Update deferred. Check saved presets, development profile, proxy settings and feature access or update manually.', file=sys.stderr)
            raise SystemExit(75) from None
        return apply_install(source, destination, args, bindir, roots, lock, config, plan, staged)


def apply_install(source, destination, args, bindir, roots, lock, config, plan=None, staged_extensions=None):
    startup = plan is not None
    from install_container_tools import install as install_tools
    from nested_setup import needs_private_toolchain
    incomplete = destination.parent / INSTALL_INCOMPLETE

    def mark_incomplete():
        incomplete.touch()

    prepare_host(source, yes=args.yes, skip=args.skip_host_setup, before_changes=mark_incomplete, lock=lock)
    private = needs_private_toolchain()
    if private:
        # The isolated toolchain never migrates the user's existing Podman store.
        install_tools(before_changes=mark_incomplete)
    # The entry point and lock must remain available between the two tree renames.
    launcher = destination.parent / 'launcher'
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / 'launcher'
        stage_launcher(source, staged)
        # Keep the old bootstrap and legacy guards until all their replacement
        # modules are installed. A staging failure leaves recovery usable.
        install_files(source, args.runtime, destination, before_changes=mark_incomplete)
        staged.replace(launcher)
    runtime = destination / "enclave/enclave-runtime"
    bindir.mkdir(parents=True, exist_ok=True)
    links = {name: launcher for name in ('jeap-agent-sandbox', 'enclave')}
    foreign = {name for name in links if ((bindir / name).exists() or (bindir / name).is_symlink())
               and not owned_link(bindir / name, roots)}
    for name, target in links.items():
        link = bindir / name
        if name in foreign:
            # The launcher runs its own enclave-runtime; an existing Enclave installation stays in place.
            if name == 'enclave':
                (destination / '.raw-enclave').touch()
            print(f"Keeping your existing {link}; jeap-agent-sandbox uses its bundled runtime {runtime}.")
            continue
        if not link.is_symlink() or link.resolve() != target:
            replace_link(link, target)
    # Keep the venv path, even when its python executable is a symlink.
    (destination / '.python').write_text(sys.executable)
    if not private:
        system = shutil.which('podman')
        if system:
            (destination / '.system-podman').write_text(os.path.abspath(system))
    if args.explicit_runtime:
        (destination / '.explicit-runtime').touch()
    if args.skip_host_setup:
        (destination / '.skip-host-setup').touch()
    retire_legacy_root()
    # Only this internal init runs under the existing exclusive lock. Public
    # launcher commands, including init, acquire their own shared lock.
    if startup:
        from native import apply_init
        apply_init(plan, runtime, staged_extensions=staged_extensions)
    else:
        command = [sys.executable, str(destination / 'enclave/native.py'), 'init']
        if args.preset:
            command += ["--preset", *args.preset]
        for values in args.preset_git or []:
            command += ['--preset-git', *values]
        if args.dev_profile:
            command += ["--dev-profile", args.dev_profile]
        subprocess.run(command, check=True, pass_fds=(lock.fileno(),))

    (destination / '.config-root').write_text(str(config.resolve()))
    if not diagnose(runtime, require_fuse=False, local=True):
        raise ValueError('Launcher installed, but host setup is incomplete. Resolve the diagnostic above, verify with jeap-agent-sandbox doctor --local, then rerun the installer.')
    if not startup:
        configure_path(yes=args.yes)
    for name in links:
        (destination.parent / f'.pre-upgrade-{name}').unlink(missing_ok=True)
    incomplete.unlink(missing_ok=True)
    (destination.parent / '.upgrade-guard').unlink(missing_ok=True)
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
