# lost-in-refactor

**"I only moved code." Did you?**

An agent skill and command-line tool that accounts for every statement in a refactor. It shows what vanished and what changed on the way to its new place, and stays quiet about everything that moved intact.

When code moves to another file, a diff shows it as deleted here and added there. A guard that got dropped, or a `30` that became `3`, is hidden among hundreds of identical lines. AI agents make this more common, because they retype code instead of cutting and pasting it.

Works on Java, TypeScript, JavaScript and Python.

## When to use it

- After any refactor that is meant to keep behaviour the same: splitting a class, extracting methods, moving or renaming code.
- When an AI agent did the refactoring, before accepting its "no functional change".
- When reviewing a pull request that says "just moved code".

## Example

A 66-line Java checkout service is split into three classes. Both versions compile. This is the real output for [`tests/samples/java`](tests/samples/java):

```text
40 statements before, in 3 files (base aac1a4c015)
  15 unchanged, 16 moved, 4 renamed, 3 altered, 2 lost, 0 fewer copies
  plus 14 new statements (--added lists them)

LOST (2): no counterpart anywhere in the change
  src/CheckoutService.java:23  in CheckoutService  [annotation]
      @Retryable(maxAttempts = 3)
      was on checkout
  src/CheckoutService.java:49  in checkout  [statement]
      events.add("payment-failed:" + orderId)

ALTERED (3): kept, but not the same
  src/CheckoutService.java:25 -> src/CheckoutService.java:31  in checkout  [condition]
      - if (orderId == null || orderId.isBlank())
      + if (orderId == null)
      || orderId.isBlank()  =>  (removed)
  src/CheckoutService.java:42 -> src/PriceCalculator.java:16  in checkout  [condition]
      - if ("WELCOME10".equals(coupon) && total.compareTo(new BigDecimal("100")) >= 0)
      + if ("WELCOME10".equals(coupon) && sum.compareTo(new BigDecimal("100")) > 0)
      >=  =>  >
  src/CheckoutService.java:12 -> src/PaymentProcessor.java:9  in CheckoutService  [statement]
      - private static final Duration GATEWAY_TIMEOUT = Duration.ofSeconds(30)
      + private static final Duration GATEWAY_TIMEOUT = Duration.ofSeconds(3)
      30  =>  3

RENAMES treated as harmless: CheckoutService -> PaymentProcessor (1), total -> sum (4)

COMMENTS gone or reworded: 1 (--comments)
```

Five behaviour changes in a refactor that was meant to have none.

## Requirements

- Python 3.9+ and git
- A git repository with the old version committed

## Install

As a Claude Code skill:

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/lost-in-refactor ~/.claude/skills/
```

Then ask: *"Use lost-in-refactor to check this branch before I open the pull request."*

## Usage

As a plain script, run from the skill's folder with `--repo` pointing at your project, or from your project with the full path to the script:

```bash
python3 scripts/lost_in_refactor.py                # uncommitted work
python3 scripts/lost_in_refactor.py --base main    # everything since the branch left main
```

It only reads. It never changes your files, index or branches, and makes no network calls.

| Option | What it does |
|---|---|
| `--base REF` | Compare with where the branch left this ref (default: `HEAD`, meaning uncommitted work) |
| `--repo PATH` | Repository to check (default: the current folder) |
| `--added` | Also list new statements |
| `--comments` | Also list comments that disappeared |
| `--limit N` | Most items to print per section (default 40) |
| `--json` | Print the full result as JSON |
| `--strict` | Exit with 1 if there is any finding |

Exit code 2 means the check could not run.

### Results

| Section | Meaning |
|---|---|
| `PLACEHOLDER` | A comment such as "rest unchanged" replaced code |
| `LOST` | No counterpart anywhere in the change |
| `ALTERED` | Kept, but not the same; the difference is shown |
| `DISPLACED` | Runs in a different order, or left or entered a block |
| `FEWER COPIES` | Duplicates were merged |

A finding is not always a mistake. It is a difference that someone should be able to explain.

## How it works

1. Splits the old and new version of every changed file into statements, ignoring formatting, imports, `this.` and access modifiers.
2. Pairs identical statements across all files, preferring the same class, function and block.
3. Pairs what is left by similarity and shows the tokens that differ. A changed name counts as a rename only if the old name is no longer declared there and the new one is, so swapped arguments are still reported. Assumed renames are listed.
4. Checks that paired statements inside a function kept their order and their enclosing block, so a call that slipped out of its transaction shows up.

Every old statement ends up in exactly one group, so the numbers in the summary add up.

## Tested on real code

`tests/measure.py` takes real source files, moves and rewraps each one (nothing lost, so nothing should be reported), then plants one mistake at a time. Results over 446 Java files from React Native, Capacitor and JPype, and 166 TypeScript files from RxJS:

| | Java | TypeScript |
|---|---|---|
| Harmless moves wrongly reported | 0 of 446 | 0 of 166 |
| Deleted statement reported | 387 of 387 | 89 of 89 |
| Changed operator reported | 293 of 293 | 73 of 73 |
| Changed number reported | 218 of 218 | 31 of 31 |
| Flipped boolean reported | 177 of 177 | 52 of 52 |
| Swapped neighbours reported | 266 of 267 | 52 of 52 |

These are easy cases: one mistake in an otherwise untouched copy. Real refactors also reshape code, so expect some findings that turn out to be intended.

## How it compares

- **`git diff --color-moved`** colours blocks that moved unchanged. It doesn't say which old line an edited one came from, or what never arrived.
- **[RefactoringMiner](https://github.com/tsantalis/RefactoringMiner)** is the closest and by far the more powerful tool. It names refactorings and draws syntax-tree diffs with moved code, for Java, Python, TypeScript, JavaScript and more. It is built for exploring a commit; this is a small script that prints a short list of what is unaccounted for, for an agent to work through.
- **[groundtruth](https://github.com/akahkhanna/groundtruth)** checks an agent's claims against the diff and flags dropped symbols. This looks inside the functions, where a changed timeout or a lost null check hides.
- **Prompt-only refactor-checking skills** ask the model to compare the versions. This gives the model a complete list to work through instead.

## Limits

- It compares text structure and doesn't run code. A clean result means nothing is missing, not that behaviour is the same. New statements are counted, not judged.
- If a statement is deleted in one place and an identical one is added in another, the two cancel out.
- Rewrites, such as a loop turned into a stream, show up as lost plus new. It is meant for moves and extractions.
- Order is only checked inside functions, not between fields or top-level statements.
- Missing imports are left to the compiler. Kotlin, HTML templates, SQL, YAML and properties files are listed as not checked.
- The parser is tolerant rather than complete. A long call containing an object or a callback is compared in pieces.

## Development

```bash
python3 -m pytest -q                        # needs pytest
python3 tests/measure.py path/to/source 200
```
