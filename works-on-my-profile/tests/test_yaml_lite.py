"""The YAML reader must agree with PyYAML, where PyYAML is installed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import yaml_lite

try:
    import yaml
except ImportError:
    yaml = None

SAMPLES = [
    '''a: 1
b:
  c: "x: y" # hi
  d: 'it''s'
  e: http://h:80/p#frag
  f: |
    one
      two

    three
  g: >-
    fold me
    please
  h: [a, "b, c", {k: v, z: [1]}]
  i: {a: 1, b: "2"}
  j:
  - x
  - y: 1
    z: 2
  -
    q: 1
  - - n1
    - n2
  k: long plain
    text
  l: &A
    p: 1
  m: *A
"quoted key": v
"[a/b]x": 3
''',
    'x: [\n a,\n b\n ]\ny: {\n a: 1\n }\nz: "multi\n  line"\n',
    '- a\n- b: c\n',
    'a: ${X:y}\n---\nb: "*"\nc: a:b:c\nd: -1\n---\n\n---\ne: f\n',
    'a:\n  - b: |\n      t\n    c: 1\n',
    'k: "a\\nb\\u0041"\nz: 0 0 * * * *\n',
    'cmd: ["sh", "-c", "echo it\'s"]\nurl: jdbc:h2:mem:x;MODE=Y\n',
]


def simple(node):
    if node is None:
        return None
    if isinstance(node, yaml_lite.Scalar):
        return node.value
    if isinstance(node, yaml_lite.Seq):
        return [simple(item) for item in node.items]
    return {key: simple(value) for key, (value, _) in node.items.items()}


class YamlLite(unittest.TestCase):
    @unittest.skipUnless(yaml, 'PyYAML is not installed')
    def test_agrees_with_pyyaml(self):
        for sample in SAMPLES:
            with self.subTest(sample[:30]):
                expected = [doc for doc in yaml.load_all(sample, yaml.BaseLoader) if doc not in (None, '')]
                actual = [simple(doc) for doc in yaml_lite.load_all(sample) if doc is not None]
                self.assertEqual(expected, actual)

    def test_merges_anchors(self):
        doc, = yaml_lite.load_all('a: &x\n  p: 1\n  q: 2\nb:\n  <<: *x\n  q: 3\n')
        found = {key: value for key, value, _ in yaml_lite.flatten(doc)}
        self.assertEqual(('1', '3'), (found['b.p'], found['b.q']))

    def test_keeps_line_numbers(self):
        doc, = yaml_lite.load_all('# top\na:\n  b: 1\n\n  c:\n    - x\n    - d: 2\n')
        self.assertEqual([('a.b', '1', 3), ('a.c[0]', 'x', 6), ('a.c[1].d', '2', 7)], list(yaml_lite.flatten(doc)))

    def test_refuses_what_it_cannot_read(self):
        for broken in ('a: "x\n', 'a: [1, 2\n', 'a:\n\tb: 1\n', 'a: *nope\n', 'a: 1\n  b: 2\n', 'just\nwords: [\n'):
            with self.subTest(broken), self.assertRaises(yaml_lite.YamlError):
                yaml_lite.load_all(broken)


if __name__ == '__main__':
    unittest.main()
