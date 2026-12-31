"""End-to-end tests: python3 -m unittest discover -s tests"""
import gzip
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "scripts" / "last_words.py"
JAVA, TS = HERE / "fixtures" / "java", HERE / "fixtures" / "ts"
JARS = [Path("/usr/share/java") / f"{n}.jar" for n in ("slf4j-api", "logback-classic", "logback-core")]
sys.path.insert(0, str(TOOL.parent))
from source_index import Matcher, Source  # noqa: E402

FLOW = ["Order {n} received", "Stock reserved for {n}", "Payment taken for {n}", "Order {n} shipped"]


def lines(n, steps, at, gap=0.01, ident=True, level="INFO"):
    """One request's log lines as (time, text)."""
    out = []
    for i, step in enumerate(steps):
        t = at + i * gap
        stamp = f"2026-05-01T10:{int(t // 60):02d}:{t % 60:06.3f}Z"
        key = f"requestId=r-{n} " if ident else ""
        out.append((t, f"{stamp} {level} {key}OrderFlow - " + step.format(n=n)))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, name, entries):
        path = self.dir / name
        path.write_text("\n".join(text for _, text in sorted(entries, key=lambda e: e[0])) + "\n")
        return path

    def run_tool(self, *args):
        out = self.dir / "out.json"
        p = subprocess.run([sys.executable, str(TOOL), *map(str, args), "--json", str(out)], capture_output=True, text=True)
        return p, json.loads(out.read_text()) if p.returncode < 2 else None

    def healthy(self, count=10, start=0):
        return [e for n in range(start, start + count) for e in lines(n, FLOW, n * 0.1)]

    def kinds(self, report):
        return [(f["kind"], f["requests"]) for f in report["findings"]]


class RealLoggers(Base):
    """Logs written by real Logback and pino from the sample projects in fixtures/."""

    def check_orders(self, log):
        p, report = self.run_tool(log, "--src", JAVA / "src")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(report["events_matched"], report["events"])
        self.assertEqual(self.kinds(report), [("STOPPED", 3), ("STOPPED", 2), ("SKIPPED", 2)])
        coupon, wallet, receipt = report["findings"]
        self.assertIn("order.coupon().trim()", "\n".join(coupon["code"][0]["lines"]))
        self.assertEqual([(v["name"], v["value"]) for v in coupon["shared_values"]], [("order.channel()", "partner-api")])
        self.assertTrue(any("background task" in m[2] for m in coupon["marks"]))
        self.assertTrue(any("DEBUG log here never appears" in m[2] for m in coupon["marks"]))
        self.assertTrue(any("no time limit" in m[2] for m in wallet["marks"]))
        self.assertTrue(any("ReceiptMailer.java" in m[0] and "swallows" in m[2] for m in receipt["marks"]))

    def test_java_captured_log(self):
        self.check_orders(JAVA / "orders.log")

    @unittest.skipUnless(shutil.which("javac") and all(j.exists() for j in JARS), "needs javac, slf4j and logback jars")
    def test_java_live_run(self):
        cp = ":".join(map(str, JARS))
        subprocess.run(["javac", "-cp", cp, "-d", str(self.dir), *map(str, (JAVA / "src/shop").glob("*.java"))],
                       check=True, capture_output=True)
        run = subprocess.run(["java", "-cp", f"{cp}:{self.dir}:{JAVA}", "shop.Main"], check=True, capture_output=True, text=True)
        log = self.dir / "live.log"
        log.write_text(run.stdout)
        self.check_orders(log)

    def test_typescript_captured_log(self):
        p, report = self.run_tool(TS / "refunds.log", "--src", TS / "src")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(self.kinds(report), [("STOPPED", 3), ("SKIPPED", 1)])
        stuck, skipped = report["findings"]
        self.assertEqual([(v["name"], v["value"]) for v in stuck["shared_values"]], [("region", "ap-south-2")])
        self.assertTrue(any("await" in m[2] for m in stuck["marks"]))
        self.assertTrue(any("swallows" in m[2] for m in skipped["marks"]))


class Judgement(Base):
    def test_healthy_log_is_clean(self):
        p, report = self.run_tool(self.write("a.log", self.healthy()))
        self.assertEqual((p.returncode, report["findings"]), (0, []))

    def test_logged_error_is_not_silent(self):
        bad = lines(50, FLOW[:2], 0.5) + lines(50, ["Payment refused for {n}"], 0.6, level="ERROR")
        p, report = self.run_tool(self.write("a.log", self.healthy() + bad))
        self.assertEqual((p.returncode, report["loud"], report["findings"]), (0, 1, []))

    def test_stack_trace_counts_as_loud(self):
        text = lines(50, FLOW[:2], 0.5)
        text[-1] = (text[-1][0], text[-1][1] + "\njava.lang.IllegalStateException: no\n\tat shop.A.b(A.java:3)")
        p, report = self.run_tool(self.write("a.log", self.healthy() + text + lines(60, FLOW, 9)))
        self.assertEqual((p.returncode, report["loud"]), (0, 1))

    def test_logged_alternative_branch_is_not_reported(self):
        other = [e for n in (50, 51) for e in lines(n, [FLOW[0], "Order {n} is a duplicate, ignoring"], 0.5)]
        p, report = self.run_tool(self.write("a.log", self.healthy() + other))
        self.assertEqual((p.returncode, report["findings"]), (0, []))

    def test_request_still_running_is_in_flight(self):
        p, report = self.run_tool(self.write("a.log", self.healthy() + lines(50, FLOW[:2], 1.0)))
        self.assertEqual((p.returncode, self.kinds(report)), (0, [("IN_FLIGHT", 1)]))

    def test_even_split_is_mixed(self):
        halves = [e for n in range(50, 60) for e in lines(n, FLOW[:2], 0.1)]
        p, report = self.run_tool(self.write("a.log", self.healthy() + halves + lines(99, FLOW, 30)))
        self.assertEqual((p.returncode, self.kinds(report)), (0, [("MIXED", 10)]))

    def test_total_outage_needs_baseline(self):
        dead = [e for n in range(50, 60) for e in lines(n, FLOW[:2], 0.1)] + lines(99, ["Heartbeat"], 60, ident=False)
        log, good = self.write("bad.log", dead), self.write("good.log", self.healthy())
        p, _ = self.run_tool(log)
        self.assertEqual(p.returncode, 0)
        self.assertIn("--baseline", p.stdout)
        p, report = self.run_tool(log, "--baseline", good)
        self.assertEqual((p.returncode, self.kinds(report)), (1, [("STOPPED", 10)]))

    def test_lost_id_is_pointed_out(self):
        lost = lines(50, FLOW[:2], 0.5) + lines(50, FLOW[2:], 0.6, ident=False) + lines(60, FLOW, 9)
        p, report = self.run_tool(self.write("a.log", self.healthy() + lost))
        self.assertEqual(report["findings"][0]["expected_without_id"], 1)
        self.assertIn("the id may be lost", p.stdout)

    def test_optional_step_is_not_a_skip(self):
        plain = [e for n in range(50, 53) for e in lines(n, [FLOW[0], FLOW[1], FLOW[3]], 0.5)]
        p, report = self.run_tool(self.write("a.log", self.healthy(12) + plain))
        self.assertEqual((p.returncode, report["findings"]), (0, []))

    def test_condition_around_the_missing_line_is_shown(self):
        src = self.dir / "Flow.java"
        src.write_text("""class Flow { void go(Order o) {
            log.info("Order {} received", o.id());
            if (o.gift()) {
                log.info("Gift note added to {}", o.id());
            }
            log.info("Order {} shipped", o.id());
        } }""")
        full = [FLOW[0], "Gift note added to {n}", FLOW[3]]
        entries = [e for n in range(20) for e in lines(n, full, n * 0.1)] + lines(50, [FLOW[0], FLOW[3]], 0.5)
        p, report = self.run_tool(self.write("a.log", entries), "--src", src)
        self.assertEqual(self.kinds(report), [("SKIPPED", 1)])
        self.assertIn([str(src), 3, "the missing line is only logged when this is true"], report["findings"][0]["marks"])

    def test_retries_do_not_confuse_the_order(self):
        retry = lines(50, [FLOW[0], FLOW[1], FLOW[1], FLOW[1], FLOW[2], FLOW[3]], 0.5)
        p, report = self.run_tool(self.write("a.log", self.healthy() + retry))
        self.assertEqual((p.returncode, report["findings"]), (0, []))


class Inputs(Base):
    def test_two_services_join_on_time(self):
        a, b = [], []
        for n in range(12):
            flow = lines(n, FLOW, n * 0.1)
            a += [flow[0], flow[3]] if n != 4 else [flow[0]]
            b += flow[1:3] if n != 4 else [flow[1]]
        tail = lines(99, FLOW, 30)
        p, report = self.run_tool(self.write("a.log", a + tail), self.write("b.log", b + tail[:1]))
        self.assertEqual((p.returncode, self.kinds(report)[0]), (1, ("STOPPED", 1)), p.stdout)
        self.assertEqual(report["findings"][0]["ids"], ["r-4"])

    def test_gzip_and_key_pattern(self):
        path = self.dir / "a.log.gz"
        text = "\n".join(t.replace("requestId=r-", "[order#") for _, t in self.healthy() + lines(50, FLOW[:2], 0.2) + lines(9, FLOW, 60))
        with gzip.open(path, "wt") as handle:
            handle.write(text)
        p, report = self.run_tool(path, "--key", r"\[order#(\d+)")
        self.assertEqual((p.returncode, report["findings"][0]["ids"]), (1, ["50"]))

    def test_spring_boot_layout_with_colours(self):
        entries = []
        for n in range(1, 13):
            for i, step in enumerate(FLOW[:2] if n == 6 else FLOW):
                entries.append((n + i / 10, f"\x1b[2m2026-05-01T10:00:{n:02d}.{i}00+05:30\x1b[0;39m \x1b[32m INFO\x1b[0;39m 4242 --- [shop] "
                                f"[nio-8080-exec-{n % 3}] [{n:032x}-{n * 7:016x}] c.e.shop.OrderFlow   : " + step.format(n=n)))
        p, report = self.run_tool(self.write("a.log", entries))
        self.assertEqual((p.returncode, report["findings"][0]["ids"]), (1, [f"{6:032x}"]))
        self.assertEqual(report["findings"][0]["last_step"], "Stock reserved for *")

    def test_no_id_is_refused(self):
        path = self.write("a.log", [e for n in range(9) for e in lines(n, FLOW, n, ident=False)])
        p, _ = self.run_tool(path)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--key", p.stderr)

    def test_missing_file_and_bad_pattern(self):
        self.assertEqual(self.run_tool(self.dir / "none.log")[0].returncode, 2)
        log = self.write("a.log", self.healthy())
        self.assertEqual(self.run_tool(log, "--key", "order=(")[0].returncode, 2)
        self.assertEqual(self.run_tool(log, "--key", r"order=\w+")[0].returncode, 2)

    def test_wrong_source_warns(self):
        p, _ = self.run_tool(self.write("a.log", self.healthy()), "--src", TS / "src")
        self.assertIn("WARNING", p.stdout)

    def test_large_log_is_quick(self):
        entries = [e for n in range(25000) for e in lines(n, FLOW, n * 0.001)] + lines(99999, FLOW[:2], 1) + lines(99998, FLOW, 60)
        started = time.time()
        p, report = self.run_tool(self.write("a.log", entries), "--src", JAVA / "src")
        self.assertEqual(report["findings"][0]["ids"], ["r-99999"])
        self.assertLess(time.time() - started, 60)


class Scanner(unittest.TestCase):
    def texts(self, code, name="A.java"):
        return [s.text for s in Source(name, code).statements]

    def test_message_forms(self):
        self.assertEqual(self.texts('''class A { void f() {
            log.info("a " + id + " done");
            log.warn(String.format("got %s of %d", a, b));
            LOGGER.atInfo().addKeyValue("k", v).log("fluent {}", x);
            // log.info("commented out");
            String s = "log.info(\\"in a string\\")";
            log.info(MESSAGE, x);
        } }'''), ["a {} done", "got {} of {}", "fluent {}"])

    def test_typescript_forms(self):
        self.assertEqual(self.texts('''class A { run = async (x: X): Promise<void> => {
            this.logger.log(`n ${list.map((v) => `${v}!`).join(",")} end`);
            const r = /["'`]/.test(x); logger.error({ err }, 'failed badly'); } }''', "a.ts"), ["n {} end", "failed badly"])

    def test_methods(self):
        src = Source("A.java", "class A { void one(int a) throws X, Y { if (a) { log.info(\"abc\"); } } }")
        self.assertEqual(src.method_at(src.statements[0].start).name, "one")
        src = Source("a.ts", "class A { run = async (x: X): Promise<void> => { log.info('abc'); } }")
        self.assertEqual(src.method_at(src.statements[0].start).name, "run")

    def test_logger_name_breaks_ties(self):
        sources = [Source(f"{n}.java", 'class X { void f() { log.info("Started job {}", id); } }') for n in ("Alpha", "Beta")]
        line = "10:00:00 INFO c.e.Beta - Started job 7"
        statement, values, tied = Matcher(sources).match(line, line)
        self.assertEqual((statement.source.path, values, tied), ("Beta.java", ("7",), False))
        self.assertTrue(Matcher(sources).match("Started job 7")[2])


if __name__ == "__main__":
    unittest.main()
