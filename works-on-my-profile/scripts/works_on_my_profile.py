#!/usr/bin/env python3
"""Shows which Spring properties the code reads that will be missing, wrong or local in a given profile."""
import argparse
import difflib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from java_reads import COLLECTION, ZERO, JavaCode, files_below
from spring_config import (ALWAYS, ENV_STYLE, ConfigError, ConfigFolder, Environment, Resolved, env_name, matches, parse_config,
                           placeholders, read, uniform)

SECRET = re.compile(r'passw(or)?d|\bpass\b|_pass\b|pwd|secret|token|credential|(api|access|private|encryption|signing)[-_.]?key|passphrase', re.I)
LOCAL = re.compile(r'\b(localhost|127\.0\.0\.1|host\.docker\.internal)\b|\[::1\]|jdbc:h2:mem'
                   r'|\b(change[-_]me|to[-_]change)\b|^(change[-_ ]?me|changeit|todo|tbd|dummy|fix[-_ ]?me|replace[-_ ]?me|your[-_].*|x{3,})$', re.I)
LAPTOP = re.compile(r'(local|dev|development|test|default|it|h2|embedded)\b', re.I)  # localhost is right in these
SECTIONS = [
    ('MISSING', 'the code reads it, and it has no value'),
    ('WRONG NAME', 'it is set, but the code asks for a name Spring does not match with it'),
    ('UNSET VARIABLE', 'the config refers to it, and nothing sets it'),
    ('EMPTY', 'it is set to nothing, and has a value elsewhere'),
    ('LOCAL VALUE', 'the value only makes sense on a developer machine, or is a dummy'),
    ('FALLS BACK', 'the default in the code is used, and another profile sets a different value'),
    ('SWITCHED OFF', 'a condition on it is met in another profile, but not here'),
]
ORDER = [name for name, _ in SECTIONS]


class Finding:
    def __init__(self, kind, key, effect):
        self.kind, self.key, self.effect = kind, key, effect
        self.reads, self.facts = [], []

    def fact(self, label, text):
        if (label, text) not in self.facts:
            self.facts.append((label, text))

    def add_read(self, read):
        if (read.file, read.line) not in [(r.file, r.line) for r in self.reads]:
            self.reads.append(read)


def shown(key, value):
    """A value as it may be printed: secrets are never shown."""
    if value is None:
        return '(set, value not in this file)'
    if value == '':
        return '(empty)'
    if SECRET.search(key) and not re.fullmatch(r'\$\{[^}:]*\}|true|false', value):
        return '(set, hidden)'
    value = re.sub(r'(\$\{[^}:]*:)([^}]+)\}', lambda m: f'{m.group(1)}(hidden)}}' if SECRET.search(m.group(1)) else m.group(), value)
    value = re.sub(r'//[^/@\s:]+:[^/@\s]+@', '//(hidden)@', value)
    value = re.sub(r'((?:password|secret|token|pwd)=)[^&;\s]+', r'\1(hidden)', value, flags=re.I).replace('\n', ' ')
    return value if len(value) <= 90 else value[:87] + '...'


def code_text(read):
    """The line of code, without a default that may be a secret."""
    text = re.sub(r'(\$\{[^}:]*:)([^}]+)\}', lambda m: f'{m.group(1)}(hidden)}}' if SECRET.search(m.group(1)) else m.group(), read.text)
    if SECRET.search(text) and read.kind != 'annotation':
        text = re.sub(r'(,\s*|=\s*)"[^"]+"', r'\1"(hidden)"', text)
    return text


class App:
    """The Java code and config files of one application."""
    def __init__(self, folder, also, show):
        self.show, self.root = show, folder
        self.resources = find_resources(folder)
        self.folder = ConfigFolder.read(self.resources, show)
        if not self.folder.files:
            raise ConfigError(f'No application.yml or application.properties in {show(self.resources)}.')
        self.java = JavaCode([folder] + also, show)
        self.extra = []
        for name in self.java.property_files:
            path = self.resources / name.split(':')[-1].lstrip('/')
            if name.endswith('.properties') and path.is_file():
                self.extra += parse_config(read(path), show(path))

    def resolve(self, profiles, environment=None):
        return Resolved(self.folder, profiles, environment, self.extra, self.resources, self.show)

    def profiles(self):
        found = self.folder.profiles()
        for documents in self.folder.files.values():
            for document in documents:
                if document.expression and re.fullmatch(r'[\w.,| -]+', document.expression):
                    found |= set(re.findall(r'[\w.-]+', document.expression))
                for entry in document.entries:
                    group = re.match(r'spring\.profiles\.group\.([\w-]+)', entry.key)
                    if group:
                        found.add(group.group(1))
        return found


def find_resources(folder):
    """The src/main/resources that holds the application files below `folder`."""
    found = set()
    for path in files_below(folder):
        if path.name.startswith('application') and path.suffix in ('.yml', '.yaml', '.properties'):
            where = path.parent.parent if path.parent.name == 'config' else path.parent
            if where.as_posix().endswith('src/main/resources'):
                found.add(where)
    if len(found) > 1:
        listed = '\n'.join(f'  {where.parents[2]}' for where in sorted(found))
        raise ConfigError('This folder holds more than one application. Pass the folder of one of them, and the shared '
                          f'modules it uses with --also:\n{listed}')
    if not found:
        raise ConfigError(f'No src/main/resources with an application.yml or application.properties below {folder}.')
    return found.pop()


class Check:
    def __init__(self, app, profiles, environment):
        self.app = app
        self.target = app.resolve(profiles, environment)
        mine = set(self.target.active)
        self.others = [app.resolve([name]) for name in sorted(app.profiles() - mine)]
        self.label = ','.join(profiles)
        self.on_laptop = all(LAPTOP.match(name) for name in self.target.asked or self.target.names)
        self.findings, self.needed, self.elsewhere = {}, {}, []
        self.reads = [r for r in app.java.reads if self.runs(r, self.target)]
        for read_ in self.reads:
            self.check(read_)
        self.check_config()
        self.only_elsewhere()

    # ------------------------------------------------------------ does this code run?

    def runs(self, read_, resolved):
        return all(self.holds(scope, resolved) for scope in read_.scopes)

    def holds(self, scope, resolved):
        kind, detail = scope
        if kind == 'profile':
            return not detail or any('\0' in e or matches(e, resolved.names) for e in detail)
        return self.condition(detail, resolved) is not False

    def condition(self, condition, resolved):
        """True, False, or None when it depends on a value that isn't known."""
        keys, having, if_missing = condition
        for key in keys:
            entry = resolved.get(key)
            if entry is None:
                if not if_missing:
                    return False
                continue
            value, _ = resolved.expand(entry.value)
            if value is None:
                return None
            if value.lower() != having.lower() if having else value.lower() == 'false':
                return False
        return True

    # ------------------------------------------------------------ findings

    def finding(self, kind, key, effect, read_=None):
        found = self.findings.setdefault((kind, uniform(key)), Finding(kind, key, effect))
        if read_:
            found.add_read(read_)
        return found

    def where_set(self, finding, key):
        mine = self.target.get(key)
        for other in self.others:
            entry = other.get(key)
            if entry and not (mine and (mine.file, mine.line) == (entry.file, entry.line)):
                finding.fact('set in', f'{",".join(other.asked)}: {shown(key, entry.value)}  {entry.file}:{entry.line}')

    def check(self, read_):
        if read_.kind == 'bound':
            return self.check_bound(read_)
        if read_.kind == 'condition':
            return self.check_condition(read_)
        key, entry = read_.key, self.target.get(read_.key)
        if entry:
            return self.check_value(key, entry, read_)
        if ALWAYS.match(key):
            return None
        near = self.near(key)
        if read_.default is not None:
            return self.check_default(read_, near)
        effect = ('the application does not start' if read_.strict else
                  'the placeholder is not replaced' if read_.kind == 'annotation' else 'the code gets null')
        if near and near.same == uniform(key):
            return self.wrong_name(read_, near, effect)
        if read_.kind == 'getenv' or ENV_STYLE.match(key):
            return self.need(key, effect, read_=read_)
        if read_.null_handled:
            return None
        found = self.finding('MISSING', key, effect, read_)
        self.where_set(found, key)
        if near:
            found.fact('similar', f'{near.key}  {near.file}:{near.line}')
        found.fact('as variable', env_name(key))
        return None

    def near(self, key):
        """A property the author probably meant: same name in another form, or a likely typo."""
        same, entries = uniform(key), [e for layer in self.target.layers for e in layer]
        for entry in entries:
            if entry.same == same:
                return entry
        read = {uniform(r.key) for r in self.app.java.reads}
        unread = {e.same: e for e in entries if e.same not in read and e.same.count('.') == same.count('.')}
        close = difflib.get_close_matches(same, unread, 1, 0.88)
        return unread[close[0]] if close else None

    def wrong_name(self, read_, near, effect):
        found = self.finding('WRONG NAME', read_.key, effect, read_)
        found.fact('set as', f'{near.key}: {shown(near.key, near.value)}  {near.file}:{near.line}')
        found.fact('why', f'${{{read_.key}}} only matches that exact spelling. Written in lower case with dashes, '
                          f'it matches every spelling')
        self.where_set(found, read_.key)

    def check_default(self, read_, near):
        key = read_.key
        default = read_.default
        value, missing = self.target.expand(default)
        text = shown(key, value if value is not None else default)
        if near and near.same == uniform(key):
            return self.wrong_name(read_, near, f'the default is used: {text}')
        for name in missing:
            self.need(name, 'the application does not start' if read_.strict else 'the code gets no value', read_=read_)
        if value and LOCAL.search(value) and not self.on_laptop:
            found = self.finding('LOCAL VALUE', key, f'the value is {text}, the default in the code', read_)
            return self.where_set(found, key)
        different = [o for o in self.others if o.get(key) and o.expand(o.get(key).value)[0] not in (value, None)]
        if different:
            found = self.finding('FALLS BACK', key, f'the default is used: {text}', read_)
            self.where_set(found, key)
        return None

    def check_value(self, key, entry, read_=None):
        value, missing = self.target.expand(entry.value)
        place = f'{entry.file}:{entry.line}'
        for name in missing:
            strict = read_ is not None and read_.kind != 'bound' and (read_.strict or read_.kind == 'lookup')
            effect = ('the application does not start' if strict and read_.kind == 'annotation' else
                      'the lookup throws an exception' if strict else
                      f'Spring passes on the text ${{{name}}} as the value')
            self.need(name, effect, read_, (key, entry))
        if value == '' and any(o.get(key) and o.get(key).value for o in self.others) and not missing:
            found = self.finding('EMPTY', key, 'the code gets an empty text, and no error', read_)
            found.fact('value', f'(empty)  {place}')
            self.where_set(found, key)
        elif value and LOCAL.search(value) and not self.on_laptop:
            variables = [name for _, _, name, default in placeholders(entry.value or '')
                         if default is not None and ENV_STYLE.match(name) and not self.target.get(name)]
            if variables and not self.target.environment.given:
                # The deployment probably sets it, and nobody has shown us the deployment
                self.needed.setdefault(variables[0], []).append(f'{place}, otherwise {shown(key, value)}')
                return
            found = self.finding('LOCAL VALUE', key, f'the value is {shown(key, value)}', read_)
            found.fact('from', place)
            self.where_set(found, key)

    def need(self, name, effect, read_=None, used=None):
        """A name without a value behind a placeholder. Variables can only be judged when --env was given."""
        dotted = not ENV_STYLE.match(name)
        if dotted or self.target.environment.given:
            old = self.findings.get(('UNSET VARIABLE', uniform(name)))
            found = self.finding('UNSET VARIABLE', name, effect, read_)
            if old and 'not start' in effect:
                old.effect = effect
            if used:
                found.fact('used by', f'{used[0]}  {used[1].file}:{used[1].line}')
            names = list(self.target.environment.variables)
            close = difflib.get_close_matches(name.upper(), [n.upper() for n in names], 1, 0.7)
            if close:
                entry = next(e for n, e in self.target.environment.variables.items() if n.upper() == close[0])
                found.fact('similar', f'{entry.key}  {entry.file}:{entry.line}')
        else:
            places = self.needed.setdefault(name, [])
            place = f'{used[1].file}:{used[1].line}' if used else f'{read_.file}:{read_.line}'
            if place not in places:
                places.append(place)

    def check_condition(self, read_):
        if self.condition(read_.condition, self.target) is not False or self.target.get(read_.key):
            return
        on = [o for o in self.others if self.runs(read_, o) and self.condition(read_.condition, o)]
        if on:
            near = self.near(read_.key)
            found = self.finding('SWITCHED OFF', read_.key, 'not set, so the annotated bean or configuration is not created', read_)
            self.where_set(found, read_.key)
            if near:
                found.fact('similar', f'{near.key}  {near.file}:{near.line}')

    def check_bound(self, read_):
        key = read_.key
        entry = self.target.get(key)
        if entry:
            return self.check_value(key, entry, read_)
        below = self.target.under(key)
        if read_.fields is not None:
            # Spring only creates a nested object if something is set below it, or it has an initial value
            if below or read_.default is not None or not (read_.required or any(o.under(key) for o in self.others)):
                if below or read_.default is not None:
                    for field in read_.fields:
                        self.check_bound(field)
                return None
        elif below:
            return None
        if read_.default is not None:
            return self.check_default(read_, None) if not (read_.fields or COLLECTION.match(read_.type)) else None
        others = [o for o in self.others if o.get(key) or o.under(key)]
        if not (read_.required or others):
            return None
        if read_.strict:
            effect = 'validation fails and the application does not start'
        else:
            effect = f'the field is {ZERO.get(read_.type, "empty or null" if COLLECTION.match(read_.type) else "null")}, and no error is raised'
        found = self.finding('MISSING', key, effect, read_)
        self.where_set(found, key)
        for other in others:
            if not other.get(key):
                found.fact('set in', f'{",".join(other.asked)}: values below {key}')
        near = self.near(key)
        if near:
            found.fact('similar', f'{near.key}  {near.file}:{near.line}')
        found.fact('as variable', env_name(key))
        return None

    def check_config(self):
        """Values that Spring itself or a library reads, such as spring.datasource.url."""
        for key, entry in self.target.effective():
            if not any(uniform(key) in (uniform(f.key) for f in [found]) for found in self.findings.values()
                       if found.kind in ('LOCAL VALUE', 'EMPTY')):
                self.check_value(key, entry)

    def only_elsewhere(self):
        mentioned = {f for _, f in self.findings}
        mine = {e.same.split('[')[0] for layer in self.target.layers for e in layer}
        found = {}
        for other in self.others:
            for key, entry in other.effective():
                same = entry.same.split('[')[0]
                key = key.split('[')[0]
                if same not in mine and same not in mentioned and not self.target.get(key) \
                        and not key.startswith(('spring.config.', 'spring.profiles')):
                    places = found.setdefault(same, (key, []))[1]
                    if other not in [o for o, _ in places]:
                        places.append((other, entry))
        self.elsewhere = [found[same] for same in sorted(found)]


# ---------------------------------------------------------------- output

def explain(app, key, profiles, environment):
    """Which value each profile gets, and who reads it."""
    runs = [(','.join(profiles), app.resolve(profiles, environment))] if profiles else []
    runs += [(name, app.resolve([name])) for name in sorted(app.profiles()) if [name] != profiles]
    runs.append(('(no profile)', app.resolve([])))
    lines, known = [key, ''], False
    for name, resolved in runs:
        entry = resolved.get(key)
        if not entry:
            near = [e for layer in resolved.layers for e in layer if e.same == uniform(key)]
            lines.append(f'  {name:14} not set' + (f', but {near[0].key} is set at {near[0].file}:{near[0].line}' if near else ''))
            known = known or bool(near)
            continue
        known = True
        value, missing = resolved.expand(entry.value)
        text = shown(key, entry.value)
        if value is not None and value != entry.value:
            text += f' = {shown(key, value)}'
        if missing:
            text += f'  ({", ".join(missing)} not set)'
        lines.append(f'  {name:14} {text}  {entry.file}:{entry.line}')
        for layer in resolved.layers:
            for other in layer:
                if other.same == entry.same and other is not entry:
                    lines.append(f'  {"":14}   overrides {shown(key, other.value)}  {other.file}:{other.line}')
    reads, queue = [], list(app.java.reads)
    while queue:
        item = queue.pop(0)
        queue += item.fields or []
        if uniform(item.key) == uniform(key):
            reads.append(f'  read by  {item.file}:{item.line}  {code_text(item)}')
    if not known and not reads:
        raise ConfigError(f'{key} is not set in any profile, and no Java code that this tool can follow reads it.')
    return '\n'.join(lines + [''] + (reads or ['  No Java code that this tool can follow reads it.']))


def count(number, noun):
    return f'{number} {noun}' + ('' if number == 1 else 's')


def report(check, findings, arguments, hidden):
    target, app = check.target, check.app
    lines = [f'Profile {check.label}' + (f', which activates {", ".join(target.active)}' if target.active != target.asked else '')
             + f'. Compared with {", ".join(",".join(o.asked) for o in check.others) or "no other profile"}.',
             f'{count(len({uniform(r.key) for r in check.reads}), "property name")} read by {count(len(app.java.sources), "Java file")}, '
             f'{count(len(target.environment.variables), "variable")} from ' + (', '.join(arguments.env) or 'no environment file')]
    if check.on_laptop:
        lines.append('Addresses such as localhost are expected in this profile, so they are not reported.')
    without = [n for n in target.asked if n != 'default' and n not in app.profiles() | target.environment.folder.profiles()]
    if without:
        lines.append(f'No config is specific to {", ".join(without)}. Check the spelling if you expected some.')
    for text in dict.fromkeys(target.unseen):
        lines.append(f'Not visible here: {text}')
    if target.unseen:
        lines.append('A value may come from there, so check it before you call a property missing.')
    for kind, meaning in SECTIONS:
        group = [f for f in findings if f.kind == kind]
        if not group:
            continue
        lines += ['', f'{kind}: {meaning}']
        for found in group:
            lines += ['', f'  {found.key}', f'    {found.effect}']
            for item in found.reads[:3]:
                lines.append(f'    read at      {item.file}:{item.line}  {code_text(item)}')
            if len(found.reads) > 3:
                lines.append(f'    read at      and {len(found.reads) - 3} more')
            for label, text in found.facts[:8]:
                lines.append(f'    {label:12} {text}')
    if check.needed:
        lines += ['', 'NEEDED FROM THE ENVIRONMENT: pass the deployment file with --env to check these', '']
        for name, places in sorted(check.needed.items()):
            lines.append(f'  {name}  {places[0]}' + (f' and {len(places) - 1} more' if len(places) > 1 else ''))
    if check.elsewhere and not arguments.new_since:
        limit = len(check.elsewhere) if arguments.all else 12
        lines += ['', f'ONLY IN OTHER PROFILES: {len(check.elsewhere)} more, often on purpose', '']
        for key, places in check.elsewhere[:limit]:
            names = ', '.join(','.join(o.asked) for o, _ in places)
            entry = places[0][1]
            lines.append(f'  {key}  ({names}) {shown(key, entry.value)}  {entry.file}:{entry.line}')
        if len(check.elsewhere) > limit:
            lines.append(f'  and {len(check.elsewhere) - limit} more, shown with --all')
    if app.java.unclear:
        lines += ['', f'NOT CHECKED: {count(len(app.java.unclear), "read")} with a name that is built in code', '']
        for file, line, text in app.java.unclear[:None if arguments.all else 5]:
            lines.append(f'  {file}:{line}  {text}')
    if app.java.kotlin:
        lines += ['', f'NOT CHECKED: {count(app.java.kotlin, "Kotlin file")}. Only Java is read.']
    lines += ['', summary(findings, hidden, arguments)]
    return '\n'.join(lines)


def summary(findings, hidden, arguments):
    if not findings:
        text = f'No {"new " if arguments.new_since else ""}findings'
    else:
        text = count(len(findings), 'new finding' if arguments.new_since else 'finding')
    return text + (f' since {arguments.new_since}. {count(hidden, "older one")} not shown.' if arguments.new_since else '.')


def as_json(check, findings):
    return {
        'profile': check.label, 'active': check.target.active, 'not_visible': list(dict.fromkeys(check.target.unseen)),
        'findings': [{'kind': f.kind, 'key': f.key, 'effect': f.effect,
                      'read_at': [f'{r.file}:{r.line}' for r in f.reads],
                      'facts': [{'label': label, 'text': text} for label, text in f.facts]} for f in findings],
        'needed_from_environment': check.needed,
        'only_in_other_profiles': [{'key': key, 'profiles': [','.join(o.asked) for o, _ in places]}
                                   for key, places in check.elsewhere],
        'not_checked': [f'{file}:{line}' for file, line, _ in check.app.java.unclear],
    }


# ---------------------------------------------------------------- git

def git(folder, *command, binary=False):
    done = subprocess.run(['git', '-C', str(folder), *command], capture_output=True)
    if done.returncode:
        raise ConfigError(done.stderr.decode(errors='replace').strip() or 'git failed')
    return done.stdout if binary else done.stdout.decode().strip()


def older_findings(arguments, folder, also, env, base):
    """The findings in the version where this branch started, read from a temporary copy."""
    top = Path(git(folder, 'rev-parse', '--show-toplevel')).resolve()
    start = git(folder, 'merge-base', base, 'HEAD')
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp).resolve()
        with tarfile.open(fileobj=io.BytesIO(git(top, 'archive', start, binary=True))) as archive:
            for member in archive:
                # Plain files only, so nothing can be written outside the copy
                if member.isfile() and member.name.endswith(('.java', '.yml', '.yaml', '.properties', '.json', '.env')):
                    path = temp / member.name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(archive.extractfile(member).read())

        def old(path):
            return temp / path.relative_to(top) if top in path.parents or path == top else path
        try:
            app = App(old(folder), [old(p) for p in also if old(p).exists()], str)
        except ConfigError:
            return set()  # the application is new on this branch
        environment = Environment.read([old(p) for p in env if old(p).exists()], str)
        environment.given = bool(env)
        return set(Check(app, arguments.profiles, environment).findings)


# ---------------------------------------------------------------- command line

def choose_profiles(arguments, app, environment):
    if arguments.profile:
        names = [n.strip() for n in arguments.profile.split(',') if n.strip()]
        unknown = [n for n in names if n not in app.profiles() | environment.folder.profiles()]
        if names == ['default']:
            return names
        if unknown and len(unknown) == len(names):
            raise ConfigError(f'No config file is specific to the profile {", ".join(unknown)}. '
                              f'Profiles found: {", ".join(sorted(app.profiles())) or "none"}. '
                              'Use --profile default to check a run without profiles.')
        return names
    variable = environment.variables.get('SPRING_PROFILES_ACTIVE')
    if variable and variable.value:
        return [n.strip() for n in variable.value.split(',')]
    for name in ('prod', 'production', 'prd'):
        if name in app.profiles():
            return [name]
    raise ConfigError(f'Say which profile to check with --profile. Found: {", ".join(sorted(app.profiles())) or "none"}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', nargs='?', default='.', help='folder of the application (default: here)')
    parser.add_argument('--profile', help='profile to check, or several separated by commas (default: SPRING_PROFILES_ACTIVE '
                                          'from --env, else prod)')
    parser.add_argument('--env', action='append', default=[], metavar='FILE',
                        help='what the deployment sets: Kubernetes, Helm values, Compose, ECS task definition or .env file; repeatable')
    parser.add_argument('--also', action='append', default=[], metavar='DIR', help='shared module whose Java code is used too; repeatable')
    parser.add_argument('--new-since', metavar='BASE', help='only findings that the branch or commit BASE did not have')
    parser.add_argument('--explain', metavar='KEY', help='show which value each profile gets for one property, and who reads it')
    parser.add_argument('--all', action='store_true', help='do not shorten the lists at the end')
    parser.add_argument('--json', metavar='FILE', help='also write the result as JSON')
    arguments = parser.parse_args()
    here = Path.cwd().resolve()

    def show(path):
        path = Path(path).resolve()
        return path.relative_to(here).as_posix() if here in path.parents else path.as_posix()

    try:
        folder = Path(arguments.app).resolve()
        also, env = [Path(p).resolve() for p in arguments.also], [Path(p).resolve() for p in arguments.env]
        for path in [folder] + also + env:
            if not path.exists():
                raise ConfigError(f'{path} does not exist.')
        app = App(folder, also, show)
        environment = Environment.read(env, show)
        if arguments.explain:
            try:
                profiles = choose_profiles(arguments, app, environment)
            except ConfigError:
                if arguments.profile:
                    raise
                profiles = []
            print(explain(app, arguments.explain, profiles, environment))
            return 0
        arguments.profiles = choose_profiles(arguments, app, environment)
        if not app.java.reads and not app.java.sources:
            raise ConfigError(f'No Java code below {show(folder)}.')
        check = Check(app, arguments.profiles, environment)
        old = older_findings(arguments, folder, also, env, arguments.new_since) if arguments.new_since else set()
        findings = sorted((f for key, f in check.findings.items() if key not in old),
                          key=lambda f: (ORDER.index(f.kind), f.key))
        print(report(check, findings, arguments, len(check.findings) - len(findings)))
        if arguments.json:
            Path(arguments.json).write_text(json.dumps(as_json(check, findings), indent=2) + '\n')
    except (ConfigError, OSError) as problem:
        print(problem, file=sys.stderr)
        return 2
    return 1 if findings else 0


if __name__ == '__main__':
    try:
        code = main()
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        code = 1
    sys.exit(code)
