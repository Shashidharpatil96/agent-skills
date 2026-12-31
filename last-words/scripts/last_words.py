#!/usr/bin/env python3
"""Find requests that went quiet with no error, and show the code they never got past.

Learns the normal order of log lines from the requests that worked, then reports
requests that stopped early or skipped a step. Read-only, no network.
"""
import argparse
import glob
import json
import re
import sys
from collections import Counter, defaultdict

from log_reader import assign_keys, fingerprint, read_events
from source_index import CALL, Matcher, load_sources, match_close

LOUD = {"ERROR", "FATAL", "SEVERE"}
MAX_REGION_LINES = 40
BACKGROUND = "background task: an exception stays in the Future unless something reads it"
STOP_MARKS = [
    (re.compile(r"\.\s*(?:get|join|take|await|acquire)\s*\(\s*\)|\.\s*lock\s*\(\s*\)|\bsynchronized\s*\("), "waits with no time limit"),
    (re.compile(r"\bawait\s"), "await: stuck here if the promise never settles"),
    (re.compile(r"\bfetch\s*\(|\baxios\b|\b(?:restTemplate|webClient|restClient|httpClient)\s*\.", re.I), "remote call: check it has a timeout"),
    (re.compile(r"\.\s*(?:submit|runAsync|supplyAsync)\s*\("), BACKGROUND),
]
RETURN_MARK = (re.compile(r"\breturn\b"), "return with no log")


class Request:
    def __init__(self, key):
        self.key, self.events = key, []

    def prepare(self):
        self.steps = [step_of(e) for e in self.events]
        self.first = {}
        for i, s in enumerate(self.steps):
            self.first.setdefault(s, i)
        self.last = {s: i for i, s in enumerate(self.steps)}
        self.loud = any(e.trace or e.level in LOUD for e in self.events)


def step_of(event):
    return event.statement or fingerprint(event)


def label(step):
    return step if isinstance(step, str) else f'"{step.text}"  {step.where}'


class Model:
    """What healthy requests do, learned from the logs."""

    def __init__(self, requests):
        self.requests, self.members = requests, {id(r) for r in requests}
        self.having = defaultdict(set)
        self.next = defaultdict(Counter)      # step -> what was logged right after its last occurrence
        self.waits = defaultdict(list)        # step -> longest waits before that next line
        for i, r in enumerate(requests):
            for s, at in r.last.items():
                self.having[s].add(i)
                if at + 1 < len(r.steps):
                    self.next[s][r.steps[at + 1]] += 1
                    before, after = r.events[at].time, r.events[at + 1].time
                    if before is not None and after is not None:
                        self.waits[s].append(after - before)
        self.slowest = {s: max(w) for s, w in self.waits.items()}
        self.together = {}

    def share_with(self, step, expected):
        """Of the requests that logged step, the share that also logged expected."""
        if (step, expected) not in self.together:
            have = self.having.get(step, set())
            self.together[step, expected] = len(have & self.having.get(expected, set())) / len(have) if have else 0
        return self.together[step, expected]


def make_finding(kind, request, at, expected, went_on, total):
    return {"kind": kind, "step": request.steps[at], "expected": expected, "request": request,
            "event": request.events[at], "went_on": went_on, "total": total, "silence": None, "slowest": None}


def find_stopped(request, model, args, log_ends):
    """The request's last line is one after which most others log something more."""
    step, event = request.steps[-1], request.events[-1]
    total, following = len(model.having.get(step, ())), model.next.get(step, Counter())
    went_on = sum(following.values())
    if went_on < args.min_support or went_on / total < 0.2:
        return None
    finding = make_finding("STOPPED", request, -1, following.most_common(1)[0][0], went_on, total)
    if went_on / total < args.confidence:
        finding["kind"] = "MIXED"
    elif step in model.slowest and event.time is not None:
        finding["silence"], finding["slowest"] = log_ends[event.file] - event.time, model.slowest[step]
        if finding["silence"] <= max(3 * model.slowest[step], args.grace):
            finding["kind"] = "IN_FLIGHT"
    return finding


def find_skipped(request, model, args):
    """The first step that nearly always comes next after one this request logged, but is absent here."""
    for i, step in enumerate(request.steps):
        if request.last[step] != i or not model.next.get(step):
            continue
        total = len(model.having[step])
        expected, count = model.next[step].most_common(1)[0]
        if expected in request.first or count < args.min_support or count / total < args.skip_confidence:
            continue
        # A line that requests with the expected step rarely write means this one took a logged branch.
        if any(model.share_with(later, expected) < 0.5 for later in request.steps[i + 1:]):
            return None
        return make_finding("SKIPPED", request, i, expected, count, total)
    return None


def shared_values(findings, model):
    """Values that every affected request logged and few others did."""
    hit = [f["request"] for f in findings]
    if len(hit) < 3:
        return []

    def values(request):
        found = set()
        for e in request.events:
            if e.statement:
                found |= {(n, v) for n, v in zip(e.statement.names, e.values) if len(v) <= 40}
            found |= {(k, str(v)) for k, v in e.fields.items()
                      if isinstance(v, (str, int, bool)) and len(str(v)) <= 40
                      and k not in ("msg", "message", "time", "timestamp", "@timestamp", "ts", "level", "pid", "hostname")}
        return found

    common = set.intersection(*(values(r) for r in hit))
    step = findings[0]["step"]
    affected = {id(r) for r in hit}
    rest = [values(r) for r in (model.requests[i] for i in model.having.get(step, ())) if id(r) not in affected]
    out = []
    for pair in sorted(common):
        elsewhere = sum(pair in v for v in rest)
        if rest and elsewhere / len(rest) <= 0.25:
            out.append({"name": pair[0], "value": pair[1], "affected": len(hit), "elsewhere": elsewhere, "others": len(rest)})
    return out


# --- source between two log statements -------------------------------------------------

def calls_to(source, name, start, end):
    return [m.start() for m in CALL.finditer(source.masked, start, end) if m.group(1) == name]


def regions(step, expected):
    """The code between two statements: list of (source, start, end)."""
    if isinstance(step, str):
        return []
    src, inside = step.source, step.source.method_at(step.start)
    end = inside.close if inside else step.end
    if isinstance(expected, str):
        return [(src, step.end, end)]
    target = expected.source.method_at(expected.start)
    if inside and target and src is expected.source and inside.open == target.open and expected.start > step.end:
        return [(src, step.end, expected.start)]
    out = []
    if inside:
        call = calls_to(src, target.name, step.end, end) if target else []
        out.append((src, step.end, call[0] + len(target.name) if call else end))
    if target:
        start = target.open + 1
        call = calls_to(expected.source, inside.name, start, expected.start) if inside else []
        out.append((expected.source, call[-1] if call else start, expected.start))
    return out


def silent_handlers(source):
    """Catch blocks and promise handlers that neither log nor rethrow: (try start, try end, line)."""
    found = []
    for m in re.finditer(r"\}\s*catch\s*(\([^{]*\))?\s*\{", source.masked):
        body = m.end() - 1
        if source.has_log(body, match_close(source.masked, body)) or re.search(r"\bthrow\b", source.masked[body:match_close(source.masked, body)]):
            continue
        depth, i = 0, m.start()
        while i >= 0:
            depth += {"}": 1, "{": -1}.get(source.masked[i], 0)
            if not depth:
                break
            i -= 1
        found.append((i, m.start(), source.line_at(m.start() + m.group().index("catch"))))
    for m in re.finditer(r"\.\s*(?:catch|exceptionally|catchError)\s*\(", source.masked):
        close = match_close(source.masked, m.end() - 1)
        handler = source.masked[m.end():close]
        if ("=>" in handler or "->" in handler) and not source.has_log(m.end(), close) and not re.search(r"\bthrow", handler):
            start = max(source.masked.rfind(";", 0, m.start()), source.masked.rfind("{", 0, m.start()))
            found.append((start, m.start(), source.line_at(m.start() + m.group().index("."))))
    return found


def guards(statement):
    """Lines of the if conditions that decide whether this statement runs."""
    src, method, found = statement.source, statement.source.method_at(statement.start), []
    for m in re.finditer(r"\bif\s*\(", src.masked[:statement.start]):
        if method and m.start() < method.open:
            continue
        body = match_close(src.masked, m.end() - 1) + 1
        while body < statement.start and src.masked[body].isspace():
            body += 1
        end = match_close(src.masked, body) if src.masked[body] == "{" else src.masked.find(";", body)
        if body <= statement.start < end:
            found.append((src.path, src.line_at(m.start()), "the missing line is only logged when this is true"))
    return found


def explain(kind, step, expected, sources, seen):
    """Code excerpts and marked lines for the silent stretch."""
    parts = regions(step, expected)
    excerpts, marks = [], []
    for src, a, b in parts:
        first, last = src.line_at(a), src.line_at(b)
        excerpts.append({"file": src.path, "from": first, "to": last,
                         "lines": src.lines[first - 1:min(last, first + MAX_REGION_LINES - 1)]})
        for pattern, why in (STOP_MARKS if kind == "STOPPED" else []) + [RETURN_MARK]:
            for m in pattern.finditer(src.masked, a, b):
                marks.append((src.path, src.line_at(m.start()), why))
        for s in src.statements:
            if a <= s.start < b and s not in seen:
                marks.append((src.path, s.line, f"{s.level} log here never appears in these logs"))
    if not isinstance(expected, str):
        marks += guards(expected)
    names = set()
    for s in (step, expected):
        method = None if isinstance(s, str) else s.source.method_at(s.start)
        names |= {method.name} if method else set()
    for src in sources:
        for start, end, line in silent_handlers(src):
            near = any(src is s and start < b and a < end for s, a, b in parts)
            if near or any(calls_to(src, n, start, end) for n in names):
                marks.append((src.path, line, "swallows the exception: no log, no rethrow"))
        if kind == "SKIPPED":
            continue
        for m in re.finditer(r"\.\s*(?:submit|runAsync|supplyAsync)\s*\(", src.masked):
            close = match_close(src.masked, m.end() - 1)
            holds = not isinstance(step, str) and src is step.source and m.start() < step.start < close
            if holds or any(re.search(r"\b" + re.escape(n) + r"\b", src.masked[m.end():close]) for n in names):
                marks.append((src.path, src.line_at(m.start()), BACKGROUND))
    return excerpts, sorted(set(marks))


# --- running and reporting ----------------------------------------------------------------

def group_requests(events):
    grouped = {}
    for e in events:
        if e.key is not None:
            grouped.setdefault(e.key, Request(e.key)).events.append(e)
    for r in grouped.values():
        # Several files: order by time. sort() is stable, so ties keep file order.
        if len({e.file for e in r.events}) > 1 and all(e.time is not None for e in r.events):
            r.events.sort(key=lambda e: e.time)
        r.prepare()
    return list(grouped.values())


def expand(patterns):
    paths = []
    for p in patterns:
        found = sorted(glob.glob(p, recursive=True))
        if not found:
            raise FileNotFoundError(f"no log file matches {p}")
        paths += [f for f in found if f not in paths]
    return paths


def analyse(args):
    sources = load_sources(args.src)
    matcher = Matcher(sources)
    events = read_events(expand(args.logs))
    healthy = read_events(expand(args.baseline)) if args.baseline else []
    if not events:
        raise ValueError("the logs are empty")
    tied = 0
    for e in events + healthy:
        e.statement, e.values, tie = matcher.match(e.message, e.header)
        tied += tie
    id_name = assign_keys(events, args.key)
    if healthy and id_name:
        # Learn from the same id the main logs use.
        assign_keys(healthy, args.key or (id_name if "shaped" not in id_name else None))
    requests = group_requests(events) if id_name else []
    model = Model(group_requests(healthy) if healthy else requests)
    if len(model.requests) < args.min_support + 1:
        raise ValueError("could not split the logs into requests. Pass --key with a field name or a pattern "
                         "with one group, for example --key orderId or --key 'order=(\\w+)'")
    log_ends = {}
    for e in events:
        if e.time is not None:
            log_ends[e.file] = max(log_ends.get(e.file, e.time), e.time)

    groups, loud = defaultdict(list), 0
    for r in requests:
        if r.loud:
            loud += 1
            continue
        f = find_stopped(r, model, args, log_ends)
        if f is None or f["kind"] == "MIXED":
            f = find_skipped(r, model, args) or f
        if f:
            groups[(f["kind"], f["step"], f["expected"])].append(f)

    endings = Counter(r.steps[-1] for r in requests)
    unknown = sum(n for s, n in endings.items() if s not in model.having)
    seen = {e.statement for e in events + healthy if e.statement}
    no_id = Counter(step_of(e) for e in events if e.key is None)
    results = []
    for (kind, step, expected), found in groups.items():
        first = found[0]
        item = {"kind": kind, "requests": len(found), "last_step": label(step), "expected_next": label(expected),
                "others_went_on": first["went_on"], "others_total": first["total"],
                "examples": [{"id": f["request"].key, "at": f"{f['event'].file}:{f['event'].line}", "line": f["event"].raw[:300],
                              "silent_seconds": f["silence"], "slowest_healthy_seconds": f["slowest"]} for f in found[:args.examples]],
                "ids": [f["request"].key for f in found]}
        if kind in ("STOPPED", "SKIPPED"):
            item["shared_values"] = shared_values(found, model)
            item["code"], item["marks"] = explain(kind, step, expected, sources, seen)
            item["expected_without_id"] = no_id.get(expected, 0)
        results.append(item)
    order = {"STOPPED": 0, "SKIPPED": 1, "MIXED": 2, "IN_FLIGHT": 3}
    results.sort(key=lambda x: (order[x["kind"]], -x["requests"], x["last_step"]))
    return {"id": id_name, "events": len(events), "events_with_id": sum(e.key is not None for e in events),
            "events_matched": sum(e.statement is not None for e in events), "events_tied": tied,
            "statements": len(matcher.statements), "statements_unreadable": sum(s.unreadable for s in sources),
            "requests": len(requests), "loud": loud, "ended_at_unknown_line": unknown,
            "endings": [{"step": label(s), "requests": n} for s, n in endings.most_common(8)], "timestamps": bool(log_ends), "findings": results}


def seconds(value):
    if value < 1:
        return f"{value * 1000:.0f} ms"
    return f"{value:.1f} s" if value < 120 else f"{value / 60:.1f} min"


def render(report):
    out = [f"{report['requests']} requests by {report['id']}, {report['events']} log lines "
           f"({report['events_matched']} matched to {report['statements']} log statements in source)"]
    if report["loud"]:
        out.append(f"{report['loud']} requests logged an error or stack trace. They are not silent, so they are left out below.")
    if not report["timestamps"]:
        out.append("No timestamps found: requests still running when the log ended may be listed as STOPPED.")
    quiet = [f for f in report["findings"] if f["kind"] in ("STOPPED", "SKIPPED")]
    for f in quiet:
        verb = "stopped here with no error" if f["kind"] == "STOPPED" else "skipped a step with no error and carried on"
        out += ["", f"{f['kind']}  {f['requests']} request{'s' * (f['requests'] != 1)} {verb}",
                f"  last seen   {f['last_step']}",
                f"  never seen  {f['expected_next']}",
                f"  normal      {f['others_went_on']} of {f['others_total']} requests that logged the first line "
                + ("logged something after it" if f["kind"] == "STOPPED" else "logged the second one next")]
        for e in f["examples"]:
            quietly = ""
            if e["silent_seconds"] is not None:
                quietly = f"  silent {seconds(e['silent_seconds'])}, slowest normal wait {seconds(e['slowest_healthy_seconds'])}"
            out.append(f"  example     {e['id']}  {e['at']}{quietly}")
        for v in f["shared_values"]:
            out.append(f"  in common   {v['name']}={v['value']} in all {v['affected']} of these, and in {v['elsewhere']} of {v['others']} others")
        if f["expected_without_id"]:
            out.append(f"  check first the missing line appears {f['expected_without_id']} times without an id: the id may be lost, not the work")
        for part in f["code"]:
            out.append(f"  code        {part['file']}:{part['from']}-{part['to']}")
            notes = defaultdict(list)
            for path, line, why in f["marks"]:
                if path == part["file"]:
                    notes[line].append(why)
            for n, text in enumerate(part["lines"], part["from"]):
                out.append(f"    {n:>4} | {text}" + "".join(f"   <-- {w}" for w in notes[n]))
            if part["to"] - part["from"] + 1 > len(part["lines"]):
                out.append(f"         ... {part['to'] - part['from'] + 1 - len(part['lines'])} more lines")
        shown = {(p["file"], n) for p in f["code"] for n in range(p["from"], p["from"] + len(p["lines"]))}
        for path, line, why in f["marks"]:
            if (path, line) not in shown:
                out.append(f"  also        {path}:{line}  {why}")
    if not quiet:
        out += ["", "No request stands out: each one ended the way most others at that line did.",
                "If they ALL fail the same way this check cannot see it. Compare with a healthy period using --baseline."]
    for f in report["findings"]:
        if f["kind"] == "MIXED":
            out += ["", f"MIXED  {f['requests']} ended at {f['last_step']}, where {f['others_went_on']} of {f['others_total']} went on. Too even to judge from logs."]
        elif f["kind"] == "IN_FLIGHT":
            out += ["", f"IN FLIGHT  {f['requests']} last seen at {f['last_step']} just before the log ended. Not judged."]
    if report["ended_at_unknown_line"]:
        out += ["", f"{report['ended_at_unknown_line']} requests ended at a line the baseline never logged. Not judged."]
    out += ["", "Where requests ended:"] + [f"  {e['requests']:>5}  {e['step']}" for e in report["endings"]]
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("logs", nargs="+", help="log files or glob patterns; .gz is fine")
    p.add_argument("--src", action="append", default=[], help="source folder (repeatable): .java .ts .tsx .js")
    p.add_argument("--key", help="request id: a field name, or a pattern with one capture group")
    p.add_argument("--baseline", action="append", default=[], help="logs from a healthy period to learn from instead")
    p.add_argument("--confidence", type=float, default=0.7, help="share of other requests that must go on (default 0.7)")
    p.add_argument("--skip-confidence", type=float, default=0.9, help="the same for a skipped step (default 0.9)")
    p.add_argument("--min-support", type=int, default=3, help="how many other requests must go on (default 3)")
    p.add_argument("--grace", type=float, default=1.0, help="seconds before the log's end that count as in flight (default 1)")
    p.add_argument("--examples", type=int, default=2, help="examples to show per finding (default 2)")
    p.add_argument("--json", metavar="FILE", help="also write the full result as JSON")
    args = p.parse_args()
    try:
        report = analyse(args)
    except (OSError, ValueError, re.error) as error:
        print(f"last-words: {error}", file=sys.stderr)
        return 2
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
    print(render(report))
    if args.src and report["events_matched"] < 0.3 * report["events"]:
        print("\nWARNING: under 30% of log lines match this source. Check --src and that the code is the version that wrote the logs.")
    return 1 if any(f["kind"] in ("STOPPED", "SKIPPED") for f in report["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
