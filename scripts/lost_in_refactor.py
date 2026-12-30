#!/usr/bin/env python3
"""Account for every statement in a refactor: what moved intact, what changed on the way, what vanished.

Read-only. Needs Python 3.9+ and git, nothing else.
"""
import argparse
import bisect
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from difflib import SequenceMatcher

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from statements import LANGUAGES, WORD, split  # noqa: E402

MIN_SIMILARITY = 0.6
CANDIDATES = 12
ACCESS_WORDS = {"public", "private", "protected", "final", "export", "readonly"}
FIXED_KINDS = {"annotation", "condition", "throw", "error handling", "signature", "comment", "return"}
KIND_ORDER = ["annotation", "condition", "throw", "error handling", "statement", "return", "logging", "signature"]
PLACEHOLDER = re.compile(
    r"(?i)(\.\.\.|…)\s*(the )?(rest|existing|remaining|other|previous|unchanged|same|keep)\b"
    r"|\b(rest of (the )?(\w+ )?(code|file|class|method|methods|function|implementation|logic)"
    r"|(existing|remaining|previous) (code|logic|methods|implementation)( here| goes here| remains| unchanged| stays)?"
    r"\s*(\.\.\.|…|$)|same as (before|above))")


class Failure(Exception):
    pass


def git(root, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")   # never touch the index, not even to refresh it
    done = subprocess.run(["git", "-C", root, *args], capture_output=True, env=env)
    if done.returncode:
        raise Failure(done.stderr.decode(errors="replace").strip() or "git %s failed" % args[0])
    return done.stdout.decode("utf-8", errors="replace")


def load_change(repo, base, paths):
    """Return (resolved base, {path: (old text, new text)}) for the base against the working tree."""
    root = git(repo, "rev-parse", "--show-toplevel").strip()
    commit = git(root, "merge-base", base, "HEAD").strip()
    specs = [":/" + os.path.relpath(os.path.join(os.path.realpath(repo), p), os.path.realpath(root))
             if not os.path.isabs(p) else p for p in paths]
    fields = git(root, "diff", "--name-status", "--no-renames", "-z", commit, "--", *specs).split("\0")
    states = dict(zip(fields[1::2], fields[0::2]))
    for path in git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *specs).split("\0"):
        if path:
            states[path] = "A"
    files = {}
    for path, state in sorted(states.items()):
        full = os.path.join(root, path)
        old = "" if state == "A" else git(root, "show", "%s:%s" % (commit, path)) \
            if os.path.splitext(path)[1] in LANGUAGES else ""
        new = ""
        if state != "D" and os.path.isfile(full) and os.path.splitext(path)[1] in LANGUAGES:
            with open(full, encoding="utf-8", errors="replace") as handle:
                new = handle.read()
        files[path] = (old, new)
    return commit, files


def scope_name(st):
    return st.scope.name if st.scope else ""


def pair_identical(old, new):
    """Pair statements with equal tokens, preferring the copy in the most similar place."""
    pairs = {}
    old_declared = {s.declares for s in old if s.declares}
    new_declared = {s.declares for s in new if s.declares}

    def text(s):
        return (s.kind, s.key, s.target)

    def parent(s):
        return s.parent.key if s.parent else ""

    def full(s):   # sibling classes often have methods of the same name
        return s.scope.path if s.scope else ()

    keys = [
        lambda s: (text(s), full(s), parent(s)),
        lambda s: (text(s), full(s)),
        lambda s: (text(s), s.path, scope_name(s), parent(s)),
        lambda s: (text(s), scope_name(s), parent(s)),
        lambda s: (text(s), s.path, scope_name(s)),
        lambda s: (text(s), scope_name(s)),
        lambda s: (text(s), parent(s)),
        text,
    ]
    taken = set()
    for key in keys:
        pool = defaultdict(list)
        for s in new:
            if s not in taken:
                pool[key(s)].append(s)
        for lists in pool.values():
            lists.reverse()
        for s in old:
            if s not in pairs and pool.get(key(s)):
                pairs[s] = pool[key(s)].pop()
                taken.add(pairs[s])
    # An annotation may follow its method through a rename, but not hop to a different method.
    pool = defaultdict(list)
    for s in new:
        if s.kind == "annotation" and s not in taken and s.target not in old_declared:
            pool[s.key].append(s)
    for s in old:
        if s.kind == "annotation" and s not in pairs and s.target not in new_declared and pool[s.key]:
            pairs[s] = pool[s.key].pop(0)
    return pairs


def pair_similar(old, new):
    """Greedily pair leftovers by token similarity. Returns {old: new}."""
    index = defaultdict(set)
    for n, s in enumerate(new):
        for token in set(s.tokens):
            if WORD.match(token) or token[0] in "\"'`" or token[0].isdigit():
                index[token].add(n)
    scored = []
    for o, s in enumerate(old):
        shared = Counter()
        for token in set(s.tokens):
            if len(index[token]) <= max(200, len(new) // 4):
                shared.update(index[token])
        nearest = sorted(shared, key=lambda n: (-shared[n] / (len(set(new[n].tokens)) + len(set(s.tokens))),
                                                scope_name(new[n]) != scope_name(s), n))[:CANDIDATES]
        for n in nearest:
            other = new[n]
            if s.kind != other.kind and (s.kind in FIXED_KINDS or other.kind in FIXED_KINDS):
                continue
            if s.kind == "condition" and s.tokens[0] != other.tokens[0]:
                continue
            if s.kind == "annotation" and (s.tokens[:2] != other.tokens[:2] or s.target != other.target):
                continue
            ratio = SequenceMatcher(None, s.tokens, other.tokens, autojunk=False).ratio()
            if ratio >= MIN_SIMILARITY:
                bonus = 0.15 * (scope_name(s) == scope_name(other)) + 0.05 * (s.path == other.path)
                scored.append((-(ratio + bonus), o, n))
    pairs, used = {}, set()
    for _, o, n in sorted(scored):
        if old[o] not in pairs and n not in used:
            pairs[old[o]] = new[n]
            used.add(n)
    return pairs


def token_changes(a, b):
    """Differing slices as (a start, a end, b start, b end)."""
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    middle = SequenceMatcher(None, a[head:len(a) - tail], b[head:len(b) - tail], autojunk=False)
    return [(i1 + head, i2 + head, j1 + head, j2 + head)
            for op, i1, i2, j1, j2 in middle.get_opcodes() if op != "equal"]


def is_rename(before, after, old, new, old_globals, new_globals):
    """True if one declared name was replaced by another newly declared name."""
    if len(before) != 1 or len(after) != 1 or not (WORD.fullmatch(before[0]) and WORD.fullmatch(after[0])):
        return False
    a, b = before[0], after[0]
    if old.kind == "signature" and (a, b) == (scope_name(old), scope_name(new)):
        return True   # a constructor named after its new class

    def local(st):
        # A signature is written in the outer scope but declares names for its own body.
        return st.header_locals if st.kind == "signature" else (st.scope.locals if st.scope else set())

    if a in local(old) and b in local(new) and a not in local(new) and b not in local(old):
        return True
    return a in old_globals and b in new_globals and a not in new_globals and b not in old_globals


def explain(old, new, old_globals, new_globals):
    """Split the differences into (real changes, renames)."""
    changes, renames = [], []
    ignored = ACCESS_WORDS | ({"static"} if old.kind == "signature" else set())
    for i1, i2, j1, j2 in token_changes(old.tokens, new.tokens):
        if i2 - i1 == j2 - j1:
            parts = [(i, i + 1, j, j + 1) for i, j in zip(range(i1, i2), range(j1, j2))
                     if old.tokens[i] != new.tokens[j]]
        else:
            parts = [(i1, i2, j1, j2)]
        real = []
        for a1, a2, b1, b2 in parts:
            before, after = old.tokens[a1:a2], new.tokens[b1:b2]
            if is_rename(before, after, old, new, old_globals, new_globals):
                renames.append("%s -> %s" % (before[0], after[0]))
            elif not set(before + after) <= ignored:
                real.append((a1, a2, b1, b2))
        if len(real) == len(parts) and real:
            real = [(i1, i2, j1, j2)]
        changes += real
    merged = []
    for a1, a2, b1, b2 in changes:   # show "from, to => to, from", not two half changes
        if merged and a1 - merged[-1][1] <= 2:
            merged[-1] = (merged[-1][0], a2, merged[-1][2], b2)
        else:
            merged.append((a1, a2, b1, b2))
    return [(old.excerpt(a1, a2), new.excerpt(b1, b2)) for a1, a2, b1, b2 in merged], renames


def pair_renamed(old, new, similar, old_globals, new_globals):
    """Pair leftovers too short to look similar: "rows = []" once "rows -> records" is known, renamed headers."""
    names = defaultdict(dict)
    for a, b in similar.items():
        for rename in explain(a, b, old_globals, new_globals)[1]:
            before, after = rename.split(" -> ")
            names[id(a.scope), id(b.scope)][before] = after
    pairs, used = {}, set(similar.values())
    for s in old:
        for (source, dest), mapping in names.items():
            if s in similar or s in pairs or source != id(s.scope):
                continue
            wanted = [mapping.get(t, t) for t in s.tokens]
            match = next((n for n in new if n not in used and id(n.scope) == dest and n.tokens == wanted), None)
            if match and wanted != s.tokens:
                pairs[s] = match
                used.add(match)

    def shape(s):   # a header without its own name: "class A" and "class B" have the same shape
        return [t for t in s.tokens if t != s.declares]

    for s in old:
        if s.kind == "signature" and s not in similar and s not in pairs and s.declares not in new_globals:
            matches = [n for n in new if n.kind == "signature" and n not in used
                       and n.declares not in old_globals and shape(n) == shape(s)]
            if len(matches) == 1:
                pairs[s] = matches[0]
                used.add(matches[0])
    return pairs


def longest_increasing(values):
    tails, tail_at, back = [], [], [None] * len(values)
    for i, v in enumerate(values):
        k = bisect.bisect_left(tails, v)
        if k == len(tails):
            tails.append(v)
            tail_at.append(i)
        else:
            tails[k], tail_at[k] = v, i
        back[i] = tail_at[k - 1] if k else None
    keep, i = set(), tail_at[-1] if tail_at else None
    while i is not None:
        keep.add(i)
        i = back[i]
    return keep


def find_displaced(pairs):
    """Kept statements that now run in a different order, or under a different condition."""
    found, reverse = [], {b: a for a, b in pairs.items()}
    groups = defaultdict(list)
    for a, b in pairs.items():
        if a.kind in ("signature", "annotation", "comment"):
            continue
        if not (a.scope and b.scope and a.scope.is_function and b.scope.is_function):
            continue
        chain, up = set(), b.parent
        while up:
            chain.add(up)
            up = up.parent
        left = a.parent in pairs and pairs[a.parent].scope is b.scope and pairs[a.parent] not in chain
        origin = reverse.get(b.parent)
        entered = b.parent and origin and origin.scope is a.scope and origin is not a.parent
        up = a.parent
        while entered and up:
            entered, up = up is not origin, up.parent
        if left:
            found.append((a, b, "no longer inside: " + a.parent.text))
        elif entered:
            found.append((a, b, "now inside: " + b.parent.text))
        else:
            groups[(id(a.scope), id(b.scope))].append((a, b))
    for members in groups.values():
        members.sort(key=lambda p: p[0].index)
        keep = longest_increasing([b.index for _, b in members])
        for i, (a, b) in enumerate(members):
            if i not in keep:
                later = next((m for j, m in enumerate(members) if j > i and m[1].index < b.index), None)
                if later:
                    found.append((a, b, "now runs after: " + later[0].text))
                else:
                    earlier = next(m for m in members[:i] if m[1].index > b.index)
                    found.append((a, b, "now runs before: " + earlier[0].text))
    return sorted(found, key=lambda f: (f[0].path, f[0].line))


def analyse(files):
    old_all, new_all, unchecked, loose = [], [], [], []
    for path, (old_src, new_src) in files.items():
        lang = LANGUAGES.get(os.path.splitext(path)[1])
        if not lang:
            unchecked.append(path)
            continue
        for src, bucket in ((old_src, old_all), (new_src, new_all)):
            statements, clean = split(path, src, lang)
            bucket.extend(statements)
            if not clean and path not in loose:
                loose.append(path)
    for s in old_all + new_all:
        s.header_locals = set()
    for bucket in (old_all, new_all):   # give each signature the names its body declares
        headers = [s for s in bucket if s.kind == "signature"]
        bodies = {}
        for s in bucket:
            if s.scope and s.scope.is_function:
                bodies.setdefault((s.path, id(s.scope)), s)
        for header in headers:
            first = next((s for (p, _), s in bodies.items() if p == header.path and s.scope.name == header.declares
                          and s.index > header.index), None)
            if first:
                header.header_locals = first.scope.locals

    old = [s for s in old_all if s.kind != "comment"]
    new = [s for s in new_all if s.kind != "comment"]
    old_globals = {s.declares for s in old if s.declares}
    new_globals = {s.declares for s in new if s.declares}
    same = pair_identical(old, new)
    used = set(same.values())
    rest_new = [s for s in new if s not in used]
    rest_old = [s for s in old if s not in same]
    similar = pair_similar(rest_old, rest_new)
    similar.update(pair_renamed(rest_old, rest_new, similar, old_globals, new_globals))
    surviving = {(s.kind, s.key) for s in new}

    findings, renames = [], Counter()
    counts = Counter(before=len(old), after=len(new))
    for s in old:
        if s in same:
            t = same[s]
            counts["unchanged" if (s.path, scope_name(s)) == (t.path, scope_name(t)) else "moved"] += 1
        elif s in similar:
            changes, names = explain(s, similar[s], old_globals, new_globals)
            for name in set(names):
                renames[name] += 1
            if changes:
                counts["altered"] += 1
                findings.append(finding("altered", s, similar[s], changes=changes))
            else:
                counts["renamed"] += 1
        elif (s.kind, s.key) in surviving:
            if s.kind == "annotation":
                holders = sorted({t.target or "?" for t in new if t.kind == "annotation" and t.key == s.key})
                counts["lost"] += 1
                findings.append(finding("lost", s, note="was on %s; still on %s" % (s.target, ", ".join(holders))))
            else:
                counts["fewer_copies"] += 1
                before = sum(1 for t in old if (t.kind, t.key) == (s.kind, s.key))
                after = sum(1 for t in new if (t.kind, t.key) == (s.kind, s.key))
                findings.append(finding("fewer_copies", s, note="%d before, %d now" % (before, after)))
        else:
            counts["lost"] += 1
            note = "was on %s" % s.target if s.kind == "annotation" and s.target else None
            findings.append(finding("lost", s, note=note))
    for a, b, note in find_displaced({**same, **similar}):
        findings.append(finding("displaced", a, b, note=note))

    old_comments = Counter(s.text for s in old_all if s.kind == "comment")
    new_comments = Counter(s.text for s in new_all if s.kind == "comment")
    for s in new_all:
        if s.kind == "comment" and s.text not in old_comments and len(s.text) < 160 and PLACEHOLDER.search(s.text):
            findings.append(finding("placeholder", s, side="new"))
    lost_comments = [s for s in old_all if s.kind == "comment" and s.text not in new_comments]
    matched = used | set(similar.values())
    added = [s for s in new if s not in matched]
    counts["added"], counts["displaced"] = len(added), sum(f["type"] == "displaced" for f in findings)
    counts["lost_comments"] = len(lost_comments)
    return {
        "counts": {k: counts[k] for k in ("before", "after", "unchanged", "moved", "renamed", "altered", "lost",
                                          "fewer_copies", "displaced", "added", "lost_comments")},
        "findings": findings,
        "renames": dict(renames),
        "added": [finding("added", s, side="new") for s in added],
        "lost_comments": [finding("lost_comment", s) for s in lost_comments],
        "unchecked_files": unchecked,
        "loosely_parsed_files": loose,
        "checked_files": len(files) - len(unchecked),
    }


def finding(type_, st, other=None, changes=None, note=None, side="old"):
    item = {"type": type_, "kind": st.kind, "text": st.text, side: st.where, "in": scope_name(st)}
    if other:
        item.update(new=other.where, new_text=other.text, new_in=scope_name(other))
    if changes:
        item["changes"] = [{"before": a, "after": b} for a, b in changes]
    if note:
        item["note"] = note
    return item


def shorten(text, limit=150):
    return text if len(text) <= limit else text[:limit - 3] + "..."


SECTIONS = [
    ("placeholder", "PLACEHOLDER", "a comment stands where code should be"),
    ("lost", "LOST", "no counterpart anywhere in the change"),
    ("altered", "ALTERED", "kept, but not the same"),
    ("displaced", "DISPLACED", "same statement, different order or block"),
    ("fewer_copies", "FEWER COPIES", "still present elsewhere; fine if duplicates were merged"),
]


def report(result, base, options):
    c, out = result["counts"], []
    out.append("%d statements before, in %d files (base %s)" % (c["before"], result["checked_files"], base[:10]))
    out.append("  %d unchanged, %d moved, %d renamed, %d altered, %d lost, %d fewer copies" % tuple(
        c[k] for k in ("unchanged", "moved", "renamed", "altered", "lost", "fewer_copies")))
    out.append("  plus %d new statements%s" % (c["added"], "" if options.added else " (--added lists them)"))
    for type_, title, meaning in SECTIONS:
        items = [f for f in result["findings"] if f["type"] == type_]
        if not items:
            continue
        items.sort(key=lambda f: KIND_ORDER.index(f["kind"]) if f["kind"] in KIND_ORDER else 0)
        out.append("\n%s (%d): %s" % (title, len(items), meaning))
        for f in items[:options.limit]:
            place = f.get("old") or f["new"]
            if "new" in f and "old" in f:
                place += " -> " + f["new"]
            out.append("  %s%s  [%s]" % (place, "  in " + f["in"] if f["in"] else "", f["kind"]))
            if type_ == "altered":
                out.append("      - " + shorten(f["text"]))
                out.append("      + " + shorten(f["new_text"]))
                for change in f["changes"][:4]:
                    out.append("      %s  =>  %s" % (shorten(change["before"], 70) or "(nothing)",
                                                      shorten(change["after"], 70) or "(removed)"))
            else:
                out.append("      " + shorten(f["text"]))
            if f.get("note"):
                out.append("      " + shorten(f["note"]))
        if len(items) > options.limit:
            out.append("  ... and %d more (--limit)" % (len(items) - options.limit))
    if result["renames"]:
        out.append("\nRENAMES treated as harmless: " + ", ".join(
            "%s (%d)" % r for r in sorted(result["renames"].items())))
    if options.added and result["added"]:
        out.append("\nADDED (%d)" % c["added"])
        out += ["  %s  %s" % (f["new"], shorten(f["text"])) for f in result["added"]]
    if c["lost_comments"]:
        hint = "" if options.comments else " (--comments)"
        out.append("\nCOMMENTS gone or reworded: %d%s" % (c["lost_comments"], hint))
        if options.comments:
            out += ["  %s  %s" % (f["old"], shorten(f["text"])) for f in result["lost_comments"]]
    if result["unchecked_files"]:
        names = result["unchecked_files"]
        out.append("\nNOT CHECKED (unsupported type): " + ", ".join(names[:10])
                   + (" and %d more" % (len(names) - 10) if len(names) > 10 else ""))
    if result["loosely_parsed_files"]:
        out.append("\nPARSED LOOSELY (brackets don't balance, results may be off): "
                   + ", ".join(result["loosely_parsed_files"]))
    if not result["findings"]:
        out.append("\nEvery statement is accounted for.")
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="limit to these paths (code moved outside them will look lost)")
    parser.add_argument("--base", default="HEAD", help="compare the working tree with where it left this ref "
                                                       "(default: HEAD, i.e. uncommitted work)")
    parser.add_argument("--repo", default=".", help="repository to check (default: current directory)")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    parser.add_argument("--added", action="store_true", help="also list statements that are new")
    parser.add_argument("--comments", action="store_true", help="also list comments that disappeared")
    parser.add_argument("--limit", type=int, default=40, help="most items to print per section (default 40)")
    parser.add_argument("--strict", action="store_true", help="exit 1 if there is any finding")
    options = parser.parse_args(argv)
    try:
        base, files = load_change(options.repo, options.base, options.paths)
    except (Failure, OSError) as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    if not files:
        print("error: nothing changed since %s. For committed work, pass --base with the branch you started from."
              % options.base, file=sys.stderr)
        return 2
    result = analyse(files)
    if not result["checked_files"]:
        print("error: none of the %d changed files is Java, JavaScript, TypeScript or Python" % len(files),
              file=sys.stderr)
        return 2
    print(json.dumps(dict(result, base=base), indent=2) if options.json else report(result, base, options))
    return 1 if options.strict and result["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
