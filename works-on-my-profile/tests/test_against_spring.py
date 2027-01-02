"""The resolver must give the same answers as Spring Boot itself.

recorded.json holds the output of a real Spring Boot 4.2.0. With SPRING_CP set, the recording is checked again.
"""
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent / 'spring'
sys.path[:0] = [str(HERE.parents[1] / 'scripts'), str(HERE)]
from spring_config import ConfigFolder, Environment, Resolved


class AgainstSpring(unittest.TestCase):
    maxDiff = None

    def test_same_values_as_spring_boot(self):
        recorded = json.loads((HERE / 'recorded.json').read_text())
        names = (HERE / 'names.txt').read_text().split('\n')[:-1]
        folder = ConfigFolder.read(HERE / 'app', str)
        for case in json.loads((HERE / 'cases.json').read_text()):
            environment = Environment()
            for name, value in case['env'].items():
                environment.set(name, value, 'env', 1)
            if case.get('mounted'):
                environment.folder = ConfigFolder.read(HERE / 'mounted', str)
            resolved = Resolved(folder, case['profiles'], environment, root=HERE / 'app')
            answers = {'active': ','.join(resolved.active)}
            for name in names:
                value, missing = resolved.expand(name)
                answers[name] = 'FAILS' if missing else '=' + str(value)
            with self.subTest(case['name']):
                expected = {key: value for key, value in recorded[case['name']].items() if key != 'bind'}
                self.assertEqual(expected, answers)

    def test_binding_facts_the_messages_rely_on(self):
        """An unset variable is bound as its own text, and a missing field stays null, 0 or its initial value."""
        bound = json.loads((HERE / 'recorded.json').read_text())
        self.assertEqual('${NOPE}|from file|null|code|0|a=deep|null|[q]', bound['prod']['bind'])
        self.assertEqual('${NOPE}|from file|null|code|0|null|null|null', bound['local']['bind'])

    @unittest.skipUnless(os.environ.get('SPRING_CP'), 'SPRING_CP is not set')
    def test_recording_is_current(self):
        import record
        self.assertEqual(json.loads((HERE / 'recorded.json').read_text()), record.run())


if __name__ == '__main__':
    unittest.main()
