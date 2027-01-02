---
name: works-on-my-profile
description: Find Spring Boot properties that work on a laptop but will be missing, misspelled, empty or still pointing at localhost in another profile such as prod, then fix the config. Starts from every property the Java code really reads (@Value, @ConfigurationProperties, getProperty, conditions) and works out what Spring would resolve for that profile, including OpenShift, Kubernetes, Helm, Compose, ECS or .env variables. Use after adding or renaming a property, before a pull request or deployment, when a service fails with "Could not resolve placeholder", when a setting seems to be ignored, or when asked which value a profile gets.
---

# Works on my profile

A developer adds a property, sets it in `application-local.yml`, and everything works. Nothing checks that prod has it too. This finds such gaps before the deployment does.

The script is `scripts/works_on_my_profile.py` in this skill's folder. It needs Python 3.9+, only reads files, and uses no network. The application is not built or started.

## 1. Find what the deployment sets

Look for the files that hand variables to the application: Kubernetes or OpenShift manifests, Helm `values-*.yaml`, Compose files, an ECS task definition, `.env` files. Pick those of the profile you check, never another stage. If there are several services in one file, its variables are treated as one set, so say so.

If the files are in another repository, ask for the path. Without them the script still runs, and lists the variables it could not check.

## 2. Run

```bash
python3 <skill-folder>/scripts/works_on_my_profile.py <app-folder> --profile prod --env deploy/prod.yaml
```

- For the current work only, add `--new-since main`.
- For one setting that seems to be ignored, use `--explain payment.timeout` instead. It shows the value in each profile, what it overrides, and who reads it.
- Repeat `--env` for more files. Name shared modules with `--also ../common`.

Exit codes: 0 no findings, 1 findings, 2 nothing was checked (the message says why). Never report exit code 2 as clean.

## 3. Judge each finding

Open the code at `read at` and the config lines shown. `git log -S'<key>'` shows who added the property and why.

| Result | Usual fix |
|---|---|
| MISSING | Add it to the profile's file, or to the deployment under the name after `as variable`. Use the base file only if the value is right everywhere. Look at `similar` first: it may be a typo. |
| WRONG NAME | Write the name in the code in lower case with dashes, as in `${payment.timeout-ms}`. That form matches every spelling in the config. |
| UNSET VARIABLE | Add the variable to the deployment, or correct the name if `similar` shows the one that was meant. |
| EMPTY | Same as MISSING. Leave it if empty is meant to switch something off. |
| LOCAL VALUE | Set the real address for this profile. Fine if it is a sidecar in the same pod, or a feature that is switched off. |
| FALLS BACK | Decide whether the default in the code is right here. If it is, nothing to do. |
| SWITCHED OFF | Decide whether the feature should be on. If it is meant to be off, nothing to do. |

Read the list ONLY IN OTHER PROFILES too. Most entries are on purpose, such as SQL logging. One that the application needs, such as a pool size or a timeout, is a finding.

If the output says `Not visible here`, a value may come from there. Call the property "not in the files", not "missing".

## 4. Fix and prove

- You may write a value yourself only if the repository already shows it, for example in another stage that shares it. Otherwise ask, and name the exact key and file.
- For a secret, add only the reference, such as `password: ${DB_PASSWORD}`, and tell the user which variable must be created. Never ask for the secret itself.
- Run the same command again: the finding must be gone with no new one. Check the profile that worked before as well, because a renamed property can break it.

## 5. Report

Start with what stops the application, then what goes wrong without an error. For each: what would happen in that profile, the cause, and what you changed or need to know. End with what was not checked.

Never invent a URL, host or credential to make a finding disappear. Never add a default such as `${x:}` only to silence a missing value: that turns a clear failure at startup into a silent one. Never say the deployment is safe: only the files given were checked.
