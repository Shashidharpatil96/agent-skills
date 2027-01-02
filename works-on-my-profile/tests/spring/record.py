"""Records what the real Spring Boot does, for tests/test_against_spring.py.

Usage: SPRING_CP='/path/to/jars/*' python3 tests/spring/record.py
The folder must hold spring-boot, spring-core, spring-context, spring-beans, spring-aop, spring-expression,
snakeyaml, micrometer-observation, micrometer-commons and a commons-logging implementation.
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run():
    jars = os.environ['SPRING_CP']
    names = (HERE / 'names.txt').read_text().split('\n')[:-1]
    clean = {key: value for key, value in os.environ.items() if key in ('PATH', 'JAVA_HOME')}
    recorded = {}
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(['javac', '-parameters', '-cp', jars, '-d', out, HERE / 'Probe.java'], check=True, env=clean)
        for case in json.loads((HERE / 'cases.json').read_text()):
            mounted = (HERE / 'mounted').as_uri() + '/' if case.get('mounted') else '-'
            done = subprocess.run(['java', '-cp', os.pathsep.join([jars, out, str(HERE / 'app')]), 'Probe',
                                   ','.join(case['profiles']) or '-', mounted, *names],
                                  env={**clean, **case['env']}, capture_output=True, text=True, check=True)
            recorded[case['name']] = dict(line.split('\t', 1) for line in done.stdout.splitlines() if '\t' in line)
    return recorded


if __name__ == '__main__':
    (HERE / 'recorded.json').write_text(json.dumps(run(), indent=1) + '\n')
