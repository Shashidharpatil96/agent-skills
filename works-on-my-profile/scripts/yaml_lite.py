"""A small YAML reader that keeps line numbers, for config files and manifests.

It reads the YAML people write in application.yml, Kubernetes, Helm and Compose
files. Anything it can't read raises YamlError; it never guesses.
"""
import re


class YamlError(Exception):
    pass


class Scalar:
    def __init__(self, value, line):
        self.value, self.line = value, line


class Seq:
    def __init__(self, line):
        self.items, self.line = [], line


class Map:
    def __init__(self, line):
        self.items, self.line = {}, line  # key -> (node, line of the key)

    def get(self, key):
        found = self.items.get(key)
        return found[0] if found else None


KEY = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|\[[^\]]*\]|[^\s\[\]{}#&*!|>'"%,][^#]*?|[^\s#])\s*:(?=\s|$)''')
ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '0': '\0', '"': '"', '\\': '\\', '/': '/', ' ': ' ',
           'b': '\b', 'e': '\x1b', 'a': '\a', 'f': '\f', 'v': '\v'}


def load_all(text):
    """Returns one node (or None when empty) per document."""
    docs, current = [], []
    for number, line in enumerate(text.lstrip('\ufeff').splitlines(), 1):
        if re.match(r'---(\s|$)', line):
            docs.append(current)
            rest = line[3:].strip()
            current = [(number, '   ' + rest)] if rest and not rest.startswith('#') else []
        elif re.match(r'\.\.\.\s*$', line) or line.startswith('%'):
            continue
        else:
            current.append((number, line))
    docs.append(current)
    return [_Reader(lines).document() for lines in docs]


class _Reader:
    def __init__(self, lines):
        self.lines, self.pos, self.anchors = lines, 0, {}

    def fail(self, why, line=None):
        if line is None:
            line = self.lines[min(self.pos, len(self.lines) - 1)][0]
        raise YamlError(f'line {line}: {why}')

    def peek(self):
        """Skips blanks and comments. Returns (line number, indent, text) or None."""
        while self.pos < len(self.lines):
            number, line = self.lines[self.pos]
            body = line.strip()
            if body and not body.startswith('#'):
                indent = len(line) - len(line.lstrip(' '))
                if line[indent] == '\t':
                    self.fail('a tab is used for indentation')
                return number, indent, line[indent:]
            self.pos += 1
        return None

    def document(self):
        here = self.peek()
        if here is None:
            return None
        node = self.block(here[1])
        if self.peek():
            self.fail('unexpected indentation')
        return node

    def block(self, indent):
        number, _, text = self.peek()
        if text.startswith('- ') or text.rstrip() == '-':
            return self.sequence(indent)
        if KEY.match(text):
            return self.mapping(indent)
        self.pos += 1
        return self.value(text, number, indent - 1)

    def sequence(self, indent):
        node = Seq(self.peek()[0])
        while True:
            here = self.peek()
            if not here or here[1] != indent or not (here[2].startswith('- ') or here[2].rstrip() == '-'):
                return node
            number, _, text = here
            rest = text[1:]
            inner = rest.lstrip()
            if inner and not inner.startswith('#') and (KEY.match(inner) or inner.startswith('- ')):
                # "- name: x" starts a block whose indent is the column of "name"
                column = indent + 1 + len(rest) - len(inner)
                self.lines[self.pos] = (number, ' ' * column + inner)
                node.items.append(self.block(column))
            else:
                self.pos += 1
                node.items.append(self.value(inner, number, indent))

    def mapping(self, indent):
        node, merges = Map(self.peek()[0]), []
        while True:
            here = self.peek()
            if not here or here[1] != indent:
                if here and here[1] > indent:
                    self.fail('unexpected indentation')
                break
            number, _, text = here
            if text.startswith('- '):
                break
            match = KEY.match(text)
            if not match:
                self.fail('expected "key: value"')
            key = _unquote(match.group(1)) if match.group(1)[0] in '"\'' else match.group(1)
            self.pos += 1
            value = self.value(text[match.end():].lstrip(), number, indent, in_map=True)
            if key == '<<':
                merges += value.items if isinstance(value, Seq) else [value]
            else:
                node.items[key] = (value, number)
        for merge in merges:
            for key, found in getattr(merge, 'items', {}).items():
                node.items.setdefault(key, found)
        return node

    def value(self, text, number, indent, in_map=False):
        """The value that starts with `text`; deeper lines belong to it."""
        anchor = None
        while True:
            prop = re.match(r'(&|!)(\S*)\s*', text)
            if not prop:
                break
            if prop.group(1) == '&':
                anchor = prop.group(2)
            text = text[prop.end():]
        node = self.plain_value(text, number, indent, in_map)
        if anchor:
            self.anchors[anchor] = node
        return node

    def plain_value(self, text, number, indent, in_map):
        if not text or text.startswith('#'):
            here = self.peek()
            if here and (here[1] > indent or (in_map and here[1] == indent and re.match(r'-(\s|$)', here[2]))):
                return self.block(here[1])
            return Scalar('', number)
        if text[0] == '*':
            name = text[1:].split()[0]
            if name not in self.anchors:
                self.fail(f'unknown alias *{name}', number)
            return self.anchors[name]
        if text[0] in '|>':
            return self.block_scalar(text, number, indent)
        if text[0] in '"\'':
            while not _closed(text):
                if self.pos >= len(self.lines):
                    self.fail('a quote is never closed', number)
                more = self.lines[self.pos][1].strip()
                text = text[:-1] + more if text.endswith('\\') else text + ('\n' if not more else ' ') + more
                self.pos += 1
            end = _quote_end(text)
            after = text[end:].strip()
            if after and not after.startswith('#'):
                self.fail('text after the closing quote', number)
            return Scalar(_unquote(text[:end]), number)
        if text[0] in '[{':
            while _depth(text) > 0:
                if self.pos >= len(self.lines):
                    self.fail('a bracket is never closed', number)
                text += ' ' + self.lines[self.pos][1].strip()
                self.pos += 1
            node, rest = self.flow(text, number)
            if rest.strip() and not rest.strip().startswith('#'):
                self.fail('text after the closing bracket', number)
            return node
        text = _strip_comment(text)
        while True:  # a plain value may continue on deeper lines
            here = self.peek()
            if not here or here[1] <= indent:
                break
            if KEY.match(here[2]):
                self.fail('unexpected indentation')
            text += ' ' + _strip_comment(here[2])
            self.pos += 1
        return Scalar('' if text in ('~', 'null', 'Null', 'NULL') else text, number)

    def block_scalar(self, text, number, indent):
        header = re.match(r'[|>]([-+]?)(\d?)([-+]?)\s*(#.*)?$', text)
        if not header:
            self.fail('unsupported block text header', number)
        lines = []
        depth = indent + int(header.group(2)) if header.group(2) else None
        if depth is not None and indent < 0:
            depth += 1
        while self.pos < len(self.lines):
            raw = self.lines[self.pos][1]
            if raw.strip():
                here = len(raw) - len(raw.lstrip(' '))
                if depth is None:
                    depth = here
                if here < depth or here <= indent:
                    break
            lines.append(raw[depth:] if depth else raw.strip())
            self.pos += 1
        while lines and not lines[-1].strip():
            lines.pop()
        body = '\n'.join(lines)
        if text[0] == '>':
            body = re.sub(r'(?<!\n)\n(?![\n ])', ' ', body)
        chomp = header.group(1) or header.group(3)
        node = Scalar(body if chomp == '-' or not body else body + '\n', number)
        node.block_start = number + 1
        return node

    def flow(self, text, number):
        text = text.lstrip()
        if text[:1] in ('[', '{'):
            is_map, close = text[0] == '{', ']}'[text[0] == '{']
            node, text = (Map if is_map else Seq)(number), text[1:].lstrip()
            while not text.startswith(close):
                if not text:
                    self.fail('a bracket is never closed', number)
                if is_map:
                    key = re.match(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^:,{}]+?)\s*(:|(?=[,}]))''', text)
                    if not key:
                        self.fail('unsupported inline map', number)
                    name = _unquote(key.group(1)) if key.group(1)[0] in '"\'' else key.group(1).strip()
                    text = text[key.end():].lstrip()
                    if text[:1] in (',', '}'):
                        value = Scalar('', number)
                    else:
                        value, text = self.flow(text, number)
                    node.items[name] = (value, number)
                else:
                    value, text = self.flow(text, number)
                    node.items.append(value)
                text = text.lstrip()
                if text.startswith(','):
                    text = text[1:].lstrip()
                elif not text.startswith(close):
                    self.fail('unsupported inline value', number)
            return node, text[1:]
        if text[:1] in ('"', "'"):
            end = _quote_end(text)
            return Scalar(_unquote(text[:end]), number), text[end:]
        # ${NAME} may stand unquoted inside [a, b]
        match = re.match(r'(?:\$\{[^}]*\}|[^,\[\]{}])*', text)
        value = match.group().strip()
        if value.startswith('*'):
            if value[1:] not in self.anchors:
                self.fail(f'unknown alias {value}', number)
            return self.anchors[value[1:]], text[match.end():]
        if not match.group():
            self.fail('unsupported inline value', number)
        return Scalar('' if value in ('~', 'null') else value, number), text[match.end():]


def _quote_end(text):
    quote, i = text[0], 1
    while i < len(text):
        if quote == '"' and text[i] == '\\':
            i += 2
            continue
        if text[i] == quote:
            if quote == "'" and text[i + 1:i + 2] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    return 0


def _closed(text):
    return _quote_end(text) > 0


def _unquote(text):
    body = text[1:-1]
    if text[0] == "'":
        return body.replace("''", "'")

    def escape(match):
        code = match.group(1)
        return chr(int(code[1:], 16)) if len(code) > 1 else ESCAPES.get(code, code)
    return re.sub(r'\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)', escape, body, flags=re.S)


def _strip_comment(text):
    return re.split(r'\s#', text, maxsplit=1)[0].strip()


def _depth(text):
    depth, i = 0, 0
    while i < len(text):
        if text[i] in '"\'' and (i == 0 or text[i - 1] in ' ,[{:'):
            end = _quote_end(text[i:])
            if not end:
                return 1
            i += end
            continue
        if text[i] == '#' and text[i - 1:i] == ' ':
            break
        depth += (text[i] in '[{') - (text[i] in ']}')
        i += 1
    return depth


def flatten(node, prefix=''):
    """Spring's view of a document: (key, value, line) with a.b[0].c keys."""
    if node is None:
        return
    if isinstance(node, Scalar):
        yield prefix, node.value, node.line
    elif isinstance(node, Seq):
        if not node.items:
            yield prefix, '', node.line
        for index, item in enumerate(node.items):
            yield from flatten(item, f'{prefix}[{index}]')
    else:
        if not node.items and prefix:
            yield prefix, '', node.line
        for key, (value, line) in node.items.items():
            name = prefix + key if key.startswith('[') else f'{prefix}.{key}' if prefix else key
            for found, text, at in flatten(value, name):
                yield found, text, line if isinstance(value, Scalar) else at
