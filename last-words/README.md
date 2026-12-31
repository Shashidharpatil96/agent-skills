# last-words

An agent skill that finds requests which went quiet with no error, and shows the code they never got past.

Searching for `ERROR` doesn't help when an exception was swallowed or a call never returned. This skill learns the normal order of log lines from the requests that worked, then looks for the line that should be there and is not.

## When to use it

- A job, order or message gets stuck, and the logs show no error.
- Something works for most users, and you need to know what the others share.
- You suspect a swallowed exception, a wait with no timeout, or a lost background task.

## Example

The sample in `tests/fixtures/java` is a small order service using SLF4J and Logback. Its log has 41 orders and no `ERROR` line. This is the first of the three findings, copied from a real run:

```
$ python3 scripts/last_words.py tests/fixtures/java/orders.log --src tests/fixtures/java/src

41 requests by traceId, 218 log lines (218 matched to 8 log statements in source)

STOPPED  3 requests stopped here with no error
  last seen   "Pricing order {}"  tests/fixtures/java/src/shop/OrderService.java:36
  never seen  "Charging {} for order {} by {}"  tests/fixtures/java/src/shop/OrderService.java:40
  normal      36 of 39 requests that logged the first line logged something after it
  example     0000000000019223  tests/fixtures/java/orders.log:67  silent 1.6 s, slowest normal wait 1 ms
  example     0000000000032446  tests/fixtures/java/orders.log:137  silent 1.6 s, slowest normal wait 1 ms
  in common   order.channel()=partner-api in all 3 of these, and in 0 of 36 others
  code        tests/fixtures/java/src/shop/OrderService.java:36-40
      36 |         log.info("Pricing order {}", order.id());
      37 |         String code = order.coupon().trim().toUpperCase();
      38 |         int total = code.isEmpty() ? order.amount() : order.amount() - 10;
      39 |         log.debug("Coupon '{}' applied to {}", code, order.id());   <-- DEBUG log here never appears in these logs
      40 |         log.info("Charging {} for order {} by {}", total, order.id(), order.method());
  also        tests/fixtures/java/src/shop/OrderService.java:20  background task: an exception stays in the Future unless something reads it
```

Orders from `partner-api` have no coupon, so line 37 throws a `NullPointerException`. The work was started with `workers.submit(...)`, so the exception sits in a `Future` nobody reads. The other two findings are a `join()` that waits forever and an empty `catch`.

## Requirements

- Python 3.9+, and nothing else
- A log with an id per request, and both healthy and affected requests. Plain text, JSON and `.gz` files all work
- For the code view, the Java, TypeScript or JavaScript source that wrote the log

## Install

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/last-words ~/.claude/skills/
```

Then ask: "Some orders never complete and there is nothing in app.log. Use last-words."

## Usage

As a plain script:

```bash
python3 ~/.claude/skills/last-words/scripts/last_words.py app.log --src src/main/java
```

| Option | What it does |
|---|---|
| `--src DIR` | Source folder; repeat for several. Without it, no code is shown |
| `--key KEY` | Request id: a field name such as `orderId`, or a pattern with one group such as `'order=(\w+)'` |
| `--baseline FILE` | Learn normal behaviour from a healthy period instead |
| `--confidence N`, `--skip-confidence N` | Share of other requests that must go on before a stop (0.7) or a skipped step (0.9) is reported |
| `--grace SECONDS` | How close to the end of the log a request counts as still running (default 1) |
| `--examples N` | Examples to show per finding (default 2) |
| `--json FILE` | Also write the full result as JSON |

Exit codes: 0 means nothing stands out, 1 means there are findings, and 2 means the input can't be used.

### Results

| Result | Meaning |
|---|---|
| `STOPPED` | The request wrote this line and nothing more |
| `SKIPPED` | A usual step is missing, but the request carried on |
| `in common` | A value the affected requests share and few others have |
| `<--` | A likely suspect in the code: a place to look, not proof |

## How it works

1. Reads every log statement in the source (`log.info("Charged {}", id)`, template literals, `String.format`, pino, Nest `Logger`, `console`) and matches each log line to the statement that wrote it.
2. Groups lines by request id, found automatically or given with `--key`.
3. For each statement, counts how many requests went on to log something else, and what came next.
4. Reports a request as **STOPPED** if its last line is one after which at least 70% of requests go on, and it has been quiet for longer than three times the slowest normal wait. Reports **SKIPPED** if a step that follows at least 90% of the time is absent but the request carried on.
5. Shows the source between the last line seen and the next one expected, and marks likely suspects: silent catches, waits with no time limit, background tasks, `if` conditions, disabled log levels.
6. Lists values that all affected requests share and few others have.

Requests that logged an error, took a branch that logged its own line, or were still running when the log ended are left out.

## How it compares

- [log2src](https://github.com/ttiimm/log2src) also maps log lines to source, and covers Rust, C++ and Python too. It is for stepping through a log like a debugger; its README doesn't describe reporting missing lines.
- [NegaLog](https://collicutt-net-cloudflare.pages.dev/software/negalog/) also reports log events that never appeared, using rules you define. Better for permanent alerts on known sequences. last-words needs no rules and points at code, but only for logs you already have.
- Tracing tools (OpenTelemetry, Jaeger and others) show a stuck span directly. If you have good traces, use them first.
- Research such as SherLog (ASPLOS 2010) worked out execution paths from logs and source with real program analysis. This is much simpler.

## Limits

- It gives a place to look, not a proven cause. The marks come from pattern matching on names, not from a compiler.
- It needs a request id in the log, and at least a few healthy requests for comparison.
- If all requests fail the same way, it finds nothing without `--baseline`.
- An optional step that most requests take can appear as SKIPPED. The `if` around it is marked so it is easy to dismiss.
- Times without a zone are read as UTC. Mixing files in different zones puts lines in the wrong order.
- Messages held in constants, custom logging wrappers and Lombok's `@CustomLog` names are not read from source. Those lines are still compared, by their text.
- Source reading covers Java, TypeScript and JavaScript only.

## Tests

```bash
python3 -m unittest discover -s tests
```

The two sample logs were written by real Logback and pino runs of the code in `tests/fixtures`. The live Java test is skipped if `javac` or the Logback jars (`apt install liblogback-java`) are missing.
