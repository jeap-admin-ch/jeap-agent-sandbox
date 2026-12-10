"""Validate only the agent process output, independently of image build logs."""
import re
import subprocess
import sys


def check_cli(agent, option):
    pattern, marker = {
        '--version': (r'\d+\.\d+', 'JEAP_AGENT_VERSION_OK'),
        '--help': (r'usage|options|commands', 'JEAP_AGENT_HELP_OK'),
    }[option]
    result = subprocess.run([agent, option], capture_output=True, text=True, timeout=120)
    print(result.stdout, end='', flush=True)
    print(result.stderr, end='', file=sys.stderr, flush=True)
    if result.returncode:
        return 1
    if not re.search(pattern, result.stdout + '\n' + result.stderr, re.IGNORECASE):
        print('Agent ' + option + ' output is missing or invalid', file=sys.stderr)
        return 1
    print('\n' + marker, flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(check_cli(sys.argv[1], sys.argv[2]))
