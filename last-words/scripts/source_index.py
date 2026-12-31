"""Find log statements and method boundaries in Java, TypeScript and JavaScript source.

This is a small scanner, not a compiler. It understands comments, strings, text
blocks and template literals, and works out methods by matching braces.
"""
import re
from pathlib import Path

EXTENSIONS = {".java", ".ts", ".tsx", ".js", ".mjs", ".cjs"}
SKIP_DIRS = {"node_modules", "target", "build", "dist", "out", ".git", ".gradle", ".angular", "coverage"}
LEVELS = {"log": "INFO", "verbose": "DEBUG", "fatal": "ERROR", "println": "INFO"}
NOT_METHODS = {"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "function", "with", "else", "do", "try"}

LOG_CALL = re.compile(
    r"(?:\b(?:\w*[lL]og(?:ger)?|LOG(?:GER)?|console)\s*\.\s*(trace|debug|info|warn|error|fatal|log|verbose)"
    r"|\bSystem\s*\.\s*(?:out|err)\s*\.\s*(println)"
    r"|\.at(Trace|Debug|Info|Warn|Error)\(\)[^;{}]*?\.\s*log)\s*\(")
METHOD = re.compile(r"([\w$]+)\s*(?:<[^<>{}()]*>\s*)?\($")
ARROW_NAME = re.compile(r"([\w$]+)\s*(?::[^=;{}]*)?=\s*(?:async\s*)?$")
CALL = re.compile(r"(?<![\w$])([\w$]+)\s*\(")


def mask(text):
    """Blank out comments and string contents, keeping every offset and newline."""
    out, i, n = list(text), 0, len(text)

    def blank(a, b):
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    def template(start):
        """Blank a template literal but keep the code inside ${...}. Returns its end."""
        k = start + 1
        while k < n:
            if text[k] == "\\":
                blank(k, k + 2)
                k += 2
            elif text[k] == "`":
                return k + 1
            elif text.startswith("${", k):
                depth, blank_from = 1, k
                blank(blank_from, k + 2)
                k += 2
                while k < n and depth:
                    if text[k] == "`":
                        k = template(k)
                        continue
                    depth += {"{": 1, "}": -1}.get(text[k], 0)
                    k += 1
                blank(k - 1, k)
            else:
                blank(k, k + 1)
                k += 1
        return n

    while i < n:
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end)
        elif text.startswith('"""', i):
            end = text.find('"""', i + 3)
            end = n if end < 0 else end + 3
            blank(i + 1, end - 1)
        elif text[i] in "\"'":
            end = i + 1
            while end < n and text[end] != text[i] and text[end] != "\n":
                end += 2 if text[end] == "\\" else 1
            blank(i + 1, end)
            end += 1
        elif text[i] == "`":
            end = template(i)
        elif text[i] == "/" and re.search(r"(?:[=(,:!&|?{;\[]|\breturn)\s*$", text[max(0, i - 12):i]):
            found = re.match(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n])+/[a-z]*", text[i:])
            end = i + (found.end() if found else 1)
            if found:
                blank(i + 1, end)
        else:
            i += 1
            continue
        i = end
    return "".join(out)


def match_close(masked, start):
    """Offset of the bracket closing the one at start, or the end of the text."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    opener, closer, depth = masked[start], pairs[masked[start]], 0
    for i in range(start, len(masked)):
        if masked[i] == opener:
            depth += 1
        elif masked[i] == closer:
            depth -= 1
            if not depth:
                return i
    return len(masked) - 1


def split_top(masked, start, end, separator):
    """Split masked[start:end] on a separator that is not inside brackets."""
    parts, depth, last = [], 0, start
    for i in range(start, end):
        c = masked[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == separator and not depth:
            parts.append((last, i))
            last = i + 1
    parts.append((last, end))
    return parts


def unescape(s):
    return s.replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\").replace("\\`", "`")


def split_placeholders(s):
    """Split 'a {} b %s' into literal pieces, with None for each placeholder."""
    out = []
    for piece in re.split(r"(\{\d*\}|%[-+0,\d.]*[sdifobxjO])", s):
        if re.fullmatch(r"\{\d*\}|%[-+0,\d.]*[sdifobxjO]", piece):
            out.append(None)
        elif piece:
            out.append(piece)
    return out


def template_pieces(body):
    """Split the inside of a template literal into text and expression names."""
    pieces, i, text = [], 0, ""
    while i < len(body):
        if body.startswith("${", i):
            end = match_close(body, i + 1)
            pieces += [text] if text else []
            pieces.append(("expr", body[i + 2:end].strip()))
            text, i = "", end + 1
        else:
            text += body[i]
            i += 1
    return pieces + ([text] if text else [])


def read_message(text, masked, start, end):
    """Turn the arguments of a log call into literal pieces and value names, or None."""
    args = split_top(masked, start, end, ",")
    for index, (a, b) in enumerate(args[:2]):
        raw = text[a:b].strip()
        fmt = re.match(r"String\s*\.\s*format\s*\(", raw)
        if fmt:
            open_at = a + text[a:b].index("(")
            return read_message(text, masked, open_at + 1, match_close(masked, open_at))
        pieces, literal = [], False
        for pa, pb in split_top(masked, a, b, "+"):
            part = text[pa:pb].strip()
            if len(part) > 1 and part[0] in "\"'" and part[-1] == part[0] and not part.startswith('"""'):
                pieces += split_placeholders(unescape(part[1:-1]))
                literal = True
            elif len(part) > 1 and part[0] == part[-1] == "`":
                pieces += template_pieces(part[1:-1])
                literal = True
            elif part:
                pieces.append(("expr", part))
        if literal:
            values = iter(text[x:y].strip() for x, y in args[index + 1:])
            return [("expr", next(values, "?")) if p is None else p for p in pieces]
    return None


class Statement:
    """One log call in the source."""

    def __init__(self, source, start, end, level, pieces):
        self.source, self.start, self.end = source, start, end
        self.level, self.pieces = level, pieces
        self.line = source.line_at(start)
        self.names = [p[1] for p in pieces if isinstance(p, tuple)]
        self.literals = [p for p in pieces if isinstance(p, str)]
        self.weight = sum(len(re.findall(r"\w", p)) for p in self.literals)
        body = "".join("(.*?)" if isinstance(p, tuple) else re.escape(p) for p in pieces)
        lead = "" if isinstance(pieces[0], tuple) else r"(?:^|(?<=[\s:\]|>-]))"
        self.regex = re.compile(lead + body + r"\s*(?=$|\s[\w.]+=\S|\s[\[{])", re.S)
        self.text = "".join("{}" if isinstance(p, tuple) else p for p in pieces)

    @property
    def where(self):
        return f"{self.source.path}:{self.line}"

    def index_words(self):
        """Words that must appear whole in any log line written by this statement."""
        words = []
        for i, p in enumerate(self.pieces):
            if isinstance(p, tuple):
                continue
            for m in re.finditer(r"\w+", p):
                left_open = m.start() == 0 and i > 0
                right_open = m.end() == len(p) and i < len(self.pieces) - 1
                if not left_open and not right_open:
                    words.append(m.group())
        return words


class Method:
    def __init__(self, name, head, open_, close):
        self.name, self.head, self.open, self.close = name, head, open_, close


class Source:
    """One parsed source file."""

    def __init__(self, path, text):
        self.path, self.text = path, text
        self.masked = mask(text)
        self.lines = text.split("\n")
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line) + 1)
        self.methods = self._methods()
        self.unreadable = 0
        self.statements = self._statements()

    def line_at(self, offset):
        return self.masked.count("\n", 0, offset) + 1

    def method_at(self, offset):
        """The innermost named method around an offset."""
        inside = [m for m in self.methods if m.open < offset < m.close]
        return max(inside, key=lambda m: m.open) if inside else None

    def _methods(self):
        found = []
        for m in re.finditer(r"\{", self.masked):
            before = self.masked[max(0, m.start() - 600):m.start()]
            base = max(0, m.start() - 600)
            arrow = re.search(r"=>\s*$", before)
            head = before[:arrow.start()] if arrow else before
            # Drop "throws X, Y" (Java) and ": ReturnType" (TypeScript).
            tail = re.search(r"\)\s*(?:throws\s+[\w.,\s]+|:\s*[^(){};=]+)?\s*$", head)
            if not tail:
                continue
            depth, i = 0, tail.start()
            while i >= 0:
                depth += {")": 1, "(": -1}.get(head[i], 0)
                if not depth:
                    break
                i -= 1
            if i < 0:
                continue
            name = ARROW_NAME.search(head[:i]) if arrow else METHOD.search(head[:i + 1])
            if name and name.group(1) not in NOT_METHODS and not re.search(r"\bnew\s+$", head[:name.start()]):
                found.append(Method(name.group(1), base + name.start(), m.start(), match_close(self.masked, m.start())))
        return found

    def _statements(self):
        found = []
        for m in LOG_CALL.finditer(self.masked):
            open_at = m.end() - 1
            close = match_close(self.masked, open_at)
            word = (m.group(1) or m.group(2) or m.group(3)).lower()
            pieces = read_message(self.text, self.masked, open_at + 1, close)
            if not pieces or sum(len(re.findall(r"[A-Za-z]", p)) for p in pieces if isinstance(p, str)) < 3:
                self.unreadable += 1
                continue
            found.append(Statement(self, m.start(), close + 1, LEVELS.get(word, word.upper()), pieces))
        return found

    def has_log(self, a, b):
        return bool(LOG_CALL.search(self.masked, a, b))


def load_sources(roots):
    sources = []
    for root in roots:
        root = Path(root)
        files = [root] if root.is_file() else sorted(root.rglob("*"))
        for path in files:
            if path.suffix not in EXTENSIONS or not path.is_file() or path.name.endswith(".d.ts"):
                continue
            if SKIP_DIRS & set(path.relative_to(root).parts[:-1]):
                continue
            if re.search(r"(Test|Tests|IT)\.java$|\.(spec|test)\.[jt]sx?$", path.name):
                continue
            sources.append(Source(str(path), path.read_text(encoding="utf-8", errors="replace")))
    return sources


class Matcher:
    """Maps a log line to the statement that wrote it."""

    def __init__(self, sources):
        self.statements = [s for src in sources for s in src.statements]
        counts = {}
        for s in self.statements:
            for w in set(s.index_words()):
                counts[w] = counts.get(w, 0) + 1
        self.by_word, self.no_word = {}, []
        for s in self.statements:
            words = s.index_words()
            if words:
                self.by_word.setdefault(min(words, key=lambda w: (counts[w], -len(w))), []).append(s)
            else:
                self.no_word.append(s)

    def match(self, message, header=""):
        """Returns (statement, values, tied). Longest literal text wins; the logger name breaks ties."""
        candidates = list(self.no_word)
        for w in set(re.findall(r"\w+", message)):
            candidates += self.by_word.get(w, ())
        hits = [(s, m) for s in candidates for m in [s.regex.search(message)] if m]
        if not hits:
            return None, (), False
        best = max(s.weight for s, _ in hits)
        hits = sorted((h for h in hits if h[0].weight == best), key=lambda h: (h[0].source.path, h[0].line))
        named = [h for h in hits if re.search(r"\b" + re.escape(Path(h[0].source.path).name.split(".")[0]) + r"\b", header)]
        hits = named or hits
        return hits[0][0], hits[0][1].groups(), len(hits) > 1
