#!/usr/bin/env python3
"""Prepare the offline Testcontainers probe using already cached Maven artifacts."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
FEATURE = HERE.parents[1] / 'sandbox/enclave/nested-podman'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New directory for the class and dependency jars')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='jeap-probe-classpath-') as temporary:
        classpath = Path(temporary) / 'classpath.txt'
        subprocess.run(['mvn', '-o', '-B', '-f', str(FEATURE / 'smoke/pom.xml'),
                        'dependency:build-classpath', '-Dmdep.outputFile=' + str(classpath)], check=True)
        dependencies = classpath.read_text().strip()
        subprocess.run(['javac', '--release', '17', '-cp', dependencies,
                        '-d', str(args.output), *map(str, sorted(HERE.glob('*.java')))], check=True)
        for dependency in dependencies.split(':'):
            source = Path(dependency)
            shutil.copy2(source, args.output / source.name)
    print('Prepared offline probe:', args.output)


if __name__ == '__main__':
    main()
