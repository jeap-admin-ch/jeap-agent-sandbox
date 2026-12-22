# jEAP Agent Sandbox runtime

These instructions describe the sandbox runtime. Follow the project's additional
instructions for code, style and build tasks.

## Container runtime

- Use the existing private Podman service **inside this sandbox**. The word
  `remote` selects its API; it does not mean the host/VM container engine.
- Use `podman --remote --url "$DOCKER_HOST"` for all container CLI operations.
  Do not use local Podman, `podman --remote=false`, or a host Docker socket.
- First verify the provided endpoint and service:

  ```sh
  test "$DOCKER_HOST" = unix:///tmp/jeap-nested-engine/client.sock
  podman --remote --url "$DOCKER_HOST" info
  ```

- Pull an image with `podman --remote --url "$DOCKER_HOST" pull <image>`.
- Do not start another daemon or replace the provided engine endpoint.
- Local Podman namespace errors are expected for the unprivileged agent process.
  They do not establish that the supervised API is unavailable. Check that API.
- If the endpoint is missing, differs from the expected sandbox socket, or the API
  fails, report the command and error. Do not fall back to another engine or
  loosen capabilities, seccomp, AppArmor, user mappings or network policy.

## AWS SSO login

- Run `aws sso login` with `--use-device-code`, for example
  `aws sso login --profile PROFILE --use-device-code`. Without it, the AWS CLI
  waits for a browser callback on `127.0.0.1` inside the sandbox, which the
  browser on the host cannot reach.
- Show the user the printed URL and code; the user approves them in a browser.

## Integration tests

- Docker-compatible libraries such as Testcontainers use the supplied
  `DOCKER_HOST`. Run the project's normal test command, for example `mvn verify`.
- Preserve the supplied `TESTCONTAINERS_*` settings. Do not enable Ryuk or reusable
  containers, and do not override the host with a VM address.
- Image pulls still follow the sandbox network policy. Use project-approved
  registries and report registry/proxy failures rather than bypassing the gateway.
  Never retag a substitute image under the expected name; a build that only passes
  that way is not a valid result.
- Remove containers created manually when finished. The supervisor owns the
  service lifecycle and cleans up the private store at session shutdown.
