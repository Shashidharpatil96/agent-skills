"""Reads Spring controllers and DTOs, and works out the JSON that Jackson would read and write."""
import re
from collections import namedtuple

Token = namedtuple("Token", "kind text pos")
TOKEN = re.compile(r'''(?P<skip>\s+|//[^\n]*|/\*.*?\*/)|(?P<str>"""(?:\\.|.)*?"""|"(?:\\.|[^"\\\n])*")'''
                   r"""|(?P<chr>'(?:\\.|[^'\\])+')|(?P<id>[A-Za-z_$][\w$]*)|(?P<num>\d[\w.]*)|(?P<op>->|::|.)""", re.S)
MODIFIERS = {"public", "protected", "private", "static", "final", "abstract", "native", "synchronized",
             "transient", "volatile", "strictfp", "default", "sealed"}
OPEN, CLOSE = {"(": ")", "{": "}", "[": "]"}, {")", "}", "]"}

STRINGS = set("""String CharSequence char Character UUID URI URL LocalDate LocalDateTime LocalTime Instant
    OffsetDateTime ZonedDateTime OffsetTime Date Timestamp YearMonth ZoneId Locale Currency""".split())
DATES = set("LocalDate LocalDateTime LocalTime Instant OffsetDateTime ZonedDateTime OffsetTime Date Timestamp YearMonth".split())
NUMBERS = set("""int long short byte double float Integer Long Short Byte Double Float BigDecimal BigInteger Number
    AtomicInteger AtomicLong""".split())
LISTS = set("List Set Collection Iterable ArrayList HashSet LinkedHashSet SortedSet Flux Stream LinkedList".split())
MAPS = set("Map HashMap LinkedHashMap TreeMap SortedMap EnumMap ConcurrentMap".split())
WRAPPERS = set("ResponseEntity HttpEntity Mono CompletableFuture CompletionStage Callable DeferredResult Future".split())
PAGE = {"content": None, "totalElements": "number", "totalPages": "number", "size": "number", "number": "number",
        "numberOfElements": "number", "first": "boolean", "last": "boolean", "empty": "boolean",
        "sort": "any", "pageable": "any"}
SLICE = {k: v for k, v in PAGE.items() if not k.startswith("total")}
VERBS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "PatchMapping": "PATCH",
         "DeleteMapping": "DELETE"}
REQUIRED = {"NotNull", "NotBlank", "NotEmpty"}
ANY = {"k": "any"}


class Member:
    def __init__(self, name, type_, annos, mods, pos, params=(), value=None):
        self.name, self.type, self.annos, self.mods, self.pos = name, type_, annos, mods, pos
        self.params, self.value = params, value


class JavaType:
    def __init__(self, kind, name, annos, file, pos, outer):
        self.kind, self.name, self.annos, self.file, self.pos, self.outer = kind, name, annos, file, pos, outer
        self.tparams, self.supers, self.interfaces = [], [], []
        self.fields, self.methods, self.components, self.constants, self.ctors = [], [], [], [], []
        self.package, self.imports = "", {}


class JavaFile:
    """A small parser for declarations. Method bodies and expressions are skipped."""

    def __init__(self, path, text):
        self.path, self.text, self.types = path, text, []
        self.toks = [Token(m.lastgroup, m.group(), m.start()) for m in TOKEN.finditer(text) if m.lastgroup != "skip"]
        self.toks.append(Token("end", "", len(text)))
        self.i, self.package, self.imports = 0, "", {}
        self.inner_annos = {}   # annotations inside a type, as in List<@Valid Line>
        while self.cur.kind != "end":
            if self.cur.text == "package":
                self.package = self.until(";")
            elif self.cur.text == "import":
                name = self.until(";").replace("static", "", 1)
                self.imports[name.rsplit(".", 1)[-1]] = name
            else:
                before = self.i
                self.member(None)
                self.i = max(self.i, before + 1)

    @property
    def cur(self):
        return self.toks[self.i]

    def take(self, text=None):
        tok = self.cur
        if text is not None and tok.text != text:
            raise ValueError("%s: expected %r, found %r" % (self.path, text, tok.text))
        self.i = min(self.i + 1, len(self.toks) - 1)
        return tok

    def until(self, end):
        self.take()
        out = ""
        while self.cur.text != end and self.cur.kind != "end":
            out += self.take().text
        self.take()
        return out

    def balanced(self):
        """Skips a bracketed group and returns the tokens inside it."""
        start, depth = self.i + 1, 0
        while self.cur.kind != "end":
            text = self.take().text if self.cur.kind == "op" else (self.take(), "")[1]
            depth += (text in OPEN) - (text in CLOSE)
            if depth == 0:
                break
        return self.toks[start:self.i - 1]

    def annotations_and_modifiers(self):
        annos, mods = {}, set()
        while True:
            if self.cur.text == "@" and self.toks[self.i + 1].text != "interface":
                self.take()
                name = self.take().text
                while self.cur.text == ".":
                    self.take()
                    name = self.take().text
                annos[name] = self.balanced() if self.cur.text == "(" else []
            elif self.cur.text in MODIFIERS:
                mods.add(self.take().text)
            elif self.cur.text == "non" and self.toks[self.i + 1].text == "-":
                self.i += 3
            else:
                return annos, mods

    def type(self):
        self.inner_annos.update(self.annotations_and_modifiers()[0])
        if self.cur.text == "?":
            self.take()
            if self.cur.text in ("extends", "super"):
                bounded = self.take().text == "extends"
                inner = self.type()
                return inner if bounded else ("Object", ())
            return ("Object", ())
        name, args = self.take().text, []
        while True:
            if self.cur.text == "<":
                args = self.type_args()
            elif self.cur.text == "." and self.toks[self.i + 1].kind == "id":
                self.take()
                name = self.take().text
            else:
                break
        out = (name, tuple(args))
        while self.cur.text == "[" and self.toks[self.i + 1].text == "]":
            self.i += 2
            out = ("[]", (out,))
        if self.cur.text == "." and self.toks[self.i + 1].text == ".":
            self.i += 3
            out = ("[]", (out,))
        return out

    def member_type(self, annos):
        self.inner_annos = {}
        out = self.type()
        if "Valid" in self.inner_annos:
            annos.setdefault("Valid", [])
        return out

    def type_args(self):
        self.take("<")
        args = []
        while self.cur.text != ">" and self.cur.kind != "end":
            args.append(self.type())
            while self.cur.text in ("extends", "&"):
                self.take()
                self.type()
            if self.cur.text == ",":
                self.take()
            elif self.cur.text != ">":
                raise ValueError("%s: can't read generic type" % self.path)
        self.take(">")
        return args

    def params(self):
        self.take("(")
        out = []
        while self.cur.text != ")" and self.cur.kind != "end":
            annos, mods = self.annotations_and_modifiers()
            type_ = self.member_type(annos)
            pos = self.cur.pos
            name = self.take().text
            while self.cur.text == "[":
                self.balanced()
                type_ = ("[]", (type_,))
            out.append(Member(name, type_, annos, mods, pos))
            if self.cur.text == ",":
                self.take()
            elif self.cur.text != ")":
                raise ValueError("%s: can't read parameters" % self.path)
        self.take(")")
        return out

    def skip_body(self):
        while self.cur.text not in ("{", ";") and self.cur.kind != "end":
            self.balanced() if self.cur.text in OPEN else self.take()
        self.balanced() if self.cur.text == "{" else self.take()

    def member(self, owner):
        annos, mods = self.annotations_and_modifiers()
        tok, nxt = self.cur, self.toks[self.i + 1]
        if tok.text == ";":
            self.take()
        elif tok.text == "{":
            self.balanced()
        elif tok.text == "@" or (tok.text in ("class", "interface", "enum", "record") and nxt.kind == "id"
                                 and self.toks[self.i + 2].text in ("{", "<", "(", "extends", "implements", "permits")):
            self.declaration(annos, owner)
        elif owner is None:
            self.take()
        else:
            if tok.text == "<":
                self.type_args()
            if self.cur.text == owner.name and self.toks[self.i + 1].text in ("(", "{"):
                self.take()
                if self.cur.text == "(":
                    owner.ctors.append(Member(owner.name, None, annos, mods, tok.pos, self.params()))
                self.skip_body()
                return
            type_, name = self.member_type(annos), self.take()
            if self.cur.text == "(":
                owner.methods.append(Member(name.text, type_, annos, mods, name.pos, self.params()))
                self.skip_body()
                return
            while True:
                value = []
                while self.cur.text == "[":
                    self.balanced()
                    type_ = ("[]", (type_,))
                if self.cur.text == "=":
                    self.take()
                    angle = 0
                    while self.cur.kind != "end" and not (self.cur.text == ";" or self.cur.text == "," and angle <= 0):
                        # Commas inside "new HashMap<String, Integer>()" do not start another field.
                        angle += (self.cur.text == "<") - (self.cur.text == ">")
                        start = self.i
                        self.balanced() if self.cur.text in OPEN else self.take()
                        value += self.toks[start:self.i]
                owner.fields.append(Member(name.text, type_, annos, mods, name.pos, value=value))
                if self.cur.text != ",":
                    break
                self.take()
                name = self.take()
            self.take(";")

    def declaration(self, annos, owner):
        kind = self.take().text
        if kind == "@":
            self.take()
            kind = "annotation"
        name = self.take()
        made = JavaType(kind, name.text, annos, self, name.pos, owner)
        made.package, made.imports = self.package, self.imports
        self.types.append(made)
        if self.cur.text == "<":
            made.tparams = [a[0] for a in self.type_args()]
        if kind == "record":
            made.components = self.params()
        while self.cur.text != "{" and self.cur.kind != "end":
            word = self.take().text
            target = made.supers if word == "extends" and kind == "class" else \
                made.interfaces if word in ("extends", "implements") else []
            if word in ("extends", "implements", "permits"):
                target.append(self.type())
                while self.cur.text == ",":
                    self.take()
                    target.append(self.type())
        self.take("{")
        if kind == "enum":
            while self.cur.kind == "id" or self.cur.text == "@":
                const_annos, _ = self.annotations_and_modifiers()
                const, args = self.take(), []
                if self.cur.text == "(":
                    args = self.balanced()
                if self.cur.text == "{":
                    self.balanced()
                made.constants.append((const.text, const_annos, args))
                if self.cur.text == ",":
                    self.take()
        while self.cur.text != "}" and self.cur.kind != "end":
            before = self.i
            self.member(made)
            if self.i == before:
                raise ValueError("%s: can't read the body of %s" % (self.path, made.name))
        self.take()


def unquote(text):
    return text[1:-1].replace('\\"', '"')


def split_args(toks):
    """{'value': [tokens], 'name': [tokens]} for the arguments of an annotation."""
    out, depth, part = {}, 0, []
    for tok in list(toks) + [Token("op", ",", 0)]:
        if tok.kind == "op":
            depth += (tok.text in OPEN) - (tok.text in CLOSE)
            if tok.text == "," and depth == 0:
                if len(part) > 1 and part[1].text == "=":
                    out[part[0].text] = part[2:]
                elif part:
                    out["value"] = part
                part = []
                continue
        part.append(tok)
    return out


def strings(toks):
    return [unquote(t.text) for t in toks if t.kind == "str"]


def has(annos, name, word):
    return name in annos and any(t.text == word for t in annos[name])


def mangle(rest):
    """Jackson 2's default: getURL gives "url", getAName gives "aname"."""
    upper = len(rest) - len(rest.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
    return rest[:upper].lower() + rest[upper:]


def snake(name):
    # Same result as Jackson's SnakeCaseStrategy: a run of capitals gets one underscore.
    return re.sub(r"(?<=[^_A-Z])([A-Z])", r"_\1", name).lower()


def separated(name, mark):
    """Jackson's kebab-case and lower.dot.case split "URLName" as "url-name"; snake_case does not."""
    return re.sub(r"(?<=[^A-Z])([A-Z])|(?<=[A-Z])([A-Z])(?=[a-z])", lambda m: mark + m.group(), name).lower()


STRATEGIES = {
    "snakecase": snake,
    "kebabcase": lambda n: separated(n, "-"),
    "lowerdotcase": lambda n: separated(n, "."),
    "uppersnakecase": lambda n: snake(n).upper(),
    "lowercase": str.lower,
    "uppercamelcase": lambda n: n[:1].upper() + n[1:],
    "lowercamelcase": lambda n: n,
}


def strategy(text):
    key = re.sub(r"strategy|class|[^a-z]", "", text.rsplit("Strategies.", 1)[-1].split(".class")[0].split(".")[-1].lower())
    return STRATEGIES.get(key)


class Prop:
    """One JSON property and the Java member it comes from."""

    def __init__(self, name, type_, cls, env, pos, annos, java):
        self.name, self.type, self.cls, self.env, self.pos, self.annos = name, type_, cls, env, pos, annos
        self.java, self.aliases = java, []


class JavaSide:
    def __init__(self, files, config):
        self.types, self.skipped, self.warnings = [], [], []
        self.config, self.renamer = config, None
        self.by_name = {}
        for path, text in files:
            try:
                self.types += JavaFile(path, text).types
            except (ValueError, IndexError, RecursionError):
                self.skipped.append(path)
        for t in self.types:
            self.by_name.setdefault(t.name, []).append(t)
        self.global_settings(files)
        self.endpoints = self.find_endpoints()

    def global_settings(self, files):
        naming = self.config.get("spring.jackson.property-naming-strategy")
        if not naming:
            for path, text in files:
                m = re.search(r"ropertyNamingStrategy\(\s*([\w.]+(?:\(\))?)", text) if "NamingStrategy" in text else None
                if m:
                    naming = m.group(1)
                    self.warnings.append("naming strategy %s is set in code: %s; assumed to apply to every endpoint"
                                         % (naming, path))
                    break
        self.renamer = strategy(naming) if naming else None
        self.names_unknown = bool(naming) and self.renamer is None
        if self.names_unknown:
            self.warnings.append("unknown naming strategy %s: missing fields are not reported" % naming)
        self.dates_as_numbers = self.config.get("spring.jackson.serialization.write-dates-as-timestamps") == "true"
        self.rejects_unknown = self.config.get("spring.jackson.deserialization.fail-on-unknown-properties") == "true"
        advice = [t for t in self.types if any(i[0] == "ResponseBodyAdvice" for i in t.interfaces)]
        self.wrapped = bool(advice)
        if advice:
            self.warnings.append("%s can change every response (ResponseBodyAdvice), so responses are not compared"
                                 % advice[0].name)

    # --- finding classes -------------------------------------------------

    def find(self, name, near):
        found = self.by_name.get(name, [])
        if len(found) <= 1:
            return found[0] if found else None
        scope = near
        while scope:
            inner = [t for t in found if t.outer is scope]
            if inner:
                return inner[0]
            scope = scope.outer
        wanted = near.imports.get(name)
        for test in (lambda t: wanted and self.full(t) == wanted,
                     lambda t: t.file is near.file,
                     lambda t: not wanted and t.package == near.package and t.outer is None):
            hit = [t for t in found if test(t)]
            if len(hit) == 1:
                return hit[0]
        return None

    @staticmethod
    def full(t):
        names = [t.name]
        while t.outer:
            t = t.outer
            names.insert(0, t.name)
        return ".".join([t.package] + names)

    def text_of(self, toks, near, depth=0):
        """The value of a String expression: literals, constants and +. None when it can't be read."""
        out, i = "", 0
        while i < len(toks):
            tok = toks[i]
            if tok.kind == "str":
                out += unquote(tok.text)
            elif tok.kind == "id" and depth < 5:
                chain = [tok.text]
                while i + 2 < len(toks) and toks[i + 1].text == ".":
                    chain.append(toks[i + 2].text)
                    i += 2
                owner = near if len(chain) == 1 else self.find(chain[-2], near)
                field = None
                while owner and not field:
                    field = next((f for f in owner.fields if f.name == chain[-1] and f.value), None)
                    value = field and self.text_of(field.value, owner, depth + 1)
                    owner = owner.outer
                if not field or value is None:
                    return None
                out += value
            elif tok.text not in ("+", "(", ")"):
                return None
            i += 1
        return out

    # --- endpoints -------------------------------------------------------

    def paths(self, annos, name, near):
        args = split_args(annos.get(name, []))
        toks = args.get("value") or args.get("path") or []
        if not toks:
            return [""]
        if toks[0].text == "{":
            toks = toks[1:-1]
        parts, part = [], []
        for tok in toks + [Token("op", ",", 0)]:
            if tok.text == "," and tok.kind == "op":
                if part:
                    parts.append(self.text_of(part, near))
                part = []
            else:
                part.append(tok)

        def placeholder(m):
            return self.config.get(m.group(1), m.group(3) or "")
        return [re.sub(r"\$\{([^}:]+)(:([^}]*))?\}", placeholder, p) for p in parts if p is not None]

    def find_endpoints(self):
        out = []
        for cls in self.types:
            if cls.kind != "class" or not {"RestController", "Controller"} & set(cls.annos):
                continue
            contracts = [c for c in (self.find(i[0], cls) for i in cls.interfaces) if c]
            base = [cls] + contracts
            owner = next((c for c in base if "RequestMapping" in c.annos), None)
            prefixes = self.paths(owner.annos, "RequestMapping", owner) if owner else [""]
            for method in cls.methods:
                source, where = method, cls
                if not (set(VERBS) | {"RequestMapping"}) & set(method.annos):
                    for c in contracts:
                        for m in c.methods:
                            if m.name == method.name and len(m.params) == len(method.params) and \
                                    (set(VERBS) | {"RequestMapping"}) & set(m.annos):
                                source, where = m, c
                mapping = next((a for a in source.annos if a in VERBS or a == "RequestMapping"), None)
                if not mapping or not ("RestController" in cls.annos or "ResponseBody" in cls.annos
                                       or "ResponseBody" in method.annos or method.type[0] == "ResponseEntity"):
                    continue
                verbs = [VERBS[mapping]] if mapping in VERBS else \
                    [t.text for t in split_args(source.annos[mapping]).get("method", [])
                     if t.text in VERBS.values()] or sorted(VERBS.values())
                body = next((b for b, c in zip(method.params, source.params)
                             if "RequestBody" in b.annos or "RequestBody" in c.annos), None)
                valid = body and any({"Valid", "Validated"} & set(m.params[method.params.index(body)].annos)
                                     for m in (method, source))
                for prefix in prefixes:
                    for path in self.paths(source.annos, mapping, where):
                        path = re.sub(r"\{(\*?\w+)(:(?:[^{}]|\{[^}]*\})*)?\}", r"{\1}", prefix.rstrip("/") + "/" + path.lstrip("/"))
                        for verb in verbs:
                            out.append({"verb": verb, "path": path.rstrip("/") or "/", "cls": cls, "method": method,
                                        "returns": method.type, "body": body, "valid": bool(valid)})
        return out

    # --- JSON shapes -----------------------------------------------------

    def resolve(self, type_, near, env, reading=False, exclude=()):
        """The JSON for a Java type. `reading` is True for request bodies."""
        name, args = type_
        if name in env:
            bound, near2, env2 = env[name]
            return self.resolve(bound, near2, env2, reading, exclude)
        arg = lambda n: {"type": args[n], "near": near, "env": env, "exclude": exclude}
        cls = self.find(name, near)
        if cls is None and name in self.by_name:
            return ANY
        if cls is None:
            if name == "[]" and args[0][0] == "byte":
                return {"k": "string", "java": "byte[]"}
            if name == "[]" or name in LISTS:
                return {"k": "array", "of": arg(0), "java": name} if args else ANY
            if name in MAPS:
                return {"k": "map", "of": arg(1), "java": name} if len(args) == 2 else ANY
            if name in WRAPPERS:
                return self.resolve(args[0], near, env, reading, exclude) if args else ANY
            if name == "Optional":
                return dict(self.resolve(args[0], near, env, reading, exclude), nullable=True) if args else ANY
            if name in ("Page", "PageImpl", "Slice") and args:
                fields = {}
                for key, kind in (SLICE if name == "Slice" else PAGE).items():
                    prop = Prop(key, None, near, env, 0, {}, key)
                    prop.shape = {"k": kind} if kind else {"k": "array", "of": arg(0), "java": "List"}
                    fields[key] = prop
                return {"k": "object", "fields": fields, "open": False, "java": name, "cls": None, "page": True}
            if name in DATES:
                return ANY if self.dates_as_numbers else {"k": "string", "java": name, "date": True}
            if name in STRINGS:
                return {"k": "string", "java": name}
            if name in NUMBERS:
                return {"k": "number", "java": name}
            if name in ("boolean", "Boolean", "AtomicBoolean"):
                return {"k": "boolean", "java": name}
            return ANY
        if {"JsonSerialize", "JsonDeserialize", "JsonComponent"} & set(cls.annos):
            return ANY
        if cls.kind == "enum":
            if any(m.name == "toString" for m in cls.methods):
                return ANY      # Jackson 2 writes the constant's name, Jackson 3 writes toString()
            values = self.enum_values(cls)
            return ANY if values is None else {"k": "string", "values": values, "java": cls.name, "cls": cls}
        if any("JsonValue" in m.annos for m in cls.methods + cls.fields + cls.components):
            return ANY
        bound = {p: (a, near, env) for p, a in zip(cls.tparams, args)}
        for p in cls.tparams[len(args):]:
            bound[p] = (("Object", ()), near, {})
        fields, opened = self.properties(cls, bound, reading)
        return {"k": "object", "fields": {k: v for k, v in fields.items() if k not in exclude},
                "open": opened or self.names_unknown, "java": cls.name, "cls": cls}

    def enum_values(self, cls):
        if "JsonFormat" in cls.annos or "JsonCreator" in {a for m in cls.methods for a in m.annos}:
            return None
        marked = [m for m in cls.methods + cls.fields if "JsonValue" in m.annos]
        if marked:
            # Only the common form: one constructor argument, returned as it is.
            if all(len(a) == 1 and a[0].kind == "str" for _, _, a in cls.constants):
                return [unquote(a[0].text) for _, _, a in cls.constants]
            return None
        return [(strings(a["JsonProperty"]) or [n])[0] if "JsonProperty" in a else n for n, a, _ in cls.constants]

    def inherited_annotations(self, cls, depth=0):
        """Jackson applies class annotations of a parent to its subclasses, unless they have their own."""
        out = {}
        for sup in (cls.supers + cls.interfaces)[::-1]:
            parent = self.find(sup[0], cls)
            if parent and parent is not cls and depth < 10:
                out.update(self.inherited_annotations(parent, depth + 1))
        out.update({k: v for k, v in cls.annos.items() if k.startswith("Json")})
        return out

    def properties(self, cls, env, reading, seen=()):
        """(name -> Prop, open). `open` means there may be properties this reader can't see."""
        class_annos = self.inherited_annotations(cls)
        opened = bool({"JsonTypeInfo", "JsonAutoDetect", "JsonIdentityInfo", "JsonFilter", "JsonAppend"} & set(class_annos))
        opened |= has(cls.annos, "Accessors", "fluent")
        fields = {}
        for sup in cls.supers:
            parent = self.find(sup[0], cls)
            if parent is None or parent in seen:
                opened = True
                continue
            inner = {p: (a, cls, env) for p, a in zip(parent.tparams, sup[1])}
            more, more_open = self.properties(parent, inner, reading, seen + (cls,))
            fields.update(more)
            opened |= more_open
        if cls.kind == "interface":
            for sup in cls.interfaces:
                parent = self.find(sup[0], cls)
                if parent is None or parent in seen:
                    opened = True
                    continue
                inner = {p: (a, cls, env) for p, a in zip(parent.tparams, sup[1])}
                more, more_open = self.properties(parent, inner, reading, seen + (cls,))
                fields.update(more)
                opened |= more_open

        groups = {}   # implicit name -> [(member, visible, how)]

        def add(implicit, member, visible, how):
            groups.setdefault(implicit, []).append((member, visible, how))

        lombok = set(cls.annos)
        for c in cls.components:
            add(c.name, c, True, c.name)
        for f in cls.fields:
            if "static" in f.mods:
                continue
            if "transient" not in f.mods:
                add(f.name, f, "public" in f.mods, f.name)
            cap = f.name[:1].upper() + f.name[1:]
            is_flag = f.type[0] == "boolean"
            stem = f.name[2:] if is_flag and re.match(r"is[A-Z]", f.name) else cap
            hidden = has(f.annos, "Getter", "NONE") or has(f.annos, "Getter", "PRIVATE")
            if ({"Data", "Getter", "Value"} & lombok or "Getter" in f.annos) and not hidden:
                add(mangle(stem), Member(f.name, f.type, {}, set(), f.pos), True, ("is" if is_flag else "get") + stem + "()")
            if {"Data", "Setter"} & lombok and "final" not in f.mods or "Setter" in f.annos:
                # Lombok copies @JsonProperty to the setter, which renames the getter's property too.
                copied = {a: v for a, v in f.annos.items() if a in ("JsonProperty", "JsonAlias")}
                add(mangle(stem), Member(f.name, f.type, copied, set(), f.pos), reading, "set" + stem + "()")
            if "Accessors" in f.annos:
                opened = True
        for m in cls.methods:
            if "static" in m.mods or not ("public" in m.mods or cls.kind == "interface"
                                          or {"JsonProperty", "JsonGetter", "JsonSetter"} & set(m.annos)):
                continue
            if "JsonAnyGetter" in m.annos or "JsonAnySetter" in m.annos:
                opened = True
            elif not m.params and m.type[0] != "void":
                if re.match(r"get.", m.name) and m.name != "getClass":
                    add(mangle(m.name[3:]), m, True, m.name + "()")
                elif re.match(r"is.", m.name) and m.type[0] in ("boolean", "Boolean"):
                    add(mangle(m.name[2:]), m, True, m.name + "()")
                elif {"JsonProperty", "JsonGetter"} & set(m.annos):
                    add(m.name, m, True, m.name + "()")
            elif reading and len(m.params) == 1 and re.match(r"set.", m.name):
                add(mangle(m.name[3:]), Member(m.name, m.params[0].type, m.annos, m.mods, m.pos), True, m.name + "()")
        if reading:
            for ctor in cls.ctors:
                for p in ctor.params:
                    add(p.name, p, True, "constructor")

        renamer = self.renamer
        if "JsonNaming" in class_annos:
            renamer = strategy("".join(t.text for t in class_annos["JsonNaming"]))
            opened |= renamer is None
        ignored = set(strings(split_args(class_annos.get("JsonIgnoreProperties", [])).get("value", [])))
        for implicit, members in groups.items():
            annos = {}
            for member, _, _ in members:
                for key, value in member.annos.items():
                    annos.setdefault(key, value)
            explicit = [a for a in ("JsonProperty", "JsonGetter", "JsonSetter") if a in annos]
            if not explicit and not any(visible for _, visible, _ in members):
                continue
            if reading and all(how.endswith("()") and not how.startswith("set") for _, _, how in members) \
                    and members[0][0].type[0] not in LISTS | MAPS:
                continue        # a getter alone can't receive a value
            if "JsonIgnore" in annos and not has(annos, "JsonIgnore", "false"):
                continue
            if "JsonBackReference" in annos or has(annos, "JsonProperty", "READ_ONLY" if reading else "WRITE_ONLY"):
                continue
            # The type and position come from the field when there is one; the getter says how it is exposed.
            shown = next((m for m in members if m[1]), members[0])
            origin = members[0][0]
            if "JsonUnwrapped" in annos:
                inner = self.resolve(origin.type, cls, env, reading)
                if inner["k"] == "object" and not has(annos, "JsonUnwrapped", "prefix"):
                    fields.update(inner["fields"])
                    opened |= inner["open"]
                else:
                    opened = True
                continue
            name = None
            for a in explicit:
                args = split_args(annos[a])
                name = name or (self.text_of(args["value"], cls) if args.get("value") else None)
                opened |= bool(args.get("value")) and name is None
            if not name:
                name = renamer(implicit) if renamer else implicit
            if name in ignored:
                continue
            prop = Prop(name, shown[0].type if shown[2].endswith("()") else origin.type, cls, env, origin.pos, annos, shown[2])
            if reading and "JsonAlias" in annos:
                prop.aliases = strings(annos["JsonAlias"])
            fields[name] = prop
        for name in ignored:
            fields.pop(name, None)
        if not fields and cls.kind != "interface":
            opened = True
        return fields, opened

    def shape_of(self, item, reading=False):
        """The shape of a property, or of the element of an array or map."""
        if isinstance(item, dict):
            return self.resolve(item["type"], item["near"], item["env"], reading, item.get("exclude", ()))
        if hasattr(item, "shape"):
            return item.shape
        if {"JsonSerialize", "JsonDeserialize", "JsonIdentityReference", "JsonRawValue"} & set(item.annos):
            return ANY
        if "JsonFormat" in item.annos:
            shape = split_args(item.annos["JsonFormat"]).get("shape")
            if shape and shape[-1].text == "STRING":
                return {"k": "string", "java": item.type[0]}
            if shape:
                return ANY
        skip = strings(split_args(item.annos.get("JsonIgnoreProperties", [])).get("value", []))
        out = self.resolve(item.type, item.cls, item.env, reading, skip)
        return dict(out, nullable=True) if "Nullable" in item.annos else out

    @staticmethod
    def is_required(prop):
        for name in REQUIRED & set(prop.annos):
            if "groups" not in split_args(prop.annos[name]):
                return name
        return None
