"""Works out which value a Spring Boot application gets for a property, per profile.

Follows Spring Boot's rules for file order, profile groups, multi-document files,
relaxed names and ${placeholders}. Checked against the real thing in tests/spring.
"""
import json
import re
from pathlib import Path

from yaml_lite import Map, Scalar, Seq, YamlError, flatten, load_all

CANONICAL = re.compile(r'[a-z0-9][a-z0-9-]*(\[[^\]]*\])*(\.[a-z0-9][a-z0-9-]*(\[[^\]]*\])*)*$')
ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*$')
ENV_STYLE = re.compile(r'[A-Z][A-Z0-9_]*$')
# Always available: JVM system properties, Spring's random values, variables a container has
ALWAYS = re.compile(r'(random|java|user|os|file|line|path|sun)\.|(HOSTNAME|HOME|PATH|PWD|USER|TMPDIR)$'
                    r'|local\.(server|management)\.port$|PID$')
REMOTE = re.compile(r'(optional:)?(configserver|vault|consul|zookeeper|kubernetes|aws-[a-z-]+|'
                    r'azure[a-z-]*|sm|configtree|nacos|apollo|https?|env):')


class ConfigError(Exception):
    pass


class Entry:
    """One property. `value` is None when it is set but the value isn't in the file, as for a Secret."""
    def __init__(self, key, value, file, line):
        self.key, self.value, self.file, self.line = key, value, file, line
        self.same = uniform(key)


class Document:
    def __init__(self, entries, file):
        self.file = file
        self.entries = entries
        self.expression = None
        for entry in entries:
            if re.fullmatch(r'spring\.(config\.activate\.on-?[pP]rofile|profiles)(\[\d+\])?', entry.key):
                self.expression = (self.expression + ',' if self.expression else '') + (entry.value or '')


def uniform(key):
    """The form in which Spring compares relaxed names: item-price = itemPrice = item_price."""
    return re.sub(r'[^a-z0-9.\[\]]', '', key.lower())


def dashed(name):
    return re.sub(r'(?<=[a-z0-9])([A-Z])', r'-\1', name).replace('_', '-').lower()


def env_name(key):
    """The environment variable Spring Boot documents for a property name."""
    return re.sub(r'_+$', '', re.sub(r'[.\[\]]+', '_', key.replace('-', ''))).upper()


# ---------------------------------------------------------------- reading files

def read(path):
    return Path(path).read_text(encoding='utf-8', errors='replace')


def parse_properties(text, file, first_line=1):
    """A .properties file as Documents. '#---' separates documents."""
    documents, entries = [], []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        number, line = i + first_line, lines[i].lstrip()
        i += 1
        if re.match(r'[#!]---\s*$', line):
            documents.append(Document(entries, file))
            entries = []
            continue
        if not line or line[0] in '#!':
            continue
        while re.search(r'(?<!\\)(\\\\)*\\$', line) and i < len(lines):
            line = line[:-1] + lines[i].lstrip()
            i += 1
        match = re.match(r'((?:\\.|[^\s:=\\])+)\s*[:=]?\s*(.*)$', line)
        if match:
            entries.append(Entry(_unescape(match.group(1)), _unescape(match.group(2)), file, number))
    documents.append(Document(entries, file))
    return documents


def _unescape(text):
    def one(match):
        code = match.group(1)
        return chr(int(code[1:], 16)) if len(code) > 1 else {'n': '\n', 't': '\t', 'r': '\r'}.get(code, code)
    return re.sub(r'\\(u[0-9a-fA-F]{4}|.)', one, text)


def parse_config(text, file, first_line=1):
    if str(file).endswith('.properties'):
        return parse_properties(text, file, first_line)
    try:
        nodes = load_all(text)
    except YamlError as problem:
        raise ConfigError(f'{file}: {problem}. This file could not be read, so nothing was checked.')
    return [Document([Entry(key, value, file, line + first_line - 1) for key, value, line in flatten(node)], file)
            for node in nodes if node is not None]


def matches(expression, active):
    """Spring's profile expressions: 'a & !b', 'a | (b & c)', and comma lists."""
    tokens = re.findall(r'[()&|!,]|[^\s()&|!,]+', expression)

    def either(i):
        left, i = both(i)
        while i < len(tokens) and tokens[i] in '|,':
            right, i = both(i + 1)
            left = left or right
        return left, i

    def both(i):
        left, i = single(i)
        while i < len(tokens) and tokens[i] == '&':
            right, i = single(i + 1)
            left = left and right
        return left, i

    def single(i):
        if i >= len(tokens):
            return False, i
        if tokens[i] == '!':
            value, i = single(i + 1)
            return not value, i
        if tokens[i] == '(':
            value, i = either(i + 1)
            return value, i + 1
        return tokens[i] in active, i + 1

    return either(0)[0]


class ConfigFolder:
    """The application and bootstrap files of one src/main/resources, or those inside a ConfigMap."""
    def __init__(self):
        self.files = {}  # (stem, profile, place, extension order) -> [Document]

    def add(self, name, place, text, shown, first_line=1):
        match = re.fullmatch(r'(application|bootstrap)(?:-(.+))?\.(ya?ml|properties)', name)
        if match:
            order = ('yaml', 'yml', 'properties').index(match.group(3))
            self.files[match.group(1), match.group(2), place, order] = parse_config(text, shown, first_line)
        return bool(match)

    @classmethod
    def read(cls, resources, show):
        folder = cls()
        for place, where in enumerate((resources, resources / 'config')):
            for path in sorted(where.glob('*')) if where.is_dir() else []:
                if path.is_file() and re.fullmatch(r'(application|bootstrap)(-.+)?\.(ya?ml|properties)', path.name):
                    folder.add(path.name, place, read(path), show(path))
        return folder

    def profiles(self):
        return {profile for _, profile, _, _ in self.files if profile}

    def documents(self, stem, profile):
        """Low to high precedence."""
        for key in sorted((k for k in self.files if k[0] == stem and k[1] == profile), key=lambda k: k[2:]):
            yield from self.files[key]


class Environment:
    """Variables, and mounted config files, that the files given with --env hand to the application."""
    def __init__(self):
        self.variables = {}  # name -> Entry
        self.folder = ConfigFolder()
        self.unseen = []     # sources that are referred to but were not given
        self.given = False

    @classmethod
    def read(cls, paths, show):
        self = cls()
        documents = []
        for path in paths:
            self.given = True
            shown, text = show(path), read(path)
            if path.suffix in ('.yml', '.yaml'):
                # Helm: drop lines that are only template code, and blank out the rest
                text = re.sub(r'(?m)^[ \t]*(-[ \t]+)?\{\{-?[^\n]*\}\}[ \t]*$', '', text)
                text = re.sub(r'\{\{.*?\}\}', 'HELM_TEMPLATE', text)
                try:
                    documents += [(node, shown) for node in load_all(text) if isinstance(node, Map)]
                except YamlError as problem:
                    raise ConfigError(f'{shown}: {problem}. This file could not be read, so nothing was checked.')
            elif path.suffix == '.json':
                try:
                    documents.append((_from_json(json.loads(text), text), shown))
                except ValueError as problem:
                    raise ConfigError(f'{shown}: {problem}')
            else:
                for document in parse_properties(re.sub(r'(?m)^\s*export\s+', '', text), shown):
                    for entry in document.entries:
                        self.set(entry.key, entry.value.strip('"\''), shown, entry.line)
        self._manifests(documents)
        return self

    def set(self, name, value, file, line):
        if value is not None and 'HELM_TEMPLATE' in value:
            value = None
        if ENV_NAME.match(name):
            self.variables[name] = Entry(name, value, file, line)

    def _manifests(self, documents):
        maps, wanted, workloads = {}, [], False
        for node, file in documents:
            kind = _text(node.get('kind'))
            if kind in ('ConfigMap', 'Secret'):
                meta = node.get('metadata')
                name = _text(meta.get('name')) if isinstance(meta, Map) else ''
                maps[kind, name] = (node, file)
            else:
                workloads = self._walk(node, file, wanted) or workloads
        for kind, name, file in wanted:
            if (kind, name) in maps:
                self._map(*maps[kind, name], variables=True)
            else:
                self.unseen.append(f'{kind} {name}, used by envFrom in {file}, is not in the files given')
        for node, file in maps.values():
            self._map(node, file, variables=not workloads)

    def _map(self, node, file, variables):
        hidden = _text(node.get('kind')) == 'Secret'
        for part in ('data', 'stringData'):
            data = node.get(part)
            for key, (value, line) in (data.items.items() if isinstance(data, Map) else ()):
                if not isinstance(value, Scalar):
                    continue
                if re.match(r'(application|bootstrap)\b.*\.(ya?ml|properties)$', key):
                    if part == 'data' and hidden:
                        self.unseen.append(f'{key} in the Secret in {file} is encoded')
                    elif 'HELM_TEMPLATE' in value.value and not value.value.strip().count('\n'):
                        self.unseen.append(f'{key} in {file} is filled in by Helm')
                    else:
                        self.folder.add(key, 0, value.value, file, getattr(value, 'block_start', line))
                elif variables:
                    self.set(key, None if hidden else value.value, file, line)

    def _walk(self, node, file, wanted):
        """Finds env lists (Kubernetes, ECS), env maps (Helm values) and environment (Compose)."""
        found = False
        if isinstance(node, Seq):
            for item in node.items:
                found = self._walk(item, file, wanted) or found
            return found
        if not isinstance(node, Map):
            return False
        for key, (value, line) in node.items.items():
            if key in ('env', 'environment', 'secrets') and isinstance(value, Seq):
                for item in value.items:
                    if isinstance(item, Map) and isinstance(item.get('name'), Scalar):
                        known = item.get('value')
                        self.set(_text(item.get('name')), known.value if isinstance(known, Scalar) else None,
                                 file, item.get('name').line)
                        found = True
                    elif isinstance(item, Scalar) and key == 'environment':
                        name, equals, text = item.value.partition('=')
                        self.set(name, text if equals else None, file, item.line)
                        found = True
            elif key in ('env', 'environment') and isinstance(value, Map):
                for name, (item, at) in value.items.items():
                    self.set(name, item.value if isinstance(item, Scalar) else None, file, at)
                    found = True
            elif key == 'envFrom' and isinstance(value, Seq):
                found = True
                for item in value.items if isinstance(value, Seq) else ():
                    for ref, kind in (('configMapRef', 'ConfigMap'), ('secretRef', 'Secret')):
                        target = item.get(ref) if isinstance(item, Map) else None
                        if isinstance(target, Map):
                            wanted.append((kind, _text(target.get('name')), file))
            elif key == 'env_file':
                self.unseen.append(f'env_file in {file}: pass that file with --env too')
            else:
                found = self._walk(value, file, wanted) or found
        return found


def _text(node):
    return node.value if isinstance(node, Scalar) else ''


def _from_json(data, text):
    """JSON as the same nodes. The line of a value is where its text first appears."""
    def line(value):
        at = text.find(json.dumps(value)) if isinstance(value, str) else -1
        return text.count('\n', 0, at) + 1 if at >= 0 else 1
    if isinstance(data, dict):
        node = Map(1)
        node.items = {key: (_from_json(value, text), line(key)) for key, value in data.items()}
        return node
    if isinstance(data, list):
        node = Seq(1)
        node.items = [_from_json(value, text) for value in data]
        return node
    return Scalar('' if data is None else str(data), line(data))


# ---------------------------------------------------------------- resolving

class Resolved:
    """The properties of one run of the application: its files, one set of profiles, one environment."""

    def __init__(self, folder, profiles, environment=None, extra=(), root=None, show=str):
        self.environment = environment or Environment()
        self.unseen = list(self.environment.unseen)
        self.asked = list(profiles)
        self.active = self._activate(folder, self.asked)
        names = self.active or ['default']
        documents = list(extra)
        for stem in ('bootstrap', 'application'):
            for place in (folder, self.environment.folder):
                for profile in [None] + names:
                    documents += [d for d in place.documents(stem, profile)
                                  if d.expression is None or matches(d.expression, names)]
        self.layers = []  # high to low: lists of entries
        for document in documents:
            # An imported file overrides the document that imports it
            self.layers += [document.entries] + self._imports(document, root, show)
        self.layers.reverse()
        self.names = names

    def _activate(self, folder, asked):
        groups, included, default = {}, [], []
        for place in (folder, self.environment.folder):
            for document in place.documents('application', None):
                for entry in document.entries:
                    group = re.fullmatch(r'spring\.profiles\.(group\.(.+?)|include|active)(\[\d+\])?', entry.key)
                    if not group or document.expression:
                        continue
                    names = [n.strip() for n in (entry.value or '').split(',') if n.strip()]
                    if group.group(2):
                        groups.setdefault(group.group(2).strip('[]'), []).extend(names)
                    elif group.group(1) == 'include':
                        included += names
                    else:
                        default += names
        active = []

        def add(name):
            if name not in active:
                active.append(name)
                for member in groups.get(name, []):
                    add(member)
        for name in included + (asked or [n for n in default if '$' not in n]):
            add(name)
        return active

    def _imports(self, document, root, show):
        found = []
        for entry in document.entries:
            if not re.fullmatch(r'spring\.config\.import(\[\d+\])?', entry.key):
                continue
            for target in re.split(r'[,;]', entry.value or ''):
                target = target.strip()
                local = re.fullmatch(r'(?:optional:)?classpath:/?(.+\.(?:ya?ml|properties))', target)
                path = root / local.group(1) if local and root else None
                if path and path.is_file():
                    found += [d.entries for d in parse_config(read(path), show(path))
                              if d.expression is None or matches(d.expression, self.active)]
                elif target:
                    self.unseen.append(f'spring.config.import {target} ({entry.file}:{entry.line})')
        for entry in document.entries:
            if re.fullmatch(r'spring\.cloud\.(config\.uri|vault\.uri|consul\.host)', entry.key):
                self.unseen.append(f'the config server at {entry.key} ({entry.file}:{entry.line})')
        return found

    def get(self, name):
        """The entry Spring would use for ${name}, or None."""
        found = self._variable(name)
        if found:
            return found
        canonical = CANONICAL.match(name)
        same = uniform(name)
        for entries in self.layers:
            for entry in reversed(entries):
                if entry.key == name or (canonical and entry.same == same):
                    return entry
        return None

    def _variable(self, name):
        variables = self.environment.variables
        if not variables:
            return None
        flat = re.sub(r'[.\[\]]+', '_', name)
        if CANONICAL.match(name):
            # MY_ITEMPRICE, and the older MY_ITEM_PRICE
            for wanted in (flat.replace('-', ''), flat.replace('-', '_')):
                for variable, entry in variables.items():
                    if variable.strip('_').lower() == wanted.strip('_').lower():
                        return entry
            return None
        for wanted in (name, name.replace('.', '_'), name.replace('-', '_'), flat.replace('-', '_')):
            for form in (wanted, wanted.upper()):
                if form in variables:
                    return variables[form]
        return None

    def under(self, prefix):
        """True if any property is set below the prefix, as Spring's binder checks for nested objects."""
        same = uniform(prefix)
        if any(e.same.startswith((same + '.', same + '[')) for entries in self.layers for e in entries):
            return True
        start = env_name(prefix) + '_'
        return any(name.upper().startswith(start) for name in self.environment.variables)

    def effective(self):
        """Every property that isn't overridden by a higher source."""
        seen = set()
        for entries in self.layers:
            for entry in reversed(entries):
                if entry.same not in seen:
                    seen.add(entry.same)
                    winner = self._variable(dashed(entry.key)) or entry
                    yield entry.key, winner

    def expand(self, text, depth=0):
        """Resolves ${...} in a value. Returns (text or None if it can't be known, [missing names])."""
        if text is None:
            return None, []
        result, missing, known, last = [], [], True, 0
        for start, end, name, default in placeholders(text):
            result.append(text[last:start])
            last = end
            value = None
            if '${' in name or depth > 20:
                known = False
                continue
            entry = self.get(name)
            if entry:
                value, more = self.expand(entry.value, depth + 1)
                missing += more
            elif ALWAYS.match(name):
                known = False
                continue
            elif default is not None:
                value, more = self.expand(default, depth + 1)
                missing += more
            else:
                missing.append(name)
            if value is None:
                known = False
            else:
                result.append(value)
        result.append(text[last:])
        return (''.join(result) if known and not missing else None), missing


def placeholders(text):
    """Top-level ${name:default} parts as (start, end, name, default or None)."""
    i = 0
    while True:
        start = text.find('${', i)
        if start < 0:
            return
        depth, j, colon = 1, start + 2, None
        while j < len(text) and depth:
            if text.startswith('${', j):
                depth += 1
                j += 2
                continue
            if text[j] == '{':  # as in the common default ${name:#{null}}
                depth += 1
            elif text[j] == '}':
                depth -= 1
            elif text[j] == ':' and depth == 1 and colon is None:
                colon = j
            j += 1
        if depth:
            return
        name = text[start + 2:colon if colon is not None else j - 1].strip()
        yield start, j, name, text[colon + 1:j - 1] if colon is not None else None
        i = j
