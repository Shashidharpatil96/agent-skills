"""Read plain-text and JSON logs into events, and group them by request id."""
import gzip
import json
import re
from datetime import datetime

ID_NAMES = ["traceId", "trace_id", "trace.id", "correlationId", "correlation_id", "correlation-id",
            "requestId", "request_id", "request-id", "reqId", "req_id", "x-request-id", "x-correlation-id",
            "transactionId", "messageId", "jobId", "jobExecutionId"]
MESSAGE_FIELDS = ("msg", "message", "@message", "log")
TIME_FIELDS = ("@timestamp", "timestamp", "time", "ts")
STANDARD = {"pid", "hostname", "v", "level", "severity", "logger", "logger_name", "thread", "thread_name",
            "level_value", "@version", "name"}
PINO_LEVELS = {10: "TRACE", 20: "DEBUG", 30: "INFO", 40: "WARN", 50: "ERROR", 60: "ERROR"}
ANSI = re.compile(r"\x1b\[[0-9;]*m")
STAMP = re.compile(r"(?:(\d{4}-\d\d-\d\d)[T ])?(\d\d:\d\d:\d\d)(?:[.,](\d{1,9}))?\s?(Z|[+-]\d\d:?\d\d)?")
LEVEL = re.compile(r"\b(TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|SEVERE)\b")
BARE_ID = re.compile(r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}|[0-9a-f]{16})\b", re.I)


class Event:
    __slots__ = ("file", "line", "time", "level", "message", "header", "raw", "fields", "trace",
                 "statement", "values", "key")

    def __init__(self, file, line, raw):
        self.file, self.line, self.raw = file, line, raw
        self.time = self.level = None
        self.message, self.header, self.fields, self.trace = raw, "", {}, False
        self.statement, self.values, self.key = None, (), None


def parse_time(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    m = STAMP.search(str(value))
    if not m:
        return None
    day, clock, fraction, zone = m.groups()
    zone = "+0000" if zone in (None, "Z") else zone.replace(":", "")
    parsed = datetime.strptime(f"{day or '1970-01-01'} {clock} {zone}", "%Y-%m-%d %H:%M:%S %z")
    return parsed.timestamp() + float("0." + (fraction or "0"))


def flatten(data, prefix=""):
    flat = {}
    for k, v in data.items():
        if isinstance(v, dict):
            flat.update(flatten(v, prefix + k + "."))
        else:
            flat[prefix + k] = v
    return flat


def json_event(file, number, raw):
    # Containers often prefix JSON with a timestamp and stream name.
    start = raw.find("{")
    if start < 0 or start > 60 or not raw.rstrip().endswith("}"):
        return None
    try:
        data = json.loads(raw[start:])
    except ValueError:
        return None
    message = next((data[f] for f in MESSAGE_FIELDS if isinstance(data.get(f), str)), None)
    if message is None:
        return None
    e = Event(file, number, raw)
    e.message, e.fields = message, flatten(data)
    e.time = next((parse_time(data[f]) for f in TIME_FIELDS if f in data), None)
    level = data.get("level", data.get("severity"))
    e.level = PINO_LEVELS.get(level, str(level).upper() if level is not None else None)
    e.header = str(data.get("logger_name") or data.get("logger") or data.get("name") or data.get("context") or "")
    e.trace = any(k.split(".")[-1] in ("stack", "stack_trace", "stackTrace") for k in e.fields)
    return e


def read_events(paths):
    """Lines without a timestamp are joined to the event above, if the file uses timestamps."""
    events = []
    for path in paths:
        opener = gzip.open if str(path).endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
            lines = ANSI.sub("", handle.read()).splitlines()
        sample = [x for x in lines[:500] if x.strip()]
        stamped = sum(1 for x in sample if STAMP.search(x[:60])) * 5 >= len(sample) > 0
        current = None
        for number, raw in enumerate(lines, 1):
            if not raw.strip():
                continue
            e = json_event(path, number, raw)
            if e is None:
                stamp = STAMP.search(raw[:60])
                if stamped and not stamp:
                    if current:
                        if re.match(r"\s+at |Caused by:|[\w.$]+(?:Exception|Error)\b", raw):
                            current.trace = True
                    continue
                e = Event(path, number, raw)
                e.time = parse_time(raw[:60]) if stamp else None
                level = LEVEL.search(raw[:200])
                e.level = level.group(1) if level else None
                e.message = e.header = raw
            events.append(e)
            current = e
    return events


def text_ids(name):
    return re.compile(r"(?<![\w.-])" + re.escape(name) + r"[\"']?\s*[=:]\s*[\"']?([\w.:/-]+)", re.I)


def assign_keys(events, key=None):
    """Give each event its request id. Returns a description of the id used, or None."""
    if key:
        if re.fullmatch(r"[\w.@-]+", key):
            options = [(key, key)]
        else:
            pattern = re.compile(key)
            if pattern.groups < 1:
                raise ValueError("--key as a pattern needs one capture group, for example 'order=(\\w+)'")
            options = [(key, pattern)]
    else:
        options = [(n, n) for n in ID_NAMES] + [("id-shaped value (UUID or 16/32 hex digits)", BARE_ID)]
    best = None
    for label, option in options:
        pattern = text_ids(option) if isinstance(option, str) else option
        found = {}
        for i, e in enumerate(events):
            value = None
            if isinstance(option, str) and e.fields:
                value = next((v for k, v in e.fields.items()
                              if k.lower() == option.lower() or k.lower().endswith("." + option.lower())), None)
            if value in (None, ""):
                m = pattern.search(e.raw)
                value = m.group(1) if m else None
            if value not in (None, "", "null", "undefined", "N/A"):
                found[i] = str(value)
        distinct = len(set(found.values()))
        # A useful id has several values, and each value covers more than one line.
        if distinct >= 2 and len(found) >= 1.5 * distinct and (best is None or len(found) > len(best[1])):
            best = (label, found)
    if not best:
        return None
    for i, value in best[1].items():
        events[i].key = value
    return best[0]


def fingerprint(event):
    """A stable name for a line whose source statement is unknown."""
    text = event.message
    if event.message == event.raw:
        head = re.match(r".*?(?: - |\s:\s|\]:\s)", text)
        text = text[head.end():] if head else LEVEL.split(text, 1)[-1]
    text = BARE_ID.sub("*", text)
    text = re.sub(r"\"[^\"]*\"|'[^']*'", "*", text)
    return re.sub(r"\b[\w-]*\d[\w.:/-]*", "*", text).strip()[:160]
