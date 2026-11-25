#!/bin/sh
set -eu
source_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
install -m 755 "$source_dir/runner.py" /usr/local/bin/jeap-testcontainers
mkdir -p /usr/local/lib/jeap-testcontainers
install -m 644 "$source_dir/session.py" /usr/local/lib/jeap-testcontainers/session.py
mkdir -p /usr/local/share/jeap-testcontainers-smoke
cp "$source_dir/smoke/pom.xml" /usr/local/share/jeap-testcontainers-smoke/
cp -R "$source_dir/smoke/src" /usr/local/share/jeap-testcontainers-smoke/
chmod -R a+rX /usr/local/share/jeap-testcontainers-smoke
# The host launcher selects the isolated rootless session profile. Never mount
# a host engine socket or configure host security policy from inside this image.
