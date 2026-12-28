"""End-to-end tests: each one builds a real git repository and runs the tool."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import hunk_witness as hw  # noqa: E402

TEST = f'"{sys.executable}" check.py'


def sh(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True).stdout


def write(repo, files):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    sh(root, "init", "-q", "-b", "main")
    sh(root, "config", "user.name", "t")
    sh(root, "config", "user.email", "t@example.com")
    return root


def commit(repo, files, message="c"):
    write(repo, files)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", message)


def results(repo, tmp_path, *extra, test=TEST):
    out = tmp_path / "out.json"
    code = hw.main(["--repo", str(repo), "--base", "main", "--test", test, "--json", str(out), *extra])
    rows = json.loads(out.read_text())["probes"] if out.exists() else []
    return code, {(r["file"], r["start"]): r["status"] for r in rows}, rows


BEFORE = "def price(n):\n    return n\n\n\n\n\n\ndef tax(n):\n    return n\n"
AFTER = "def price(n):\n    return n * 2\n\n\n\n\n\ndef tax(n):\n    return n * 3\n"


@pytest.fixture
def feature(repo):
    commit(repo, {"shop.py": BEFORE, "check.py": "import shop\nassert shop.price(1)\n"})
    sh(repo, "checkout", "-qb", "feature")
    commit(repo, {"shop.py": AFTER, "check.py": "import shop\nassert shop.price(1) == 2\nshop.tax(1)\n"})
    return repo


def test_separates_witnessed_from_unwitnessed(feature, tmp_path):
    code, status, _ = results(feature, tmp_path)
    assert code == 0
    # tax() is executed by the test, so line coverage would call it covered.
    assert status[("shop.py", 2)] == hw.WITNESSED
    assert status[("shop.py", 9)] == hw.UNWITNESSED


def test_strict_exit_code(feature, tmp_path):
    assert results(feature, tmp_path, "--only", "shop.py", "--strict")[0] == 1


def test_checkout_is_untouched_and_worktree_removed(feature, tmp_path):
    (feature / "shop.py").write_text(AFTER + "# wip\n")
    (feature / "new.py").write_text("x = 1\n")
    before = sh(feature, "status", "--porcelain"), sh(feature, "rev-parse", "HEAD")
    results(feature, tmp_path)
    assert (sh(feature, "status", "--porcelain"), sh(feature, "rev-parse", "HEAD")) == before
    assert (feature / "shop.py").read_text() == AFTER + "# wip\n"
    assert len(sh(feature, "worktree", "list").splitlines()) == 1


def test_uncommitted_and_untracked_work_is_checked(repo, tmp_path):
    commit(repo, {"a.py": "x = 1\n", "check.py": "import a\n"})
    write(repo, {"a.py": "x = 2\n", "b.py": "y = 1\n"})
    _, status, _ = results(repo, tmp_path)
    assert status == {("a.py", 1): hw.UNWITNESSED, ("b.py", 1): hw.UNWITNESSED}


def test_new_file_is_probed_guard_by_guard(repo, tmp_path):
    commit(repo, {"check.py": "pass\n"})
    sh(repo, "checkout", "-qb", "feature")
    commit(repo, {
        "pay.py": "def pay(n):\n    if n < 0:\n        raise ValueError\n    if n > 100:\n        raise ValueError\n    return n\n",
        "tests/run.py": "import sys; sys.path.insert(0, '.')\nimport pay\ntry:\n    pay.pay(-1)\nexcept ValueError:\n    pass\nelse:\n    raise SystemExit(1)\n",
    })
    _, status, rows = results(repo, tmp_path, test=f'"{sys.executable}" tests/run.py')
    assert status == {("pay.py", 2): hw.WITNESSED, ("pay.py", 4): hw.UNWITNESSED}
    assert {r["kind"] for r in rows} == {"block"}


def test_undo_that_breaks_syntax_or_build_is_coupled(repo, tmp_path):
    commit(repo, {"m.py": "x = 1\n", "n.cfg": "ok\n", "check.py": "pass\n"})
    write(repo, {"m.py": "def f(n):\n    if n:\n        return 1\n\nx = 1\n", "n.cfg": "new\n"})
    _, status, _ = results(repo, tmp_path, "--deep", "--build", "grep -q new n.cfg")
    assert status[("m.py", 2)] == hw.COUPLED
    assert status[("n.cfg", 1)] == hw.COUPLED


def test_red_baseline_is_an_error(feature, tmp_path, capsys):
    code, status, _ = results(feature, tmp_path, test="exit 1")
    assert code == 2 and status == {}
    assert "before anything is undone" in capsys.readouterr().err


def test_timeout_is_not_counted_as_proof(repo, tmp_path):
    commit(repo, {"a.cfg": "slow\n"})
    write(repo, {"a.cfg": "fast\n"})
    _, status, _ = results(repo, tmp_path, "--timeout", "2", test="grep -q fast a.cfg || sleep 30")
    assert status == {("a.cfg", 1): hw.TIMEOUT}


def test_deleted_file_and_missing_final_newline(repo, tmp_path):
    commit(repo, {"gone.py": "x = 1\n", "end.cfg": "a"})
    (repo / "gone.py").unlink()
    (repo / "end.cfg").write_text("b")
    _, status, _ = results(repo, tmp_path, test="test ! -e gone.py")
    assert status == {("gone.py", 1): hw.WITNESSED, ("end.cfg", 1): hw.UNWITNESSED}


def test_linked_dependencies_survive(repo, tmp_path):
    commit(repo, {".gitignore": "node_modules/\n", "a.cfg": "1\n", "b.cfg": "1\n"})
    write(repo, {"a.cfg": "2\n", "b.cfg": "2\n", "node_modules/dep.js": "keep"})
    _, status, _ = results(repo, tmp_path, "--link", "node_modules", test="test -f node_modules/dep.js")
    assert set(status.values()) == {hw.UNWITNESSED} and len(status) == 2
    assert (repo / "node_modules/dep.js").read_text() == "keep"


def test_max_probes_is_reported(feature, tmp_path, capsys):
    results(feature, tmp_path, "--max-probes", "1")
    assert "not checked" in capsys.readouterr().out


def test_paths_with_spaces(repo, tmp_path):
    commit(repo, {"my dir/a b.cfg": "1\n"})
    write(repo, {"my dir/a b.cfg": "2\n"})
    _, status, _ = results(repo, tmp_path, test="true")
    assert status == {("my dir/a b.cfg", 1): hw.UNWITNESSED}


def test_java_blocks_keep_else_and_catch_together():
    source = """class A {
  void f() {
    if (a) {
      b();
    } else {
      c();
    }
    try {
      d();
    }
    catch (E e) {
      g();
    }
    h();
  }
}""".split("\n")
    assert hw.find_blocks(source, set(range(1, len(source) + 1))) == [(3, 7), (8, 13)]


def test_block_must_be_fully_added():
    source = ["if a:", "    b()", "    c()"]
    assert hw.find_blocks(source, {1, 2}) == []


# The tests below were added after hunk-witness reported these lines of its own
# source as unwitnessed.

def error(capsys, *argv):
    assert hw.main(list(argv)) == 2
    return capsys.readouterr().err


def test_errors_are_explained(feature, tmp_path, capsys):
    where = ["--repo", str(feature), "--test", TEST]
    assert "cannot find base 'nope'" in error(capsys, *where, "--base", "nope")
    assert "--link gone: not found" in error(capsys, *where, "--link", "gone")
    assert "already tracked" in error(capsys, *where, "--link", "shop.py")
    assert "build fails before" in error(capsys, *where, "--build", "exit 3")
    assert "git rev-parse failed" in error(capsys, "--repo", str(tmp_path), "--test", "true")


@pytest.mark.parametrize("flag", ["--max-probes", "--baseline-runs", "--timeout"])
def test_limits_must_be_positive(flag):
    with pytest.raises(SystemExit):
        hw.parse_args(["--test", "true", flag, "0"])


def test_clean_checkout_needs_no_snapshot_commit(feature, tmp_path):
    assert hw.snapshot(feature, tmp_path) == sh(feature, "rev-parse", "HEAD").strip()


def test_snapshot_works_without_git_identity(feature, tmp_path, monkeypatch):
    sh(feature, "config", "--unset", "user.name")
    sh(feature, "config", "--unset", "user.email")
    sh(feature, "config", "user.useConfigOnly", "true")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(name, raising=False)
    (feature / "shop.py").write_text("x = 1\n")
    assert len(hw.snapshot(feature, tmp_path)) == 40


def test_list_runs_nothing(feature, tmp_path, capsys):
    marker = tmp_path / "ran"
    assert hw.main(["--repo", str(feature), "--test", f"touch '{marker}'", "--list", "--max-probes", "1"]) == 0
    out = capsys.readouterr().out
    assert "hunk" in out and "more not listed" in out
    assert not marker.exists()


def test_blank_and_test_only_changes_are_ignored(repo, capsys):
    commit(repo, {"a.py": "x = 1\n"})
    write(repo, {"a.py": "x = 1\n\n\n", "tests/test_a.py": "x = 1\n", "README.md": "hi\n"})
    assert hw.main(["--repo", str(repo), "--test", "exit 1"]) == 0
    assert "No production changes" in capsys.readouterr().out


def test_reports_show_the_code_and_the_catching_test(feature, tmp_path, capsys):
    comment = tmp_path / "c.md"
    results(feature, tmp_path, "--only", "shop.py", "--markdown", str(comment),
            test=f"{TEST} || {{ echo 'FAILED test_price'; exit 1; }}")
    out = capsys.readouterr().out
    assert "+    return n * 3" in out and "+    return n * 2" not in out
    assert "caught by: AssertionError" in out or "caught by: FAILED test_price" in out
    text = comment.read_text()
    assert "1 of 2 changes" in text and "+    return n * 3" in text and "shop.py:9" in text


def test_markdown_warns_about_skipped_and_survives_backticks():
    probe = hw.Probe("a.md", "hunk", 1, 1, "+```", status=hw.UNWITNESSED)
    text = hw.report_markdown([probe], 3)
    assert "3 change(s) were not checked" in text and "````diff" in text


def test_default_timeout_follows_the_suite(repo, tmp_path):
    commit(repo, {"a.cfg": "fast\n"})
    write(repo, {"a.cfg": "fast2\n"})
    args = hw.parse_args(["--repo", str(repo), "--test", "true"])
    hw.witness(args)
    assert 10 <= args.timeout < 20


def test_block_drops_trailing_blank_lines():
    assert hw.find_blocks(["if a:", "    b()", "", "c()"], {1, 2, 3, 4}) == [(1, 2)]


def test_runs_as_a_script(feature):
    script = SCRIPTS / "hunk_witness.py"
    done = subprocess.run([sys.executable, str(script), "--test", TEST, "--strict", "--only", "shop.py"],
                          cwd=feature, capture_output=True, text=True)
    assert done.returncode == 1 and "1 witnessed, 1 unwitnessed" in done.stdout
