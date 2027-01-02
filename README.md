# agent-skills

Small, tested skills that give an AI coding agent something a prompt can't: a script that checks the facts, and clear steps for acting on what it finds.

Each folder is one self-contained skill with its own instructions, scripts, tests and README. They are written for [Claude Code](https://code.claude.com/docs), and every script also works on its own from the command line.

## Contents

- [Skills](#skills)
- [Quick start](#quick-start)
- [Installation](#installation)
- [Usage](#usage)
- [What every skill has in common](#what-every-skill-has-in-common)
- [Repository layout](#repository-layout)
- [Running the tests](#running-the-tests)
- [Privacy and safety](#privacy-and-safety)
- [Feedback](#feedback)

## Skills

| Skill | What it does |
|---|---|
| [hunk-witness](hunk-witness) | Undoes each change in a diff, reruns the tests, and lists every change no test notices. |
| [lost-in-refactor](lost-in-refactor) | Accounts for every statement in a refactor and shows what vanished or changed while code moved. |
| [last-words](last-words) | Finds requests that went quiet with no error, and shows the code they never got past. |
| [two-truths](two-truths) | Finds where TypeScript types and the Spring Boot API behind them disagree about the JSON, and fixes the side that is wrong. |
| [works-on-my-profile](works-on-my-profile) | Finds Spring Boot properties that work locally but will be missing, misspelled or still on `localhost` in prod, and fixes the config. |

Each skill's README covers when to use it, a real example, all the main options, how it compares with other tools, and its limits.

## Quick start

Clone the repository and try a skill on its bundled sample. This one reads the log of a small order service in which some orders fail without a single `ERROR` line:

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
cd agent-skills/last-words
python3 scripts/last_words.py tests/fixtures/java/orders.log --src tests/fixtures/java/src
```

The first finding, shortened:

```text
STOPPED  3 requests stopped here with no error
  last seen   "Pricing order {}"  tests/fixtures/java/src/shop/OrderService.java:36
  never seen  "Charging {} for order {} by {}"  tests/fixtures/java/src/shop/OrderService.java:40
  in common   order.channel()=partner-api in all 3 of these, and in 0 of 36 others
```

## Installation

You need git and Python 3.9 or later. A skill that needs anything else says so in its own README.

**One skill, for all your projects.** Run this from the folder that contains your clone, and replace `last-words` with the skill you want:

```bash
mkdir -p ~/.claude/skills
cp -r agent-skills/last-words ~/.claude/skills/
```

**Every skill:**

```bash
mkdir -p ~/.claude/skills
for skill in agent-skills/*/SKILL.md; do cp -r "$(dirname "$skill")" ~/.claude/skills/; done
```

**One project only.** Copy the folder to `.claude/skills/` inside that project instead. Commit it if you want your team to have it too.

**To update,** run `git pull` in your clone and copy the folder again. **To remove a skill,** delete its folder from `~/.claude/skills/`.

## Usage

**Through the agent.** Describe the problem, or name the skill:

> Use last-words. Some orders never complete and there is nothing in app.log.

The agent runs the script, reads the code behind each finding, and reports what matters.

**From the command line.** Every script can be run directly and lists its options with `--help`:

```bash
python3 ~/.claude/skills/last-words/scripts/last_words.py --help
```

## What every skill has in common

- **One specific problem.** Each skill answers a question developers often face and can't easily settle by reading.
- **A script does the checking.** The same input gives the same findings to work from. The agent's job is to judge them and act.
- **Tested end to end.** Tests run the real tool on realistic input, including cases where it should stay quiet or refuse to answer.
- **Honest documentation.** Example output is copied from real runs, and each README names similar tools and says what the skill can't do.

## Repository layout

```text
agent-skills/
├── README.md
└── <skill-name>/
    ├── SKILL.md      Instructions the agent follows
    ├── README.md     Guide for people
    ├── scripts/      The tool itself
    └── tests/        End-to-end tests and sample inputs
```

## Running the tests

The tests run with [pytest](https://docs.pytest.org). From the root of the repository:

```bash
python3 -m pip install pytest
for skill in */SKILL.md; do (cd "$(dirname "$skill")" && python3 -m pytest -q); done
```

A test that needs a tool you don't have, such as `javac`, is skipped rather than failed.

## Privacy and safety

- The scripts run on your machine, send no telemetry, and make no network calls of their own.
- They don't change your source files. `hunk-witness` runs your own build and test commands in a temporary copy, so anything those commands touch, such as a shared database, is still affected.
- When you use a skill through an agent, the agent sees the script's output and any code or logs it opens. Check that this is acceptable before using production logs.

## Feedback

Found a wrong result or a missing case? [Open an issue](https://github.com/Shashidharpatil96/agent-skills/issues) with the command you ran, the output, and what you expected.
