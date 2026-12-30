"""Split Java, JavaScript/TypeScript and Python source into comparable statements.

This is a tolerant tokenizer, not a compiler front end. It has to give the same
statement the same token list wherever it sits and however it is wrapped.
"""
import re

LANGUAGES = {
    ".java": "java", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js",
    ".ts": "js", ".tsx": "js", ".mts": "js", ".cts": "js", ".py": "py",
}
WORD = re.compile(r"[^\W\d][\w$]*|\$[\w$]*|#[^\W\d]\w*")
NUMBER = re.compile(r"0[xXbBoO][\da-fA-F_]+[nLl]?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[a-zA-Z]?")
OPERATOR = re.compile(
    r">>>=|\.\.\.|===|!==|\*\*=|<<=|>>=|&&=|\|\|=|\?\?=|//=|->|=>|==|!=|<=|>=|&&|\|\||\?\?|\?\.|::|:="
    r"|\+\+|--|\+=|-=|\*=|/=|%=|&=|\|=|\^=|\*\*|<<|.", re.S)
PY_STRING = re.compile(r"(?i)(?:[rbuft]{0,2})('''|\"\"\"|'|\")")

CONTROL = {"if", "else", "for", "while", "switch", "case", "default", "do", "elif", "match", "assert"}
HANDLING = {"try", "catch", "finally", "except", "with"}
PAREN_HEADS = {"if", "for", "while", "switch", "catch", "try", "synchronized"}
PY_COMPOUND = {"if", "elif", "else", "for", "while", "try", "except", "finally", "with", "def", "class", "async",
               "match", "case"}
TYPE_WORDS = {"class", "interface", "enum", "record"}
CLOSERS = {"(": ")", "[": "]", "{": "}"}
# A JavaScript line that ends or starts with one of these continues the statement.
JS_OPEN_END = {"const", "let", "var", "new", "extends", "implements", "typeof", "function", "in", "of", "async",
               "export", "default", "public", "private", "protected", "static", "readonly", "abstract"}


class Token:
    __slots__ = ("type", "text", "line", "col", "newline", "spaced")

    def __init__(self, type_, text, line, col, newline, spaced=False):
        self.type, self.text, self.line, self.col = type_, text, line, col
        self.newline, self.spaced = newline, spaced


class Scope:
    """The function or class that a statement belongs to."""

    def __init__(self, name, is_function, outer=None):
        self.name, self.is_function, self.locals = name, is_function, set()
        self.path = (outer.path if outer else ()) + (name,)


class Statement:
    def __init__(self, path, line, tokens, kind, scope, parent, index, source=()):
        self.path, self.line, self.tokens, self.kind = path, line, tokens, kind
        self.scope, self.parent, self.index = scope, parent, index
        self.declares = None   # name of the function, class or field declared here
        self.target = None     # for annotations: the name of the thing annotated
        self.key = " ".join(tokens)
        self.source = source   # the Token behind each entry of tokens, for display
        self.text = self.key

    def excerpt(self, start, end):
        return _join(self.source[start:end])

    @property
    def where(self):
        return "%s:%d" % (self.path, self.line)


def _join(tokens):
    """Source text of the tokens on one line, spaced as the author wrote it."""
    text = "".join((" " if t.spaced and i else "") + " ".join(t.text.split()) for i, t in enumerate(tokens))
    return re.sub(r"(?<=[(\[]) | (?=[)\].])", "", text)


def _quoted_end(src, start, quote):
    """Index just after the closing quote, or None if the string isn't closed."""
    i, multi = start, len(quote) == 3
    while i < len(src):
        if src[i] == "\\":
            i += 2
        elif src.startswith(quote, i):
            return i + len(quote)
        elif src[i] == "\n" and not multi:
            return None
        else:
            i += 1
    return None


def _template_end(src, start):
    i = start
    while i < len(src):
        if src[i] == "\\":
            i += 2
        elif src[i] == "`":
            return i + 1
        elif src.startswith("${", i):
            depth, i = 1, i + 2
            while i < len(src) and depth:
                if src[i] == "`":
                    i = _template_end(src, i + 1)
                    continue
                depth += {"{": 1, "}": -1}.get(src[i], 0)
                i += 1
        else:
            i += 1
    return len(src)


def _regex_end(src, start):
    i, in_class = start, False
    while i < len(src) and src[i] != "\n":
        if src[i] == "\\":
            i += 1
        elif src[i] == "[":
            in_class = True
        elif src[i] == "]":
            in_class = False
        elif src[i] == "/" and not in_class:
            return re.compile(r"[a-z]*").match(src, i + 1).end()
        i += 1
    return None


def tokenize(src, lang):
    tokens, i, line, line_start, newline, last = [], 0, 1, 0, True, None

    def add(type_, end):
        nonlocal i, line, line_start, newline, last
        text = src[i:end]
        token = Token(type_, text, line, i - line_start, newline, i > 0 and src[i - 1].isspace())
        tokens.append(token)
        if type_ != "comment":
            last = token
        breaks = text.count("\n")
        if breaks:
            line += breaks
            line_start = i + text.rindex("\n") + 1
        newline, i = False, end

    while i < len(src):
        ch = src[i]
        if ch == "\n":
            line, line_start, newline, i = line + 1, i + 1, True, i + 1
        elif ch.isspace() or ch == "\ufeff":
            i += 1
        elif lang == "py" and ch == "\\" and src[i + 1:i + 2] == "\n":
            line, line_start, i = line + 1, i + 2, i + 2
        elif (lang == "py" and ch == "#") or (lang != "py" and src.startswith("//", i)):
            end = src.find("\n", i)
            add("comment", len(src) if end < 0 else end)
        elif lang != "py" and src.startswith("/*", i):
            end = src.find("*/", i + 2)
            add("comment", len(src) if end < 0 else end + 2)
        elif lang == "py" and PY_STRING.match(src, i):
            m = PY_STRING.match(src, i)
            add("string", _quoted_end(src, m.end(), m.group(1)) or m.end())
        elif lang != "py" and ch in "\"'":
            quote = '"""' if lang == "java" and src.startswith('"""', i) else ch
            end = _quoted_end(src, i + len(quote), quote)
            add("string" if end else "op", end or i + 1)
        elif lang == "js" and ch == "`":
            add("string", _template_end(src, i + 1))
        elif lang == "js" and ch == "/" and _regex_end(src, i + 1) and (
                last is None or last.text in ("return", "typeof", "case")
                or (last.type == "op" and last.text not in (")", "]", "}"))) and not (last and last.text == "<"):
            add("string", _regex_end(src, i + 1))
        elif WORD.match(src, i):
            add("word", WORD.match(src, i).end())
        elif ch.isdigit() or (ch == "." and src[i + 1:i + 2].isdigit()):
            add("number", NUMBER.match(src, i).end())
        else:
            add("op", OPERATOR.match(src, i).end())
    return tokens


def _match_close(texts, start):
    """Index of the bracket that closes texts[start], or None."""
    depth = 0
    for i in range(start, len(texts)):
        if texts[i] in CLOSERS:
            depth += 1
        elif texts[i] in (")", "]", "}"):
            depth -= 1
            if depth == 0:
                return i
    return None


def _is_word(text):
    return bool(WORD.fullmatch(text))


def _declared_block(texts, lang):
    """(name, is_function) for a class or function header, else (None, False)."""
    for i, text in enumerate(texts[:-1]):
        if text in TYPE_WORDS and _is_word(texts[i + 1]) and (i == 0 or texts[i - 1] != "."):
            if "(" not in texts[:i] and "=" not in texts[:i]:
                return texts[i + 1], False
    if not texts or texts[0] in CONTROL | HANDLING | {"return", "throw", "new", "."}:
        return None, False
    if texts[-1] == "=>" and "=" in texts:
        if sum(texts.count(b) for b in "([") == sum(texts.count(b) for b in ")]"):
            names = [t for t in texts[:texts.index("=")] if _is_word(t) and t not in JS_OPEN_END]
            return (names[0], True) if names else (None, False)
    if "(" not in texts:
        return None, False
    paren = texts.index("(")
    close = _match_close(texts, paren)
    if close is None or "=" in texts[:paren] or paren == 0:
        return None, False
    rest, name = texts[close + 1:], paren - 1
    if rest and rest[0] not in ("throws", ":"):
        return None, False
    if texts[name] == ">":
        while name > 0 and texts[name] != "<":
            name -= 1
        name -= 1
    if name < 0 or not _is_word(texts[name]) or texts[name] == "function":
        return None, False
    if name > 0 and texts[name - 1] in (".", "new"):
        return None, False
    return texts[name], True


def _field_name(texts):
    head = texts[:texts.index("=")] if "=" in texts else texts
    if "(" in head:
        return None
    if ":" in head:
        head = head[:head.index(":")]
    return head[-1] if head and _is_word(head[-1]) and head[-1] not in JS_OPEN_END else None


def _local_names(texts, lang, is_header):
    names = set()
    if is_header and "(" in texts:
        start = texts.index("(")
        end = _match_close(texts, start) or len(texts)
        depth = 0
        for i in range(start + 1, end):
            depth += {"(": 1, "[": 1, "<": 1, ")": -1, "]": -1, ">": -1}.get(texts[i], 0)
            following = texts[i + 1] if i + 1 < len(texts) else ""
            before = texts[i - 1]
            if depth == 0 and _is_word(texts[i]) and following in (",", ")", ":", "=", "?"):
                if lang == "java" or before in ("(", ",", "...", "*", "**") or before in JS_OPEN_END:
                    names.add(texts[i])
        return names
    for i, text in enumerate(texts[:-1]):
        if text in ("const", "let", "var", "as") and _is_word(texts[i + 1]):
            names.add(texts[i + 1])
        if text == "for" and lang == "py":
            names.add(texts[i + 1])
    if lang == "py" and len(texts) > 1 and _is_word(texts[0]) and texts[1] in ("=", ":"):
        names.add(texts[0])
    if lang == "java":
        inner = texts[2:] if texts[0] in ("for", "catch", "try") else texts
        for i in range(1, len(inner)):
            ends = i + 1 == len(inner) or inner[i + 1] in ("=", ":", ")")
            if ends and _is_word(inner[i]) and (_is_word(inner[i - 1]) or inner[i - 1] in (">", "]")):
                if inner[i - 1] not in ("return", "throw", "new", "case", "else", "instanceof", "break", "continue"):
                    names.add(inner[i])
                break
            if inner[i] in ("=", "("):
                break
    return names


def _kind(texts, name):
    first = texts[0]
    if first == "@":
        return "annotation"
    if name:
        return "signature"
    if first in CONTROL:
        return "condition"
    if first in ("throw", "raise"):
        return "throw"
    if first in HANDLING:
        return "error handling"
    if first == "return":
        return "return"
    if len(texts) > 2 and texts[1] == "." and first.lower() in ("log", "logger", "console", "logging"):
        return "logging"
    return "statement"


class _Collector:
    def __init__(self, path, lang):
        self.path, self.lang, self.out = path, lang, []

    def comment(self, token, scope, parent):
        body = re.sub(r"^(?:/\*+|//+|#+!?)|\*+/$", "", token.text)
        words = " ".join(re.sub(r"(?m)^\s*\*+ ?", "", body).split())
        if re.search(r"\w", words):
            self.out.append(Statement(self.path, token.line, [words], "comment", scope, parent, len(self.out)))

    def add(self, tokens, scope, parent, opens_block=False):
        while tokens and tokens[0].text in (")", "]", "}", ",", ";", ":"):
            tokens = tokens[1:]
        while tokens and tokens[-1].text in (";", ",", "{"):
            tokens = tokens[:-1]
        if not any(t.type != "op" for t in tokens):
            return None
        raw = [t.text for t in tokens]
        name = None
        if opens_block or (scope and not scope.is_function):   # otherwise "foo(x)" is a call, not a header
            name, _ = _declared_block(raw, self.lang)
        if self.lang == "py":
            words = [t for t in raw if t != "async"]
            is_header = words[0] in ("def", "class") and len(words) > 1
            name = words[1] if is_header else None
        texts, source, i = [], [], 0
        while i < len(raw):   # "this.x" and "x" are the same thing after most moves
            if raw[i] in ("this", "self") and i + 1 < len(raw) and raw[i + 1] == "." and self.lang != "py":
                i += 2
                continue
            texts.append(raw[i])
            source.append(tokens[i])
            i += 1
        kind = _kind(texts, name)
        if self.lang == "py" and len(tokens) == 1 and tokens[0].type == "string":
            kind = "comment"
        st = Statement(self.path, tokens[0].line, texts, kind, scope, parent, len(self.out), source)
        st.text = _join(tokens)
        st.declares = name
        if not name and kind == "statement" and not (scope and scope.is_function):
            st.declares = _field_name(texts)
        if scope and scope.is_function and not name:
            scope.locals |= _local_names(texts, self.lang, False)
        self.out.append(st)
        return st

    def finish(self):
        target = None
        for st in reversed(self.out):
            if st.kind == "annotation":
                st.target = target
            elif st.kind != "comment":
                target = st.declares
        return self.out


def _split_python(tokens, col):
    frames = [(-1, None, None)]   # indentation of the header, scope, parent
    cur, depth, pending_comments = [], 0, []

    def flush():
        nonlocal cur
        if not cur:
            return
        line, cur = cur, []
        column = line[0].col
        while frames[-1][0] >= column:
            frames.pop()
        _, scope, parent = frames[-1]
        for c in pending_comments:
            col.comment(c, scope, parent)
        pending_comments.clear()
        texts = [t.text for t in line]
        if texts[0] in ("import", "from"):
            return
        body = []
        if texts[0] in PY_COMPOUND and not (texts[0] in ("match", "case") and texts[-1] != ":"):
            level = 0
            for i, text in enumerate(texts):
                level += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(text, 0)
                if text == ":" and level == 0 and "lambda" not in texts[:i]:
                    line, body = line[:i], line[i + 1:]
                    break
            else:
                col.add(line, scope, parent)
                return
            st = col.add(line, scope, parent)
            if st and st.declares:
                scope, parent = Scope(st.declares, "def" in texts[:2], scope), None
                scope.locals |= _local_names(st.tokens, "py", True) if scope.is_function else set()
            else:
                parent = st
            frames.append((column, scope, parent))
            if body:
                col.add(body, scope, parent)
            return
        col.add(line, scope, parent)

    for token in tokens:
        if token.newline and depth == 0:
            flush()
        if token.type == "comment":
            pending_comments.append(token)
            continue
        if token.text == ";" and depth == 0:
            flush()
            continue
        if token.type == "op":
            depth = max(0, depth + {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(token.text, 0))
        cur.append(token)
    flush()
    for c in pending_comments:
        col.comment(c, None, None)
    return depth == 0


def _js_continues(last, token):
    if last.type == "op" and last.text not in (")", "]", "}", "++", "--"):
        return True
    if last.text in JS_OPEN_END:
        return True
    return token.type == "op" and token.text not in ("++", "--", "!", "~", "@", "[", "...")


def _split_braces(tokens, col):
    lang, balanced = col.lang, True
    brackets = []
    frames = [{"scope": None, "parent": None, "base": None, "object": False}]
    cur, start_depth, pending = [], 0, None
    texts = [t.text for t in tokens if t.type != "comment"]
    code_index = -1

    def emit(opens_block=False):
        nonlocal cur, pending
        st = col.add(cur, frames[-1]["scope"], pending or frames[-1]["parent"], opens_block) if cur else None
        cur = []
        if st:
            pending = None
        return st

    skip_until = -1
    for token in tokens:
        if token.type == "comment":
            col.comment(token, frames[-1]["scope"], frames[-1]["parent"])
            continue
        code_index += 1
        if code_index <= skip_until:
            continue
        text = token.text
        inner = brackets[-1] if brackets else "{"
        following = texts[code_index + 1] if code_index + 1 < len(texts) else ""
        if lang == "js" and token.newline and cur and inner == "{" and not _js_continues(cur[-1], token):
            emit()
        if not cur:
            start_depth = len(brackets)
            if text in ("import", "package") and token.type == "word" and following not in ("(", ".", ":", "="):
                # Compilers catch bad imports. Keep only side-effect imports: import './setup'
                if not (lang == "js" and following[:1] in "\"'"):
                    end = code_index
                    while end < len(texts) and not (texts[end] == ";" or (lang == "js" and texts[end][0] in "\"'")):
                        end += 1
                    skip_until = end
                    continue
        if token.type != "op":
            cur.append(token)
            nxt = following
            if len(cur) == 1 and text in ("else", "do", "finally", "try") and inner == "{" and not (
                    (text == "else" and nxt == "if") or (text == "try" and nxt == "(") or nxt in (":", "(", ".", "=")):
                pending = emit()
            elif cur[0].text == "@" and inner == "{" and cur[-2].text in ("@", ".") and nxt not in (".", "("):
                emit()
            continue
        if text in ("(", "["):
            brackets.append(text)
            cur.append(token)
        elif text in (")", "]"):
            if brackets and brackets[-1] == ("(" if text == ")" else "["):
                brackets.pop()
            else:
                balanced = False
            cur.append(token)
            if len(brackets) == start_depth and cur[0].type != "op" or cur[0].text == "@":
                head = [t.text for t in cur]
                if (head[0] in PAREN_HEADS and head[1] in ("(", "await")) or head[:2] == ["else", "if"]:
                    pending = emit()
                elif head[0] == "@" and len(brackets) == start_depth:
                    emit()
        elif text == "{":
            if cur and cur[0].text == "@" and lang == "java":   # @Foo({"a", "b"}) stays one annotation
                brackets.append("[")
                cur.append(Token("op", "[", token.line, token.col, False))
                continue
            previous = cur[-1].text if cur else (texts[code_index - 1] if code_index else "")
            is_object = lang == "js" and previous in ("(", ",", "=", ":", "[", "return", "?", "&&", "||", "??", "...")
            header = [t.text for t in cur]
            name, is_function = _declared_block(header, lang) if cur else (None, False)
            outer, waiting = frames[-1], pending
            st = emit(opens_block=True)
            scope, parent = outer["scope"], st or waiting or outer["parent"]
            if name:
                scope, parent = Scope(name, is_function, scope), None
                if is_function:
                    scope.locals |= _local_names(header, lang, True)
            elif not (scope and scope.is_function) and header and (
                    header[-1] == "=>" or "function" in header or header == ["static"]):
                scope = Scope(scope.name if scope else "", True)   # callback or static block outside any function
            pending = None
            brackets.append("{")
            frames.append({"scope": scope, "parent": parent, "base": parent, "object": is_object})
        elif text == "}":
            if brackets and brackets[-1] == "[" and cur and cur[0].text == "@" and lang == "java":
                brackets.pop()
                cur.append(Token("op", "]", token.line, token.col, False))
                continue
            emit()
            pending = None
            while brackets and brackets[-1] != "{":
                brackets.pop()
                balanced = False
            if brackets:
                brackets.pop()
                frames.pop()
            else:
                balanced = False
        elif inner == "{" and (text == ";" or (text == "," and frames[-1]["object"])):
            if not emit():
                pending = None
        elif inner == "{" and cur and text in (":", "->") and cur[0].text in ("case", "default") \
                and not frames[-1]["object"]:
            frame = frames[-1]
            frame["parent"], pending = frame["base"], None
            frame["parent"] = emit() or frame["base"]
        else:
            cur.append(token)
    emit()
    return balanced and not brackets


def split(path, src, lang):
    """Return (statements, parsed_cleanly)."""
    collector = _Collector(path, lang)
    tokens = tokenize(src, lang)
    clean = (_split_python if lang == "py" else _split_braces)(tokens, collector)
    return collector.finish(), clean
