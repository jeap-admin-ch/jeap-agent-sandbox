#!/usr/bin/env python3
"""Apply host CA trust to gateway dependency downloads during Enclave builds."""
import os
import shutil
import ssl
import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import csv
import hashlib
import io

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import foreground


def host_ca_bundle():
    """Use the explicitly selected host bundle, otherwise the platform trust store."""
    value = os.environ.get('JEAP_HOST_CA_BUNDLE')
    if not value:
        defaults = ssl.get_default_verify_paths()
        value = defaults.cafile
        # Some Debian hosts expose the bundle only through OpenSSL's CA directory.
        if not value and defaults.capath:
            value = str(Path(defaults.capath) / 'ca-certificates.crt')
    if not value or not Path(value).is_file():
        raise RuntimeError('Host CA bundle is unavailable; configure host_ca_bundle in your preset')
    return Path(value)


MAX_CA_BUNDLE = 4 * 1024 * 1024
CERTIFICATE = re.compile(r'-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+?-----END CERTIFICATE-----')


def stage_ca_bundle(source, directory):
    """Copy only PEM certificates from a preset-selected file to a private location.

    A preset names a host path that is mounted into containers; never expose
    anything else from that file (such as private keys) or the file itself.
    """
    path = Path(source).expanduser()
    try:
        if not path.is_file() or path.stat().st_size > MAX_CA_BUNDLE:
            raise ValueError
        text = path.read_bytes().decode('latin-1')
    except (OSError, ValueError):
        raise ValueError(f'host_ca_bundle must be a readable PEM file up to 4 MiB: {path}') from None
    certificates = [match.replace('\r\n', '\n') for match in CERTIFICATE.findall(text)]
    if not certificates:
        raise ValueError(f'host_ca_bundle contains no PEM certificates: {path}')
    content = '\n'.join(certificates) + '\n'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / (hashlib.sha256(content.encode()).hexdigest() + '.pem')
    if not target.is_file():
        with tempfile.NamedTemporaryFile('w', dir=directory, delete=False) as output:
            output.write(content)
        os.chmod(output.name, 0o644)
        os.replace(output.name, target)
    return target


def bind_mount(source, destination):
    """CSV-encode a read-only bind mount, so paths with commas stay one field."""
    mount = io.StringIO()
    csv.writer(mount, lineterminator='').writerow(
        ['type=bind', 'src=' + str(source), 'dst=' + destination, 'readonly'])
    return mount.getvalue()


def ca_mount(destination):
    return bind_mount(host_ca_bundle(), destination)


def add_plugin_cache(args, cache):
    """Persist OpenCode packages only when native package caches are enabled."""
    if not cache or not args or args[0] not in ("run", "create"):
        return args
    if not any(arg.startswith("enclave-opencode:") for arg in args):
        return args
    destinations = set()
    for i, arg in enumerate(args):
        if arg == "--mount" and i + 1 < len(args):
            mount = args[i + 1]
        elif arg.startswith("--mount="):
            mount = arg.partition("=")[2]
        else:
            mount = None
        if mount is not None:
            fields = dict(field.split("=", 1) for field in next(csv.reader([mount])) if "=" in field)
            destinations.add(fields.get("target", fields.get("dst", fields.get("destination", ""))))
        elif arg in ("-v", "--volume") and i + 1 < len(args):
            fields = args[i + 1].split(":")
            if len(fields) >= 2:
                destinations.add(fields[1])
    # Native Enclave omits the npm mount for --no-cache (also from config).
    npm = next((path for path in destinations if path.endswith("/.npm")), None)
    if npm is None:
        return args
    # Mount the parent too: Docker otherwise creates it as root in older images,
    # so the agent cannot create sibling caches such as bin/.
    target = str(Path(npm).parent / ".cache/opencode")
    if target in destinations:
        return args
    directory = Path(cache).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    mount = io.StringIO()
    csv.writer(mount, lineterminator="").writerow(
        ["type=bind", "src=" + str(directory), "dst=" + target])
    return [args[0], "--mount", mount.getvalue(), *args[1:]]


def repair_auth_sync(command):
    # Enclave e8ce58a treats Copilot config.json as write-once auth. Copilot
    # atomically replaces this file during login, breaking the initial symlink.
    if "enclave_sync_shared_auth()" not in command:
        return command
    old = 'elif [ "$tool" = "mistral-vibe" ] && [ "$auth_file" = ".env" ]; then'
    new = ('elif { [ "$tool" = "copilot" ] && [ "$auth_file" = "config.json" ]; } || '
           '{ [ "$tool" = "mistral-vibe" ] && [ "$auth_file" = ".env" ]; }; then')
    if new in command:
        return command
    return patch_once(command, old, new, "the shared-auth sync script")


def add_direct_port_sets(dnsmasq, endpoints):
    """Let dnsmasq also record a direct host's IPs in a per-port ipset."""
    lines = dnsmasq.read_text().splitlines()
    for host, port in endpoints:
        prefix = "ipset=/" + host.lower() + "/"
        index = next((i for i, line in enumerate(lines) if line.startswith(prefix)), None)
        if index is None:
            raise RuntimeError("Direct port host missing from the gateway policy: " + host)
        sets = lines[index][len(prefix):].split(",")
        if "jeap_port_" + str(port) not in sets:
            lines[index] += ",jeap_port_" + str(port)
    dnsmasq.write_text("\n".join(lines) + "\n")


def patch_once(text, old, new, name):
    """Patch pristine Enclave sources exactly once; fail on unknown layouts."""
    if text.count(old) != 1:
        raise RuntimeError(f"Unexpected Enclave source in {name}; "
                           "remove the Enclave asset cache and retry")
    return text.replace(old, new)


def patch_gateway(context):
    target = context / "internal/gateway/mitm"
    shutil.copyfile(Path(__file__).with_name("gateway_upstream.go"), target / "gateway_upstream.go")
    proxy = target / "proxy.go"
    code = proxy.read_text()
    code = patch_once(code, "Proxy:                 nil,", "Proxy:                 jeapGatewayProxy,", proxy.name)
    # Loopback dispatch to the MITM listener must stay local.
    code = patch_once(code, '(&net.Dialer{Timeout: 10 * time.Second}).Dial("tcp", upstreamAddr)',
                      'jeapGatewayDialLocalAware(upstreamAddr)', proxy.name)
    code = patch_once(code, 'func (p *proxy) hostPermitted(host string) bool {',
                      'func (p *proxy) hostPermitted(host string) bool {\n'
                      '\tif !jeapHostPermitted(host) {\n\t\treturn false\n\t}', proxy.name)
    code = patch_once(code, '\t\tend := p.exchanges.begin()',
                      '\t\tif jeapRejectPlainHTTP(w, scheme) {\n\t\t\treturn\n\t\t}\n'
                      '\t\tend := p.exchanges.begin()', proxy.name)
    proxy.write_text(code)
    entry = context / "gateway-entrypoint.sh"
    script = entry.read_text()
    marker = '\n    proxy_uid=$(id -u "$PROXY_USER")\n'
    script = patch_once(script, marker, marker +
        '    iptables -A OUTPUT -p tcp -d "$JEAP_PROXY_IP" --dport "$JEAP_PROXY_PORT" -m owner --uid-owner "$proxy_uid" -j ACCEPT || return 1\n',
        entry.name)
    # Other ports must go through the upstream proxy, except validated direct ports.
    # Both sets are required, so a policy reload without our dnsmasq tags fails closed.
    script = patch_once(script, 'iptables -A OUTPUT -m set --match-set "$IPSET_NAME" dst -j ACCEPT',
        'iptables -A OUTPUT -p tcp --dport 443 -m set --match-set "$IPSET_NAME" dst -j ACCEPT\n'
        '    for jeap_port in ${JEAP_DIRECT_PORTS:-}; do\n'
        '        ipset create "jeap_port_$jeap_port" hash:net -exist || return 1\n'
        '        iptables -A OUTPUT -p tcp --dport "$jeap_port" -m set --match-set "jeap_port_$jeap_port" dst '
        '-m set --match-set "$IPSET_NAME" dst -j ACCEPT || return 1\n'
        '    done', entry.name)
    entry.write_text(script)


def patch_agent_build_trust(source):
    """Add temporary CA trust to feature and agent installs, preserving cache mounts."""
    def patch(match):
        instruction = match.group()
        logical = instruction.replace('\\\n', ' ')
        run = re.fullmatch(r'RUN\s+((?:--mount=\S+\s+)*)(.*)', logical)
        if not run:
            return instruction
        feature_install = any(script in run[2] for script in (
            '/opt/enclave/build-scripts/run-feature-installs.sh',
            '/opt/enclave/build-scripts/install-feature-apt-packages.sh'))
        agent_install = (run[2].startswith('echo "Agent update stamp:')
                         and 'enclave-install-tool ' in run[2])
        if not (feature_install or agent_install):
            return instruction
        cache_mount = ('--mount=type=cache,id=jeap-tool-downloads,target=/var/cache/jeap-tools,sharing=locked '
                       if feature_install and "FEATURES='dev-tools'" in run[2] else '')
        # CA certificates are public trust material. Agent and user-phase feature
        # installs need read access too; secret mounts default to root-only 0400.
        return ('RUN --mount=type=secret,id=jeap-build-ca,mode=0444 ' + run[1] + cache_mount +
                'export SSL_CERT_FILE=/run/secrets/jeap-build-ca '
                'CURL_CA_BUNDLE=/run/secrets/jeap-build-ca '
                'NODE_EXTRA_CA_CERTS=/run/secrets/jeap-build-ca && ' + run[2])
    return re.sub(r'^RUN\b(?:[^\n]*\\\n)*[^\n]*', patch, source, flags=re.M)


def creates_agent_container(args):
    """Match the enclave.agent label queried by the installer, including inline values."""
    if not args or args[0] not in ('run', 'create'):
        return False
    for i, arg in enumerate(args[1:], 1):
        if arg in ('--label', '-l') and i + 1 < len(args):
            value = args[i + 1]
        elif arg.startswith(('--label=', '-l=')):
            value = arg.partition('=')[2]
        elif arg.startswith('-l'):
            value = arg[2:]
        else:
            continue
        if value.partition('=')[0] == 'enclave.agent':
            return True
    return False


def main():
    binary, *args = sys.argv[1:]
    if binary == '--track-engine':
        backend, root, inode, binary, *args = args
        if creates_agent_container(args):
            return execute(binary, args, tracking=(Path(root), int(inode), backend))
    return execute(binary, args)


def execute(binary, args, tracking=None):
    args = [repair_auth_sync(arg) for arg in args]
    args = add_plugin_cache(args, os.environ.get("JEAP_OPENCODE_PLUGIN_CACHE"))
    from agent_instructions import add_mounts
    args = add_mounts(args, os.environ.get('JEAP_INSTRUCTIONS_WORKSPACE'),
                      os.environ.get('JEAP_INSTRUCTIONS_DIR'))
    if os.environ.get('JEAP_NESTED_DEFAULT') == '1' and Path(binary).name == 'podman':
        from nested_setup import adapt
        args = adapt(args, binary)
    routes = os.environ.get("JEAP_GATEWAY_ROUTES")
    if routes:
        args = [re.sub(r"^(enclave-gateway-[^:]+):latest$", r"\1:gateway-v6", arg) for arg in args]
    if args and args[0] in ("run", "create") and routes and any(a.startswith("enclave-gateway-") for a in args):
        data = json.loads(Path(routes).read_text())
        from network_setup import PROXY_USERINFO, parse_direct_ports
        endpoints = parse_direct_ports(data.get("DirectPorts", []), data.get("Direct", []))
        if os.environ.get("JEAP_NATIVE_POLICY") == "1":
            for arg in args:
                if "target=/etc/enclave-gateway-config" in arg:
                    mounts = dict(item.split("=", 1) for item in next(csv.reader([arg])) if "=" in item)
                    if not mounts.get("source", mounts.get("src")):
                        raise ValueError("Native gateway policy mount has no source: " + arg)
                    directory = Path(mounts.get("source", mounts.get("src")))
                    data["Allowed"] = (directory / "domains.txt").read_text().splitlines()
                    data["NativePolicy"] = True
                    if endpoints:
                        add_direct_port_sets(directory / "dnsmasq.conf", endpoints)
                    route_file = directory / "jeap-gateway-routes.json"
                    route_file.write_text(json.dumps(data))
                    route_file.chmod(0o644)
                    routes = str(route_file)
                    break
            else:
                raise RuntimeError("Native gateway policy mount is missing")
        elif endpoints:
            raise RuntimeError("direct_ports requires the native gateway policy")
        args[1:1] = ["--mount", bind_mount(routes, "/run/jeap-gateway-routes.json"),
                     "-e", "JEAP_GATEWAY_ROUTES=/run/jeap-gateway-routes.json",
                     "-e", "JEAP_PROXY_IP=" + data["ProxyIP"],
                     "-e", "JEAP_PROXY_PORT=" + str(data["ProxyPort"]),
                     "-e", "JEAP_DIRECT_PORTS=" + " ".join(sorted({str(port) for _, port in endpoints}))]
        if os.environ.get(PROXY_USERINFO):
            # By name only: the engine copies the value without exposing it in argv.
            args[1:1] = ["-e", PROXY_USERINFO]
    if args and args[0] in ("run", "create") and (routes or os.environ.get('JEAP_HOST_CA_BUNDLE')) and any(a.startswith("enclave-gateway-") for a in args):
        args[1:1] = ["--mount", ca_mount("/run/jeap-gateway-ca.crt"),
                     "-e", "SSL_CERT_FILE=/run/jeap-gateway-ca.crt"]
    if args and args[0] in ("run", "create") and (routes or os.environ.get('JEAP_HOST_CA_BUNDLE')) and any(a.startswith("enclave-") and ":" in a and not a.startswith("enclave-gateway-") for a in args):
        args[1:1] = ["--mount", ca_mount("/run/jeap-host-ca.crt")]
        endpoints = json.loads(Path(routes).read_text()).get("DirectPorts", []) if routes else []
        if endpoints:
            # Direct ports bypass the gateway CA; the engine must trust the host CA for them.
            args[1:1] = ["-e", "JEAP_DIRECT_ENDPOINTS=" + ",".join(endpoints)]
    if not args or args[0] != "build":
        if tracking is None:
            return foreground.call([binary, *args])
        # Publish only after preparation succeeds. The engine can outlive
        # the wrapper in its separate process group, so pass the lock along.
        from release_updates import container_start
        with container_start(*tracking, binary, os.environ) as creation:
            creation.status = foreground.call([binary, *creation.options, *args],
                                              pass_fds=(creation.lock.fileno(),), raw_status=True)
            return 128 - creation.status if creation.status < 0 else creation.status
    index = next((i + 1 for i, arg in enumerate(args) if arg in ("-f", "--file")), None)
    if index is None:
        return foreground.call([binary, *args])
    if args[index] == "-":
        return foreground.call([binary, *args])
    source = Path(args[index]).read_text()
    trusted_source = patch_agent_build_trust(source)
    markers = ("RUN apk upgrade --no-cache ca-certificates-bundle",
               "RUN CGO_ENABLED=0 go build")
    if trusted_source == source and not any(marker in source for marker in markers):
        return foreground.call([binary, *args])
    source = trusted_source
    bundle = host_ca_bundle()
    for marker in markers:
        replacement = ("RUN --mount=type=secret,id=jeap-build-ca " +
                       "export SSL_CERT_FILE=/run/secrets/jeap-build-ca CURL_CA_BUNDLE=/run/secrets/jeap-build-ca && " + marker[4:])
        source = source.replace(marker, replacement)
    context = Path(args[-1])
    with tempfile.TemporaryDirectory(prefix="jeap-gateway-context-") as temp:
        if routes and (context / "internal/gateway/mitm/proxy.go").is_file():
            # Patch a private copy: the context is Enclave's shared asset cache.
            context = Path(temp) / "context"
            shutil.copytree(args[-1], context, symlinks=True)
            args[-1] = str(context)
            patch_gateway(context)
        with tempfile.NamedTemporaryFile(mode="w", suffix=".Dockerfile") as dockerfile:
            dockerfile.write(source)
            dockerfile.flush()
            args[index] = dockerfile.name
            secret = io.StringIO()
            csv.writer(secret, lineterminator='').writerow(['id=jeap-build-ca', 'src=' + str(bundle)])
            args[1:1] = ["--secret", secret.getvalue()]
            return foreground.call([binary, *args])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit("jeap-agent-sandbox: " + str(error))
