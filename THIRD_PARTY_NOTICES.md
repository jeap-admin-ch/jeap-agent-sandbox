# Third-party notices

jEAP Agent Sandbox is licensed under the [Apache License 2.0](LICENSE).
Copyright and license notices accompanying source files apply to those files.

Release bundles include the reviewed Eclipse Enclave runtime under its
[MIT license](third_party/enclave/LICENSE). Its revision and binary checksum are
recorded in `sandbox/enclave/runtime-lock.json`. An explicitly supplied runtime
remains supported. Container features install
additional software, including agent CLIs and development tools. Those components
remain subject to their own licenses and terms; this repository's Apache-2.0 license
does not relicense them.

The targeted Enclave source revision and installed tool versions are documented in
[sandbox/enclave/README.md](sandbox/enclave/README.md). Feature installation scripts
in `sandbox/enclave/development/` and `sandbox/enclave/opencode/` identify downloaded components.
Python versions before 3.11 use the separately installed `tomli` dependency declared
in `sandbox/enclave/requirements.txt`.

Experimental AppArmor profiles under `research/nested-podman/`
are derived from the Apache-2.0 licensed Moby v28.1.1 AppArmor template. Their
source links and SPDX notices are included in each profile. The experiment takes
a separately reviewed Moby seccomp baseline as input.

The standard `nested-podman/apparmor.profile` also derives from that Moby
template. `nested-podman/seccomp.json` is generated from Moby v28.1.1's
Apache-2.0 default seccomp policy (input SHA-256
`9c1025c88ccaa517b648da571961838744ea2137f176bfe6a48b21294cae9c76`), with
capability-conditioned exceptions removed and the reviewed namespace operations added.

The optional automatically provisioned host toolchain comes from the
[mgoltzsche/podman-static](https://github.com/mgoltzsche/podman-static) community
project, release v5.8.10. Its archive SHA-256 is
`9e7f117bb301aeab4f930935d4f3ae1b04243f449d83265fb635e5b103c23a80`, verified
against a release signature under primary fingerprint
`0CCF102C4F95D89E583FF1D4F8B5AF50344BB503`. Its Podman, crun, conmon, Netavark,
aardvark-dns, pasta, fuse-overlayfs and other bundled components retain their own
licenses. The installer keeps the publisher's README with the installation.

## Development tool artifacts

Development profiles download Eclipse Temurin JDK ([Adoptium](https://github.com/adoptium/temurin25-binaries)),
[Apache Maven](https://maven.apache.org/), [Node.js and bundled npm](https://nodejs.org/),
and CPython from Astral's [python-build-standalone](https://github.com/astral-sh/python-build-standalone).
Exact versions, URLs and published checksums are in
`sandbox/enclave/development/versions.json`. Distributions retain their bundled
license and notice files. The JDK is GPLv2 with Classpath Exception; Maven is
Apache-2.0; Node.js is MIT with bundled dependency notices; Python includes PSF
and bundled dependency licenses. These downloaded artifacts are not stored in
this repository. OS packages follow their individual Debian package licenses.
