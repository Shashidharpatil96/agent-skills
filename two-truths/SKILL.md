---
name: two-truths
description: Find where TypeScript types and the Spring Boot API behind them disagree about the JSON, then fix the side that is wrong. Matches each Angular HttpClient, axios or fetch call to its controller and compares the TypeScript type with the JSON that Jackson really produces from the DTO, including Lombok getters, renamed fields, enums, dates and validation rules. Use after adding or renaming a DTO field, before a full-stack pull request, or when a value is undefined, a date method fails, a saved field does not stick or a request gets a 400 although everything compiles.
---

# Two truths

The Java DTO and the TypeScript interface both claim to describe the same JSON. Neither compiler checks the other. This finds the places where the two claims differ.

The script is `scripts/two_truths.py` in this skill's folder. It needs Python 3.9+, only reads files, and uses no network. Nothing has to be built or running.

## 1. Run

From the folder that holds both sides, or with both folders as arguments:

```bash
python3 <skill-folder>/scripts/two_truths.py
python3 <skill-folder>/scripts/two_truths.py ../shop-api ../shop-web
```

- To check only the current work, add `--changed main`. Git must track both sides in one repository for this.
- Add `--all` when looking for one specific bug. It also lists weaker differences and the calls that were not compared.

Exit codes: 0 no findings, 1 findings, 2 nothing could be checked (the message says why). Never report exit code 2 as clean.

## 2. Judge each finding

Open both places shown, and the lines after `used at`. Then decide which side is wrong:

- Which side changed last? `git log -S'<field>' -- <file>` on each side usually shows a rename that only one side got.
- What do the other users of the DTO expect? Search for them before changing what the backend sends.
- If the intent is still unclear, ask. Do not guess which name is right.

| Result | Usual meaning and fix |
|---|---|
| NEVER SENT | The value is `undefined`. Use the name the backend sends, or add the field to the DTO if the screen needs it. |
| WRONG TYPE, Date | JSON has no dates. Type it as `string` and convert where it is used, or convert in the service and give the raw response its own type. If the line says the result is processed there, check for an existing conversion first. |
| WRONG TYPE, other | Correct the TypeScript type and the code that relied on it. |
| MAY BE NULL | Add `\| null` and handle it where it is used. |
| UNHANDLED VALUE | Add the value, then find each `switch`, map or label list that must handle it. |
| IGNORED | The user's input is lost without an error. Fix the name, or stop sending it. Harmless if it is display data sent back with the object. |
| REJECTED | The request gets a 400. Send the field, or correct the value. |
| WRONG METHOD | The request gets a 405. |

## 3. Fix and prove

- Prefer the smaller change. Changing the TypeScript side is safe for other clients; renaming a JSON field is not. Say so before you change a DTO.
- Fix the code under `used at` too, not only the type. That list is matched by field name, so confirm each line really uses this type.
- Run the script again: the finding must be gone with no new one. Then run the TypeScript compiler and the tests.

## 4. Report

For each finding: what the user of the app would see, which side was wrong and why, and what you changed. Then say how many calls were compared and how many were not.

Never silence a finding with `any`, `as` or an optional mark. Never say the whole API matches: only the compared calls were checked. Never change a JSON name that other clients may use without asking.
