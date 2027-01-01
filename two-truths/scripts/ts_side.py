"""Reads TypeScript: the HTTP calls, and the types the code believes they send and return."""
import os
import re
from collections import namedtuple

Token = namedtuple("Token", "kind text pos")
WORD = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER = re.compile(r"\d[\w.]*")
OPEN, CLOSE = {"(": ")", "{": "}", "[": "]"}, {")", "}", "]"}
VERBS = {"get", "post", "put", "patch", "delete"}
UNKNOWN = "\0"
ANY = {"k": "any"}
# Types whose values are objects at run time, so JSON.parse never produces them.
INSTANCES = {"Date", "Map", "Set", "Dayjs", "Moment", "DateTime"}
CLIENT = re.compile(r"http|axios|api|client|request|rest|ky$", re.I)
NOT_FUNCTIONS = {"if", "for", "while", "switch", "catch", "with", "return"}
ANY_T = ("any",)


def tokenize(text):
    toks, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c in "'\"":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            toks.append(Token("str", text[i + 1:j], i))
            i = j + 1
        elif c == "`":
            j = template_end(text, i)
            toks.append(Token("tpl", text[i + 1:j], i))
            i = j + 1
        elif WORD.match(text, i):
            m = WORD.match(text, i)
            toks.append(Token("id", m.group(), i))
            i = m.end()
        elif NUMBER.match(text, i):
            m = NUMBER.match(text, i)
            toks.append(Token("num", m.group(), i))
            i = m.end()
        elif c == "/" and (not toks or toks[-1].kind == "op" and toks[-1].text not in (")", "]", "}")
                           or toks[-1].text == "return"):
            m = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*").match(text, i)
            toks.append(Token("op", "/regex/" if m else c, i))
            i = m.end() if m else i + 1
        else:
            op = "=>" if text.startswith("=>", i) else "..." if text.startswith("...", i) else \
                "?." if text.startswith("?.", i) else c
            toks.append(Token("op", op, i))
            i += len(op)
    return toks


def template_end(text, i):
    j, n = i + 1, len(text)
    while j < n and text[j] != "`":
        if text[j] == "\\":
            j += 2
        elif text.startswith("${", j):
            j = hole_end(text, j + 2) + 1
        else:
            j += 1
    return j


def hole_end(text, j):
    depth = 0
    while j < len(text):
        if text[j] == "`":
            j = template_end(text, j)
        elif text[j] in "'\"":
            quote, j = text[j], j + 1
            while j < len(text) and text[j] != quote:
                j += 2 if text[j] == "\\" else 1
        elif text[j] == "{":
            depth += 1
        elif text[j] == "}":
            if depth == 0:
                return j
            depth -= 1
        j += 1
    return j


def template_parts(text):
    """Splits a template literal into plain strings and lists of tokens."""
    out, i, plain = [], 0, ""
    while i < len(text):
        if text.startswith("${", i):
            end = hole_end(text, i + 2)
            out += [plain, tokenize(text[i + 2:end])]
            plain, i = "", end + 1
        else:
            plain += text[i]
            i += 1
    return out + [plain]


class TypeField:
    def __init__(self, name, type_, optional, file, pos, env=None):
        self.name, self.type, self.optional, self.file, self.pos, self.env = name, type_, optional, file, pos, env or {}


class Unreadable(Exception):
    pass


class TsFile:
    def __init__(self, path, text):
        self.path, self.text = path, text
        self.toks = tokenize(text) + [Token("end", "", len(text))]
        self.pair, self.decls, self.imports = {}, {}, {}
        self.functions, self.values, self.class_types = [], {}, {}
        stack = []
        for i, t in enumerate(self.toks):
            if t.kind == "op" and t.text in OPEN:
                stack.append(i)
            elif t.kind == "op" and t.text in CLOSE and stack:
                self.pair[stack.pop()] = i
        self.scan()

    # --- types -----------------------------------------------------------

    def parse_type(self, i):
        """Returns (type, next index)."""
        t = self.toks[i]
        if t.text in ("|", "&"):
            i += 1
        parts, (first, i) = [], self.parse_intersection(i)
        parts.append(first)
        while self.toks[i].text == "|":
            part, i = self.parse_intersection(i + 1)
            parts.append(part)
        if self.toks[i].text == "extends" and self.toks[i].kind == "id":
            # Conditional type: read past it, but don't try to evaluate it.
            _, i = self.parse_type(i + 1)
            if self.toks[i].text == "?":
                _, i = self.parse_type(i + 1)
                _, i = self.parse_type(i + 1)
            return ANY_T, i
        return (parts[0] if len(parts) == 1 else ("union", tuple(parts))), i

    def parse_intersection(self, i):
        first, i = self.parse_postfix(i)
        parts = [first]
        while self.toks[i].text == "&":
            part, i = self.parse_postfix(i + 1)
            parts.append(part)
        return (parts[0] if len(parts) == 1 else ("inter", tuple(parts))), i

    def parse_postfix(self, i):
        out, i = self.parse_primary(i)
        while self.toks[i].text == "[" and not self.newline_before(i):
            if self.toks[i + 1].text == "]":
                out, i = ("arr", out), i + 2
            else:
                key, _ = self.parse_type(i + 1)
                out, i = ("index", out, key), self.close(i) + 1
        return out, i

    def newline_before(self, i):
        return "\n" in self.text[self.toks[i - 1].pos:self.toks[i].pos]

    def close(self, i):
        if i not in self.pair:
            raise Unreadable()
        return self.pair[i]

    def parse_primary(self, i):
        t = self.toks[i]
        if t.kind in ("str", "num"):
            return ("lit", t.text if t.kind == "str" else float(t.text) if re.fullmatch(r"[\d.]+", t.text) else 0.0), i + 1
        if t.kind == "tpl":
            return ("ref", "string", ()), i + 1
        if t.text == "-" and self.toks[i + 1].kind == "num":
            return ("lit", 0.0), i + 2
        if t.text == "(":
            end = self.close(i)
            if self.toks[end + 1].text == "=>":
                _, nxt = self.parse_type(end + 2)
                return ANY_T, nxt
            inner, _ = self.parse_type(i + 1)
            return inner, end + 1
        if t.text == "[":
            return ("arr", ANY_T), self.close(i) + 1
        if t.text == "{":
            return self.parse_members(i), self.close(i) + 1
        if t.text in ("keyof", "infer", "unique"):
            inner, nxt = self.parse_postfix(i + 1)
            return ("keyof", inner) if t.text == "keyof" else ANY_T, nxt
        if t.text == "readonly":
            return self.parse_postfix(i + 1)
        if t.text == "typeof":
            i += 2
            while self.toks[i].text == ".":
                i += 2
            return ("typeof", self.toks[i - 1].text), i
        if t.kind != "id":
            raise Unreadable()
        name, i = t.text, i + 1
        while self.toks[i].text == "." and self.toks[i + 1].kind == "id":
            name, i = self.toks[i + 1].text, i + 2
        args = ()
        if self.toks[i].text == "<":
            args, i = self.parse_args(i)
        if name in ("true", "false"):
            return ("ref", "boolean", ()), i
        if self.toks[i].text == "is" and self.toks[i].kind == "id":
            _, i = self.parse_type(i + 1)
            return ("ref", "boolean", ()), i
        return ("ref", name, args), i

    def parse_args(self, i):
        args, i = [], i + 1
        while self.toks[i].text != ">":
            arg, i = self.parse_type(i)
            args.append(arg)
            if self.toks[i].text == ",":
                i += 1
            elif self.toks[i].text != ">":
                raise Unreadable()
        return tuple(args), i + 1

    def parse_members(self, i):
        end, i, members, index = self.close(i), i + 1, [], None
        if self.toks[i].text in ("readonly", "+", "-") and self.toks[i + 1].text in ("[", "readonly"):
            i += 1
        if self.toks[i].text == "[" and self.toks[i + 2].text == "in":
            return ANY_T
        while i < end:
            t = self.toks[i]
            if t.text in (";", ",") and t.kind == "op":
                i += 1
                continue
            if t.text in ("readonly", "get", "set") and self.toks[i + 1].kind in ("id", "str") :
                i += 1
                t = self.toks[i]
            if t.text == "[":
                close = self.close(i)
                if self.toks[close + 1].text == ":":
                    index, i = self.parse_type(close + 2)
                    continue
                raise Unreadable()
            if t.text == "(" or t.text == "<" or t.text == "new":
                i = self.skip_signature(i + (t.text == "new"))
                continue
            i += 1
            optional = self.toks[i].text == "?"
            i += optional
            if self.toks[i].text in ("(", "<"):
                i = self.skip_signature(i)
            elif self.toks[i].text == ":":
                type_, i = self.parse_type(i + 1)
                members.append(TypeField(t.text, type_, optional, self, t.pos))
            else:
                members.append(TypeField(t.text, ANY_T, optional, self, t.pos))
        return ("obj", tuple(members), index)

    def skip_signature(self, i):
        if self.toks[i].text == "<":
            _, i = self.type_params(i)
        i = self.close(i) + 1
        if self.toks[i].text == ":":
            _, i = self.parse_type(i + 1)
        return i

    def type_params(self, i):
        names, i = [], i + 1
        while self.toks[i].text != ">":
            name, default = self.toks[i].text, ANY_T
            i += 1
            if self.toks[i].text == "extends":
                _, i = self.parse_type(i + 1)
            if self.toks[i].text == "=":
                default, i = self.parse_type(i + 1)
            names.append((name, default))
            if self.toks[i].text == ",":
                i += 1
            elif self.toks[i].text != ">":
                raise Unreadable()
        return names, i + 1

    # --- declarations ----------------------------------------------------

    def scan(self):
        constants = []
        for i, t in enumerate(self.toks[:-1]):
            nxt = self.toks[i + 1]
            try:
                if t.kind == "id" and nxt.kind == "id" and (i == 0 or self.toks[i - 1].text != "."):
                    if t.text in ("interface", "class"):
                        self.read_class(i, t.text)
                    elif t.text == "type":
                        self.read_alias(i)
                    elif t.text == "enum":
                        self.read_enum(i)
                    elif t.text in ("const", "let", "var"):
                        constants.append((i, self.read_value(i + 1)))
                if t.text == "import" and t.kind == "id":
                    self.read_import(i)
                if t.text == "(" and i in self.pair and t.kind == "op":
                    self.read_function(i)
            except (Unreadable, IndexError, RecursionError):
                continue
        for i, value in constants:      # only file-level ones; `local` finds those inside functions
            if value and not self.enclosing(i):
                self.values.setdefault(self.toks[i + 1].text, value)

    def read_import(self, i):
        end = i
        while self.toks[end].kind not in ("str", "end") and self.toks[end].text != ";":
            end += 1
        if self.toks[end].kind != "str":
            return
        names = [t.text for t in self.toks[i + 1:end] if t.kind == "id" and t.text not in ("type", "from")]
        for j, name in enumerate(names):
            if j + 2 < len(names) + 0 and names[j + 1] == "as":
                self.imports[names[j + 2]] = (self.toks[end].text, name)
            elif name != "as" and (j == 0 or names[j - 1] != "as"):
                self.imports[name] = (self.toks[end].text, name)

    def read_class(self, i, kind):
        name, j, params, supers = self.toks[i + 1].text, i + 2, [], []
        if self.toks[j].text == "<":
            params, j = self.type_params(j)
        while self.toks[j].text != "{":
            word = self.toks[j].text
            if word not in ("extends", "implements", ","):
                raise Unreadable()
            type_, j = self.parse_type(j + 1)
            if word == "extends" or kind == "interface":
                supers.append(type_)
            while self.toks[j].text == ",":
                type_, j = self.parse_type(j + 1)
                if kind == "interface":
                    supers.append(type_)
        body = self.parse_members(j) if kind == "interface" else self.class_body(j)
        old = self.decls.get(name)
        if old and old[0] == "type" and kind == "interface":
            supers.append(old[2])   # two interfaces with one name are merged
        self.decls[name] = ("type", params, ("inter", tuple(supers) + (body,)) if supers else body)

    def class_body(self, start):
        end, i, members = self.close(start), start + 1, []
        words = {"public", "private", "protected", "readonly", "static", "declare", "override", "abstract", "accessor"}
        while i < end:
            if self.toks[i].text == "@":
                i += 2
                while self.toks[i].text == ".":
                    i += 2
                i = self.close(i) + 1 if self.toks[i].text == "(" else i
                continue
            mods = set()
            while self.toks[i].text in words | {"async", "get", "set"} and self.toks[i + 1].kind in ("id", "str"):
                mods.add(self.toks[i].text)
                i += 1
            t, i = self.toks[i], i + 1
            if t.kind not in ("id", "str"):
                i = self.pair.get(i - 1, i - 1) + 1
                continue
            optional = self.toks[i].text == "?"
            i += self.toks[i].text in ("?", "!")
            if self.toks[i].text in ("(", "<"):
                if self.toks[i].text == "<":
                    _, i = self.type_params(i)
                close = self.close(i)
                if t.text == "constructor":
                    for p in self.read_params(i, words):
                        self.class_types[p.name] = p.type
                        if p.optional != "plain":
                            members.append(TypeField(p.name, p.type, p.optional, self, p.pos))
                i = close + 1
                if self.toks[i].text == ":":
                    _, i = self.parse_type(i + 1)
                if self.toks[i].text == "{":
                    i = self.close(i) + 1
                continue
            type_ = None
            if self.toks[i].text == ":":
                type_, i = self.parse_type(i + 1)
            if self.toks[i].text == "=":
                value, i = self.expression(i + 1)
                self.values.setdefault(t.text, value)
                type_ = type_ or literal_type(value)
            type_ = type_ or ANY_T
            self.class_types[t.text] = type_
            if not {"static", "private", "get", "set"} & mods:
                members.append(TypeField(t.text, type_, optional, self, t.pos))
        return ("obj", tuple(members), None)

    def expression(self, i):
        """Tokens up to the end of an initialiser."""
        start = i
        while True:
            t = self.toks[i]
            if t.kind == "end" or t.kind == "op" and t.text in (";", ",", ")", "}", "]"):
                break
            if i > start and self.newline_before(i) and (t.kind == "id" or t.text in ("@", "#")) \
                    and self.toks[i - 1].text not in ("=>", "=", "+", "?", ":", "(", "&", "|", ".") \
                    and t.text not in ("as", "satisfies"):
                break
            i = self.close(i) + 1 if t.kind == "op" and t.text in OPEN else i + 1
        return self.toks[start:i], i

    def read_alias(self, i):
        name, j, params = self.toks[i + 1].text, i + 2, []
        if self.toks[j].text == "<":
            params, j = self.type_params(j)
        if self.toks[j].text == "=":
            type_, _ = self.parse_type(j + 1)
            self.decls[name] = ("type", params, type_)

    def read_enum(self, i):
        name, j = self.toks[i + 1].text, i + 2
        end, j, values, numeric, keys = self.close(j), j + 1, [], False, []
        while j < end:
            keys.append(self.toks[j].text)
            j += 1
            if self.toks[j].text == "=":
                numeric |= self.toks[j + 1].kind != "str"
                values.append(self.toks[j + 1].text)
                _, j = self.expression(j + 1)
            else:
                numeric = True
            j += 1
        self.decls[name] = ("type", [], ("enum", name, None if numeric else tuple(values), tuple(keys)))

    def read_value(self, i):
        j = i + 1
        if self.toks[j].text == ":":
            _, j = self.parse_type(j + 1)
        return self.expression(j + 1)[0] if self.toks[j].text == "=" else None

    def read_params(self, i, words=()):
        end, i, out = self.close(i), i + 1, []
        while i < end:
            while self.toks[i].text == "@":
                i += 2
                i = self.close(i) + 1 if self.toks[i].text == "(" else i
            is_field = False
            while self.toks[i].text in words and self.toks[i + 1].kind == "id":
                i, is_field = i + 1, True
            i += self.toks[i].text == "..."
            if self.toks[i].text in OPEN:       # destructured parameter
                name, pos, i = "", self.toks[i].pos, self.close(i) + 1
            else:
                name, pos, i = self.toks[i].text, self.toks[i].pos, i + 1
            optional, type_ = self.toks[i].text == "?", ANY_T
            i += optional
            if self.toks[i].text == ":":
                type_, i = self.parse_type(i + 1)
            if self.toks[i].text == "=":
                _, i = self.expression(i + 1)
            out.append(TypeField(name, type_, optional if not words or is_field else "plain", self, pos))
            if self.toks[i].text == ",":
                i += 1
            elif i < end:
                raise Unreadable()
        return out

    def read_function(self, i):
        before = self.toks[i - 1].text if i else ""
        if before in NOT_FUNCTIONS:
            return
        end, returns = self.close(i), None
        j = end + 1
        if self.toks[j].text == ":" and before != "?":
            try:
                returns, j = self.parse_type(j + 1)
            except Unreadable:
                return
        if self.toks[j].text == "=>":
            j += 1
            if self.toks[j].text != "{":
                _, stop = self.expression(j)
            else:
                stop = self.close(j)
        elif self.toks[j].text == "{":
            stop = self.close(j)
        else:
            return
        name = before
        k = i - 1
        if name in ("=", "async"):
            while k > 0 and self.toks[k].text in ("=", "async"):
                k -= 1
            name = self.toks[k].text
        self.functions.append({"name": name, "params": self.read_params(i), "returns": returns, "body": (j, stop)})

    def enclosing(self, i):
        """Functions around a token, innermost first."""
        return sorted((f for f in self.functions if f["body"][0] <= i <= f["body"][1]),
                      key=lambda f: f["body"][1] - f["body"][0])


def literal_type(value):
    if len(value) == 1:
        t = value[0]
        if t.kind in ("str", "tpl"):
            return ("ref", "string", ())
        if t.kind == "num":
            return ("ref", "number", ())
        if t.text in ("true", "false"):
            return ("ref", "boolean", ())
    return None


def split_top(toks, sep=","):
    out, part, depth = [], [], 0
    for t in toks:
        if t.kind == "op":
            depth += (t.text in OPEN) - (t.text in CLOSE)
            if t.text == sep and depth == 0:
                out.append(part)
                part = []
                continue
        part.append(t)
    return out + [part] if part or out else []


class TsSide:
    def __init__(self, files):
        self.files, self.skipped = {}, []
        for path, text in files:
            try:
                self.files[os.path.normpath(path)] = TsFile(path, text)
            except (IndexError, RecursionError):
                self.skipped.append(path)
        self.by_name = {}
        for f in self.files.values():
            for name in f.decls:
                self.by_name.setdefault(name, []).append(f)
        self.calls = [c for f in self.files.values() for c in self.find_calls(f)]

    def find(self, name, near):
        """(file, declaration) for a type name used in `near`, or None."""
        if name in near.decls:
            return near, near.decls[name]
        target, original = near.imports.get(name, (None, name))
        found = self.by_name.get(original, [])
        if target and target.startswith("."):
            base = os.path.normpath(os.path.join(os.path.dirname(near.path), target))
            for path in (base + ".ts", base + ".tsx"):
                if path in self.files and original in self.files[path].decls:
                    return self.files[path], self.files[path].decls[original]
        if len(found) > 1 and target:
            tail = [s for s in target.split("/") if s not in (".", "..")][-2:]
            found = [f for f in found if tail and os.path.splitext(f.path)[0].split(os.sep)[-len(tail):] == tail] or found
        return (found[0], found[0].decls[original]) if len(found) == 1 else None

    # --- shapes ----------------------------------------------------------

    def resolve(self, type_, near, env=None, depth=0):
        env = env or {}
        if depth > 25:
            return ANY
        again = lambda t, n=near, e=env: self.resolve(t, n, e, depth + 1)
        kind = type_[0]
        if kind == "lit":
            return {"k": "string", "values": [type_[1]]} if isinstance(type_[1], str) else {"k": "number"}
        if kind == "arr":
            return {"k": "array", "of": (type_[1], near, env)}
        if kind == "enum":
            return {"k": "string", "values": list(type_[2]), "name": type_[1]} if type_[2] is not None \
                else {"k": "number", "numeric_enum": type_[1]}
        if kind == "union":
            return union([again(t) for t in type_[1]])
        if kind == "inter":
            return self.merge([again(t) for t in type_[1]])
        if kind == "obj":
            if type_[2] is not None and not type_[1]:
                return {"k": "map", "of": (type_[2], near, env)}
            return {"k": "object", "open": type_[2] is not None, "name": None,
                    "fields": {f.name: TypeField(f.name, f.type, f.optional, f.file, f.pos, env) for f in type_[1]}}
        if kind == "index":
            outer, key = again(type_[1]), again(type_[2])
            if outer["k"] == "values":      # (typeof LIST)[number] or (typeof MAP)[keyof typeof MAP]
                return {"k": "string", "values": outer["values"]} if outer["values"] else ANY
            if outer["k"] == "object" and len(key.get("values") or []) == 1 and key["values"][0] in outer["fields"]:
                return self.field_shape(outer["fields"][key["values"][0]])
            return ANY
        if kind == "keyof":
            inner = again(type_[1])
            keys = inner.get("keys") if inner["k"] == "values" else list(inner["fields"]) if inner["k"] == "object" else None
            return {"k": "string", "values": list(keys)} if keys else ANY
        if kind == "typeof":
            found = self.find(type_[1], near)
            if found and found[1][2][0] == "enum":
                _, _, values, keys = found[1][2]
                return {"k": "values", "values": list(values or ()), "keys": list(keys)}
            value = near.values.get(type_[1]) or []
            entries = object_entries(value)
            if entries:
                simple = all(v and v[0].kind == "str" for v in entries.values())
                return {"k": "values", "values": [v[0].text for v in entries.values()] if simple else [], "keys": list(entries)}
            inner = [t for t in value if t.text not in ("[", "]", ",", "as", "const")]
            return {"k": "values", "values": [t.text for t in inner]} if inner and all(t.kind == "str" for t in inner) else ANY
        if kind != "ref":
            return ANY
        name, args = type_[1], type_[2]
        if name in env:
            bound, near2, env2 = env[name]
            return self.resolve(bound, near2, env2, depth + 1)
        if name in ("string", "number", "boolean", "null", "undefined"):
            return {"k": name}
        if name == "bigint":
            return {"k": "instance", "name": "bigint"}
        found = self.find(name, near)
        if not found:
            if name in INSTANCES and name not in self.by_name:
                return {"k": "instance", "name": name}
            if name in ("Array", "ReadonlyArray") and args:
                return {"k": "array", "of": (args[0], near, env)}
            if name in ("Observable", "Promise", "HttpResponse", "AxiosResponse", "Signal") and args:
                return again(args[0])
            if name == "Record" and len(args) == 2:
                return {"k": "map", "of": (args[1], near, env)}
            if name in ("Partial", "Required", "Readonly", "NonNullable", "Pick", "Omit") and args:
                return self.utility(name, again(args[0]), again(args[1]) if len(args) > 1 else None)
            return ANY
        file, (_, params, body) = found
        inner = {p: (args[n], near, env) if n < len(args) else (default, file, {}) for n, (p, default) in enumerate(params)}
        out = self.resolve(body, file, inner, depth + 1)
        return dict(out, name=name) if out["k"] == "object" else out

    def utility(self, name, shape, keys):
        if name == "NonNullable":
            return {k: v for k, v in shape.items() if k != "nullable"}
        if shape["k"] != "object":
            return ANY
        fields = dict(shape["fields"])
        if name in ("Pick", "Omit"):
            if not keys or not keys.get("values"):
                return ANY
            fields = {k: v for k, v in fields.items() if (k in keys["values"]) == (name == "Pick")}
        if name in ("Partial", "Required"):
            fields = {k: TypeField(v.name, v.type, name == "Partial", v.file, v.pos, v.env) for k, v in fields.items()}
        return dict(shape, fields=fields)

    @staticmethod
    def merge(shapes):
        objects = [s for s in shapes if s["k"] == "object"]
        scalar = next((s for s in shapes if s["k"] in ("string", "number")), None)
        if scalar:
            return scalar       # a branded type such as string & { __brand: 'id' }
        out = {"k": "object", "open": len(objects) < len(shapes), "name": None, "fields": {}}
        for s in objects:
            out["open"] |= s["open"]
            out["fields"].update(s["fields"])
        return out if objects else ANY

    def field_shape(self, field):
        return self.resolve(field.type, field.file, field.env)

    def element(self, shape):
        type_, near, env = shape["of"]
        return self.resolve(type_, near, env)

    # --- calls -----------------------------------------------------------

    def find_calls(self, f):
        toks, out = f.toks, []
        for i, t in enumerate(toks[:-1]):
            if t.kind != "id":
                continue
            j, types = i + 1, ()
            if toks[j].text == "<":
                try:
                    types, j = f.parse_args(j)
                except (Unreadable, IndexError):
                    continue
            if toks[j].text != "(" or j not in f.pair or (i and toks[i - 1].text in ("function", "new")):
                continue
            if any(fn["body"][0] == f.pair[j] + 1 for fn in f.functions) or toks[f.pair[j] + 1].text == "{":
                continue        # a method declaration, not a call
            args = split_top(toks[j + 1:f.pair[j]])
            method = i > 1 and toks[i - 1].text in (".", "?.")
            verb = response = body = None
            if method and (t.text in VERBS or t.text == "request"):
                if not types and not CLIENT.search(toks[i - 2].text):
                    continue
                if t.text == "request":
                    if len(args) < 2 or len(args[0]) != 1 or args[0][0].kind != "str":
                        continue
                    verb, args = args[0][0].text.upper(), args[1:]
                else:
                    verb = t.text.upper()
                if verb in ("POST", "PUT", "PATCH") and len(args) > 1:
                    body = args[1]
            elif not method and t.text == "fetch" or not method and types:
                if t.text == "httpResource" and args and "=>" in [x.text for x in args[0]]:
                    args[0] = args[0][[x.text for x in args[0]].index("=>") + 1:]
                options = object_entries(args[1]) if len(args) > 1 else {}
                verb = options["method"][0].text.upper() if options.get("method") and options["method"][0].kind == "str" \
                    else "GET" if "method" not in options else None
                body = options.get("body")
            if not verb or not args or not args[0]:
                continue
            url = self.url(args[0], f, i)
            if "/" not in url.replace(UNKNOWN, "") and not method:
                continue
            if not url.replace(UNKNOWN, "").strip("/") and not types:
                continue
            converted, text_reply = False, False
            around = f.enclosing(i)
            if around:
                start, stop = around[-1]["body"]
                words = {x.text for x in toks[i:stop]}
                converted = bool({"map", "Date", "dayjs", "moment", "parseISO", "then"} & words)
            for arg in args[1:]:
                text_reply |= any(x.text == "responseType" and y.text in ("text", "blob", "arraybuffer", "stream")
                                  for x, _, y in zip(arg, arg[1:], arg[2:]))
            if types:
                response = types[0]
            else:
                response = self.untyped_response(f, i, f.pair[j], around, t.text == "fetch")
            out.append({"file": f, "pos": t.pos, "index": i, "verb": verb, "url": url, "body": body,
                        "response": None if text_reply else response, "converted": converted})
        return out

    def untyped_response(self, f, i, end, around, is_fetch):
        """The declared type when the call itself has none: a return type, or a cast of response.json()."""
        if not around:
            return None
        toks, fn = f.toks, around[0]
        stop = fn["body"][1]
        if is_fetch:
            for j in range(end, stop - 3):
                if [t.text for t in toks[j:j + 4]] == [".", "json", "(", ")"]:
                    k = j + 4
                    while toks[k].text == ")":
                        k += 1
                    if toks[k].text == "as":
                        return f.parse_type(k + 1)[0]
                    k = j
                    while k > fn["body"][0] and toks[k].text not in (";", "{", "}", "=", "return", "=>"):
                        k -= 1
                    if toks[k].text == "return":
                        return fn["returns"] if fn["returns"] and toks[j + 4].text in (";", "}", ")") else None
                    if toks[k].text == "=":
                        while k > fn["body"][0] and toks[k].text not in ("const", "let", "var"):
                            k -= 1
                        if toks[k + 2].text == ":":
                            return f.parse_type(k + 3)[0]
                    return None
            return None
        k = i
        while k > fn["body"][0] and toks[k].text not in (";", "{", "}", "return", "=>", "="):
            k -= 1
        # A piped or chained result may have another type than the call, so it is left alone.
        direct = toks[end + 1].text in (";", "}") or f.newline_before(end + 1) and toks[end + 1].text != "."
        return fn["returns"] if toks[k].text == "return" and direct and toks[i - 2].text != "axios" else None

    def url(self, toks, f, at, depth=0):
        """The URL text with UNKNOWN in place of anything that is not a constant."""
        out = ""
        for part in split_top(toks, "+"):
            if len(part) == 1 and part[0].kind == "str":
                out += part[0].text
            elif len(part) == 1 and part[0].kind == "tpl":
                for piece in template_parts(part[0].text):
                    out += piece if isinstance(piece, str) else self.url(piece, f, at, depth + 1)
            elif part and depth < 6 and all(t.kind == "id" or t.text in (".", "?.", "!") for t in part):
                names = [t.text for t in part if t.kind == "id"]
                value = None
                if len(names) == 1 or names[0] == "this" and len(names) == 2:
                    inside = f.enclosing(at) if len(names) == 1 else []
                    local = next((d for d in (self.local(f, fn, names[0], at) for fn in inside) if d), None)
                    if local:
                        value = local[1]
                    elif not any(p.name == names[0] for fn in inside for p in fn["params"]):
                        value = f.values.get(names[-1]) or (self.exported(names[-1]) if names[-1] in f.imports else None)
                else:
                    value = self.entry(names[-2], names[-1], f)
                out += self.url(value, f, at, depth + 1) if value else UNKNOWN
            else:
                # A helper such as endpointFor('api/orders'): keep the literal, with an unknown start.
                texts = [t for t in part if t.kind in ("str", "tpl") and "/" in t.text]
                is_call = part and part[0].kind == "id" and part[-1].text == ")"
                out += UNKNOWN + "/" + self.url(texts[:1], f, at, depth + 1).lstrip("/") if is_call and len(texts) == 1 and depth < 6 \
                    else UNKNOWN
        return out if toks else UNKNOWN

    def exported(self, name):
        found = [f.values[name] for f in self.files.values() if name in f.values]
        return found[0] if len(found) == 1 else None

    def entry(self, owner, key, near):
        places = [near] if owner in near.values else self.files.values()
        found = [object_entries(f.values[owner]).get(key) for f in places if owner in f.values]
        texts = {"".join(t.text for t in v) for v in found if v}
        return next(v for v in found if v) if len(texts) == 1 else None

    def body_shape(self, toks, f, at, depth=0):
        """What the code sends: a typed variable, an object literal, or JSON.stringify of either."""
        if not toks or depth > 5:
            return ANY
        texts = [t.text for t in toks]
        if "as" in texts and toks[texts.index("as")].kind == "id":
            k = f.toks.index(toks[texts.index("as")])
            return self.resolve(f.parse_type(k + 1)[0], f) if f.toks[k + 1].text != "const" else ANY
        if texts[:4] == ["JSON", ".", "stringify", "("]:
            return self.body_shape(split_top(toks[4:-1])[0], f, at, depth + 1)
        if texts[0] == "{" and texts[-1] == "}":
            out = {"k": "object", "open": False, "name": None, "fields": {}, "literal": True}
            for part in split_top(toks[1:-1]):
                if not part:
                    continue
                if part[0].text == "...":
                    more = self.body_shape(part[1:], f, at, depth + 1)
                    out["open"] |= more["k"] != "object" or more["open"]
                    out["fields"].update(more.get("fields", {}))
                elif part[0].kind in ("id", "str") and (len(part) == 1 or part[1].text == ":"):
                    value = part[2:] or part
                    field = TypeField(part[0].text, ANY_T, False, f, part[0].pos)
                    field.shape = self.body_shape(value, f, at, depth + 1)
                    out["fields"][field.name] = field
                else:
                    out["open"] = True
            return out
        if len(toks) == 1:
            t = toks[0]
            if t.kind == "str":
                return {"k": "string", "values": [t.text]}
            literal = literal_type(toks)
            if literal:
                return self.resolve(literal, f)
            for fn in f.enclosing(at):
                for p in fn["params"]:
                    if p.name == t.text:
                        out = self.resolve(p.type, f)
                        return out
                declared = self.local(f, fn, t.text, at)
                if declared:
                    return self.resolve(declared[0], f) if declared[0] else self.body_shape(declared[1], f, at, depth + 1)
            return ANY
        if texts[:2] == ["this", "."] and len(toks) == 3 and texts[2] in f.class_types:
            return self.resolve(f.class_types[texts[2]], f)
        if texts[-1] == ")" and "(" in texts:
            k = texts.index("(")
            if k in (1, 3) and (k == 1 or texts[0] == "this") and len(split_top(toks, ".")) <= 2:
                made = [fn for fn in f.functions if fn["name"] == texts[k - 1] and fn["returns"]]
                if len(made) == 1:
                    return self.resolve(made[0]["returns"], f)
        return ANY

    def local(self, f, fn, name, at):
        """(type, value) of a variable declared in a function. The value is given only for a const."""
        start = fn["body"][0]
        for j in range(at, start, -1):
            if f.toks[j].text == name and f.toks[j - 1].text in ("const", "let", "var"):
                type_, k = None, j + 1
                if f.toks[k].text == ":":
                    type_, k = f.parse_type(k + 1)
                fixed = f.toks[j - 1].text == "const" and f.toks[k].text == "="
                return type_, f.expression(k + 1)[0] if fixed else None
        return None


def object_entries(toks):
    if not toks or toks[0].text != "{":
        return {}
    end = len(toks) - 1
    while end and toks[end].text != "}":
        end -= 1
    return {p[0].text: p[2:] or p for p in split_top(toks[1:end]) if p and (len(p) == 1 or p[1].text == ":")}


def union(shapes):
    nullable = any(s["k"] in ("null", "undefined") or s.get("nullable") for s in shapes)
    rest = [s for s in shapes if s["k"] not in ("null", "undefined")]
    if not rest:
        return ANY
    kinds = {s["k"] for s in rest}
    if "any" in kinds:
        out = ANY
    elif len(rest) == 1:
        out = rest[0]
    elif kinds == {"string"}:
        known = all(s.get("values") for s in rest)
        out = {"k": "string", "values": [v for s in rest for v in s["values"]]} if known else {"k": "string"}
    elif len(kinds) == 1 and kinds <= {"number", "boolean"}:
        out = rest[0]
    else:
        out = {"k": "any"}
    return dict(out, nullable=True) if nullable else out
