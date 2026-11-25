# Reproduction and historical namespace experiments

This directory is not installed or included in release bundles.
The [standard feature](../../docs/nested-testcontainers.md) now uses
[`session.py`](../../sandbox/enclave/nested-podman/session.py), the persistent `jeap-agent-engine` profile and disjoint gateway/
engine IDs. The earlier experiments below remain historical evidence.

## Standard integration record (2026-11-25)

- Host: Ubuntu 22.04, Linux 6.8, x86-64. Private Podman 5.8.10 and Netavark 1.17.2.
- Both subordinate-ID files now provide 131,072 IDs. Engine and gateway ranges
  overlap only at the ordinary host-user identity, not at privileged service IDs.
- Lazy activation, a UID-1000 client without capabilities, normal
  PostgreSQLContainer/JDBC `SELECT 42`, dynamic port, PID view and cleanup passed.
- Two simultaneous supervisors completed independently. A hard-killed outer test
  container and its fixture gateway were removed, with no remaining test containers.
- The disjoint-ID fixture denied gateway firewall mutation and a request made as
  numeric UID 101 that would otherwise match a privileged gateway owner rule.
- The installed Enclave launcher completed the JDBC test with its real gateway
  and a prepared local Copilot integration image (`--no-rebuild`). No model login
  or interactive agent session was needed. All four adapter paths have unit tests.
- The installed launcher also passed HTTPS allow/deny checks from the agent and
  an inner Alpine container, using default DNS and no host-loopback exception.
- The persistent profile fixes the old nonfatal slirp read-only remount denial.
  Store-local file locks avoid cross-store shared-memory lock interference.

To test the actual supervisor with the offline fixture, add `--session-test` to
`premapped_probe.py --gateway-test --separate-ids`, provide the PostgreSQL/Java
artifacts described below, and use `--storage-driver overlay` when selecting an
existing overlay store. A stock image must include Python, Java, Podman and
iptables. The host must have loaded the standard profile. The fixture has no
external network, so this does not replace the real gateway HTTPS allow/deny test.

## Earlier mapped-namespace experiment


This separate, opt-in host probe demonstrates nested Podman inside a Docker
sandbox with `no-new-privileges`, seccomp filtering and enforcing AppArmor.
This earlier Docker probe is separate from the standard Podman integration above.

## Start with the explanation

For a plain-language walkthrough with architecture and startup diagrams, read
[The experiment explained](../../docs/nested-testcontainers.md#isolation-model).
It explains the host mapping step, what namespace-local root means, how the SQL
result reaches Java, and how the standard JDBC workflow works. This page
provides the measured results and exact reproduction commands.

## What was demonstrated in the earlier Docker experiment

On Linux 6.8, Docker 28.1.1 and the existing Copilot sandbox image containing
Podman 5.4.2, the following passed on 2026-11-25:

| Check | Result |
|---|---|
| Outer non-root process with zero effective/bounding capabilities | Pass |
| Host-assisted UID and GID mapping with 65,536 subordinate IDs each | Pass |
| Child user/mount namespaces, private tmpfs and file ownership as UID/GID 65534 | Pass |
| AppArmor denial of a tmpfs outside the approved test directory | Pass |
| seccomp denial of standalone `unshare(CLONE_NEWNET)` | Pass; the engine profile separately permits the OCI clone combination |
| Offline Alpine import and inner application process | Pass |
| Unmounted host sentinel and standard external engine sockets absent | Pass in outer/Alpine checks |
| PostgreSQL initialization, `SELECT 42` and shutdown | Pass through the inner Podman CLI |
| Testcontainers 1.21.4 lifecycle and `execInContainer` SQL through the private API | Pass |
| Published TCP ports, JDBC from the agent and gateway allow/deny rules | Not tested |

The test containers have **no external network**. Images and Java dependencies
come from local, read-only test artifacts. No image pull is enabled during a probe.

## How the mapping works

1. Docker starts a fixed Python probe as the invoking host user's numeric UID/GID,
   with `--cap-drop ALL`, `no-new-privileges`, private container namespaces and
   `--network none`. No host engine socket is mounted.
2. The probe creates a child user namespace and waits on stdin.
3. The host obtains the PID of its own disposable container and calls the existing
   `newuidmap`/`newgidmap` helpers. These use the caller's authorized `/etc/subuid`
   and `/etc/subgid` ranges. No subordinate-ID files are edited.
4. Only after mapping does the host release the probe. Namespace UID 0 maps to the
   invoking host user; IDs 1–65536 map to subordinate IDs.
5. The engine receives capabilities **inside that child user namespace**, not in
   the host user namespace. `no-new-privileges` and the outer filters stay active.
6. Podman uses a private VFS store and API socket inside the disposable outer
   container. Docker removes that container in a `finally` block, including on
   failed tests and handled interruptions.

The host helper runs before untrusted application code. This script accepts no
container-supplied mapping ranges or PIDs. It is not a production mapping broker.
The tested host's older mapping helpers require numeric PIDs; a production broker
needs stronger lifecycle/race handling, preferably descriptor-based mapping.

## Limitations of the earlier Docker experiment

- Inner containers bind the **outer sandbox's `/proc` read-only**. They do not get
  the host's `/proc`, but their process view does not match their private PID
  namespace. Inner containers are not isolated from the agent's process view.
  A fresh inner procfs is blocked by the kernel with the outer protected mounts.
- Inner `/sys` is an empty read-only tmpfs. Cgroups and kernel keyrings are disabled
  in the private engine. Existing outer cgroup/resource limits remain applicable.
- The Java test deliberately uses PostgreSQL's Unix socket via container exec.
  It does not validate the normal `PostgreSQLContainer` JDBC/published-port workflow.
- Ryuk and Testcontainers' generic startup checks are disabled for this offline
  probe. Container removal is checked explicitly; the disposable outer container
  bounds remaining processes and storage.
- The experiment uses Podman's internal `_CONTAINERS_*` namespace markers and
  depends on the tested version. Do not expose these as user-facing configuration.
- The profiles expand the kernel operations available inside the sandbox. The
  checks above are not a sandbox-escape audit or proof of complete isolation.
- Engine `setns` rules permit joining available inner namespaces for container
  exec. They do not make host namespace handles accessible. The engine's OCI
  clone rule includes a network namespace even though standalone network unshare
  remains denied; that negative check is not proof of egress enforcement.
- No VM, privileged container, outer `SYS_ADMIN`, host engine socket, or disabled
  seccomp/AppArmor profile is used. The Docker backend remains unchanged.

## Reproduce

Run as the normal host user from the repository root. Requirements are Docker,
Python, `newuidmap`/`newgidmap`, subordinate-ID ranges, a local Enclave image with
Python/Podman/crun, and the reviewed AppArmor profiles below. The image must be
compatible with the host UID/GID; the tested host and image use UID/GID 1000.

Obtain and review the matching upstream Docker seccomp baseline. The tested
baseline is [Moby v28.1.1 default.json](https://github.com/moby/moby/blob/v28.1.1/profiles/seccomp/default.json),
with SHA-256 `9c1025c88ccaa517b648da571961838744ea2137f176bfe6a48b21294cae9c76`.
The probe creates a temporary modified copy and never changes Docker's global defaults.
Other Docker versions and architectures require review; the clone argument
filters in this experiment target x86-64.

The AppArmor profiles are based on
[Moby's default profile](https://github.com/moby/moby/blob/v28.1.1/profiles/apparmor/template.go),
retaining its proc/sys restrictions. The engine profile additionally permits
mounts under the private engine tree, required root propagation/pivot operations,
and crun's temporary executable mount. They require one-time administrator loading:

```sh
sudo /usr/sbin/apparmor_parser -r research/nested-podman/apparmor.profile
sudo /usr/sbin/apparmor_parser -r research/nested-podman/apparmor-engine.profile
```

Use `-r` again after changing a profile. The files are policy data, not commands.
Loading a named profile does not select it for ordinary sandbox sessions.

Set paths for your existing local artifacts:

```sh
SANDBOX_IMAGE=enclave-copilot:custom-REPLACE-latest
SECCOMP_BASE=/absolute/path/to/reviewed-docker-default.json
```

The experiment is agent-independent; an existing Codex, Copilot, Claude Code or
OpenCode image with the required tools can be selected. No agent login is used.

First run the prerequisite test:

```sh
python3 research/nested-podman/namespace_probe.py \
  --image "$SANDBOX_IMAGE" --seccomp-base "$SECCOMP_BASE" \
  --apparmor jeap-nested-probe
```

Omit `--apparmor` to reproduce the `docker-default` mount denial (exit code 2).
The script never substitutes an unconfined profile when a named profile is missing.

Export already available local images, then run the application tests:

```sh
docker save -o /tmp/jeap-probe-alpine.tar alpine:3.24.1
docker save -o /tmp/jeap-probe-postgres.tar postgres:17-alpine
python3 research/nested-podman/namespace_probe.py \
  --image "$SANDBOX_IMAGE" --seccomp-base "$SECCOMP_BASE" \
  --apparmor jeap-nested-engine-probe --engine \
  --archive /tmp/jeap-probe-alpine.tar \
  --postgres-archive /tmp/jeap-probe-postgres.tar
```

For Testcontainers, first prepare the Java test and its dependencies outside the
sandbox. This uses the smoke project's existing Maven cache in offline mode and
requires `mvn` and a JDK supporting `--release 17`. An empty/new output directory
is required. No Maven settings, credentials or complete host cache are mounted.

```sh
python3 research/nested-podman/prepare_java.py /tmp/jeap-probe-java
python3 research/nested-podman/namespace_probe.py \
  --image "$SANDBOX_IMAGE" --seccomp-base "$SECCOMP_BASE" \
  --apparmor jeap-nested-engine-probe --engine \
  --archive /tmp/jeap-probe-alpine.tar \
  --postgres-archive /tmp/jeap-probe-postgres.tar \
  --java-probe-dir /tmp/jeap-probe-java
```

Expected success markers include `INNER_CONTAINER_OK`, `POSTGRES_SELECT_42_OK`
and `TESTCONTAINERS_POSTGRES_SELECT_42_OK`. All process operations have timeouts.
Do not treat a successful prerequisite test as an application/egress test.

## Cleanup and next integration steps

The probe removes its outer container, private engine store and temporary host
seccomp file. Exported image archives, prepared Java files and redirected logs are
explicit test artifacts in `/tmp`; remove them when no longer needed.
Loaded AppArmor profiles remain until unloaded or the host restarts. After all
probe containers have stopped, remove only these named experimental profiles with:

```sh
sudo /usr/sbin/apparmor_parser -R research/nested-podman/apparmor-engine.profile
sudo /usr/sbin/apparmor_parser -R research/nested-podman/apparmor.profile
```

The newer premapped probe below resolves the proc/PID mismatch and validates
published ports and JDBC. The standard integration and its gateway/lifecycle validation are recorded above.

## Premapped outer-container probe

`premapped_probe.py` tests the next integration candidate: rootless Podman creates
the outer user namespace before setting up protected mounts. Inner containers use
fresh procfs and normal sysfs. The Java test is a stock `PostgreSQLContainer` using
a dynamic published port and JDBC; it does not override container mounts or use
exec as a substitute for JDBC.

The ordinary launcher now enables the standard feature for all four agents; see the [current diagram and validation status](../../docs/nested-testcontainers.md#scope-and-validation).

Additional prerequisites: rootless host Podman, `/dev/net/tun`, `/usr/bin/aa-exec`,
and the updated engine AppArmor profile. The tested host uses Podman 3.4.4 and
Linux 6.8 on x86-64. `aa-exec` selects the enforcing profile before Python runs
because this host Podman cannot select it directly. Missing enforcement fails
closed. Namespace-local `SYS_ADMIN`, `NET_ADMIN` and `SYS_PTRACE` are available
to the fixed engine probe. The Java client runs as UID 1000 with zero effective
and bounding capabilities, while engine storage remains directly inaccessible.
The private engine API remains trusted session authority; this split is not a
tenant security boundary.

Prepare a **dedicated** temporary VFS store, using a flat filesystem export of an
already available sandbox image. Flattening avoids duplicating every large image
layer in VFS storage. It drops image metadata; the probe sets its entrypoint
explicitly. Allow several GB for the image and one disposable writable copy.
Never substitute your normal Podman store in cleanup commands.

```sh
PROBE_ROOT=$(mktemp -d /tmp/jeap-premapped-outer.XXXXXX)
EXPORT_CONTAINER=$(docker create "$SANDBOX_IMAGE")
docker export "$EXPORT_CONTAINER" | podman --root "$PROBE_ROOT/store" \
  --runroot "$PROBE_ROOT/run" --storage-driver vfs import - localhost/jeap-premapped-probe:local
docker rm "$EXPORT_CONTAINER"
python3 research/nested-podman/premapped_probe.py \
  --store "$PROBE_ROOT/store" --runroot "$PROBE_ROOT/run" \
  --image localhost/jeap-premapped-probe:local --seccomp-base "$SECCOMP_BASE" \
  --archive /tmp/jeap-probe-alpine.tar \
  --postgres-archive /tmp/jeap-probe-postgres.tar \
  --java-probe-dir /tmp/jeap-probe-java
```

Prepare the Java directory using `prepare_java.py` above; it compiles both probes.
The outer test still has `--network=none`; TUN permits inner virtual networking,
not access to the host network namespace. The seccomp generator strips baseline
capability-conditioned exceptions before adding exact namespace operations.
Modern mount APIs are enabled and an actual denied `move_mount` is checked.

The probe removes its disposable container on success, failure or handled
interruption. It retains the imported outer image for reruns. After testing:

```sh
podman --root "$PROBE_ROOT/store" --runroot "$PROBE_ROOT/run" \
  --storage-driver vfs system reset --force
```

The full probe passed on 2026-11-25, including with the unprivileged Java client:
`INNER_PID_VIEW_OK`, `POSTGRES_SELECT_42_OK`, `PASS denied modern move_mount`,
`TESTCONTAINERS_JDBC_SELECT_42_OK`, `POSTGRES_PID_VIEW_OK` and an empty private
container store. The unprivileged run used dynamically allocated port 38117;
ports vary between runs. The host confirmed that no probe container remained.

At this earlier stage, gateway enforcement and session lifecycle validation were
still outstanding. Those checks are recorded in the standard integration above.
Ryuk and generic Testcontainers startup checks remain disabled for the probe.
An IPv6 sysctl warning persists; only the tested IPv4 loopback JDBC path is proven.

In the historical experimental profile, the final read-only remount was denied in the
kernel audit (the existing `fstype=tmpfs` remount rule does not match). The helper
treats it as nonfatal, so it does not block JDBC; resolve this hardening detail
before production integration. The standard profile now includes the corrected rule.
