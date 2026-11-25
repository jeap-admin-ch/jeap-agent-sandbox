#!/usr/bin/env python3
"""One-time host setup: disjoint subordinate IDs and persistent AppArmor policy."""
import argparse
import os
from pathlib import Path
import pwd
import shutil
import subprocess


def allocation(files, username, uid):
    records = []
    totals = []
    for path in files:
        # usermod creates a missing file when it adds the first range.
        text = path.read_text() if path.exists() else ''
        rows = [line.split(':') for line in text.splitlines() if line.strip()]
        for number, row in enumerate(rows, 1):
            if len(row) != 3 or not row[1].isdigit() or not row[2].isdigit():
                raise ValueError(f'Malformed entry {number} in {path}: expected name:start:count')
        totals.append(sum(int(count) for owner, start, count in rows if owner in (username, str(uid))))
        records.extend((int(start), int(start) + int(count)) for owner, start, count in rows)
    if min(totals) >= 131072:
        return None
    # Add one new common range after all existing allocations; preserve every
    # previous mapping and never reuse another account's assigned IDs.
    start = max([100000, *(end for _, end in records)])
    count = 131072 - min(totals)
    if start + count >= 2**32 - 1:
        raise ValueError('No subordinate-ID range available')
    return start, start + count - 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user', default=os.environ.get('SUDO_USER'))
    parser.add_argument('--apply', action='store_true', help='Apply the printed setup (requires sudo)')
    args = parser.parse_args()
    if not args.user:
        parser.error('Specify --user or run through sudo')
    account = pwd.getpwnam(args.user)
    if account.pw_uid == 0:
        parser.error('Choose an ordinary host account')
    try:
        extra = allocation([Path('/etc/subuid'), Path('/etc/subgid')], args.user, account.pw_uid)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    source = Path(__file__).resolve().parent / 'nested-podman/apparmor.profile'
    target = Path('/etc/apparmor.d/jeap-agent-engine')
    subprocess.run(['/usr/sbin/apparmor_parser', '-Q', '-T', str(source)], check=True)
    print('AppArmor:', source, '->', target, flush=True)
    if extra:
        print('Additional subordinate UID/GID range:', f'{extra[0]}-{extra[1]}', 'for', args.user, flush=True)
    if not args.apply:
        return
    if os.geteuid() != 0:
        parser.error('--apply requires host administrator rights')
    if extra:
        subprocess.run(['/usr/sbin/usermod', '--add-subuids', f'{extra[0]}-{extra[1]}',
                        '--add-subgids', f'{extra[0]}-{extra[1]}', args.user], check=True)
    shutil.copyfile(source, target)
    target.chmod(0o644)
    subprocess.run(['/usr/sbin/apparmor_parser', '-r', str(target)], check=True)
    print('Host setup complete.')
    if extra:
        # A running rootless Podman namespace keeps its previous ID mappings.
        print('If Podman already runs for this user, stop the sandbox sessions and run '
              '"podman system migrate" with the Podman used by the sandbox '
              '(~/.local/lib/jeap-agent-sandbox/container-tools/bin/podman when installed).')


if __name__ == '__main__':
    main()
