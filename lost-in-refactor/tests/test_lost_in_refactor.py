"""End-to-end tests: each builds a git repository, applies a refactor and runs the command-line tool."""
import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "scripts", "lost_in_refactor.py")
SAMPLES = os.path.join(HERE, "samples")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                           "-c", "core.autocrlf=false", *args], check=True, capture_output=True, text=True).stdout


def write(repo, files):
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))


def start(repo, before):
    git(repo, "init", "-q", "-b", "main")
    write(repo, before)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "before")


def run(repo, *args):
    return subprocess.run([sys.executable, TOOL, "--repo", str(repo), *args], capture_output=True, text=True)


def check(repo, before, after, *args):
    start(repo, before)
    write(repo, after)
    done = run(repo, "--json", *args)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def sample(repo, name):
    def load(side):
        folder = os.path.join(SAMPLES, name, side)
        return {f: open(os.path.join(folder, f), encoding="utf-8").read() for f in sorted(os.listdir(folder))}
    return check(repo, load("before"), load("after"))


def found(result, type_):
    return [f["text"] for f in result["findings"] if f["type"] == type_]


def changes(result):
    return [(c["before"], c["after"]) for f in result["findings"] if f["type"] == "altered" for c in f["changes"]]


def java(body, name="A"):
    return "class %s {\n%s\n}\n" % (name, body)


# Realistic refactors with planted mistakes

def test_java_service_split_into_three_classes(tmp_path):
    result = sample(tmp_path, "java")
    assert found(result, "lost") == ["@Retryable(maxAttempts = 3)", 'events.add("payment-failed:" + orderId)']
    assert sorted(changes(result)) == [("30", "3"), (">=", ">"), ("|| orderId.isBlank()", "")]
    assert result["renames"]["total -> sum"] == 4
    assert not found(result, "displaced") and not found(result, "fewer_copies")


@pytest.mark.skipif(not shutil.which("javac"), reason="needs javac")
@pytest.mark.parametrize("side", ["before", "after"])
def test_the_java_sample_compiles_so_the_compiler_would_not_have_helped(tmp_path, side):
    folder = os.path.join(SAMPLES, "java", side)
    sources = [os.path.join(folder, f) for f in os.listdir(folder)]
    subprocess.run(["javac", "-d", str(tmp_path), *sources], check=True, capture_output=True)


def test_typescript_service_split(tmp_path):
    result = sample(tmp_path, "ts")
    assert found(result, "placeholder") == ["... rest of the methods unchanged"]
    assert sorted(changes(result)) == [(".trim()", ""), ("from, to", "to, from"), ("true", "false")]
    lost = found(result, "lost")
    assert len(lost) == 2 and "takeUntil" in lost[0] and lost[1] == "notify: true"
    assert found(result, "displaced") == ["this.ledger.move(from, to, amount)"]


def test_python_function_extracted(tmp_path):
    result = sample(tmp_path, "py")
    assert found(result, "lost") == ['log.warning("skipping row without sku: %r", row)']
    assert changes(result) == [('"utf-8-sig"', '"utf-8"')]
    [moved_out] = [f for f in result["findings"] if f["type"] == "displaced"]
    assert "UPDATE meta" in moved_out["text"] and "no longer inside: with" in moved_out["note"]


# Harmless refactors must stay quiet

def test_moving_rewrapping_and_changing_access_is_silent(tmp_path):
    before = java("""
    private int limit = 5;
    @Audit(level = "x")
    private String pick(String a, int b) {
        if (a == null) return "none"; // default
        return this.table.find(a, b).orElse(fallback(a));
    }""")
    after = java("""
    final int limit = 5;

    @Audit(
        level = "x")
    static String pick(
            String a,
            int b)
    {
        if (a == null)
        {
            return "none";
        }
        return table
            .find(a, b)
            .orElse(fallback(a));
    }""", "B")
    result = check(tmp_path, {"A.java": before}, {"A.java": None, "x/B.java": after})
    assert result["findings"] == [] and result["renames"] == {"A -> B": 1}


def test_annotation_follows_a_renamed_method(tmp_path):
    body = '    @Transactional\n    void %s(int a) {\n        save(a);\n    }'
    result = check(tmp_path, {"A.java": java(body % "place")}, {"A.java": java(body % "submit")})
    assert result["findings"] == [] and result["renames"] == {"place -> submit": 1}


def test_semicolons_and_trailing_commas_do_not_matter(tmp_path):
    before = "const a = { x: 1, y: 2 }\nfunction f(b) {\n  go(b)\n  return a\n}\n"
    after = "const a = {\n  x: 1,\n  y: 2,\n};\nfunction f(b) {\n  go(b);\n  return a;\n}\n"
    assert check(tmp_path, {"a.ts": before}, {"a.ts": after})["findings"] == []


def test_windows_line_endings_do_not_matter(tmp_path):
    source = java("    void f() {\n        go(1);\n    }")
    result = check(tmp_path, {"A.java": source}, {"A.java": source.replace("\n", "\r\n") + "// é\r\n"})
    assert result["findings"] == []


# Particular mistakes

def test_annotation_that_hops_to_another_method_is_lost(tmp_path):
    before = java("    @Secured\n    void a() {\n        x();\n    }\n    void b() {\n        y();\n    }")
    after = java("    void a() {\n        x();\n    }\n    @Secured\n    void b() {\n        y();\n    }")
    result = check(tmp_path, {"A.java": before}, {"A.java": after})
    assert result["findings"][0]["note"] == "was on a; still on b"


def test_swapped_variable_is_not_taken_for_a_rename(tmp_path):
    body = "    void f(int net, int gross) {\n        log(net);\n        charge(%s);\n        log(gross);\n    }"
    result = check(tmp_path, {"A.java": java(body % "gross")}, {"A.java": java(body % "net")})
    assert changes(result) == [("gross", "net")]


def test_a_different_method_or_constant_is_not_taken_for_a_rename(tmp_path):
    body = "    void f(int a) {\n        repo.%s(a, %s);\n    }"
    result = check(tmp_path, {"A.java": java(body % ("save", "MAX"))}, {"A.java": java(body % ("remove", "MIN"))})
    assert result["renames"] == {}
    assert changes(result) == [("save", "remove"), ("MAX", "MIN")]


def test_reordered_calls_are_reported(tmp_path):
    body = "    void f() {\n        %s\n        %s\n    }"
    result = check(tmp_path, {"A.java": java(body % ("save();", "publish();"))},
                   {"A.java": java(body % ("publish();", "save();"))})
    assert len(found(result, "displaced")) == 1


def test_statement_that_escapes_its_if_is_reported(tmp_path):
    before = "function f(ok) {\n  if (ok) {\n    a();\n    b();\n  }\n}\n"
    after = "function f(ok) {\n  if (ok) {\n    a();\n  }\n  b();\n}\n"
    result = check(tmp_path, {"a.js": before}, {"a.js": after})
    assert [f["note"] for f in result["findings"]] == ["no longer inside: if (ok)"]


def test_merged_duplicates_are_kept_apart_from_losses(tmp_path):
    guard = '        if (a == null) throw new IllegalStateException("a");\n'
    before = java("    void f(String a) {\n%s        x(a);\n    }\n    void g(String a) {\n%s        y(a);\n    }"
                  % (guard, guard))
    after = java("    void f(String a) {\n%s        x(a);\n    }\n    void g(String a) {\n        y(a);\n    }" % guard)
    result = check(tmp_path, {"A.java": before}, {"A.java": after})
    assert found(result, "lost") == [] and len(found(result, "fewer_copies")) == 2


def test_strings_comments_and_regexes_do_not_confuse_the_parser(tmp_path):
    before = ('function f(s) {\n  const r = /[{"]\\/}/g; // } " {\n  const t = `a ${s ? `{${s}` : "}"} b`;\n'
              "  /* { */ return s.replace(r, t) / 2;\n}\n")
    result = check(tmp_path, {"a.js": before}, {"a.js": before.replace("/ 2", "/ 4")})
    assert changes(result) == [("2", "4")] and result["loosely_parsed_files"] == []


# The command line

def test_every_statement_is_counted_once(tmp_path):
    counts = sample(tmp_path, "java")["counts"]
    outcomes = ("unchanged", "moved", "renamed", "altered", "lost", "fewer_copies")
    assert counts["before"] == sum(counts[k] for k in outcomes)
    assert counts["after"] == sum(counts[k] for k in outcomes[:4]) + counts["added"]


def test_base_branch_ignores_what_landed_on_it_later(tmp_path):
    start(tmp_path, {"A.java": java("    int a = 1;\n    int b = 2;")})
    git(tmp_path, "checkout", "-qb", "work")
    write(tmp_path, {"A.java": java("    int a = 1;")})
    git(tmp_path, "commit", "-qam", "refactor")
    git(tmp_path, "checkout", "-q", "main")
    write(tmp_path, {"C.java": java("    int c = 3;")})
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "later")
    git(tmp_path, "checkout", "-q", "work")
    result = json.loads(run(tmp_path, "--base", "main", "--json").stdout)
    assert found(result, "lost") == ["int b = 2"] and result["counts"]["before"] == 3
    clean = run(tmp_path)
    assert clean.returncode == 2 and "--base" in clean.stderr


def test_the_repository_is_not_touched(tmp_path):
    start(tmp_path, {"A.java": java("    int a = 1;")})
    write(tmp_path, {"A.java": java("    int a = 2;"), "new.py": "x = 1\n"})
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob("*") if p.is_file()}
    run(tmp_path)
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob("*") if p.is_file()}


def test_strict_exit_code_and_text_report(tmp_path):
    start(tmp_path, {"A.java": java("    int a = 1;")})
    write(tmp_path, {"A.java": java("    int a = 1;\n    int b = 2;")})
    done = run(tmp_path, "--strict", "--added")
    assert done.returncode == 0 and "Every statement is accounted for." in done.stdout and "int b = 2" in done.stdout
    write(tmp_path, {"A.java": java("    int a = 9;")})
    done = run(tmp_path, "--strict")
    assert done.returncode == 1 and "1  =>  9" in done.stdout


def test_paths_are_relative_to_the_given_directory(tmp_path):
    start(tmp_path, {"m/A.java": java("    int a = 1;"), "n/B.java": java("    int b = 1;")})
    write(tmp_path, {"m/A.java": java(""), "n/B.java": java("")})
    done = run(tmp_path / "m", "--json", "A.java")
    assert found(json.loads(done.stdout), "lost") == ["int a = 1"]


def test_unsupported_files_are_named_not_ignored(tmp_path):
    result = check(tmp_path, {"A.java": java("    int a = 1;"), "q.sql": "select 1;"},
                   {"A.java": java(""), "q.sql": "select 2;"})
    assert result["unchecked_files"] == ["q.sql"]


def test_broken_source_is_flagged(tmp_path):
    result = check(tmp_path, {"A.java": java("    int a = 1;")}, {"A.java": "class A {\n    int a = 1;\n"})
    assert result["loosely_parsed_files"] == ["A.java"]


@pytest.mark.parametrize("setup", ["no repo", "no change", "bad base", "only unsupported"])
def test_errors_exit_2_with_a_message(tmp_path, setup):
    args = []
    if setup != "no repo":
        start(tmp_path, {"a.txt": "a", "b.py": "x = 1\n"})
    if setup == "bad base":
        args = ["--base", "nope"]
    if setup == "only unsupported":
        write(tmp_path, {"a.txt": "b"})
    done = run(tmp_path, *args)
    assert done.returncode == 2 and done.stderr.startswith("error: ") and "Traceback" not in done.stderr
