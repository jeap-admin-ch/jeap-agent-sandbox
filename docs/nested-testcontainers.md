# Podman architecture, isolation and Testcontainers

Each standard Codex, Copilot, Claude Code or OpenCode session has a private
Podman engine for container tests. The deployment is **Podman-in-Podman**: both
engines are rootless relative to the Linux execution host. “Docker-compatible”
describes the inner API protocol; it does not mean a Docker daemon is involved.

[Overview](sandbox.md) · [Installation and daily use](sandbox-howto.md) ·
[Launcher architecture](sandbox-architecture.md) · [Configuration](enclave.md)

- [Architecture diagram](#architecture)
- [What the agent can access and what risks remain](#access-and-risk)
- [Run container tests](#use-it)
- [Prepare the host](#one-time-installation)
- [Technical isolation and lifecycle](#isolation-model)
- [Scope, validation and sources](#scope-and-validation)

## Architecture

Host Podman starts two sibling containers: the **session** runs the agent and
private test engine; the **gateway** controls outbound access and holds managed
service tokens. The inner engine starts on the first API request and is discarded
at session end. All containers share the execution host's Linux kernel. Enclave
is a logical isolation boundary, not another VM or kernel.

```mermaid
%%{init: {"theme":"base","themeVariables":{"darkMode":false,"background":"#ffffff","primaryColor":"#eff6ff","primaryTextColor":"#000000","primaryBorderColor":"#2563eb","secondaryColor":"#ede9fe","secondaryTextColor":"#000000","tertiaryColor":"#f1f5f9","tertiaryTextColor":"#000000","textColor":"#000000","lineColor":"#64748b","clusterBkg":"#f1f5f9","clusterBorder":"#64748b","edgeLabelBackground":"#ffffff","actorBkg":"#eff6ff","actorBorder":"#2563eb","actorTextColor":"#000000","signalColor":"#64748b","signalTextColor":"#000000","labelBoxBkgColor":"#ffffff","labelTextColor":"#000000","noteBkgColor":"#fef3c7","noteTextColor":"#000000"}}}%%
flowchart TB
    subgraph VM["Linux VM / Container Host"]
        subgraph HOST["Host environment"]
            L["jEAP Agent Sandbox Launcher"] --> HP["Outer Podman · rootless"]
            HP --- HS[("Host container store")]
            WS[("Workspace / cache")]
            AUTH[("Optional agent login / AWS credential stores")]
            TOKENS[("Host service-token sources")]
        end
        subgraph ENC["Enclave isolation boundary · per session"]
            subgraph SC["Session container · Enclave image · User Namespace A"]
                SUP["Trusted supervisor · namespace root"]
                AG["AI agent · host UID/GID · zero capabilities"]
                CS["client.sock · Docker-compatible API"]
                RS["runtime/api.sock · private"]
                ENG["Inner Podman · rootless · same User NS A"]
                STORE[("Private Overlay store")]
                NAT["slirp4netns · user-space NAT"]
                SEC["AppArmor · Seccomp · NoNewPrivs · restricted capabilities"]
                SUP -->|Starts unprivileged| AG
                SUP -.->|Starts on demand| ENG
                AG -->|Testcontainers API| CS
                CS -->|Supervisor byte relay| RS
                RS --> ENG
                ENG --- STORE
                SEC -.-> SUP
                subgraph TC["Nested test containers 0..n · same User NS A"]
                    TNS["Per container: own PID / Mount / IPC / UTS / Network NS"]
                    APP["PostgreSQL / other test service"]
                    TNS --- APP
                end
                ENG -->|Creates| TC
                AG -->|Local published port| APP
                APP --> NAT
            end
            subgraph GW["Gateway container · Enclave image · User Namespace B"]
                FW["Firewall"]
                PROXY["DNS / Proxy"]
                CA["Gateway CA"]
                CREDS[("Real service tokens · gateway-held")]
                INJECT["Replace credential placeholders for matching destinations"]
                CREDS --> INJECT
                INJECT --> PROXY
                FW --> PROXY
            end
            NET["Shared Network Namespace N · owned by B"]
            AG -->|Requests with service-token placeholders| NET
            ENG -->|Image pulls| NET
            NAT --> NET
            NET --> FW
            GW -.->|Owns N| NET
        end
        HP -->|Starts| SC
        HP -->|Starts| GW
        WS <-->|Explicit bind mounts| AG
        AUTH <-.->|Optional credential mounts / auth stores| AG
        TOKENS -->|Enclave credential provisioning| CREDS
        ENG --x|No host API access| HP
        ENG --x|No shared store| HS
        K["Shared Linux VM kernel · enforces isolation"]
    end
    PROXY -->|Allowed domains only| EXT["External services · allowed registries / APIs"]
    style VM fill:#f1f5f9,stroke:#475569,stroke-width:2px,color:#000000
    style HOST fill:#e2e8f0,stroke:#64748b,color:#000000
    style ENC fill:#eff6ff,stroke:#2563eb,stroke-width:3px,stroke-dasharray:8 4,color:#000000
    style SC fill:#ede9fe,stroke:#7c3aed,stroke-width:2px,color:#000000
    style GW fill:#ffedd5,stroke:#d97706,stroke-width:2px,color:#000000
    style TC fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#000000
    style NET fill:#ccfbf1,stroke:#0d9488,color:#000000
    style K fill:#cbd5e1,stroke:#1e293b,color:#000000
    style SEC fill:#fef3c7,stroke:#d97706,color:#000000
    classDef default fill:#dbeafe,stroke:#475569,color:#000000
    classDef session fill:#ddd6fe,stroke:#7c3aed,color:#000000
    classDef gateway fill:#fed7aa,stroke:#d97706,color:#000000
    classDef test fill:#bbf7d0,stroke:#16a34a,color:#000000
    classDef host fill:#e2e8f0,stroke:#64748b,color:#000000
    class SUP,AG,CS,RS,ENG,STORE,NAT session
    class FW,PROXY,CA,CREDS,INJECT gateway
    class TNS,APP test
    class L,HP,HS,WS,AUTH,TOKENS host
```

| Colour | Meaning |
|---|---|
| Grey | Linux VM and host environment |
| Dashed blue | Enclave isolation boundary |
| Purple | Session container and user namespace A |
| Orange | Gateway container and user namespace B |
| Teal | Shared network namespace N, owned by B |
| Green | Nested test containers and their additional namespaces |
| Yellow | Session security controls |

## Access and risk

The following boundaries describe the standard configuration. They do not grant
the agent general host access or unrestricted internet access.

| Resource | What the agent can do | Boundary and remaining risk |
|---|---|---|
| External services | Reach destinations allowed by gateway policy, including from test containers | Arbitrary destinations are blocked. An allowed service may still accept uploads or writes: a domain allowlist does not prevent sending readable sensitive data to that service. |
| Containers | Create test containers through the session's private Podman API | No host Docker/Podman socket or host engine store is exposed. The API controls inner containers and their visible mounts, not the host engine. |
| Host files | Read exposed files permitted by its mapped identity; modify them through writable mounts | Paths not exposed to the session are not made available by the private API. Writable workspace/cache mounts can affect host data. |
| Gateway service tokens | Send requests containing placeholders; the gateway substitutes real tokens for matching destinations | The gateway holds the real values. Permitted service operations still have the authority granted by those tokens. |
| Agent logins and AWS credentials | Use credentials exposed by configured auth stores or mounts | These can be readable by the agent and are separate from gateway-held tokens. Only expose credentials needed for the session. |
| CPU, RAM and disk | Run agent tools and test workloads | These can exhaust resources. Configure limits on the outer session; nested cgroups are disabled. |
| FUSE device | Open the exposed `/dev/fuse` when device permissions allow | The agent shares the device with the supervisor. Mount operations remain subject to kernel capability checks, AppArmor and seccomp. |
| Linux kernel | Use the syscalls permitted by the security profiles | A reachable kernel or runtime vulnerability could break container isolation. Rootless operation, AppArmor and seccomp reduce exposure; a dedicated VM adds a separate virtualization boundary to the physical host. |

“Optional credential mounts” in the diagram means configuration-dependent.
Enabled integrations may manage agent-login or AWS auth stores automatically;
a separate manual mount is not always required. Gateway-managed Bitbucket,
Jira, Confluence and GitHub tokens follow the placeholder path instead. See
[Authentication and persistence](sandbox-architecture.md#authentication-and-persistence)
for the storage mechanisms.

The **whole Enclave session** is the security boundary. The private API relays
requests without filtering them and is not a boundary between mutually untrusted
tenants. A kernel escape would violate the intended isolation; it is not a
regular capability to start host containers or access arbitrary host paths.

## Use it

Start any agent normally:

```sh
jeap-agent-sandbox codex
jeap-agent-sandbox copilot
jeap-agent-sandbox claude
jeap-agent-sandbox opencode
```

Inside the session, run your project's usual tests, such as `mvn test` or
`./gradlew test`. `DOCKER_HOST` already points to the session's private socket;
there is no extra feature flag or host Docker socket to configure.
The image includes Debian's Docker CLI and Compose plugin. The tested Spring Boot
stack pulled its images and created its containers, then failed during network
setup. See [Scope and validation](#scope-and-validation).

For diagnostics or the bundled PostgreSQL test:

```sh
jeap-testcontainers doctor
jeap-testcontainers smoke --image YOUR_ALLOWED_REGISTRY/postgres:17-alpine
```

Image registries and their authentication/CDN endpoints must be allowed by the
selected network policy. `DEFAULT` includes public Docker Hub endpoints. Internal
registries are configured by an external organization preset; organization-specific registry settings
and examples belong in that preset's documentation.
Never substitute a missing image by retagging another one; report the pull failure.
Inner HTTPS clients must trust the gateway CA: mount the session CA bundle
read-only when needed. Do not disable TLS verification.

### Legacy backend

`--without-testcontainers --backend docker` explicitly selects the legacy Docker
path. It has no nested engine. Existing running Docker sessions can still be
managed using that explicit backend. Raw `enclave` commands bypass this starter's
session adapter; use `jeap-agent-sandbox` for the standard feature.

## One-time installation

Use the guided installer or `./install` from a source checkout. A compatible
host installation needs rootless Podman 5+, Netavark 1.7+, x86-64 Linux,
`newuidmap`/`newgidmap`, `slirp4netns`, `iptables`, AppArmor and `/dev/net/tun`.
Container tests additionally need read and write access to `/dev/fuse`; the
installer completes without it, and `jeap-agent-sandbox doctor` reports it.
If a compatible Podman installation is unavailable, the installer provisions a
pinned private toolchain under `~/.local/lib/jeap-agent-sandbox/container-tools/`.
It uses its own image/container store and does not migrate the system Podman store.

The portable toolchain is the community-maintained `mgoltzsche/podman-static`
release **5.8.10**, with Netavark **1.17.2**. Its archive hash is pinned in
`install_container_tools.py`, after verification against the publisher's release
signature. The Ubuntu/Docker packages and system `podman` command are unchanged.

The guided installer offers host preparation. For administrator-managed hosts,
these commands provide the same setup manually from the repository root:

```sh
# Preview the exact ID allocation and profile installation:
python3 sandbox/enclave/setup_host.py --user "$USER"
# Apply that setup with host administrator rights:
sudo python3 sandbox/enclave/setup_host.py --user "$USER" --apply
```

The setup preserves existing mappings, allocates additional free subordinate IDs
when needed, and installs `jeap-agent-engine` under `/etc/apparmor.d/` so it loads
on reboot. Both UID and GID mappings need at least 131,072 subordinate IDs. If
Podman was already running with smaller mappings, stop sandbox sessions and run
`~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman system migrate` before
restarting. Do not run a global `system reset` on your existing Podman store.

Missing prerequisites stop startup with an actionable error. There is no fallback
to privileged containers or disabled seccomp/AppArmor.

## Isolation model

### Namespaces and identities

Session user namespace **A** and gateway user namespace **B** have disjoint
subordinate ID ranges, but both map the ordinary host-user identity. The inner
engine and its test containers share A. Each test container gets additional
PID, mount, IPC, UTS and network namespaces. Sharing a namespace is a relationship
between processes, not another container.

| Component | User namespace | PID, mount, IPC, UTS | Network namespace |
|---|---|---|---|
| Gateway container | B | Outer gateway context | N, owned by B |
| Session container | A | Outer session context | N, joined from gateway |
| Supervisor / agent / inner engine | A | Session context | N |
| Each test container | A (shared) | Additional nested namespaces | Private namespace, connected via slirp4netns |

The table does not enumerate or independently verify each outer PID, mount, IPC
and UTS runtime setting.

### Why the gateway remains in control

The session shares the gateway's network namespace. Inner containers use
`slirp4netns`, a user-space NAT in the session, so their traffic also leaves
through that namespace and the gateway's rules. Host loopback is not enabled.

The gateway runs in its own user namespace with **disjoint** subordinate range B.
Starting from the rootless Podman namespace (`0` = host user, `1…` = subordinate
IDs):

| Container | Inside UID | Maps to |
|---|---|---|
| Agent session (range A) | Host user's UID | Host user |
| | All others | Subordinate IDs `1…65536` |
| Gateway (range B) | Host user's UID | Host user |
| | All others | Subordinate IDs `65537…131072` |

The network namespace belongs to the gateway's user namespace, so the session's
`NET_ADMIN` cannot change its firewall; the `iptables -S` check enforces this.
The gateway's owner-based rules match the host UIDs of its DNS and proxy users.
These IDs are in range B, so neither the engine nor an inner container can
create a process with those identities and bypass the rules. `setup_host.py`
allocates both ranges without changing other accounts' mappings.

### Security controls

| Control | Enforcement |
|---|---|
| Rootless UID/GID mapping | Namespace root maps to an unprivileged subordinate host ID. The agent keeps the host UID/GID for mounted file ownership. |
| Capabilities | The supervisor has a fixed namespace-local allowlist; the agent has empty effective and bounding sets. These capabilities do not grant host or gateway-network authority. |
| AppArmor | `jeap-agent-engine` restricts mounts and `pivot_root` to the private engine tree plus required runtime operations, and protects sensitive kernel interfaces. |
| Seccomp | The session filter allows `chroot` based on the container capabilities at filter creation. The agent inherits that filter, but the kernel requires `CAP_SYS_CHROOT` for the call to succeed. `clone3` is blocked. |
| No new privileges | `no-new-privileges` prevents gaining privileges through exec, including setuid binaries. |
| Mounts | Only selected host paths are exposed. The trusted supervisor script is mounted read-only. |
| Engine separation | No host engine sockets are mounted. Inherited engine variables are cleared, `--remote=false` is forced, and the inner engine uses its own Overlay store. |

Missing prerequisites abort startup. Privileged sessions and conflicting
AppArmor/seccomp profiles are rejected. The runner also refuses to run if
`/var/run/docker.sock` or `/run/podman/podman.sock` exists in the session.

### Supervisor and engine lifecycle

The supervisor is
[`nested-podman/session.py`](../sandbox/enclave/nested-podman/session.py). The
host launcher bind-mounts it **read-only** from the installed runtime to
`/run/jeap-session.py`, so neither the image nor the agent can modify it.
[`nested_setup.py`](../sandbox/enclave/nested_setup.py) rewrites the
`podman run` command of every agent session (never the gateway's) as follows:

| Setting | Value | Effect |
|---|---|---|
| `--uidmap`/`--gidmap` | Host user → same UID; all other IDs → subordinate range A | Namespace root is an unprivileged host subordinate ID |
| `--user` | `0:0` | Supervisor is root **only inside** the session user namespace |
| `--cap-drop=ALL --cap-add=…` | Fixed list (`SYS_ADMIN`, `NET_ADMIN`, `SETUID`, …) | Capabilities apply only to objects owned by the session user namespace |
| `--security-opt` | `no-new-privileges`, `seccomp=nested-podman/seccomp.json` | No privilege gain via setuid binaries; only listed syscalls are allowed |
| `--entrypoint` | `aa-exec -p jeap-agent-engine` | AppArmor profile is enforced before the supervisor runs |
| `--network` | `container:<gateway>` (required) | All traffic uses the gateway's network namespace |
| `--privileged`, other AppArmor/seccomp profiles | Rejected | No silent weakening |

On startup, the supervisor refuses to continue unless it is namespace root,
`NoNewPrivs=1`, `Seccomp=2` (filter mode) and the AppArmor profile
`jeap-agent-engine` is enforcing. It then runs `iptables -S`: this command must
**fail**. Success would mean that the session can read the gateway firewall, and
the session is aborted.

The supervisor then:

1. Creates `/tmp/jeap-nested-engine` itself. The creation fails if the directory
   already exists, so stale or agent-prepared state is never reused. The top-level
   directory is `0711` so the agent can reach `client.sock`;
   private engine subdirectories are `0700` and owned by namespace root.
2. Opens `client.sock`, owned by the agent UID with mode `0600`. This is the only
   engine entry point visible to the agent.
3. Starts the agent by re-executing itself with `--client`. Before `exec`, it
   removes every capability from the bounding set (`PR_CAPBSET_DROP`), clears
   supplementary groups, switches to the host user's UID/GID and verifies
   `CapEff=0`, `CapBnd=0` and `NoNewPrivs=1`. `podman exec` sessions use the
   same path.
4. On the first API connection, runs `podman info` and checks for rootless mode,
   the expected `graphRoot` and the Overlay driver. Only then does it start
   `podman system service` on `runtime/api.sock` (not reachable by the agent) and
   relay the raw byte stream between both sockets.
5. On exit, closes the listener and all connections, stops the engine, runs
   `podman system reset --force` on the private store only and removes the
   socket.

The supervisor therefore manages the lifecycle. It performs no request filtering:
anyone who can use `client.sock` controls this session's inner containers.

Ryuk, container reuse and Testcontainers' generic startup checks are disabled.
The supervisor performs engine checks and cleanup; the private Overlay store is not
reused. A hard kill of the outer session terminates its inner PID namespace.
Native Enclave supervises the gateway lifecycle.

## Storage and diagnostics

For image extraction, Podman 5.4 can fall back from `pivot_root` to `chroot`.
The seccomp profile permits that syscall for the existing `CAP_SYS_CHROOT`
capability. The agent starts with an empty capability bounding set.

Each standard session uses Podman's `overlay` driver with
`/usr/bin/fuse-overlayfs`. Image layers store their own changes, and each
container adds a writable layer. The host must expose a readable and writable
`/dev/fuse`. Run `jeap-agent-sandbox <agent> --rebuild` on the host to update older images. The host diagnostic checks launcher access. The supervisor opens
the device for reading and writing inside the session before starting the API. An unavailable
helper or a failed mount stops the private engine operation. If the device or
the helper is missing, the engine answers every Docker API request with that
cause, and the in-session diagnostics report it. There is no automatic retry
with VFS.

Inside the session, inspect the running engine:

```sh
podman --remote --url "$DOCKER_HOST" info --format '{{.Store.GraphDriverName}} {{.Store.GraphOptions}}'
```

On the host, use the sandbox's Podman and the session container ID to include
files owned by subordinate IDs. The paths below apply to the default private
toolchain. With a compatible system Podman, set `sandbox_podman` to the binary
that `jeap-agent-sandbox doctor` prints after `Podman:`, and pass the store that
`"$sandbox_podman" info --format '{{.Store.GraphRoot}}'` reports to `df`.
The `session_id` lookup expects exactly one running session; with several, pick
the ID of the session under test from
`"$sandbox_podman" ps --filter label=jeap.private-engine=1`. Run the `df` and
`system df` commands before the test and repeat them during and after it.
Measure the private store after engine activation and before closing the
session:

```sh
sandbox_podman=~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman
session_id=$("$sandbox_podman" ps -q --filter label=jeap.private-engine=1)
df -h ~/.local/lib/jeap-agent-sandbox/container-tools/storage
"$sandbox_podman" system df
"$sandbox_podman" exec --user 0 "$session_id" du -sx -B1 /tmp/jeap-nested-engine/store
```

On the reference VM, pulling the same linux/amd64 PostgreSQL 17 Alpine image
(manifest digest `sha256:69bacad2d537e24ac7f3e54cf875c3f0c2e8a985a40db3f63d27ab777748cd67`)
in fresh sessions used 1,631,150,080 bytes with VFS and 319,320,064 bytes with
Overlay. This saved 1,311,830,016 bytes (80.4%) for this image. To reproduce,
pull the digest into empty sessions on the previous and updated launchers and
measure the private graph root with the command above.

A separate Spring Boot Compose run with PostgreSQL 19.0, Confluent Kafka 8.4.1
and Schema Registry 8.4.1 occupied 1,554,071,552 bytes after the three images
were pulled and five containers created. This measures startup storage only;
the run did not complete (see [Scope and validation](#scope-and-validation)).
The bundled PostgreSQL smoke test passed.

The byte count is allocated storage. `df` also includes concurrent VM writes,
outer sandbox images and build caches. See the [outer image cleanup instructions](sandbox-howto.md#inspect-and-reclaim-image-storage)
to reclaim unused build images.

## Scope and validation

The reviewed syscall profile currently targets x86-64. Nested cgroups and kernel
keyrings are disabled; resource limits belong to the outer session. IPv4 local
published ports are validated. IPv6 and arbitrary privileged/nested-daemon images
are not promised. The remaining IPv6 read-only sysctl warning is nonfatal for the
tested IPv4 path.

Known limitation: in validation, a Spring Boot Compose stack pulled its images
and created its containers, then stopped while Compose set up the project's
rootless network because mounting `/etc/resolv.conf` was denied. The separate
`PostgreSQLContainer` smoke test completed successfully.

The implementation has been tested with a stock PostgreSQLContainer, dynamically
allocated JDBC ports, `SELECT 42`, an unprivileged client, correct inner PID/proc
views, denied mounts outside the engine tree, parallel sessions, and hard-stop
cleanup. Real Enclave gateway tests also verified allowed and denied HTTPS from both the
agent and an inner container. Inner DNS uses the slirp resolver (`10.0.2.3`),
without enabling host-loopback access. Gateway validation includes blocked firewall mutation and attempts to
use the gateway's privileged numeric UID. See the integration record in the
[reproduction guide](../research/nested-podman/README.md).

### Sources and documentation status

This description incorporates the clarified Podman-in-Podman deployment and was
checked against the current working-tree
[session adapter](../sandbox/enclave/nested_setup.py) and
[supervisor](../sandbox/enclave/nested-podman/session.py). Security policies are in
[AppArmor](../sandbox/enclave/nested-podman/apparmor.profile) and
[seccomp](../sandbox/enclave/nested-podman/seccomp.json); host ID allocation is in
[host setup](../sandbox/enclave/setup_host.py).

The integration results above are recorded evidence, not tests rerun for this
documentation update. The Mermaid diagrams have not been tested in the target
documentation renderer.
