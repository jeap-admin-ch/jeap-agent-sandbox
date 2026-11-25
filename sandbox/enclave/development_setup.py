"""Select organization-independent, reproducible developer tool bundles."""
import json
from pathlib import Path

from config_io import replace_tree

PROFILES = {'core': [], 'java-25': ['java', 'maven'], 'node-24': ['node'], 'python-3.13': ['python'],
            'full': ['java', 'maven', 'node', 'python']}


def resolve(value):
    if not isinstance(value, str):
        raise ValueError("Development profile must be a string")
    names = value.split(',')
    if not names or any(name not in PROFILES for name in names):
        raise ValueError('Unknown development profile. Choose full, core, java-25, node-24, python-3.13 '
                         'or a comma-separated combination.')
    return list(dict.fromkeys(tool for name in names for tool in PROFILES[name]))


def configure(root, profile):
    selected = resolve(profile)
    destination = root / 'extensions/features/dev-tools'
    replace_tree(Path(__file__).parent / 'development', destination)
    (destination / 'selected.json').write_text(json.dumps(selected) + '\n')
    if 'java' in selected:
        with (destination / 'spec.yaml').open('a') as out:
            out.write('environment:\n  variables:\n    JAVA_HOME: /opt/jeap-tools/java\n'
                      '    MAVEN_HOME: /opt/jeap-tools/maven\n')
    (root / 'development.json').write_text(json.dumps({'profile': profile}) + '\n')
