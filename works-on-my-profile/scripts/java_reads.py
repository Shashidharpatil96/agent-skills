"""Finds every place where Java code reads a Spring property."""
import os
import re
from bisect import bisect_right
from pathlib import Path

from spring_config import dashed, placeholders, read

SKIP = {'target', 'build', 'out', 'bin', 'node_modules', 'generated'}
TEST_FOLDERS = re.compile(r'(test|it|integration-?test|testFixtures)$', re.I)
# Spring resolves ${...} in these strictly: a missing value stops the application
STRICT = {'Value', 'KafkaListener', 'RetryableTopic', 'Scheduled', 'FeignClient', 'RabbitListener', 'JmsListener',
          'SqsListener', 'RequestMapping', 'GetMapping', 'PostMapping', 'PutMapping', 'DeleteMapping',
          'PatchMapping', 'HttpExchange', 'GetExchange', 'PostExchange', 'CrossOrigin', 'PropertySource'}
REQUIRED = {'NotNull', 'NotBlank', 'NotEmpty'}
COLLECTION = re.compile(r'(List|Set|Map|Collection|Properties|Optional)\b|.*\[\]$')
ZERO = {'int': '0', 'long': '0', 'short': '0', 'byte': '0', 'double': '0.0', 'float': '0.0', 'boolean': 'false',
        'char': 'an empty character'}
UNKNOWN = '\0'
NULL_HANDLED = re.compile(r'\bofNullable\(|"\s*\.\s*equals(IgnoreCase)?\(|[!=]=\s*null|'
                          r'(parseBoolean|requireNonNullElse|hasText|hasLength|isBlank|isEmpty)\(')


def files_below(folder):
    """All files, without build output, hidden folders and test code."""
    for where, folders, names in os.walk(folder):
        in_src = os.path.basename(where) == 'src'
        folders[:] = sorted(f for f in folders if f not in SKIP and not f.startswith('.')
                            and not (in_src and TEST_FOLDERS.match(f)))
        for name in sorted(names):
            yield Path(where, name)


class Read:
    def __init__(self, kind, key, default, file, line, text, scopes, **more):
        self.kind = kind            # annotation, lookup, condition, bound
        self.key, self.default = key, default
        self.file, self.line, self.text = file, line, text
        self.scopes = scopes        # conditions under which this code runs at all
        self.strict = more.get('strict', False)
        self.required = more.get('required', False)
        self.type = more.get('type', '')
        self.fields = more.get('fields')    # nested object: its own reads
        self.condition = more.get('condition')
        self.null_handled = more.get('null_handled', False)


class Source:
    """One Java file. `plain` has comments blanked, `code` has string contents blanked too."""
    def __init__(self, path, shown):
        self.file = shown
        raw = read(path)
        self.plain, self.code = _mask(raw)
        self.lines = raw.split('\n')
        self.starts = [0] + [m.end() for m in re.finditer('\n', raw)]
        self.annotations = list(self._annotations())
        self.runs = self._runs()

    def line(self, at):
        return bisect_right(self.starts, at)

    def text(self, at):
        number = self.line(at)
        text = self.lines[number - 1].strip()
        # An annotation alone on its line says little: add the next line
        while text.startswith('@') and re.search(r'\)$|^@\w+$', text) and number < len(self.lines) and len(text) < 90:
            number += 1
            text += ' ' + self.lines[number - 1].strip()
        return text if len(text) <= 120 else text[:117] + '...'

    def close(self, at):
        """The index after the bracket that closes the one at `at`."""
        pair = {'(': ')', '{': '}', '[': ']'}[self.code[at]]
        depth = 0
        for i in range(at, len(self.code)):
            if self.code[i] == self.code[at]:
                depth += 1
            elif self.code[i] == pair:
                depth -= 1
                if not depth:
                    return i + 1
        return len(self.code)

    def _annotations(self):
        end = 0
        for match in re.finditer(r'@(?!interface\b)([\w.]+)[ \t]*(\()?', self.code):
            if match.start() < end:
                continue
            end = self.close(match.end() - 1) if match.group(2) else match.end()
            arguments = (match.end(), end - 1) if match.group(2) else None
            yield match.start(), end, match.group(1).rsplit('.', 1)[-1], arguments

    def _runs(self):
        """Annotations that stand together, with the extent of what they annotate."""
        runs = []
        for annotation in self.annotations:
            if runs and not self.code[runs[-1][-1][1]:annotation[0]].strip():
                runs[-1].append(annotation)
            else:
                runs.append([annotation])
        return [(run, self._extent(run[-1][1])) for run in runs]

    def _extent(self, at):
        i = at
        while i < len(self.code):
            char = self.code[i]
            if char in '([':
                i = self.close(i)
                continue
            if char == '{':
                return self.close(i)
            if char in ';)':
                return i
            i += 1
        return i


def _mask(raw):
    plain, code = list(raw), list(raw)

    def blank(target, start, end):
        for k in range(start, end):
            if target[k] != '\n':
                target[k] = ' '
    for match in re.finditer(r'"""[\s\S]*?(?<!\\)"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*[\s\S]*?\*/', raw):
        start, end = match.span()
        if raw[start] == '/':
            blank(plain, start, end)
            blank(code, start, end)
        else:
            blank(code, start + 1, end - 1)
    return ''.join(plain), ''.join(code)


def split_top(source, start, end, separator=','):
    """Spans between top-level separators, ignoring those inside brackets and generics."""
    depth, last = 0, start
    for i in range(start, end):
        char = source.code[i]
        if char in '([{<':
            depth += 1
        elif char in ')]}' or (char == '>' and source.code[i - 1] != '-'):
            depth -= 1
        elif char == separator and depth == 0:
            yield last, i
            last = i + 1
    if source.code[last:end].strip():
        yield last, end


class JavaCode:
    def __init__(self, folders, show):
        self.sources, self.kotlin = [], 0
        seen = set()
        for folder in folders:
            for path in files_below(folder):
                if path in seen or path.suffix not in ('.java', '.kt'):
                    continue
                seen.add(path)
                if path.suffix == '.kt':
                    self.kotlin += 1
                else:
                    self.sources.append(Source(path, show(path)))
        self.constants = self._constants()
        self.types = {}
        for source in self.sources:
            for match in re.finditer(r'\b(class|record|enum|interface)\s+(\w+)', source.code):
                self.types.setdefault(match.group(2), []).append((source, match))
        self.reads, self.unclear, self.property_files = [], [], []
        for source in self.sources:
            self._annotation_reads(source)
            self._lookups(source)

    # ------------------------------------------------------------ strings

    def _constants(self):
        found, raw = {}, []
        for source in self.sources:
            for match in re.finditer(r'\bString\s+([A-Z][A-Z0-9_]*)\s*=', source.code):
                end = source.code.find(';', match.end())
                owner = re.findall(r'\b(?:class|interface|enum|record)\s+(\w+)', source.code[:match.start()])
                raw.append((owner[-1] if owner else '', match.group(1), source, match.end(), end))
        for _ in range(3):  # constants made from other constants
            for owner, name, source, start, end in raw:
                text = self.string(source, start, end, found)
                if UNKNOWN not in text:
                    found[owner + '.' + name] = text
        for owner, name, *_ in raw:
            values = {value for key, value in found.items() if key.endswith('.' + name)}
            if len(values) == 1:
                found.setdefault(name, values.pop())
        return found

    def string(self, source, start, end, constants=None):
        """The value of a constant expression. A part that can't be worked out becomes UNKNOWN."""
        constants = self.constants if constants is None else constants
        result = ''
        for start, end in split_top(source, start, end, '+'):
            part = source.plain[start:end].strip()
            if part.startswith('"""'):
                result += part[3:-3].strip()
            elif part.startswith('"'):
                result += re.sub(r'\\(.)', lambda m: {'n': '\n', 't': '\t'}.get(m.group(1), m.group(1)), part[1:-1])
            else:
                own = re.findall(r'\b(?:class|interface|enum|record)\s+(\w+)', source.code[:start])
                names = [o + '.' + part for o in own] + ['.'.join(part.split('.')[-2:]), part]
                result += next((constants[n] for n in names if n in constants), UNKNOWN)
        return result

    def arguments(self, source, span):
        """Annotation arguments: name -> list of strings."""
        found = {}
        for start, end in split_top(source, *span) if span else ():
            named = re.match(r'\s*(\w+)\s*=(?!=)', source.code[start:end])
            name = named.group(1) if named else 'value'
            start += named.end() if named else 0
            if source.code[start:end].strip().startswith('{'):
                start = source.code.index('{', start)
                spans = list(split_top(source, start + 1, source.close(start) - 1))
            else:
                spans = [(start, end)]
            found[name] = [self.string(source, s, e) for s, e in spans]
        return found

    # ------------------------------------------------------------ reads

    def scopes(self, source, at):
        """@Profile and @ConditionalOnProperty that decide whether the code at `at` is used."""
        found = []
        for run, end in source.runs:
            if run[0][0] <= at < end:
                for start, _, name, span in run:
                    if start != at and name == 'Profile':
                        found.append(('profile', self.arguments(source, span).get('value', [])))
                    elif start != at and name in ('ConditionalOnProperty', 'ConditionalOnBooleanProperty'):
                        found.append(('condition', self._condition(source, name, span)))
        return found

    def _condition(self, source, name, span):
        given = self.arguments(source, span)
        prefix = (given.get('prefix') or [''])[0].strip().rstrip('.')
        names = given.get('name') or given.get('value') or []
        having = (given.get('havingValue') or [''])[0]
        if name == 'ConditionalOnBooleanProperty':
            having = having if having and having != UNKNOWN else 'true'
            if 'havingValue' in given and 'false' in source.code[span[0]:span[1]].split('havingValue')[1][:10]:
                having = 'false'
        missing = re.search(r'matchIfMissing\s*=\s*true', source.code[span[0]:span[1]])
        return [f'{prefix}.{n}' if prefix else n for n in names], having, bool(missing)

    def _annotation_reads(self, source):
        for run, _ in source.runs:
            names = {name for _, _, name, _ in run}
            for start, end, name, span in run:
                place = source.file, source.line(start), source.text(start)
                if name == 'ConfigurationProperties':
                    self._bound(source, start, run, self.arguments(source, span), 'Validated' in names)
                    continue
                if name in ('ConditionalOnProperty', 'ConditionalOnBooleanProperty'):
                    condition = self._condition(source, name, span)
                    for key in condition[0]:
                        if UNKNOWN in key:
                            self.unclear.append(place)
                        else:
                            self.reads.append(Read('condition', key, None, *place, self.scopes(source, start),
                                                   condition=condition))
                    continue
                if not span:
                    continue
                if name == 'PropertySource':
                    self.property_files += self.arguments(source, span).get('value', [])
                if '${' not in source.plain[span[0]:span[1]] and not (name == 'Value' and '"' not in source.plain[span[0]:span[1]]):
                    continue
                for values in self.arguments(source, span).values():
                    for value in values:
                        self._placeholders(source, start, value, place, strict=name in STRICT)

    def _placeholders(self, source, start, value, place, strict):
        if UNKNOWN in value:
            self.unclear.append(place)
            return
        for _, _, key, default in placeholders(value):
            if '${' in key:
                self.unclear.append(place)
            else:
                self.reads.append(Read('annotation', key, default, *place, self.scopes(source, start), strict=strict))

    def _lookups(self, source):
        pattern = r'\b(?:\w*[eE]nv(?:ironment)?(?:\(\))?)\s*\.\s*(getProperty|getRequiredProperty)\s*\(|\bSystem\s*\.\s*(getenv)\s*\('
        for match in re.finditer(pattern, source.code):
            method = match.group(1) or match.group(2)
            spans = list(split_top(source, match.end(), source.close(match.end() - 1) - 1))
            if not spans:
                continue
            key = self.string(source, *spans[0])
            place = source.file, source.line(match.start()), source.text(match.start())
            if UNKNOWN in key:
                self.unclear.append(place)
                continue
            # The default is the last argument, unless that is the target type
            default = None
            if method == 'getProperty' and len(spans) > 1 and '.class' not in source.code[slice(*spans[-1])]:
                default = self.string(source, *spans[-1])
                if UNKNOWN in default:
                    default = source.plain[slice(*spans[-1])].strip()
            self.reads.append(Read('getenv' if method == 'getenv' else 'lookup', key, default, *place,
                                   self.scopes(source, match.start()), strict=method == 'getRequiredProperty',
                                   null_handled=method != 'getRequiredProperty' and self._null_handled(source, match.start())))

    def _null_handled(self, source, at):
        """True if the code plainly expects that there may be no value."""
        start = max(source.code.rfind(c, 0, at) for c in ';{}') + 1
        end = source.code.find(';', at)
        if NULL_HANDLED.search(source.code[start:end]):
            return True
        variable = re.search(r'(\w+)\s*=\s*$', source.code[start:at])
        return bool(variable and re.search(r'\b%s\s*[!=]=\s*null|(hasText|hasLength|isBlank|isEmpty|ofNullable)\(\s*%s\b'
                                           % (variable.group(1), variable.group(1)), source.code[end:end + 400]))

    # ------------------------------------------------------------ @ConfigurationProperties

    def _bound(self, source, start, run, given, validated):
        prefix = (given.get('prefix') or given.get('value') or [''])[0]
        after = run[-1][1]
        header = source.code[after:after + 400]
        kind = re.match(r'\s*(?:(?:public|final|static|protected|private|abstract)\s+)*(class|record)\s+(\w+)', header)
        if kind:
            found = (source, re.compile(r'\b(class|record)\s+(\w+)').search(source.code, after))
        else:
            method = re.match(r'\s*(?:(?:public|final|static|protected|private)\s+)*([\w.]+)(?:<[^(]*>)?\s+\w+\s*\(', header)
            found = self._type(method.group(1), source) if method else None
            if not found:
                return  # a class from a library: its fields aren't known
        if UNKNOWN in prefix:
            self.unclear.append((source.file, source.line(start), source.text(start)))
            return
        self.reads += self._fields(found, prefix, self.scopes(source, start), validated, ())

    def _type(self, name, near):
        found = self.types.get(name.split('.')[-1], [])
        found = [f for f in found if f[1].group(1) in ('class', 'record')]
        own = [f for f in found if f[0] is near]
        return (own or found)[0] if own or len(found) == 1 else None

    def _fields(self, found, prefix, scopes, validated, parents):
        source, match = found
        name = match.group(2)
        reads = []
        brace = source.code.find('{', match.end())
        if match.group(1) == 'record':
            open_at = source.code.index('(', match.end())
            parts = [(s, e) for s, e in split_top(source, open_at + 1, source.close(open_at) - 1)]
        else:
            parent = re.search(r'\bextends\s+(\w+)', source.code[match.end():brace])
            base = self._type(parent.group(1), source) if parent else None
            if base and parent.group(1) not in parents:
                reads += self._fields(base, prefix, scopes, validated, parents + (name,))
            parts = self._members(source, brace)
        for start, end in parts:
            field = self._field(source, start, end)
            if not field:
                continue
            type_name, field_name, default, notes, at = field
            key = (prefix + '.' if prefix else '') + dashed(field_name)
            nested = None
            target = None if COLLECTION.match(type_name) else self._type(type_name, source)
            if target and target[1].group(2) not in parents + (name,):
                nested = self._fields(target, key, scopes, validated, parents + (name,))
            read = Read('bound', key, default, source.file, source.line(at), source.text(at), scopes,
                        required=bool(REQUIRED & notes), strict=validated and bool(REQUIRED & notes),
                        type=type_name, fields=nested)
            reads.append(read)
        return reads

    def _members(self, source, brace):
        """Spans of the field declarations directly inside a class body."""
        i = start = brace + 1
        end = source.close(brace) - 1
        while i < end:
            char = source.code[i]
            if char == '(':
                i = source.close(i)
                continue
            if char == '{':
                i = source.close(i)
                # the end of a method or a nested type, unless it is an initializer
                if '=' not in re.sub(r'@\w+\([^)]*\)', '', source.code[start:i].split('{')[0]):
                    start = i
                continue
            if char == ';':
                yield start, i
                start = i + 1
            i += 1

    def _field(self, source, start, end):
        notes, text, default = set(), list(source.code[start:end]), None
        for a, b, name, span in source.annotations:
            if start <= a and b <= end:
                notes.add(name)
                text[a - start:b - start] = ' ' * (b - a)
                if name == 'DefaultValue':
                    default = ','.join(self.arguments(source, span).get('value', []))
                elif name == 'Name':
                    return None
        text = ''.join(text)
        match = re.match(r'\s*(?:(?:private|protected|public|final|volatile|transient)\s+)*'
                         r'([\w.]+(?:\s*<[^=;]*>)?(?:\s*\[\])*)\s+(\w+)\s*(=[\s\S]*)?$', text)
        if not match or match.group(1) in ('static', 'return', 'package', 'import'):
            return None
        if match.group(3):
            at = start + match.start(3) + 1
            default = source.plain[at:end].strip()
            if default == 'null':
                default = None
            elif re.fullmatch(r'"(?:\\.|[^"\\])*"', default):
                default = default[1:-1]
        return re.sub(r'\s', '', match.group(1)), match.group(2), default, notes, start + match.start(2)
