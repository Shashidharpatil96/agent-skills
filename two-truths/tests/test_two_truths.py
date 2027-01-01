"""End-to-end tests. Run from the skill folder: python3 -m unittest discover -s tests"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "scripts", "two_truths.py")
sys.path.insert(0, os.path.join(HERE, "jackson"))
import predict  # noqa: E402

LOMBOK = "import lombok.*;\n"


def run(*args, cwd=HERE):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, cwd=cwd)


class Project(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, **files):
        for name, text in files.items():
            base, _, ext = name.rpartition("_")
            path = os.path.join(self.dir, base.replace("__", "/") + "." + ext)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

    def check(self, *args):
        out = os.path.join(self.dir, "result.json")
        done = run(".", "--json", out, *args, cwd=self.dir)
        self.assertNotIn("Traceback", done.stderr)
        result = None
        if os.path.exists(out):
            with open(out) as f:
                result = json.load(f)
            os.remove(out)
        return done, result

    def found(self, *args):
        done, result = self.check(*args)
        self.assertIsNotNone(result, done.stderr)
        return sorted((f["kind"], f["field"]) for f in result["findings"])

    def get(self, dto, ts, returns="Thing", call="http.get<Thing>('/api/things/1')", extra=""):
        """One GET endpoint returning a Java type, and one call that expects a TypeScript type."""
        self.write(Api_java="package a;\n@RestController @RequestMapping(\"/api/things\")\nclass Api {\n"
                            "  @GetMapping(\"/{id}\") public %s one(@PathVariable long id) { return null; }\n}\n%s" % (returns, extra),
                   Thing_java="package a;\n" + dto, thing_ts=ts + "\nclass S { load() { return this.%s; } }\n" % call)

    def post(self, dto, ts, valid="@Valid ", body="thing: Thing"):
        self.write(Api_java="package a;\n@RestController class Api {\n"
                            "  @PostMapping(\"/things\") public void add(%s@RequestBody Thing t) { }\n}\n" % valid,
                   Thing_java="package a;\n" + dto,
                   thing_ts=ts + "\nclass S { save(%s) { return this.http.post<void>('/things', thing); } }\n" % body)


class Sample(Project):
    def test_finds_every_planted_difference(self):
        out = os.path.join(self.dir, "r.json")
        done = run("sample", "--json", out)
        self.assertEqual(done.returncode, 1, done.stderr)
        with open(out) as f:
            result = json.load(f)
        self.assertEqual(sorted((f["kind"], f["field"]) for f in result["findings"]), [
            ("ignored", "NewOrder.coupon"), ("ignored", "body.note"), ("never sent", "Order.isGift"),
            ("unhandled value", "Order.status"), ("wrong type", "Order.createdAt")])
        self.assertIn("called gift in the JSON", done.stdout)
        gift = next(f for f in result["findings"] if f["field"] == "Order.isGift")
        self.assertEqual(len(gift["calls"]), 4)
        self.assertTrue(gift["reads"][0]["file"].endswith("order-detail.component.html"))

    def test_is_clean_once_the_types_are_right(self):
        shutil.copytree(os.path.join(HERE, "sample"), os.path.join(self.dir, "s"))
        app = os.path.join(self.dir, "s/frontend/src/app/")
        for name, old, new in [("order.model.ts", "createdAt: Date", "createdAt: string"), ("order.model.ts", "isGift", "gift"),
                               ("order.model.ts", "'SHIPPED'", "'SHIPPED' | 'REFUNDED'"), ("order.model.ts", "coupon?", "couponCode?"),
                               ("order.service.ts", "{ note }", "{ text: note }")]:
            with open(app + name) as f:
                text = f.read()
            self.assertIn(old, text)
            with open(app + name, "w") as f:
                f.write(text.replace(old, new))
        done, result = self.check()
        self.assertEqual((done.returncode, result["findings"]), (0, []), done.stdout)


class Jackson(unittest.TestCase):
    def test_json_names_match_recorded_jackson_output(self):
        with open(os.path.join(HERE, "jackson", "recorded.json")) as f:
            self.compare(json.load(f))

    def test_json_names_match_live_jackson(self):
        jars = ["/usr/share/java/%s.jar" % j for j in ("jackson-databind", "jackson-core", "jackson-annotations", "lombok")]
        # Ubuntu's Lombok is too old for JDK 21 and later.
        homes = sorted(glob.glob("/usr/lib/jvm/java-17-openjdk-*/bin"))
        if not homes or not os.path.exists(homes[0] + "/javac") or not all(map(os.path.exists, jars)):
            self.skipTest("needs JDK 17 and the Ubuntu packages libjackson2-databind-java and liblombok-java")
        with tempfile.TemporaryDirectory() as out:
            path = ":".join(jars)
            subprocess.run([homes[0] + "/javac", "-cp", path, "-d", out, os.path.join(HERE, "jackson", "Shapes.java")],
                           check=True, capture_output=True)
            done = subprocess.run([homes[0] + "/java", "-cp", path + ":" + out, "Shapes"] + predict.candidates(),
                                  check=True, capture_output=True, text=True)
        self.compare(json.loads(done.stdout))

    def compare(self, real):
        ours = predict.predict()
        self.assertEqual(set(real), set(ours))
        for name, facts in real.items():
            for key, names in facts.items():
                if (name, key) == ("Unwrapped", "reads"):
                    continue    # with @JsonUnwrapped, Jackson never reports an unknown name
                self.assertEqual(sorted(names), sorted(ours[name][key]), "%s %s" % (name, key))


class Responses(Project):
    def test_missing_and_renamed_fields(self):
        self.get("record Thing(long id, String fullName) {}", "interface Thing { id: number; name: string; colour: string }")
        self.assertEqual(self.found(), [("never sent", "Thing.colour"), ("never sent", "Thing.name")])
        self.assertIn("Thing sends fullName instead", self.check()[0].stdout)

    def test_optional_field_the_backend_lacks_is_only_a_note(self):
        self.get("record Thing(long id) {}", "interface Thing { id: number; selected?: boolean }")
        done, result = self.check()
        self.assertEqual((done.returncode, len(result["notes"])), (0, 1))

    def test_snake_case_setting(self):
        self.write(src__main__resources__application_yml="spring:\n  jackson:\n    property-naming-strategy: SNAKE_CASE\n")
        self.get("record Thing(String fullName) {}", "interface Thing { fullName: string }")
        self.assertEqual(self.found(), [("never sent", "Thing.fullName")])
        self.get("record Thing(String fullName) {}", "interface Thing { full_name: string }")
        self.assertEqual(self.found(), [])

    def test_wrong_types(self):
        self.get("record Thing(UUID id, LocalDate day, List<String> tags, Kind kind, @Nullable String memo) {}\nenum Kind { A, B }",
                 "enum Kind { A, B }\ninterface Thing { id: number; day: Date; tags: string; kind: Kind; memo: string }")
        self.assertEqual(self.found(), [("may be null", "Thing.memo"), ("wrong type", "Thing.day"), ("wrong type", "Thing.id"),
                                        ("wrong type", "Thing.kind"), ("wrong type", "Thing.tags")])

    def test_page_read_as_a_list(self):
        self.get("record Thing(long id) {}", "interface Thing { id: number }", "Page<Thing>", "http.get<Thing[]>('/api/things/1')")
        self.assertEqual(self.found(), [("wrong type", "Thing[]")])
        self.assertIn("content field", self.check()[0].stdout)

    def test_nested_generic_and_inherited_types(self):
        self.get("@Data class Base<T> { private T data; private List<Line> lines; }\n@Data class Line { private int qty; }\n"
                 "@Data class Info { private String city; }\n@Data class Thing extends Base<Info> { private long id; }",
                 "interface Thing { id: number; data: { city: string; zip: string }; lines: Line[] }\n"
                 "interface Line { qty: number; price: number }")
        self.assertEqual(self.found(), [("never sent", "Line.price"), ("never sent", "Thing.data.zip")])

    def test_utility_types_and_intersections(self):
        self.get("record Thing(long id, String name) {}",
                 "interface Full { id: number; name: string; secret: string; when: Date }\n"
                 "type Thing = Omit<Full, 'secret' | 'when'> & Partial<Pick<Full, 'when'>>;")
        self.assertEqual(self.found(), [])

    def test_recursive_type_ends(self):
        self.get("record Thing(long id, List<Thing> children) {}", "interface Thing { id: number; children: Thing[]; depth: number }")
        self.assertEqual(self.found(), [("never sent", "Thing.depth")])

    def test_says_nothing_when_the_java_type_is_not_fully_visible(self):
        ts = "interface Thing { id: number; links: string[] }"
        for dto in ("@Data class Thing extends RepresentationModel<Thing> { private long id; }",
                    "@JsonTypeInfo(use = Id.NAME) @Data class Thing { private long id; }",
                    "class Thing { private long id; public long getId() { return id; }\n"
                    "  @JsonAnyGetter public Map<String, Object> more() { return null; } }"):
            self.get(dto, ts)
            self.assertEqual(self.found(), [], dto)

    def test_wrapped_responses_are_not_compared(self):
        self.get("record Thing(long id) {}", "interface Thing { name: string }",
                 extra="@ControllerAdvice class Wrap implements ResponseBodyAdvice<Object> { }")
        done, _ = self.check()
        self.assertEqual(done.returncode, 2)
        self.assertIn("ResponseBodyAdvice", done.stdout)

    def test_two_classes_with_one_name(self):
        self.get("record Thing(long id) {}", "interface Thing { id: number; name: string }")
        self.write(other__Thing_java="package other;\nrecord Thing(String name) {}")
        self.assertEqual(self.found(), [("never sent", "Thing.name")])


class Requests(Project):
    def test_required_and_unknown_fields(self):
        self.post("record Thing(@NotBlank String name, @NotNull Integer size, String memo) {}",
                  "interface Thing { name?: string; comment: string }")
        done, result = self.check()
        self.assertEqual([(f["kind"], f["field"]) for f in result["findings"]], [("ignored", "Thing.comment"), ("rejected", "Thing.size")])
        self.assertEqual([f["field"] for f in result["notes"]], ["Thing.name"])

    def test_rules_apply_only_where_spring_checks_them(self):
        self.post("record Thing(@NotBlank String name) {}", "interface Thing { }", valid="")
        self.assertEqual(self.found(), [])
        inner = "record Inner(@NotBlank String code) {}\n"
        ts = "interface Thing { inner: { } }"
        self.post(inner + "record Thing(Inner inner) {}", ts)
        self.assertEqual(self.found(), [])
        self.post(inner + "record Thing(@Valid Inner inner) {}", ts)
        self.assertEqual(self.found(), [("rejected", "Thing.inner.code")])

    def test_enum_value_the_backend_refuses(self):
        self.post("record Thing(Kind kind) {}\nenum Kind { NEW, OLD }", "interface Thing { kind: 'NEW' | 'used' }")
        self.assertEqual(self.found(), [("rejected", "Thing.kind")])

    def test_object_literal_body(self):
        self.write(Api_java="@RestController class Api { @PostMapping(\"/things\") void add(@RequestBody Thing t) {} }\n"
                            "record Thing(String name, int size) {}",
                   a_ts="async function save(name: string) {\n  const body = { name, sizes: 3 };\n"
                        "  await fetch('/things', { method: 'POST', body: JSON.stringify(body) });\n}")
        self.assertEqual(self.found(), [("ignored", "body.sizes")])


class Matching(Project):
    JAVA = ("package a;\nclass Paths { static final String ROOT = \"/api\"; static final String THINGS = ROOT + \"/things\"; }\n"
            "@RestController @RequestMapping(Paths.THINGS) class Api {\n"
            "  @GetMapping(\"/{id:\\\\d+}\") Thing one() { return null; }\n"
            "  @GetMapping({\"/latest\", \"/newest\"}) Other latest() { return null; }\n"
            "  @RequestMapping(value = \"/{id}/close\", method = RequestMethod.PUT) Thing close() { return null; }\n}\n"
            "record Thing(long id) {}\nrecord Other(String code) {}\n")

    def status(self, ts):
        self.write(Api_java=self.JAVA, a_ts="interface Thing { id: number }\ninterface Other { code: string }\n" + ts)
        done, result = self.check()
        self.assertNotIn("Traceback", done.stderr)
        return [(c["status"], c.get("path")) for c in result["calls"]]

    def test_ways_to_write_a_url(self):
        one = [("compared", "/api/things/{id}")]
        for ts in ("const base = '/api/things';\nconst f = (id: number) => axios.get<Thing>(base + '/' + id);",
                   "const f = (id: number) => axios.get<Thing>(`http://localhost:8080/api/things/${id}?full=true`);",
                   "class S { private url = `${environment.apiUrl}/things`;\n one(id: number) { return this.http.get<Thing>(`${this.url}/${id}`); } }",
                   "const API = { things: '/api/things' };\nfunction f(id: string) { const url = `${API.things}/${encodeURIComponent(id)}`;\n return api.get<Thing>(url); }",
                   "class S { one(id: number): Observable<Thing> { return this.http.get('/gateway/shop/api/things/' + id); } }",
                   "async function f(id: number): Promise<Thing> {\n const res = await fetch(`/api/things/${id}`);\n return res.json(); }",
                   "async function f(id: number) {\n const res = await fetch(`/api/things/${id}`);\n const t = (await res.json()) as Thing; }",
                   "const r = httpResource<Thing>(() => `/api/things/${id()}`);"):
            self.assertEqual(self.status(ts), one, ts)
        self.assertEqual(self.status("const f = () => axios.get<Other>('/api/things/newest');"), [("compared", "/api/things/newest")])
        self.assertEqual(self.status("const f = (i: number) => axios.put<Thing>(`/api/things/${i}/close`, {});"),
                         [("compared", "/api/things/{id}/close")])

    def test_same_variable_name_in_two_functions(self):
        self.assertEqual(self.status("const a = () => { const url = '/api/things/latest'; return axios.get<Other>(url); };\n"
                                     "const b = (i: number) => { const url = `/api/things/${i}`; return axios.get<Thing>(url); };"),
                         [("compared", "/api/things/latest"), ("compared", "/api/things/{id}")])

    def test_wrong_method_and_unknown_path(self):
        self.assertEqual([s for s, _ in self.status("const f = (i: number) => axios.post<Thing>(`/api/things/${i}/close`, {});\n"
                                                    "const g = () => axios.get<Thing>('/api/elsewhere');")],
                         ["wrong method", "no endpoint found in this source"])
        self.assertEqual(self.found(), [("wrong method", "POST /api/things/{}/close")])

    def test_mappings_declared_on_an_interface(self):
        self.write(Api_java="@RequestMapping(\"/v1\") interface ThingApi { @GetMapping(\"/t\") Thing t(); }\n"
                            "@RestController class Api implements ThingApi { public Thing t() { return null; } }\nrecord Thing(long id) {}",
                   a_ts="const f = () => axios.get<{ id: number; x: string }>('/v1/t');")
        self.assertEqual(self.found(), [("never sent", "response.x")])

    def test_maps_and_other_gets_are_not_http_calls(self):
        self.write(Api_java=self.JAVA, a_ts="const cache = new Map<string, number>();\nconst x = cache.get('/a');\nform.get('name');")
        done, _ = self.check()
        self.assertEqual(done.returncode, 2)
        self.assertIn("no HTTP calls", done.stderr)


class CommandLine(Project):
    def test_exit_code_2_when_nothing_can_be_checked(self):
        self.write(a_ts="const f = () => axios.get<string>('/x');")
        done, _ = self.check()
        self.assertEqual(done.returncode, 2)
        self.assertIn("no Spring controllers", done.stderr)
        self.assertEqual(run("missing-folder", cwd=self.dir).returncode, 2)

    def test_untyped_calls_are_listed_and_not_called_clean(self):
        self.get("record Thing(long id) {}", "", call="http.get('/api/things/1')")
        done, _ = self.check("--all")
        self.assertEqual(done.returncode, 2)
        self.assertIn("the call has no response type", done.stdout)

    def test_broken_file_is_named_and_the_rest_is_checked(self):
        self.get("record Thing(long id) {}", "interface Thing { id: string }")
        self.write(Broken_java="class Broken { int x = ; void (")
        done, _ = self.check()
        self.assertEqual(done.returncode, 1, done.stdout)

    def test_output_can_be_cut_short(self):
        tool = subprocess.Popen([sys.executable, "-u", TOOL, "sample"], cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tool.stdout.readline()
        tool.stdout.close()
        self.assertEqual(tool.stderr.read(), b"")
        tool.stderr.close()
        tool.wait()

    def test_test_code_is_left_out(self):
        self.get("record Thing(long id) {}", "interface Thing { id: number }")
        self.write(src__test__java__Fake_java="@RestController class Fake { @GetMapping(\"/api/things/{id}\") String x() { return null; } }",
                   b_spec_ts="const f = () => axios.get<string>('/api/things/1');")
        os.rename(os.path.join(self.dir, "b_spec.ts"), os.path.join(self.dir, "b.spec.ts"))
        self.assertEqual(self.found(), [])

    def test_changed_shows_only_findings_from_this_branch(self):
        git = lambda *a: subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@example.com") + a, cwd=self.dir,
                                        check=True, capture_output=True)
        self.get("record Thing(long id, Inner inner) {}", "interface Thing { id: number; old: string; inner: Inner }\nimport { Inner } from './inner';")
        self.write(Inner_java="package a;\nrecord Inner(String a) {}", inner_ts="export interface Inner { a: string }")
        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "x")
        self.assertEqual(self.found("--changed", "HEAD"), [])
        self.assertIn("1 more finding in files you did not change", self.check("--changed", "HEAD")[0].stdout)
        self.write(Inner_java="package a;\nrecord Inner(String b) {}")
        self.assertEqual(self.found("--changed", "HEAD"), [("never sent", "Inner.a")])
        self.assertEqual(len(self.found()), 2)
        self.assertEqual(self.check("--changed", "nope")[0].returncode, 2)


if __name__ == "__main__":
    unittest.main()
