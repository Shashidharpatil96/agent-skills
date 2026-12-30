#!/usr/bin/env python3
"""Measure the tool on real source: python3 tests/measure.py DIR [files] [seed]

For each file: move it to a new path and rewrap its lines (a refactor that loses nothing), and count
false alarms. Then plant one mistake in the moved copy, and count how often it is reported.
"""
import os
import random
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from lost_in_refactor import analyse  # noqa: E402
from statements import LANGUAGES, tokenize  # noqa: E402

STATEMENT = re.compile(r"^\s{2,}[\w.$]+(\.[\w$]+)*\([^(){}]*\);?$|^\s{2,}[\w.$]+ [-+*/]?= [^(){}]+;?$")


def rewrap(src, lang):
    """Break lines after opening parentheses and commas inside them; join nothing, drop nothing."""
    lines = src.split("\n")
    depth, cuts = [], []
    for t in tokenize(src, lang):
        if t.type != "op":
            continue
        if t.text in "([{":
            depth.append(t.text)
        elif t.text in ")]}" and depth:
            depth.pop()
        if t.text == "(" or (t.text == "," and depth and depth[-1] == "("):
            cuts.append((t.line - 1, t.col + 1))
    for line, col in reversed(cuts):
        lines[line] = lines[line][:col] + "\n        " + lines[line][col:].lstrip(" ")
    return "\n".join(lines)


def mutations(src, lang, rng):
    lines = src.split("\n")
    code = [t for t in tokenize(src, lang) if t.type != "comment"]
    starts = {t.line: t for t in code if t.newline}
    simple = [i for i, l in enumerate(lines) if STATEMENT.match(l) and i + 1 in starts and starts[i + 1].type == "word"
              and i and re.search(r"[;{}:]\s*$" if lang != "py" else r"[\w\"')\]:]\s*$", lines[i - 1])]
    if simple:
        i = rng.choice(simple)
        yield "delete a statement", "\n".join(lines[:i] + lines[i + 1:])
    pairs = [i for i in simple if i + 1 in simple and lines[i] != lines[i + 1]]
    if pairs:
        i = rng.choice(pairs)
        yield "swap two statements", "\n".join(lines[:i] + [lines[i + 1], lines[i]] + lines[i + 2:])

    def replace(options):
        spots = [t for t in code if t.text in options and "\n" not in t.text]
        if not spots:
            return None
        t = rng.choice(spots)
        line = lines[t.line - 1]
        new = line[:t.col] + options[t.text] + line[t.col + len(t.text):]
        return "\n".join(lines[:t.line - 1] + [new] + lines[t.line:])

    operators = {"<=": "<", ">=": ">", "==": "!=", "&&": "||", "===": "!==", "and": "or"}
    numbers = {t.text: t.text + "0" for t in code if t.type == "number" and t.text.isdigit() and t.text != "0"}
    for name, options in (("change an operator", operators), ("change a number", numbers),
                          ("flip a boolean", {"true": "false", "True": "False"})):
        changed = replace(options)
        if changed:
            yield name, changed


def main():
    root, limit = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 200
    rng = random.Random(int(sys.argv[3]) if len(sys.argv) > 3 else 1)
    paths = [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs
             if os.path.splitext(f)[1] in LANGUAGES and not f.endswith((".min.js", ".d.ts"))]
    paths = sorted(p for p in paths if 1500 < os.path.getsize(p) < 80000)
    rng.shuffle(paths)
    files = statements = noisy = 0
    planted, caught, examples = Counter(), Counter(), []
    for path in paths[:limit]:
        with open(path, encoding="utf-8", errors="replace") as handle:
            src = handle.read()
        ext = os.path.splitext(path)[1]
        lang = LANGUAGES[ext]
        old, new = "old" + ext, "sub/new" + ext
        clean = analyse({old: (src, ""), new: ("", rewrap(src, lang))})
        files += 1
        statements += clean["counts"]["before"]
        if clean["findings"]:
            noisy += 1
            examples.append(("FALSE ALARM", path, clean["findings"][0]))
            continue
        for name, mutated in mutations(src, lang, rng):
            planted[name] += 1
            if analyse({old: (src, ""), new: ("", rewrap(mutated, lang))})["findings"]:
                caught[name] += 1
            else:
                examples.append(("MISSED " + name, path, ""))
    print("%d files, %d statements, false alarms in %d files" % (files, statements, noisy))
    for name in planted:
        print("  %-22s reported %d of %d" % (name, caught[name], planted[name]))
    if "-v" in sys.argv:
        for e in examples:
            print(*e)


if __name__ == "__main__":
    main()
