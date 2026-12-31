---
name: lost-in-refactor
description: Accounts for every statement when code is moved, split, extracted, renamed or rewritten, and reports what vanished or changed on the way, such as a dropped annotation or null check, a timeout that went from 30 to 3, swapped arguments, a call that left its transaction, or a "rest unchanged" placeholder. Deterministic and read-only, for Java, TypeScript, JavaScript and Python. Use after any refactor meant to keep behaviour the same, especially one written by an AI agent, before calling it done, and when reviewing a pull request that says "just moved code" or "no functional change".
---

# lost-in-refactor

A refactor diff shows moved code as deleted and re-added, so a small change inside it is easy to miss. This script matches every old statement to a new one, across files, and prints only what doesn't match.

## Steps

1. **Run it**, from the repository being refactored. `SKILL_DIR` is the folder holding this file.

   ```bash
   python3 SKILL_DIR/scripts/lost_in_refactor.py               # uncommitted work
   python3 SKILL_DIR/scripts/lost_in_refactor.py --base main   # everything since the branch left main
   ```

   It compares against the working tree, untracked files included. To review someone's branch, check it out first. Don't pass paths unless you are sure no code moved outside them.

2. **Open the old and new code for every finding** and put it in one of three groups:
   - **Mistake**: nobody asked for this change. Restore the original.
   - **Intended**: the user asked for it, or it can't matter. Be able to say why in one sentence.
   - **Unsure**: ask the user. Don't guess.

3. **Read the findings by section.**

   | Section | Meaning | Usual action |
   |---|---|---|
   | `PLACEHOLDER` | A comment such as "rest unchanged" replaced code | Restore the code |
   | `LOST` | No counterpart anywhere in the change | Restore it, or find what replaced it |
   | `ALTERED` | Kept, but tokens differ; the difference is shown | Restore it, unless asked for |
   | `DISPLACED` | Runs in a different order, or left or entered a block | Check transactions, locks, early returns and events |
   | `FEWER COPIES` | Duplicates were merged | Check that every old caller still reaches the remaining copy |

4. **Check the footer too.** `RENAMES treated as harmless` lists assumptions: confirm each pair is a real rename. Read files under `NOT CHECKED` or `PARSED LOOSELY` yourself. Use `--comments` if comments went missing, because "why" comments are often lost in a move.

5. **Run it again after fixing**, then run the project's build and tests.

6. **Report** what you restored, and each remaining difference with its reason. Use `--added` if the user needs to know what is new.

## Never

- Never say "no functional change" while a finding is unexplained, or treat a clean result as proof of equal behaviour. It means the statements are all there. It doesn't run the code or judge new statements.
- Never rewrite good code only to silence a finding. Explain it instead.
- Never undo a change the user asked for because it was reported.
- Never dismiss findings in bulk as "formatting". Formatting, `this.`, access modifiers and imports are already ignored.

`--json` gives the full result, and `--strict` exits with 1 when there are findings (2 means the check could not run).
