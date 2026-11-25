#!/bin/sh
set -eu
install -m 755 "$(dirname "$0")/scripts/team-info" /usr/local/bin/team-info
