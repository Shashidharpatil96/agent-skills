# hunk-witness

**Would any test notice if this change were gone?**

An agent skill and command-line tool for reviewing diffs, especially AI-written ones. It undoes each change in a diff on its own, reruns your tests, and lists every change that no test notices.

It works with any language and test runner, because it edits the diff rather than parsing your code.

## When to use it

- Before committing or merging code an AI agent wrote together with its own tests.
- When reviewing a pull request whose coverage looks good but whose tests look thin.
- After fixing a bug, to confirm that the new test fails without the fix.

## Example

This Java service has three guards, and a passing test for each case its author thought of, including one called `repeatedRequestIsHandled`:

```text
WITNESSED    block RefundService.java:10-12
    caught by: java.lang.AssertionError: FAILED rejectsNonPositiveAmounts
UNWITNESSED  block RefundService.java:13-15
    +        if (amount > paid) {
    +            throw new IllegalArgumentException("refund exceeds payment");
    +        }
UNWITNESSED  block RefundService.java:16-18
    +        if (!processed.add(requestId)) {
    +            return paid;
    +        }
```

You could delete the over-refund check and the duplicate-refund check and still get a green build. The third test runs the duplicate path but only asserts that the result is positive.

## Requirements

- Python 3.9+ and git, on macOS or Linux
- A project whose tests run from one command and currently pass

## Install

As a Claude Code skill:

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/hunk-witness ~/.claude/skills/
```

Then ask: *"Use hunk-witness on this branch and write tests for the gaps."*

## Usage

As a plain script, run from the skill's folder with `--repo` pointing at your project, or from your project with the full path to the script:

```bash
python3 scripts/hunk_witness.py --base main --test "pytest -q -x"
python3 scripts/hunk_witness.py --base main --build "mvn -q test-compile" --test "mvn -q test"
python3 scripts/hunk_witness.py --base main --link node_modules --test "npx jest"
```

| Option | What it does |
|---|---|
| `--test CMD` | Test command; exit code 0 means pass. Required |
| `--build CMD` | Compile command. Always give it for compiled languages, so a broken build isn't mistaken for a failing test |
| `--base REF` | Compare with the point where the branch left this ref (default: the main branch) |
| `--repo PATH` | Repository to check (default: the current folder) |
| `--list` | Show what would be checked, without running anything (`--test` must still be given) |
| `--deep` | Also remove each small block added to existing files |
| `--only GLOB`, `--exclude GLOB` | Limit or skip files |
| `--link DIR` | Make an ignored dependency folder, such as `node_modules`, available to the tests |
| `--max-probes N` | Most changes to check (default 40) |
| `--json FILE`, `--markdown FILE` | Save the result, or write it as a pull request comment |
| `--strict` | Exit with 1 if any change is unwitnessed |

`--help` lists the rest. Exit code 2 means the result can't be trusted, usually because the tests already fail. In CI, check out full history (`fetch-depth: 0`) so the base branch can be found.

## How it works

1. Copies your work, including uncommitted files, into a temporary git worktree. Your checkout, index and branches are not changed.
2. Confirms the tests pass twice, so an already failing suite or an obvious flake doesn't count as proof.
3. Undoes one change, builds, tests, restores, and repeats. In new files, where undoing everything would only break the build, it removes one small `if`, loop or `try` block at a time.

### Results

| Result | Meaning |
|---|---|
| `WITNESSED` | A test fails without this change |
| `UNWITNESSED` | Every test still passes without it: missing test, or unneeded code |
| `COUPLED` | The code doesn't build without it, so tests prove nothing either way |
| `TIMEOUT` | Inconclusive |

## How it compares

- **Coverage** reports lines that ran, not lines that were checked.
- **Mutation testing** (PIT, Stryker, mutmut) makes small synthetic edits, such as `<` to `<=`. It is more thorough within a line, but needs a tool for each language.
- **Reverting the whole PR** and expecting failure is a known technique. It shows that some test covers some part of the change; this shows which parts have none.

## Limits

- The test command runs once per change, so point it at the relevant tests. The default cap is 40 changes, and anything skipped is reported.
- A flaky test can make a change look witnessed.
- In new files, only code inside control blocks is checked, not straight-line statements.
- Block detection relies on indentation, so unformatted code is found less reliably.
- Tests that write to a shared database or service will still do so.

## Development

```bash
python3 -m pytest -q
```

About half of these tests exist because the tool was run on its own source and reported the gaps.
