# agent-skills

Agent skills for software developers. Each folder is one skill, with its own README, scripts and tests.

| Skill | What it does |
|---|---|
| [last-words](last-words) | Finds requests that went quiet with no error, and shows the code they never got past. |

## Install a skill

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/last-words ~/.claude/skills/
```
