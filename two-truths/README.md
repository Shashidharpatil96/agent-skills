# two-truths

An agent skill that finds where your TypeScript types and your Spring Boot API disagree about the JSON, and fixes the side that is wrong.

## When to use it

A full-stack feature describes the same JSON twice: once as a Java DTO, once as a TypeScript interface. `http.get<Order>(...)` is a promise, not a check, so both sides compile even when they differ. Use this skill:

- after adding, renaming or removing a DTO field
- before opening a pull request that touches both sides
- when a value is `undefined`, `getTime is not a function` appears, a saved field doesn't stick, or a request gets a 400, and everything compiles

## Example

The sample in `tests/sample` is a small order screen: an Angular service and a Spring controller. It compiles with `tsc --strict`, and has five differences. This is the start of a real run:

```
$ python3 scripts/two_truths.py tests/sample

4 HTTP calls in the frontend, 4 endpoints in the backend, 4 calls compared

NEVER SENT: the frontend expects it, the backend does not send it

  Order.isGift
    the Java field isGift is called gift in the JSON because of isGift()
    frontend  tests/sample/frontend/src/app/order.model.ts:15  isGift: boolean;
    backend   tests/sample/backend/src/main/java/shop/OrderDto.java:17  private boolean isGift;
    call      GET /api/orders  tests/sample/frontend/src/app/order.service.ts:12
    call      GET /api/orders/{id}  tests/sample/frontend/src/app/order.service.ts:16
    call      and 2 more
    used at   tests/sample/frontend/src/app/order-detail.component.html:2
```

Both sides say `isGift`, so reading them side by side shows nothing wrong. But Lombok generates the getter `isGift()`, and Jackson turns that into `gift`. The "hide the price" badge never appears.

The other four: a `Date` that is really a string, a `REFUNDED` status the frontend doesn't know, a coupon code sent under the wrong name, and a note that is silently not saved.

## Requirements

- Python 3.9+, and nothing else. You don't need to build or start either side
- A backend in Java with Spring controllers (`@RestController`) and Jackson
- A frontend in TypeScript that calls it with Angular `HttpClient`, axios or `fetch`

## Install

```bash
git clone https://github.com/Shashidharpatil96/agent-skills
mkdir -p ~/.claude/skills && cp -r agent-skills/two-truths ~/.claude/skills/
```

Then ask: "Use two-truths to check that the frontend matches the API."

## Usage

As a plain script, from the folder that holds both sides:

```bash
python3 ~/.claude/skills/two-truths/scripts/two_truths.py
```

If they are in separate folders, pass both: `two_truths.py ../shop-api ../shop-web`.

| Option | What it does |
|---|---|
| `--changed BASE` | Only findings that involve a file changed since this branch or commit, such as `main`. Needs both sides in one git repository |
| `--all` | Also list weaker differences, and the calls that were not compared with the reason |
| `--json FILE` | Also write the full result as JSON |

Exit codes: 0 means no findings, 1 means there are findings, and 2 means nothing could be checked. Test code, `node_modules` and build folders are skipped.

### Results

| Result | Meaning | What the user sees |
|---|---|---|
| `NEVER SENT` | The TypeScript type has a field the JSON doesn't | `undefined`, or an empty space |
| `WRONG TYPE` | The value has another type at run time, such as `Date` for a string | An error when a method is called, or a comparison that never matches |
| `MAY BE NULL` | `@Nullable` or `Optional` in Java, never null in TypeScript | An error on some records only |
| `UNHANDLED VALUE` | The Java enum has a value the TypeScript type lacks | A blank label or a skipped case |
| `IGNORED` | The frontend sends a field the backend doesn't read | Input that is not saved, with no error |
| `REJECTED` | A required field is never sent, or a value isn't accepted | A 400 |
| `WRONG METHOD` | The path exists, but not for this HTTP method | A 405 |

Weaker differences are counted but don't affect the exit code. An example is an optional TypeScript field the backend doesn't have, which is often screen state such as `selected?: boolean`.

## How it works

1. Finds every HTTP call in the TypeScript, and works out its URL through constants, class fields and template strings.
2. Finds every Spring endpoint, and matches each call by HTTP method and path. A call that fits two endpoints equally well is not compared.
3. Works out the JSON for the Java type as Jackson would: getters, records, Lombok, `@JsonProperty`, `@JsonIgnore`, `@JsonNaming`, `@JsonUnwrapped`, generics, parent classes and the naming strategy in `application.yml`.
4. Compares it, field by field, with the TypeScript type, including `Omit`, `Pick`, `Partial`, intersections and generics. Requests are compared the other way round, with `@NotNull`, `@NotBlank` and `@NotEmpty`.
5. The agent reads both places and the git history, decides which side is wrong, fixes it, and runs the script again.

When part of a Java type can't be seen, such as a parent class from a library, the tool doesn't claim that a field is missing.

### How it was checked

- The JSON names are compared with what the real Jackson 2.14 and Lombok 1.18.24 produce for ten classes and two enums full of awkward cases (`tests/jackson/Shapes.java`).
- On an Angular and Spring Boot app generated by JHipster 8, it compared 31 of 46 calls and reported 2 findings. In the React version it compared 26 of 42 and reported 5. All 7 were real differences between type and JSON. Six are dates typed as `Date` or `Dayjs`, which may be harmless where the code only formats them.
- Most of the calls it left out return nothing, or go to Spring Actuator, which has no controller in the source.

## How it compares

- [typescript-generator](https://github.com/vojtechhabarta/typescript-generator) and [OpenAPI Generator](https://github.com/OpenAPITools/openapi-generator) create the TypeScript types from the backend, so they can't drift. If you can adopt one, do. two-truths is for the many projects with types written by hand.
- [Pact](https://docs.pact.io) proves the contract with tests that run both sides. It is stronger, and needs those tests to be written.
- [API Drift Detector](https://www.claudepluginhub.com/plugins/petrovicistefan-api-drift-detector-api-drift-detector) is the closest skill found. It compares TypeScript types with backend DTOs and Prisma or SQL schemas. Its page doesn't mention Java.
- [seamcheck](https://pypi.org/project/seamcheck/) matches frontend calls to backend routes for Python and Node backends. Its page doesn't mention Java or comparing field types.

What two-truths adds is the Java side: it compares with the JSON that Jackson and Lombok produce, not with the field names in the DTO.

## Limits

- It reads source and doesn't run it. Changes made at run time, such as an Angular interceptor, a custom serializer or an `ObjectMapper` set up in code, are mostly not seen. A `ResponseBodyAdvice` is detected, and responses are then not compared.
- Only typed calls are checked. `http.get(url)` with no type, or `any`, is listed as not compared.
- The rules are those of Jackson 2. Spring Boot 4 uses Jackson 3, which was not tested.
- Kotlin, JavaScript without types, GraphQL, form posts, query parameters and generated clients that hide the URL are not supported.
- If the frontend converts a response itself, for example `map(o => new Date(o.createdAt))`, a date can still be reported. The line then says the result is processed there.
- `used at` matches by field name, so it can list lines that use another type.

## Tests

```bash
python3 -m unittest discover -s tests
```

One test runs the real Jackson and Lombok. It is skipped unless JDK 17 and two Ubuntu packages are present: `apt install openjdk-17-jdk-headless libjackson2-databind-java liblombok-java`. A recorded copy of the same output is always checked.
