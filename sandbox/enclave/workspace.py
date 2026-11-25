"""Committed snapshots with a separate, trusted index for patch export."""
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile

from config_io import state_root

LFS_POINTER = b"version https://git-lfs.github.com/spec/v1\n"


def snapshot(repository, destination):
    """Export committed HEAD only. Never copy host Git config, hooks or credentials."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    head = subprocess.run(["git", "-C", str(repository), "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
                          env=environment, stdout=subprocess.PIPE)
    if head.returncode:
        raise ValueError("Snapshot mode needs a commit; commit at least once or use --mount-workspace")
    commit = head.stdout.decode().strip()
    tree = subprocess.run(["git", "-C", str(repository), "ls-tree", "-r", "-z", commit],
                          env=environment, check=True, stdout=subprocess.PIPE).stdout
    if any(entry.startswith(b"160000 ") for entry in tree.split(b"\0")):
        raise ValueError("Snapshot mode does not support submodules; use an empty workspace and clone explicitly")
    entries = []
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        path = PurePosixPath(os.fsdecode(name))
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
            raise ValueError("Unsafe snapshot path")
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("Snapshot mode does not support symlinks or special files: " + str(path))
        entries.append((path, mode, oid))
    # Read raw blobs in one process: archive attributes and checkout filters must not alter HEAD.
    lfs_pointers = []
    with subprocess.Popen(["git", "-C", str(repository), "cat-file", "--batch"], env=environment,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as batch:
        try:
            for path, mode, oid in entries:
                batch.stdin.write(oid + b"\n")
                batch.stdin.flush()
                header = batch.stdout.readline().split()
                if len(header) != 3 or header[0] != oid or header[1] != b"blob":
                    raise ValueError("Cannot read snapshot blob: " + str(path))
                remaining = int(header[2])
                target = destination.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    first = True
                    while remaining:
                        block = batch.stdout.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise ValueError("Truncated snapshot blob: " + str(path))
                        if first and block.startswith(LFS_POINTER):
                            lfs_pointers.append(str(path))
                        first = False
                        output.write(block)
                        remaining -= len(block)
                if batch.stdout.read(1) != b"\n":
                    raise ValueError("Cannot read snapshot blob: " + str(path))
                target.chmod(0o755 if mode == b"100755" else 0o644)
        except BaseException:
            batch.kill()  # A partly read blob would otherwise block the pipe.
            raise
        finally:
            batch.stdin.close()
    if batch.returncode:
        raise subprocess.CalledProcessError(batch.returncode, "git cat-file --batch")
    if lfs_pointers:
        print(f"Warning: {len(lfs_pointers)} Git LFS file(s) are exported as pointer files, e.g. "
              f"{lfs_pointers[0]}. Use --mount-workspace when the agent needs their content.",
              file=sys.stderr, flush=True)


def initialize_snapshot_git(workspace, executable, environment):
    """Index raw snapshot blobs, then let isolated Git materialize worktree attributes."""
    def git(*args, **kwargs):
        return subprocess.run([str(executable), "-c", "core.hooksPath=/dev/null", *args],
                              cwd=workspace, env=environment, check=True, **kwargs)

    # Capture paths before creating .git. Snapshot mode contains regular files only.
    paths = [path for path in workspace.rglob("*") if path.is_file()]
    git("-c", "init.templateDir=", "init", "-q")
    names = [path.relative_to(workspace).as_posix() for path in paths]
    # --stdin-paths unquotes and strips lines; hash the rare names it would alter one by one.
    simple = [name for name in names if "\n" not in name and not name.startswith('"') and not name.endswith("\r")]
    oids = dict(zip(simple, git("hash-object", "-w", "--no-filters", "--stdin-paths",
                                input=os.fsencode("".join(name + "\n" for name in simple)),
                                stdout=subprocess.PIPE).stdout.decode("ascii").split()))
    for name in names:
        if name not in oids:
            oids[name] = git("hash-object", "-w", "--no-filters", "--", name,
                             stdout=subprocess.PIPE).stdout.decode("ascii").strip()
    index = b"".join(b"%s %s\t%s\0" % (b"100755" if path.stat().st_mode & 0o111 else b"100644",
                                       oids[name].encode("ascii"), os.fsencode(name))
                     for path, name in zip(paths, names))
    git("update-index", "-z", "--index-info", input=index)
    # This repository has no host filters/configuration. Git handles encodings,
    # BOMs and line endings using only the committed .gitattributes files.
    checkout = git("checkout-index", "--all", "--force", stderr=subprocess.PIPE)
    # Git can report encoding failures on stderr while returning success and
    # leaving raw bytes in place. Fail closed on checkout diagnostics.
    if checkout.stderr:
        raise ValueError("Cannot materialize snapshot: " + checkout.stderr.decode("utf-8", errors="replace").strip())
    git("-c", "user.name=Sandbox", "-c", "user.email=sandbox@localhost",
        "commit", "-q", "--allow-empty", "-m", "Sandbox baseline")


def git_environment(home):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C")
    return env


def create_workspace(source, runtime_instructions=False):
    sessions = state_root() / "sessions"
    sessions.mkdir(exist_ok=True, mode=0o700)
    session = Path(tempfile.mkdtemp(prefix="jeap-agent-session-", dir=sessions))
    try:
        return populate_session(session, source, runtime_instructions)
    except BaseException:
        # Do not leave partial snapshots behind, e.g. for unsupported submodules.
        shutil.rmtree(session, ignore_errors=True)
        raise


def populate_session(session, source, runtime_instructions):
    workspace = session / "workspace"
    workspace.mkdir()
    control = session / "control"
    control.mkdir(mode=0o700)
    env = git_environment(control)
    probe = subprocess.run(["git", "-C", str(source), "rev-parse", "--show-toplevel"],
                           env=env, capture_output=True, text=True)
    if probe.returncode == 0:
        repository = Path(probe.stdout.rstrip("\n"))
        snapshot(repository, workspace)
    elif not probe.stderr.startswith("fatal: not a git repository"):
        raise ValueError(probe.stderr.strip())
    if runtime_instructions:
        from agent_instructions import prepare
        prepare(workspace, control)
    initialize_snapshot_git(workspace, "git", env)
    shutil.copytree(workspace / ".git", control / "git")
    return workspace, control


def export_changes(workspace, control):
    # Never consult the agent-writable .git configuration, hooks or index.
    command = ["git", "--git-dir=" + str(control / "git"), "--work-tree=" + str(workspace),
               "-c", "core.hooksPath=/dev/null"]
    env = git_environment(control)
    subprocess.run([*command, "-c", "advice.addEmbeddedRepo=false", "add", "-A", "--", "."],
                   cwd=workspace, env=env, check=True)
    staged = subprocess.run([*command, "ls-files", "--stage", "-z", "--", "."], cwd=workspace, env=env,
                            check=True, capture_output=True).stdout
    nested = [entry.split(b"\t", 1)[1].decode("utf-8", "replace")
              for entry in staged.split(b"\0") if entry.startswith(b"160000 ")]
    if nested:
        # Git records nested repositories as commit pointers; their files are not in the patch.
        print("Warning: nested Git repositories are exported only as commit pointers, without their files: "
              + ", ".join(nested) + ". Use --mount-workspace to keep such repositories.",
              file=sys.stderr, flush=True)
    destination = control.parent / "changes.patch"
    with destination.open("wb") as output:
        subprocess.run([*command, "diff", "--cached", "--no-ext-diff", "--no-textconv",
                        "--binary", "HEAD", "--", "."], cwd=workspace, env=env,
                       stdout=output, check=True)
    return destination
