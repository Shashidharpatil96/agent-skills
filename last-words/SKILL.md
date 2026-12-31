---
name: last-words
description: Find requests that went quiet with no error, and the exact code they never got past. Learns the normal order of log lines from healthy requests in the same log, then reports requests that stopped early or skipped a step, with the source between the last line seen and the next one expected. Use when debugging a hang, a swallowed exception, a lost message or a stuck order or job, or when someone says "there is nothing in the logs", "it just stops" or "it worked for most users".
---

# Last words

An error search finds nothing when the bug is silence. This looks for the log line that should be there and is not.

The script is `scripts/last_words.py` in this skill's folder. It needs Python 3.9+, reads files only, and uses no network. It reads log statements from Java, TypeScript and JavaScript. Without `--src` it still works on any log, but shows no code.

## 1. Get the right input

- A log with both healthy and affected requests, and one id per request (trace id, request id, order id). Plain text, JSON and `.gz` all work. Pass several files if the request crosses services.
- Source at the version that wrote the log. If production runs an older commit, make a separate `git worktree` for it; do not switch the user's checkout.
- Logs can hold personal data. Keep them on this machine and quote only the lines needed.

## 2. Run

```bash
python3 <skill-folder>/scripts/last_words.py app.log --src src/main/java --json /tmp/last-words.json
```

- Common id names (`traceId`, `requestId`, `correlationId`, ...) and UUIDs are found on their own. Check the first output line names the right id. Otherwise pass `--key orderId`, or a pattern with one group: `--key 'order=(\w+)'`.
- If every request fails, there is nothing healthy to learn from. Add `--baseline good.log` from before the incident.

Exit codes: 0 nothing stands out, 1 findings, 2 the input can't be used (the message says why).

## 3. Act on each result

- **STOPPED**: the request wrote this line and nothing more. Read the code shown, from the last line seen to the next one expected. The cause is an exception nobody logged, a wait that never ends, or a return with no log. The `<--` marks are places to look, not proof.
- **SKIPPED**: a step is missing but the request carried on. First check the `if` marks: the step may be optional by design. Otherwise look for a swallowed exception.
- **in common**: a value every affected request has and few others do. Usually the fastest route to a reproduction.
- **check first ... without an id**: the missing line was written, but with no id. The work may have run on another thread that lost the logging context. Check this before calling it a hang.
- **MIXED** and **IN FLIGHT**: not judged. Never report these as failures. For IN FLIGHT, get a longer log.
- **Nothing found**: read "Where requests ended". If most ended somewhere other than the real last step, use `--baseline`.

## 4. Prove the cause

The tool gives a place, not a cause. Write a test or a small run that uses the shared value and goes silent at the same line. If you can't reproduce it, say so, and suggest the one log line that would settle it: usually an error log in the catch, or turning on a DEBUG line marked as never appearing.

## 5. Report

Lead with the place: file and lines, how many requests, what they share. Then the cause, saying whether it is proven or suspected. Then the fix, plus the log line or timeout that would have made it loud.

Never call a request failed only because it is quiet, never present a mark as the root cause without evidence, and never edit code or restart anything unless asked.
