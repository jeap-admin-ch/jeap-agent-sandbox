#!/usr/bin/env python3
"""Exercise the real lazy session supervisor as its unprivileged client."""
import os
from pathlib import Path
import subprocess
import time

status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
assert os.getuid() == 1000
assert int(status['CapEff'], 16) == int(status['CapBnd'], 16) == 0
assert status['NoNewPrivs'].strip() == '1'
assert status['Seccomp'].strip() == '2'
for archive in ('/probe-image.tar', '/probe-postgres.tar'):
    subprocess.run(['podman', '--remote', '--url', os.environ['DOCKER_HOST'], 'load', '-i', archive],
                   check=True, timeout=60)
subprocess.run(['java', '-cp', '/probe-java:/probe-java/*', 'JdbcPostgresProbe'],
               env=dict(os.environ, TESTCONTAINERS_CHECKS_DISABLE='true'), check=True, timeout=75)
remaining = subprocess.check_output(['podman', '--remote', '--url', os.environ['DOCKER_HOST'],
                                     'ps', '-aq'], text=True, timeout=10)
assert not remaining.strip(), remaining
print('SESSION_CLIENT_OK', flush=True)
if os.environ.get('JEAP_SESSION_TEST_HOLD') == '1':
    time.sleep(120)
