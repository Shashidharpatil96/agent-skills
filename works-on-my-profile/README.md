# works-on-my-profile

An agent skill that finds the Spring Boot properties that work on your laptop but will be missing, misspelled or still pointing at `localhost` in prod, and fixes them.

## When to use it

You add `@Value("${payment.refund-url}")`, set it in `application-local.yml`, and it works. The tests pass and the review looks fine. Nobody notices that `application-prod.yml` was not changed, until the deployment fails. The quieter cases are worse: a default in the code is used, a field is 0, or a base file sends prod to `localhost`, and nothing raises an error.

Use this skill:

- after adding, renaming or removing a property
- before opening a pull request, or before a deployment
- when a service fails with `Could not resolve placeholder`
- when a setting seems to be ignored, or you need to know which value a profile really gets

## Example

The sample in `tests/sample` is a small order service with a `local` and a `prod` profile and a Kubernetes deployment. It works locally. This is the start of a real run:

```
$ python3 scripts/works_on_my_profile.py tests/sample --env tests/sample/deploy/prod.yaml

Profile prod. Compared with local.
10 property names read by 5 Java files, 4 variables from tests/sample/deploy/prod.yaml

MISSING: the code reads it, and it has no value

  payment.refund-url
    the application does not start
    read at      tests/sample/src/main/java/shop/PaymentClient.java:15  @Value("${payment.refund-url}") String refundUrl,
    set in       local: http://localhost:8082/refunds  tests/sample/src/main/resources/application-local.yml:10
    as variable  PAYMENT_REFUNDURL
```

That one is at least loud. This one, from the same run, is not:

```
WRONG NAME: it is set, but the code asks for a name Spring does not match with it

  payment.timeoutMs
    the default is used: 2000
    read at      tests/sample/src/main/java/shop/PaymentClient.java:16  @Value("${payment.timeoutMs:2000}") int timeoutMs) {
    set as       payment.timeout-ms: 10000  tests/sample/src/main/resources/application-prod.yml:7
```

Both files say 10 seconds. Prod uses 2, because `@Value` with a camelCase name does not match `timeout-ms`.

The other three: a retry limit that becomes 0, a database password that the deployment sets under another name, and an inventory address that stays on `localhost`. The sample's classes were also run with the real Spring Boot 4.2.0: it refuses to start without the refund URL, and with one it gives a timeout of 2000, a retry limit of 0 and the text `${DB_PASSWORD}` as the password.

## Requirements

- Python 3.9+, and nothing else. The application is not built or started
- A Spring Boot application in Java, with `application.yml` or `application.properties` files in `src/main/resources`
- Optional: the file that sets environment variables in the deployment

## Install

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/works-on-my-profile ~/.claude/skills/
```

Then ask: "Use works-on-my-profile to check my branch against prod."

## Usage

**Through the agent.** It finds the deployment files, runs the script, reads the code behind each finding, and decides what is a mistake and what is on purpose. It adds what the repository already shows, asks for the values it can't know, and runs the script again.

> Use works-on-my-profile. I added some properties for refunds, is prod ready for them?

> Use works-on-my-profile. Why is payment.timeout ignored in staging?

**As a plain script**, from the folder of the application:

```bash
python3 ~/.claude/skills/works-on-my-profile/scripts/works_on_my_profile.py
```

| Option | What it does |
|---|---|
| `--profile prod` | The profile to check, or several separated by commas. Without it: `SPRING_PROFILES_ACTIVE` from the `--env` files, else `prod` |
| `--env FILE` | What the deployment sets: Kubernetes or OpenShift manifests (also a ConfigMap that holds an `application.yml`), Helm values or templates, Compose, an ECS task definition, or a `.env` file. Repeat it for more files |
| `--new-since main` | Only findings that the branch did not have when it started. Also catches a property that was removed from a config file |
| `--explain KEY` | For one property: the value in each profile, what it overrides, and who reads it |
| `--also DIR` | A shared module whose Java code is used too. Repeat it for more modules |
| `--all` | Don't shorten the lists at the end |
| `--json FILE` | Also write the result as JSON |

Exit codes: 0 means no findings, 1 means there are findings, and 2 means nothing was checked. A config file that can't be read gives 2, never a clean result.

`--explain` on the sample:

```
$ python3 scripts/works_on_my_profile.py tests/sample --explain payment.timeoutMs

payment.timeoutMs

  prod           not set, but payment.timeout-ms is set at tests/sample/src/main/resources/application-prod.yml:7
  local          10000  tests/sample/src/main/resources/application-local.yml:11
  (no profile)   not set

  read by  tests/sample/src/main/java/shop/PaymentClient.java:16  @Value("${payment.timeoutMs:2000}") int timeoutMs) {
```

### Results

| Result | Meaning | What happens in that profile |
|---|---|---|
| `MISSING` | The code reads it and it has no value | The application does not start, or the code gets `null`, 0 or `false`. The finding says which |
| `WRONG NAME` | It is set, in a spelling Spring does not match with the one in the code | As for `MISSING`, or the default in the code is used |
| `UNSET VARIABLE` | The config says `${NAME}` and the deployment does not set it | The application does not start, or the text `${NAME}` itself becomes the value |
| `EMPTY` | It is set to nothing here and has a value elsewhere | The code gets an empty text |
| `LOCAL VALUE` | It resolves to `localhost`, an in-memory database or a dummy such as `changeme` | Calls go to the wrong place |
| `FALLS BACK` | The default in the code is used, while another profile sets a different value | Behaviour you didn't see when testing |
| `SWITCHED OFF` | A `@ConditionalOnProperty` is met in another profile, but the property is not set here | The bean does not exist |

Two lists at the end are not findings and don't affect the exit code. `NEEDED FROM THE ENVIRONMENT` names the variables that can't be checked without `--env`. `ONLY IN OTHER PROFILES` shows settings such as `spring.jpa.show-sql` that only another profile has.

Values of properties that look like secrets, by name, are printed as `(set, hidden)`.

## How it works

1. Finds every place where the Java code reads a property: `@Value` and other annotations with `${...}`, `@ConfigurationProperties` classes and records with their nested types and `@NotNull` rules, `getProperty`, `System.getenv` and `@ConditionalOnProperty`. Names built from constants are followed.
2. Leaves out code that doesn't run in the profile, because of `@Profile` or a condition that isn't met.
3. Works out what Spring Boot would resolve: file order, `config/` folder, profile groups, documents with `on-profile`, `spring.config.import` from the classpath, relaxed names, environment variables, and placeholders inside values.
4. Compares the profile with the others, and describes what the difference does.
5. The agent judges each finding, fixes it, and runs the script again.

### How it was checked

- 59 expressions in 5 setups give the same result in this tool as in the real Spring Boot 4.2.0. They cover relaxed names, groups, documents, imports and mounted files (`tests/spring`).
- On two applications generated by JHipster 8 with their Compose files, it reported 5 and 3 findings in the prod profile. Seven are generated placeholder values that must be changed before the feature is used, such as a mail server on `localhost`. One is a development feature that is off in prod on purpose.

## How it compares

- [spring-drift](https://github.com/jolle93/spring-boot-config-drift-detector) is the closest tool found. It compares the config files of the profiles with each other and warns about unsafe values. [Its description](https://dev.to/jolle93/i-scanned-50-open-source-spring-boot-projects-more-than-half-had-silent-config-drift-4jci) doesn't mention Java code or deployment files. A key that no profile has, or that is spelled differently in the code, can't be seen from the config files alone.
- [Spring Boot Config Check](https://www.agensi.io/skills/spring-boot-config-check) is a skill that looks for risky settings in config files, such as exposed actuator endpoints. It answers a different question, and goes well with this one.
- [IntelliJ IDEA](https://www.jetbrains.com/help/inspectopedia/Spring-Spring-Boot.html) checks keys in `application.yml` while you edit. It is better for typos in Spring's own properties.
- A test that starts the whole application with the prod profile is stronger for missing values. It needs every external value, and it doesn't notice a default or a `localhost` that is used silently.

What works-on-my-profile adds is the direction: it starts from what the code reads, follows it through the profile and the deployment file, and says what will happen.

## Limits

- It reads files and doesn't run anything. Values from a config server, Parameter Store, Vault or the command line (`--server.port=...`, `-D...`) are not seen. Remote sources named in the config are listed as `Not visible here`.
- It reads Java, not Kotlin or XML. Kotlin files are counted as not checked.
- `@ConfigurationProperties` classes from libraries are not known, so a missing property of a library is only shown under `ONLY IN OTHER PROFILES`.
- `--env` files are treated as one set of variables. In a file with several services or containers, a variable of one counts for all.
- Helm templates are not rendered. A variable whose value comes from a template counts as set.
- It can't tell whether a value is right, only that it exists and isn't obviously local.
- The comparison with real Spring Boot used version 4.2.0. Versions before 2.4 order config files differently and were not checked.

## Tests

```bash
python3 -m unittest discover -s tests
```

One test compares the YAML reader with PyYAML, and is skipped if that isn't installed. Another runs the real Spring Boot, and is skipped unless `SPRING_CP` points to its jars; `tests/spring/record.py` lists them. A recorded copy of the same output is always checked.
