#!/usr/bin/env python3
"""Run the fixed JDBC client as a different user without kernel capabilities.

The engine API is still trusted session authority, not a tenant security boundary.
"""
import ctypes
import os
from pathlib import Path

from namespace_probe import status


def main():
    libc = ctypes.CDLL(None, use_errno=True)
    last_cap = int(Path('/proc/sys/kernel/cap_last_cap').read_text())
    for capability in range(last_cap + 1):
        if libc.prctl(24, capability, 0, 0, 0):  # PR_CAPBSET_DROP
            raise OSError(ctypes.get_errno(), 'Cannot drop capability bounding set')
    os.setgroups([])
    os.setgid(1000)
    os.setuid(1000)
    state = status()
    if (os.getuid() != 1000 or int(state['CapEff'], 16) or int(state['CapBnd'], 16)
            or state['NoNewPrivs'] != '1' or state['Seccomp'] != '2'):
        raise ValueError('Unexpected client privileges: ' + repr(state))
    try:
        list(Path('/tmp/jeap-nested-engine/store').iterdir())
    except PermissionError:
        pass
    else:
        raise ValueError('Client can directly read engine storage')
    print('PASS client UID 1000, zero effective/bounding capabilities, private engine storage', flush=True)
    os.execvp('java', ['java', '-cp', '/probe-java:/probe-java/*', 'JdbcPostgresProbe'])


if __name__ == '__main__':
    main()
