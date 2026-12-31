# agent-skills

Agent skills for software developers. Each folder is one skill, with its own README, scripts and tests.

| Skill | What it does |
|---|---|
| [hunk-witness](hunk-witness) | Undoes each change in a diff, reruns the tests, and lists every change no test notices. |
| [lost-in-refactor](lost-in-refactor) | Accounts for every statement in a refactor and shows what vanished or changed while code moved. |
| [last-words](last-words) | Finds requests that went quiet with no error, and shows the code they never got past. |

## Install a skill

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/last-words ~/.claude/skills/
```

Replace `last-words` with the folder of the skill you want.
