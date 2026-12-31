#!/usr/bin/env python3
"""hunk-witness: prove that each change in a diff is noticed by a test.

For every hunk of a diff, undo only that hunk in a throwaway git worktree and
run the test command. If the tests still pass, no test witnesses the change.

Python 3.9+ standard library and git only. Your checkout is never modified.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

WITNESSED, UNWITNESSED = "WITNESSED", "UNWITNESSED"
COUPLED, TIMEOUT = "COUPLED", "TIMEOUT"

# Files whose changes are not production logic, so undoing them proves nothing.
DEFAULT_EXCLUDES = [
    "test/*", "tests/*", "*/test/*", "*/tests/*", "*/__tests__/*", "e2e/*", "*/e2e/*",
    "test_*.py", "*/test_*.py", "*_test.py", "*_test.go", "conftest.py", "*/conftest.py",
    "*Test.java", "*Tests.java", "*IT.java", "*Test.kt",
    "*.spec.ts", "*.spec.tsx", "*.spec.js", "*.test.ts", "*.test.tsx", "*.test.js", "*.test.jsx",
    "*.md", "*.txt", "*.rst", "*.lock", "package-lock.json", "*/package-lock.json",
    "*.svg", ".gitignore", "*/.gitignore",
]
FAILURE_LINE = re.compile(r"(FAILED|FAIL:|FAIL\b|✕|✗|●|AssertionError|\[ERROR\]\s+\S*Test|not ok)")
BLOCK_START = re.compile(r"^(if|for|while|try|with|switch|synchronized)\b")
BLOCK_CONTINUES = re.compile(r"^(\}?\s*(else|elif|except|finally|catch)\b)")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MAX_BLOCK_LINES = 25
FIRST_RUN_LIMIT = 1800


class WitnessError(Exception):
    """A problem that makes the result meaningless; reported with exit code 2."""


@dataclass
class Probe:
    """One change to undo: a whole diff hunk, or one block inside added code."""
    file: str
    kind: str          # "hunk" or "block"
    start: int         # line in the new version of the file
    end: int
    preview: str
    patch: str = ""    # for hunks: patch to apply in reverse
    status: str = ""
    seconds: float = 0.0
    evidence: list[str] = field(default_factory=list)

    @property
    def where(self) -> str:
        return f"{self.file}:{self.start}" + (f"-{self.end}" if self.end > self.start else "")


# --------------------------------------------------------------------- git

def git(repo: Path, *args: str, stdin: str | None = None, env: dict | None = None,
        check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=None if stdin is None else stdin.encode("utf-8", "surrogateescape"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, **(env or {})},
    )
    proc.stdout = proc.stdout.decode("utf-8", "surrogateescape")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    if check and proc.returncode:
        raise WitnessError(f"git {args[0]} failed: {proc.stderr.strip()}")
    return proc


def snapshot(repo: Path, scratch: Path) -> str:
    """Commit object holding HEAD plus uncommitted and untracked work.

    Uses a temporary index, so the real index, branch and files stay untouched.
    """
    if not git(repo, "status", "--porcelain").stdout.strip():
        return git(repo, "rev-parse", "HEAD").stdout.strip()
    env = {"GIT_INDEX_FILE": str(scratch / "index")}
    for who in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{who}_NAME"] = "hunk-witness"
        env[f"GIT_{who}_EMAIL"] = "hunk-witness@localhost"
    git(repo, "read-tree", "HEAD", env=env)
    git(repo, "add", "-A", env=env)
    tree = git(repo, "write-tree", env=env).stdout.strip()
    return git(repo, "commit-tree", "--no-gpg-sign", tree, "-p", "HEAD", "-m", "hunk-witness snapshot",
               env=env).stdout.strip()


def resolve_base(repo: Path, wanted: str | None) -> str:
    """Merge base with the wanted ref, or with the first main branch found."""
    for ref in [wanted] if wanted else ["origin/HEAD", "origin/main", "origin/master", "main", "master"]:
        found = git(repo, "merge-base", ref, "HEAD", check=False)
        if found.returncode == 0:
            return found.stdout.strip()
        if wanted:
            raise WitnessError(f"cannot find base '{wanted}' (is this a shallow clone?)")
    raise WitnessError("cannot guess the base branch; pass --base")


# -------------------------------------------------------------------- diff

def excluded(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def parse_diff(diff: str) -> list[Probe]:
    """Split a unified diff into one self-contained patch per hunk."""
    probes: list[Probe] = []
    for section in re.split(r"(?m)^(?=diff --git )", diff):
        lines = section.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        first = next((i for i, line in enumerate(lines) if HUNK.match(line)), None)
        if first is None:
            continue  # binary, mode-only or empty file
        header = lines[:first]
        old = next(line[4:] for line in header if line.startswith("--- "))
        new = next(line[4:] for line in header if line.startswith("+++ "))
        path = (old if new.startswith("/dev/null") else new).rstrip("\t")[2:]
        # A mode change must not be undone along with every hunk.
        header = [line for line in header if not line.startswith(("old mode", "new mode"))]
        starts = [i for i in range(first, len(lines)) if HUNK.match(lines[i])] + [len(lines)]
        for begin, stop in zip(starts, starts[1:]):
            body = lines[begin + 1:stop]
            line_no = int(HUNK.match(lines[begin]).group(3))
            touched = []
            for line in body:
                if line.startswith("+"):
                    touched.append(line_no)
                    line_no += 1
                elif line.startswith("-"):
                    touched.append(max(line_no, 1))
                elif line.startswith(" "):
                    line_no += 1
            changed = [line for line in body if line[:1] in "+-" and line[1:].strip()]
            if not changed:
                continue  # blank lines only
            probes.append(Probe(
                path, "hunk", min(touched), max(touched), "\n".join(changed[:4]),
                patch="\n".join(header + lines[begin:stop]) + "\n",
            ))
    return probes


def find_blocks(source: list[str], added: set[int]) -> list[tuple[int, int]]:
    """Find small, fully added control blocks (guards, loops, try/except).

    Works on indentation, so it suits any formatted language. Line numbers are
    1-based and inclusive.
    """
    def indent(i: int) -> int:
        return len(source[i]) - len(source[i].lstrip())

    blocks = []
    for i, line in enumerate(source):
        if not BLOCK_START.match(line.strip()) or i + 1 not in added:
            continue
        level, j = indent(i), i + 1
        while j < len(source):
            text = source[j].strip()
            if not text or indent(j) > level:
                j += 1
            elif indent(j) == level and BLOCK_CONTINUES.match(text):
                j += 1
            elif indent(j) == level and text[0] in "})":
                j += 1
                after = next((k for k in range(j, len(source)) if source[k].strip()), None)
                more = after is not None and indent(after) == level and BLOCK_CONTINUES.match(source[after].strip())
                if text.endswith("{") or more:
                    continue
                break
            else:
                break
        while j > i + 1 and not source[j - 1].strip():
            j -= 1
        if j - i <= MAX_BLOCK_LINES and all(n in added for n in range(i + 1, j + 1)):
            blocks.append((i + 1, j))
    return blocks


def added_lines(patch: str) -> set[int]:
    added, line_no = set(), 0
    for line in patch.split("\n"):
        match = HUNK.match(line)
        if match:
            line_no = int(match.group(3))
        elif line_no and line.startswith("+"):
            added.add(line_no)
            line_no += 1
        elif line_no and line.startswith(" "):
            line_no += 1
    return added


def plan(tree: Path, hunks: list[Probe], deep: bool) -> list[Probe]:
    """Add block probes: always for brand-new files, for every hunk with --deep."""
    probes: list[Probe] = []
    for hunk in hunks:
        is_new = "\nnew file mode" in hunk.patch
        blocks = []
        if (is_new or deep) and (tree / hunk.file).is_file():
            source = (tree / hunk.file).read_bytes().decode("utf-8", "surrogateescape").split("\n")
            blocks = find_blocks(source, added_lines(hunk.patch))
            blocks = [b for b in blocks if b != (hunk.start, hunk.end)]
        # Deleting a whole new file nearly always just breaks the build.
        if not (is_new and blocks):
            probes.append(hunk)
        probes += [Probe(hunk.file, "block", a, b, "\n".join("+" + s for s in source[a - 1:min(b, a + 3)]))
                   for a, b in blocks]
    return probes


# --------------------------------------------------------------- execution

def run(command: str, cwd: Path, timeout: float) -> tuple[int | None, str]:
    """Run a shell command; exit code None means it timed out."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CI": "true"}
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            code = proc.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        out.seek(0)
        return code, out.read().decode("utf-8", "replace")


def undo(tree: Path, probe: Probe) -> None:
    if probe.kind == "hunk":
        git(tree, "apply", "--reverse", "--whitespace=nowarn", "-", stdin=probe.patch)
        return
    path = tree / probe.file
    lines = path.read_bytes().split(b"\n")
    path.write_bytes(b"\n".join(lines[:probe.start - 1] + lines[probe.end:]))


def python_syntax_broken(tree: Path, file: str) -> bool:
    path = tree / file
    if path.suffix != ".py" or not path.exists():
        return False
    try:
        compile(path.read_bytes(), file, "exec")
        return False
    except (SyntaxError, ValueError):
        return True


def judge(tree: Path, probe: Probe, args: argparse.Namespace) -> None:
    began = time.monotonic()
    undo(tree, probe)
    if python_syntax_broken(tree, probe.file):
        probe.status = COUPLED
    elif args.build and run(args.build, tree, args.timeout)[0] != 0:
        probe.status = COUPLED
    else:
        code, output = run(args.test, tree, args.timeout)
        probe.status = TIMEOUT if code is None else UNWITNESSED if code == 0 else WITNESSED
        if probe.status == WITNESSED:
            hits = [s.strip()[:160] for s in output.splitlines() if FAILURE_LINE.search(s)]
            probe.evidence = list(dict.fromkeys(hits))[:3]
    probe.seconds = round(time.monotonic() - began, 1)


def restore(tree: Path, commit: str, links: list[str]) -> None:
    git(tree, "checkout", "--force", "--detach", commit)
    git(tree, "clean", "-fdq", *[arg for link in links for arg in ("-e", "/" + link)])


def link_dependencies(repo: Path, tree: Path, links: list[str]) -> None:
    for link in links:
        source, target = repo / link, tree / link
        if not source.exists():
            raise WitnessError(f"--link {link}: not found in the repository")
        if target.exists():
            raise WitnessError(f"--link {link}: already tracked by git, no link needed")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(source.resolve())


def check_baseline(tree: Path, args: argparse.Namespace) -> None:
    limit = args.timeout or FIRST_RUN_LIMIT
    began = time.monotonic()
    if args.build:
        code, output = run(args.build, tree, limit)
        if code != 0:
            raise WitnessError("the build fails before anything is undone:\n" + output[-1500:])
    for _ in range(args.baseline_runs):
        code, output = run(args.test, tree, limit)
        if code != 0:
            why = "time out" if code is None else "fail (or are flaky)"
            raise WitnessError(f"the tests {why} before anything is undone:\n" + output[-1500:])
        if args.timeout is None:
            limit = args.timeout = 10 + 5 * (time.monotonic() - began)


# --------------------------------------------------------------- reporting

def report_text(probes: list[Probe], skipped: int) -> str:
    out = []
    for probe in probes:
        out.append(f"{probe.status:<12} {probe.kind:<5} {probe.where}  ({probe.seconds}s)")
        if probe.status == UNWITNESSED:
            out += ["    " + s for s in probe.preview.split("\n")]
        out += ["    caught by: " + s for s in probe.evidence[:1]]
    count = {s: sum(p.status == s for p in probes) for s in (WITNESSED, UNWITNESSED, COUPLED, TIMEOUT)}
    out.append("")
    out.append(f"{count[WITNESSED]} witnessed, {count[UNWITNESSED]} unwitnessed, "
               f"{count[COUPLED]} coupled (would not build alone), {count[TIMEOUT]} timed out")
    if skipped:
        out.append(f"WARNING: {skipped} change(s) not checked because of --max-probes")
    return "\n".join(out)


def report_markdown(probes: list[Probe], skipped: int) -> str:
    bad = [p for p in probes if p.status == UNWITNESSED]
    out = ["## Hunk witness", "", f"{len(bad)} of {len(probes)} changes can be undone without any test failing.", ""]
    if skipped:
        out += [f"**{skipped} change(s) were not checked** (`--max-probes`).", ""]
    for probe in bad:
        fence = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", probe.preview)), default=0))
        out += [f"**`{probe.where}`**", "", fence + "diff", probe.preview, fence, ""]
    return "\n".join(out)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="hunk_witness", description=__doc__.split("\n\n")[0])
    p.add_argument("--test", required=True, help="test command; exit code 0 means pass")
    p.add_argument("--build", help="compile command; separates broken builds from failing tests")
    p.add_argument("--base", help="compare with the merge base of this ref (default: main branch)")
    p.add_argument("--repo", default=".", help="repository path")
    p.add_argument("--deep", action="store_true", help="also remove each small added block in edited files")
    p.add_argument("--link", action="append", default=[], metavar="DIR",
                   help="symlink an ignored dependency folder such as node_modules (repeatable)")
    p.add_argument("--only", action="append", default=[], metavar="GLOB", help="check only these files")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip these files too")
    p.add_argument("--timeout", type=float,
                   help="seconds per command (default: 5x the first green run plus 10s)")
    p.add_argument("--max-probes", type=int, default=40, help="most changes to check (default 40)")
    p.add_argument("--baseline-runs", type=int, default=2, help="green runs needed first (default 2)")
    p.add_argument("--json", metavar="FILE", help="write results as JSON")
    p.add_argument("--markdown", metavar="FILE", help="write a pull request comment")
    p.add_argument("--strict", action="store_true", help="exit 1 if any change is unwitnessed")
    p.add_argument("--list", action="store_true", help="list the changes without running anything")
    args = p.parse_args(argv)
    if args.max_probes < 1 or args.baseline_runs < 1 or (args.timeout is not None and args.timeout <= 0):
        p.error("--max-probes, --baseline-runs and --timeout must be positive")
    args.link = [link.strip("/") for link in args.link]
    return args


def witness(args: argparse.Namespace) -> tuple[list[Probe], int]:
    repo = Path(git(Path(args.repo), "rev-parse", "--show-toplevel").stdout.strip())
    scratch = Path(tempfile.mkdtemp(prefix="hunk-witness-"))
    tree = scratch / "tree"
    try:
        base = resolve_base(repo, args.base)
        commit = snapshot(repo, scratch)
        diff = git(repo, "-c", "core.quotePath=false", "-c", "diff.noprefix=false",
                   "-c", "diff.mnemonicPrefix=false", "diff", "--no-color", "--no-ext-diff",
                   "--no-textconv", "--no-renames", "-U1", base, commit).stdout
        hunks = [h for h in parse_diff(diff)
                 if not excluded(h.file, DEFAULT_EXCLUDES + args.exclude)
                 and (not args.only or excluded(h.file, args.only))]
        git(repo, "worktree", "add", "--detach", "--quiet", str(tree), commit)
        probes = plan(tree, hunks, args.deep)
        skipped = max(0, len(probes) - args.max_probes)
        probes = probes[:args.max_probes]
        if args.list or not probes:
            return probes, skipped
        link_dependencies(repo, tree, args.link)
        print("checking that the tests pass first...", file=sys.stderr)
        check_baseline(tree, args)
        for number, probe in enumerate(probes, 1):
            print(f"[{number}/{len(probes)}] undoing {probe.where}", file=sys.stderr)
            restore(tree, commit, args.link)
            judge(tree, probe, args)
        return probes, skipped
    finally:
        for link in args.link:  # never let cleanup walk into the real folder
            if (tree / link).is_symlink():
                (tree / link).unlink()
        git(repo, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(scratch, ignore_errors=True)
        git(repo, "worktree", "prune", check=False)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        probes, skipped = witness(args)
    except WitnessError as error:
        print(f"hunk-witness: {error}", file=sys.stderr)
        return 2
    if not probes:
        print("No production changes to check.")
        return 0
    if args.list:
        print("\n".join(f"{p.kind:<5} {p.where}" for p in probes))
        if skipped:
            print(f"WARNING: {skipped} more not listed because of --max-probes")
        return 0
    print(report_text(probes, skipped))
    if args.json:
        rows = [{k: v for k, v in asdict(p).items() if k != "patch"} for p in probes]
        Path(args.json).write_text(json.dumps({"skipped": skipped, "probes": rows}, indent=2) + "\n")
    if args.markdown:
        Path(args.markdown).write_text(report_markdown(probes, skipped), encoding="utf-8", errors="replace")
    return 1 if args.strict and any(p.status == UNWITNESSED for p in probes) else 0


if __name__ == "__main__":
    sys.exit(main())
