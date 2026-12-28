---
name: hunk-witness
description: Prove that tests really check a code change. Undoes each hunk of a diff one at a time, reruns the tests, and reports every change no test notices. Use when reviewing a PR or AI-written code, before committing, or when asked "are these tests any good?", "is this change covered?" or "what did the tests miss?".
---

# Hunk witness

Line coverage says code ran. This says whether a test would notice if the change were gone.

The script is `scripts/hunk_witness.py` in this skill's folder. It needs Python 3.9+, git, and macOS or Linux.

## 1. Find the commands

Read the project's build files or CI config for the test command. Use the narrowest command that covers the changed code, because it runs once per change.

| Project | `--test` | `--build` | Also |
|---|---|---|---|
| Maven | `mvn -q -o test -pl <module>` | `mvn -q -o test-compile -pl <module>` | |
| Gradle | `./gradlew :<module>:test --offline` | `./gradlew :<module>:testClasses --offline` | |
| Angular / Node | `npx jest <path>` or `npx ng test --watch=false` | `npx tsc --noEmit -p <tsconfig>` | `--link node_modules` |
| Python | `python -m pytest -q -x <path>` | not needed | |
| Go | `go test ./<pkg>/...` | `go vet ./<pkg>/...` | |

Always pass `--build` for compiled languages. Without it, a compile error looks like a test that caught the change.

Tests run in a separate worktree, but they can still reach databases and services. If the test command touches shared or production systems, ask before running.

## 2. Run

```bash
python3 <skill-folder>/scripts/hunk_witness.py --base main --list          # what will be checked
python3 <skill-folder>/scripts/hunk_witness.py --base main --test "<cmd>" --build "<cmd>" --json /tmp/witness.json
```

Uncommitted and untracked files are included. Add `--deep` to also remove each small `if`, loop or `try` block added to existing files; new files always get this. Narrow a slow run with `--only "src/payments/*"`.

Exit code 2 means the result can't be trusted, usually because the tests already fail. Fix that first.

## 3. Act on each result

- **WITNESSED**: a test fails without it. Nothing to do. If the evidence shows an unrelated test or a crash in setup, say so.
- **UNWITNESSED**: decide which of these it is, by reading the code:
  1. **Missing test.** The behaviour matters. Write a test that asserts it.
  2. **Unneeded code.** Nothing requires it. Suggest removing it; do not delete it without asking.
  3. **Not testable this way.** Logging, comments, renames, equivalent refactors. Say so and move on.
- **COUPLED**: other code won't build without it. This is not proof that it is tested.
- **TIMEOUT**: inconclusive. Often a loop that never ends without the change.

Put money, auth, data loss and input validation first.

## 4. Prove the new tests

After writing tests, run again with `--only` on the affected files. A gap is closed only when it reads WITNESSED. Never weaken an assertion, edit the exclusions or mock the code under test to get there.

## 5. Report

Lead with the unwitnessed changes that carry real risk: file and line, what could break unnoticed, and the test added or suggested. Then one line of totals. Mention any changes skipped by `--max-probes`.
