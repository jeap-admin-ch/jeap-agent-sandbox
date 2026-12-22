#!/usr/bin/env python3
"""Shared build-proxy and gateway setup for all Enclave agents."""
import json
import os
from pathlib import Path
import ipaddress
import re
import socket
from urllib.parse import urlsplit
import shlex
import shutil
import sys

HERE = Path(__file__).resolve().parent
# Ports with existing gateway semantics (DNS, proxied web traffic, proxy listeners).
RESERVED_PORTS = {53, 80, 443, 15080, 15443}
PROXY_USERINFO = "JEAP_GATEWAY_PROXY_USERINFO"
# systemd-resolved keeps the real upstream servers behind its loopback stub.
RESOLV_FILES = (Path("/etc/resolv.conf"), Path("/run/systemd/resolve/resolv.conf"))


def parse_direct_ports(values, direct_hosts):
    """Validate HOST:PORT entries that bypass the proxy to a direct host."""
    if not isinstance(values, list):
        raise ValueError("direct_ports must be a list of HOST:PORT strings")
    result = []
    for value in values:
        host, separator, port = value.rpartition(":") if isinstance(value, str) else ("", "", "")
        if (not separator or not re.fullmatch(r"[a-z0-9.-]+", host) or not port.isdigit()
                or not 0 < int(port) < 65536 or int(port) in RESERVED_PORTS):
            raise ValueError(f"Invalid direct_ports entry: {value!r}")
        if host not in direct_hosts:
            raise ValueError(f"direct_ports host must be included in direct_hosts: {value}")
        result.append((host, int(port)))
    return list(dict.fromkeys(result))


def configure_build_proxy(root, env, *, tracking_root=None):
    keys = ("http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
    for key in keys:
        value = os.environ.get(key, os.environ.get(key.swapcase()))
        if value:
            env[key] = value
    engines = {name: shutil.which(name, path=env["PATH"]) for name in ("docker", "podman")}
    from install_container_tools import podman as managed_podman
    managed = managed_podman()
    if managed.is_file():
        engines['podman'] = str(managed)
    if env.get('JEAP_NESTED_DEFAULT') == '1':
        from nested_setup import check_host
        engines['podman'] = check_host()
    if not any(engines.values()):
        return
    # Enclave invokes docker build. Forward Docker's predefined proxy arguments
    # by name so the build gets the values without adding them to argv or ENV.
    directory = root / "build-bin"
    directory.mkdir()
    flags = " ".join("--build-arg " + key for key in keys if key in env)
    # Internal DNS may only be available on the host (e.g. VPN split DNS).
    hosts = {urlsplit(env[key]).hostname for key in keys if key in env and key.lower() != "no_proxy"}
    for host in sorted(filter(None, hosts)):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            try:
                address = socket.gethostbyname(host)
            except socket.gaierror:
                continue  # Let the build network resolve it normally.
            flags += " --add-host " + shlex.quote(f"{host}:{address}")
    for name, engine in engines.items():
        if not engine:
            continue
        wrapper = directory / name
        command = [sys.executable, "-I", str(HERE / "docker_build.py")]
        if tracking_root:
            command.extend(['--track-engine', name, str(tracking_root), str(tracking_root.stat().st_ino)])
        binary = shlex.join([*command, engine])
        wrapper.write_text('#!/bin/sh\n'
                           f'if [ "$1" = build ]; then\n'
                           f'    shift\n    exec {binary} build {flags} "$@"\n'
                           f'fi\nexec {binary} "$@"\n')
        wrapper.chmod(0o700)
    env["PATH"] = str(directory) + os.pathsep + env["PATH"]


def configure_gateway(profile, root, env):
    data = json.loads(profile.read_text())
    variable = data.get("upstream_proxy_env")
    if not variable:
        return
    proxy = os.environ.get(variable)
    if not proxy:
        raise ValueError(f"Missing upstream proxy environment variable: {variable}")
    parsed = urlsplit(proxy)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError("Gateway requires an HTTP CONNECT proxy")
    try:
        address = socket.gethostbyname(parsed.hostname)
    except OSError as error:
        raise ValueError(f"Cannot resolve the upstream proxy host {parsed.hostname} from {variable}: {error}") from error
    port = parsed.port or 80
    # Resolve the proxy on the host, where split DNS (for example via a VPN) is available.
    proxy = parsed._replace(netloc=address + ":" + str(port)).geturl()
    # The routes file must be readable by the gateway's non-root proxy user, so
    # credentials travel only through the gateway's environment.
    env.pop(PROXY_USERINFO, None)
    if parsed.username is not None:
        env[PROXY_USERINFO] = parsed.netloc.rsplit("@", 1)[0]
    direct = data.get("direct_hosts", [])
    allowed = data["allow_hosts"]
    if not set(direct).issubset(allowed):
        raise ValueError("direct_hosts must be included in allow_hosts")
    direct_ports = [f"{host}:{number}" for host, number in
                    parse_direct_ports(data.get("direct_ports", []), direct)]
    routes = root / "routes.json"
    routes.write_text(json.dumps(dict(Proxy=proxy, ProxyIP=address, ProxyPort=port,
                                     Direct=direct, Allowed=allowed, DirectPorts=direct_ports)))
    # Only the gateway receives this bind mount. Its non-root proxy reads it.
    routes.chmod(0o644)
    env["JEAP_GATEWAY_ROUTES"] = str(routes)
    resolvers = host_resolvers()
    (root / "config/enclave/network.jsonc").write_text(json.dumps(
        dict(mode="restricted", inherit_tool_allowlist=False,
             advanced=dict(resolvers=resolvers))))


def read_resolvers(path):
    """Return IPv4 upstream nameservers; ignore comments, options and IPv6/zone entries."""
    result = []
    for line in path.read_text().splitlines():
        words = line.split("#", 1)[0].split(";", 1)[0].split()
        if len(words) >= 2 and words[0] == "nameserver":
            try:
                ip = ipaddress.ip_address(words[1])
            except ValueError:
                continue
            if ip.version == 4 and not ip.is_loopback:
                result.append(str(ip))
    return list(dict.fromkeys(result))


def host_resolvers(files=RESOLV_FILES):
    """The gateway cannot reach a host-local stub such as systemd-resolved on 127.0.0.53."""
    for path in files:
        try:
            resolvers = read_resolvers(path)
        except OSError:
            continue
        if resolvers:
            return resolvers
    raise ValueError("No non-loopback IPv4 DNS resolver found in " + " or ".join(map(str, files))
                     + "; configure one that the sandbox gateway can reach")
