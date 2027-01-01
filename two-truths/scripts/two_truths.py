#!/usr/bin/env python3
"""two-truths: finds where TypeScript types and the Java API behind them disagree about the JSON."""
import argparse
import bisect
import difflib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from java_side import WRAPPERS, JavaSide  # noqa: E402
from ts_side import UNKNOWN, TsSide, Unreadable  # noqa: E402

SKIP_DIRS = {"node_modules", "dist", "build", "target", "out", "coverage", "bin", "vendor"}
TITLES = {
    "never sent": "the frontend expects it, the backend does not send it",
    "wrong type": "the value has another type at run time",
    "may be null": "the backend can send null, the frontend type does not allow it",
    "unhandled value": "the backend can send a value the frontend type leaves out",
    "ignored": "the frontend sends it, the backend drops it without an error",
    "rejected": "the backend answers this request with an error",
    "wrong method": "the path exists, but not for this HTTP method",
}
ORDER = list(TITLES)


class Text:
    """Turns offsets into line numbers and keeps the source for display."""

    def __init__(self, files):
        self.files = {os.path.normpath(p): t for p, t in files}
        self.starts = {}

    def line(self, path, pos):
        path = os.path.normpath(path)
        if path not in self.starts:
            self.starts[path] = [0] + [m.end() for m in re.finditer("\n", self.files[path])]
        return bisect.bisect_right(self.starts[path], pos)

    def at(self, path, pos):
        return {"file": os.path.normpath(path), "line": self.line(path, pos)}

    def source(self, place):
        return self.files[place["file"]].split("\n")[place["line"] - 1].strip()


def collect(roots):
    java, ts, html, config = [], [], [], {}
    seen = set()
    for root in roots:
        if not os.path.exists(root):
            raise SystemExit2("no such folder: %s" % root)
        walk = os.walk(root) if os.path.isdir(root) else [(os.path.dirname(root) or ".", [], [os.path.basename(root)])]
        for folder, dirs, names in walk:
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            parts = os.path.abspath(folder).split(os.sep)
            for name in sorted(names):
                path = os.path.relpath(os.path.join(folder, name))
                if path in seen:
                    continue
                seen.add(path)
                if name.endswith(".java") and not any(a == "src" and b.lower().endswith("test") for a, b in zip(parts, parts[1:])):
                    java.append((path, read(path)))
                elif re.search(r"\.(ts|tsx)$", name) and not re.search(r"\.(spec|test|stories|d)\.tsx?$", name):
                    ts.append((path, read(path)))
                elif name.endswith((".html", ".vue")):
                    html.append((path, read(path)))
                elif name == "application.properties":
                    for line in read(path).splitlines():
                        key, mark, value = line.partition("=")
                        if mark and not line.lstrip().startswith("#"):
                            config[canonical(key)] = value.strip()
                elif name in ("application.yml", "application.yaml"):
                    config.update(read_yaml(read(path)))
    return java, ts, html, config


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def canonical(key):
    return key.strip().replace("_", "-").lower()


def read_yaml(text):
    """Enough YAML for plain `key: value` settings, which is all this tool needs."""
    out, stack = {}, []
    for line in text.splitlines():
        m = re.match(r"^(\s*)([\w.\-\[\]]+)\s*:\s*(.*?)\s*(?:#.*)?$", line)
        if not m:
            continue
        indent = len(m.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, m.group(2)))
        if m.group(3):
            out.setdefault(canonical(".".join(k for _, k in stack)), m.group(3).strip("'\""))
    return out


# --- matching calls to endpoints -----------------------------------------

def front_path(url):
    """(segments, whether the start is unknown). A segment that is not constant is None."""
    url = re.sub(r"^[a-z]+://[^/]*", "", url.split("?")[0].split("#")[0], flags=re.I)
    unknown_start = not url.startswith("/") and UNKNOWN in url.split("/")[0]
    segments = []
    for part in url.strip("/").split("/"):
        bare = part.strip(UNKNOWN)
        if part and not bare:
            segments.append(None)
        elif UNKNOWN in bare:
            segments.append(None)
        elif part:
            # A constant followed by something unknown, as in `orders${query}`.
            segments.append(bare)
    if unknown_start and segments and segments[0] is None:
        segments = segments[1:]
    return segments, unknown_start


def score(front, unknown_start, path):
    """How well a call fits an endpoint, or None. Paths are compared from the end."""
    back = [s for s in path.strip("/").split("/") if s]
    if len(front) < len(back) and not unknown_start:
        return None
    literal = 0
    for f, b in zip(reversed(front), reversed(back)):
        if b.startswith("{"):
            literal -= f is not None
        elif f is None or f != b:
            return None
        else:
            literal += 2
    return literal * 10 - abs(len(front) - len(back)) if literal > 0 else None


def match(call, endpoints):
    """(status, endpoint): matched, wrong method, ambiguous or unmatched."""
    front, unknown_start = front_path(call["url"])
    scored = [(score(front, unknown_start, e["path"]), e) for e in endpoints]
    scored = [(s, e) for s, e in scored if s is not None]
    right = [(s, e) for s, e in scored if e["verb"] == call["verb"]]
    if not right:
        exact = [e for s, e in scored if len(front) == len([p for p in e["path"].split("/") if p])
                 and not any(f is not None and b.startswith("{") for f, b in zip(front, e["path"].strip("/").split("/")))]
        return ("wrong method", exact) if exact else ("no endpoint found in this source", None)
    best = max(s for s, _ in right)
    top = [e for s, e in right if s == best]
    if len({id(e["method"]) for e in top}) > 1:
        return "fits several endpoints", None
    return "matched", top[0]


# --- comparing -----------------------------------------------------------

def plain(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def split_words(name):
    return re.findall(r"[a-z]+|[0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).lower())


def closest(name, others):
    """The name on the other side that probably means the same thing."""
    for other in others:
        a, b = plain(name), plain(other)
        if a == b or a == "is" + b or b == "is" + a:
            return other
    words = set(split_words(name))
    for other in others:            # total and totalAmount, customer and customerName
        theirs = set(split_words(other))
        if words < theirs or theirs < words and theirs - {"id", "name", "date", "type", "code"}:
            return other
    near = difflib.get_close_matches(plain(name), [plain(o) for o in others], 1, 0.75)
    return next(o for o in others if plain(o) == near[0]) if near else None


def describe(shape):
    if shape["k"] == "instance":
        return shape["name"]
    if shape["k"] == "array":
        return "an array"
    if shape["k"] == "object":
        return "an object" if not shape.get("page") else "a %s object" % shape["java"]
    if shape["k"] == "map":
        return "an object"
    return "a " + shape["k"]


class Comparer:
    def __init__(self, java, ts, text):
        self.java, self.ts, self.text = java, ts, text
        self.found, self.notes = {}, {}

    def report(self, kind, what, front, back, detail, call, note=False, fields=None):
        into = self.notes if note else self.found
        # One mistake is one finding, even when several type names (Order, NewOrder) share the field.
        key = (kind, fields or what, front and (front["file"], front["line"]), back and (back["file"], back["line"]), detail)
        item = into.setdefault(key, {"kind": kind, "field": what, "frontend": front, "backend": back, "detail": detail,
                                     "calls": [], "name": fields})
        if call not in item["calls"]:
            item["calls"].append(call)

    def places(self, jprop, tfield, jshape, call):
        front = self.text.at(tfield.file.path, tfield.pos) if tfield else call["at"]
        if jprop is not None and jprop.pos:
            back = self.text.at(jprop.cls.file.path, jprop.pos)
        elif jshape and jshape.get("cls"):
            back = self.text.at(jshape["cls"].file.path, jshape["cls"].pos)
        else:
            back = call["endpoint"]
        return front, back

    def compare(self, j, t, call, sending, name, tfield=None, jprop=None, seen=()):
        """`j` is what Jackson writes (or accepts, when sending); `t` is what TypeScript believes."""
        if j["k"] == "any" or t["k"] in ("any", "values"):
            return
        front, back = self.places(jprop, tfield, None, call)
        leaf = tfield.name if tfield else None
        if not sending and j.get("nullable") and tfield and not (t.get("nullable") or tfield.optional):
            self.report("may be null", name, front, back, "declared nullable in Java, never null in TypeScript", call, fields=leaf)
        kinds = (j["k"], t["k"])
        if kinds == ("object", "object"):
            self.objects(j, t, call, sending, name, seen, jprop)
        elif kinds == ("array", "array"):
            self.compare(self.java.shape_of(j["of"], sending), self.ts.element(t), call, sending, name + "[]", tfield, jprop, seen)
        elif kinds == ("map", "map"):
            self.compare(self.java.shape_of(j["of"], sending), self.ts.element(t), call, sending, name + "[key]", tfield, jprop, seen)
        elif set(kinds) == {"map", "object"}:
            return
        elif sending:
            self.sent_value(j, t, call, name, front, back, leaf)
        elif t["k"] == "instance":
            # JSON.parse never makes a Date, Map or Set, whatever the type says.
            self.report("wrong type", name, front, back, "TypeScript says %s, but JSON delivers %s%s" % (
                t["name"], describe(j), " (Java %s)" % j["java"] if j.get("java") and not j.get("page") else ""), call, fields=leaf)
        elif j["k"] != t["k"]:
            hint = "; the list is in its content field" if j.get("page") else ""
            if t.get("numeric_enum"):
                hint = "; %s is a numeric enum" % t["numeric_enum"]
            self.report("wrong type", name, front, back, "TypeScript says %s, the backend sends %s (Java %s)%s" % (
                describe(t), describe(j), j.get("java"), hint), call, fields=leaf)
        elif j.get("values") and t.get("values"):
            extra = [v for v in j["values"] if v not in t["values"]]
            if extra:
                case = [v for v in extra if v.lower() in {x.lower() for x in t["values"]}]
                self.report("unhandled value", name, front, back, "%s can be %s; TypeScript allows only %s%s" % (
                    j["java"], ", ".join(extra), ", ".join(t["values"]), " (upper/lower case differs)" if case else ""),
                    call, fields=leaf)

    def sent_value(self, j, t, call, name, front, back, leaf):
        if j.get("values") and t.get("values"):
            extra = [v for v in t["values"] if v not in j["values"]]
            if extra:
                self.report("rejected", name, front, back, "TypeScript can send %s; %s accepts only %s" % (
                    ", ".join(extra), j["java"], ", ".join(j["values"])), call, fields=leaf)
        elif (j["k"] in ("array", "object")) != (t["k"] in ("array", "object")) or {j["k"], t["k"]} == {"array", "object"}:
            if "map" not in (j["k"], t["k"]) and not (t["k"] == "instance" and t["name"] in ("Map", "Set")):
                self.report("rejected", name, front, back, "TypeScript sends %s, the backend expects %s" % (
                    describe(t), describe(j)), call, fields=leaf)

    def objects(self, j, t, call, sending, name, seen, holder=None):
        # Bean Validation only looks inside a nested object when its field has @Valid.
        validated = call["valid"] and (holder is None or "Valid" in holder.annos)
        pair = (j["java"], t["name"])
        if t["name"] and pair in seen:
            return
        seen += (pair,)
        name = t["name"] or name    # the same mistake is reported once, however deep the type is nested
        known = dict(j["fields"])
        for prop in j["fields"].values():
            for alias in prop.aliases:
                known[alias] = prop
        unclaimed = [n for n in j["fields"] if n not in t["fields"]]
        for field in t["fields"].values():
            path = name + "." + field.name
            prop = known.get(field.name)
            if prop is None:
                if j["open"]:
                    continue
                near = closest(field.name, unclaimed)
                front, back = self.places(None, field, j, call)
                if near and j["fields"][near].pos:
                    _, back = self.places(j["fields"][near], field, j, call)
                java_name = self.java_name(j, field.name)
                detail = self.missing_detail(j, near, java_name, sending)
                if not sending:
                    self.report("never sent", path, front, back, detail, call, note=field.optional and not near, fields=field.name)
                elif self.java.rejects_unknown:
                    self.report("rejected", path, front, back, detail + "; unknown fields are an error here", call, fields=field.name)
                else:
                    routine = not near and field.name in ("id", "version")
                    self.report("ignored", path, front, back, detail, call, note=routine, fields=field.name)
                continue
            self.compare(self.java.shape_of(prop, sending), field.shape if hasattr(field, "shape") else self.ts.field_shape(field),
                         call, sending, path, field, prop, seen)
        if sending and validated and not t["open"]:
            for prop in j["fields"].values():
                rule = self.java.is_required(prop)
                sent = next((t["fields"][n] for n in [prop.name] + prop.aliases if n in t["fields"]), None)
                if not rule or sent and not sent.optional and not self.may_be_null(sent):
                    continue
                if sent:
                    front, back = self.places(prop, sent, j, call)
                    detail = "@%s in Java, but TypeScript allows it to be missing or null" % rule
                else:
                    near = closest(prop.name, [n for n in t["fields"] if n not in known])
                    front, back = self.places(prop, None, j, call)
                    detail = "@%s in Java, but TypeScript never sends it%s" % (rule, "; it sends %s" % near if near else "")
                self.report("rejected", name + "." + prop.name, front, back, detail, call,
                            note=bool(sent), fields=prop.name)

    def may_be_null(self, field):
        return bool((field.shape if hasattr(field, "shape") else self.ts.field_shape(field)).get("nullable"))

    @staticmethod
    def java_name(j, name):
        """Why a field that exists in Java is missing from the JSON."""
        cls = j.get("cls")
        if not cls:
            return None
        member = next((m for m in cls.fields + cls.components if m.name == name), None)
        if member is None:
            return None
        if "JsonIgnore" in member.annos:
            return "%s has this field, but it is @JsonIgnore" % j["java"]
        renamed = next((p for p in j["fields"].values() if p.pos == member.pos), None)
        if renamed:
            via = " because of %s" % renamed.java if renamed.java.endswith("()") else ""
            return "the Java field %s is called %s in the JSON%s" % (name, renamed.name, via)
        return "%s has this field, but it is not in the JSON (no getter, or write-only)" % j["java"]

    @staticmethod
    def missing_detail(j, near, java_name, sending):
        if java_name:
            return java_name
        verb = "reads" if sending else "sends"
        return "%s %s %s instead" % (j["java"], verb, near) if near else "%s has no such field" % j["java"]


def check(roots, changed=None):
    java_files, ts_files, html, config = collect(roots)
    java, ts = JavaSide(java_files, config), TsSide(ts_files)
    if not java.endpoints:
        raise SystemExit2("no Spring controllers found in %d Java files" % len(java_files))
    if not ts.calls:
        raise SystemExit2("no HTTP calls found in %d TypeScript files" % len(ts_files))
    text = Text(java_files + ts_files + html)
    comparer, calls = Comparer(java, ts, text), []
    for c in ts.calls:
        at = text.at(c["file"].path, c["pos"])
        status, endpoint = match(c, java.endpoints)
        call = {"at": at, "verb": c["verb"], "url": c["url"].replace(UNKNOWN, "{}"), "status": status, "compared": [],
                "endpoint": None, "converted": c["converted"], "valid": False}
        calls.append(call)
        if status == "wrong method":
            method = endpoint[0]["method"]
            call["endpoint"] = text.at(endpoint[0]["cls"].file.path, method.pos)
            comparer.report("wrong method", "%s %s" % (c["verb"], call["url"]), at, call["endpoint"],
                            "the backend has %s %s" % (", ".join(sorted({e["verb"] for e in endpoint})), endpoint[0]["path"]), call)
        if status != "matched":
            continue
        call["endpoint"] = text.at(endpoint["cls"].file.path, endpoint["method"].pos)
        call["path"], call["valid"] = endpoint["path"], endpoint["valid"]
        reasons = []
        if innermost(endpoint["returns"])[0] in ("void", "Void"):
            reasons.append("no response body")
        elif c["response"] is None:
            reasons.append("the call has no response type")
        elif java.wrapped:
            reasons.append("responses are wrapped")
        else:
            j = java.resolve(endpoint["returns"], endpoint["cls"], {})
            t = ts.resolve(c["response"], c["file"])
            if j["k"] == "any":
                reasons.append("the Java return type %s can't be read" % show_type(endpoint["returns"]))
            elif t["k"] == "any":
                reasons.append("the TypeScript response type can't be read")
            else:
                call["compared"].append("response")
                comparer.compare(j, t, call, False, t.get("name") or type_name(c["response"]))
        if endpoint["body"] and c["body"]:
            j = java.resolve(endpoint["body"].type, endpoint["cls"], {}, reading=True)
            try:
                t = ts.body_shape(c["body"], c["file"], c["index"])
            except (Unreadable, IndexError):
                t = {"k": "any"}
            if "any" in (j["k"], t["k"]):
                reasons.append("the request body type can't be read")
            else:
                call["compared"].append("request")
                comparer.compare(j, t, call, True, t.get("name") or "body")
        call["status"] = "compared" if call["compared"] else "not compared"
        call["reason"] = "; ".join(reasons)
    findings = sorted(comparer.found.values(), key=lambda f: (ORDER.index(f["kind"]), f["field"]))
    notes = sorted(comparer.notes.values(), key=lambda f: f["field"])
    add_reads(findings, ts_files + html, text)
    total = len(findings)
    if changed is not None:
        findings = [f for f in findings if touched(f, changed)]
        notes = [f for f in notes if touched(f, changed)]
    return {"endpoints": len({(e["verb"], e["path"]) for e in java.endpoints}), "calls": calls, "findings": findings,
            "findings_outside_change": total - len(findings),
            "notes": notes, "warnings": java.warnings, "unread_files": java.skipped + ts.skipped}


def show_type(type_):
    name, args = type_
    return name + ("<%s>" % ", ".join(show_type(a) for a in args) if args else "")


def innermost(type_):
    return innermost(type_[1][0]) if type_[0] in WRAPPERS and type_[1] else type_


def type_name(type_):
    return type_name(type_[1]) + "[]" if type_[0] == "arr" else type_[1] if type_[0] == "ref" else "response"


def touched(finding, changed):
    places = [finding["frontend"], finding["backend"]] + [p for c in finding["calls"] for p in (c["at"], c["endpoint"])]
    return any(p and os.path.realpath(p["file"]) in changed for p in places)


def add_reads(findings, files, text):
    """Where the frontend uses a field with this name. Matched by name, so these are places to look."""
    for f in findings:
        f["reads"] = []
        if f["name"] and f["kind"] in ("never sent", "wrong type", "may be null"):
            pattern = re.compile(r"(?<=[\w\])!?])\.%s\b(?!\s*\()" % re.escape(f["name"]))
            places = {(p["file"], p["line"]) for path, body in files for m in pattern.finditer(body)
                      for p in [text.at(path, m.start())]}
            f["reads"] = [{"file": a, "line": b} for a, b in sorted(places)]


def changed_files(base):
    try:
        run = lambda *a: subprocess.run(("git",) + a, check=True, capture_output=True, text=True).stdout
        top = run("rev-parse", "--show-toplevel").strip()
        names = run("-C", top, "diff", "--name-only", "-z", base, "--") + \
            run("-C", top, "ls-files", "-z", "--others", "--exclude-standard")
    except (OSError, subprocess.CalledProcessError) as e:
        raise SystemExit2("git can't compare with %s: %s" % (base, (getattr(e, "stderr", "") or str(e)).strip()))
    return {os.path.realpath(os.path.join(top, n)) for n in names.split("\0") if n}


class SystemExit2(Exception):
    """The input can't be checked. Reported on stderr with exit code 2."""


def count(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def where(place):
    return "%s:%d" % (place["file"], place["line"])


def print_report(result, text_of, show_all):
    calls = result["calls"]
    compared = [c for c in calls if c["compared"]]
    print("%s in the frontend, %s in the backend, %s compared"
          % (count(len(calls), "HTTP call"), count(result["endpoints"], "endpoint"), count(len(compared), "call")))
    for w in result["warnings"]:
        print("note: " + w)
    if result["unread_files"]:
        print("note: could not read %s" % ", ".join(result["unread_files"]))
    last = None
    for f in result["findings"]:
        if f["kind"] != last:
            last = f["kind"]
            print("\n%s: %s" % (last.upper(), TITLES[last]))
        print("\n  %s" % f["field"])
        print("    %s" % f["detail"])
        print("    frontend  %s  %s" % (where(f["frontend"]), text_of.source(f["frontend"])[:90]))
        print("    backend   %s  %s" % (where(f["backend"]), text_of.source(f["backend"])[:90]))
        for c in f["calls"][:2] if f["kind"] != "wrong method" else []:
            print("    call      %s %s  %s%s" % (c["verb"], c["path"], where(c["at"]),
                                                "  (result is processed there: check for a conversion)"
                                                if c["converted"] and f["kind"] == "wrong type" else ""))
        if len(f["calls"]) > 2:
            print("    call      and %d more" % (len(f["calls"]) - 2))
        if f["reads"]:
            more = len(f["reads"]) - 3
            print("    used at   %s%s" % (", ".join(where(r) for r in f["reads"][:3]), " and %d more" % more if more > 0 else ""))
    if not result["findings"]:
        print("\nNo disagreement found in the calls that were compared." if not result["findings_outside_change"]
              else "\nNo finding involves a changed file.")
    else:
        print("\n" + count(len(result["findings"]), "finding"))
    if result["findings_outside_change"]:
        print("\n%s in files you did not change (run without --changed to see them)"
              % count(result["findings_outside_change"], "more finding"))
    if result["notes"]:
        print("\n%s%s" % (count(len(result["notes"]), "weaker difference"), ":" if show_all else " (--all lists them)"))
        for f in result["notes"] if show_all else []:
            print("  %s  %s  %s" % (f["field"], f["detail"], where(f["frontend"])))
    left = [c for c in calls if not c["compared"] and c["status"] != "wrong method"]
    if left:
        print("\n%s not compared%s" % (count(len(left), "call"), ":" if show_all else " (--all lists them)"))
        for c in left if show_all else []:
            print("  %s %s  %s  %s" % (c["verb"], c["url"], where(c["at"]), c.get("reason") or c["status"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find where TypeScript types and the Spring API behind them disagree.")
    ap.add_argument("paths", nargs="*", default=["."], help="folders with the Java and TypeScript source (default: this folder)")
    ap.add_argument("--changed", metavar="BASE", help="only findings that involve a file changed since this commit or branch")
    ap.add_argument("--all", action="store_true", help="also list calls that were not compared, and weaker differences")
    ap.add_argument("--json", metavar="FILE", help="also write the full result as JSON")
    args = ap.parse_args(argv)
    try:
        result = check(args.paths, changed_files(args.changed) if args.changed else None)
        text = Text([(p, read(p)) for p in {f[s]["file"] for f in result["findings"] for s in ("frontend", "backend")}])
        print_report(result, text, args.all)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
    except SystemExit2 as e:
        print("two-truths: %s" % e, file=sys.stderr)
        return 2
    if result["findings"]:
        return 1
    if not any(c["compared"] for c in result["calls"]):
        print("two-truths: no call could be compared, so this is not a clean result", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        code = main()
        sys.stdout.flush()
    except BrokenPipeError:     # the reader, such as `head`, stopped early
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 1
    sys.exit(code)
