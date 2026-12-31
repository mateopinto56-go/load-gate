import importlib.machinery, importlib.util, json, subprocess, sys, tempfile, unittest, datetime as dt
from pathlib import Path

BIN = str(Path(__file__).resolve().parent.parent / "bin" / "rate-gate")


def gate(log, *args, limit="2", window="1h"):
    return subprocess.run([sys.executable, BIN, "--limit", limit, "--window", window, "--log", str(log), *args],
                          capture_output=True, text=True)


class RateGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "sub" / "log.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_runs_until_budget_then_blocks(self):
        out = Path(self.tmp.name) / "out"
        for _ in range(2):
            self.assertEqual(gate(self.log, "--", "sh", "-c", f"echo x >> {out}").returncode, 0)
        r = gate(self.log, "--", "sh", "-c", f"echo x >> {out}")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not running", r.stderr)
        self.assertEqual(out.read_text().count("x"), 2)  # third never ran

    def test_command_exit_code_is_returned(self):
        self.assertEqual(gate(self.log, "--", "sh", "-c", "exit 7").returncode, 7)

    def test_failed_attempt_still_counts(self):
        gate(self.log, "--", "sh", "-c", "exit 1")
        gate(self.log, "--", "sh", "-c", "exit 1")
        self.assertEqual(gate(self.log, "--", "true").returncode, 1)

    def test_old_entries_expire(self):
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)).isoformat()
        self.log.parent.mkdir()
        self.log.write_text((json.dumps({"utc": old}) + "\n") * 2)
        r = gate(self.log, "status")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "0/2"))

    def test_damaged_line_fails_closed(self):
        self.log.parent.mkdir()
        self.log.write_text("not json\nalso bad\n")
        self.assertEqual(gate(self.log, "--", "true").returncode, 1)

    def test_damaged_last_line_without_newline_is_not_merged_with_the_next(self):
        self.log.parent.mkdir()
        self.log.write_text("garbage")  # no trailing newline
        self.assertEqual(gate(self.log, "--", "true").returncode, 0)  # 1 of 2 used by the damaged line
        self.assertEqual(gate(self.log, "--", "true").returncode, 1)
        self.assertEqual(len(self.log.read_text().splitlines()), 2)

    def test_symlinked_lock_file_is_refused_and_its_target_left_intact(self):
        self.log.parent.mkdir()
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep me\n")
        Path(str(self.log) + ".lock").symlink_to(victim)
        r = gate(self.log, "--", "true")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(victim.read_text(), "keep me\n")

    def test_runs_when_called_directly(self):
        r = subprocess.run([BIN, "--limit", "1", "--window", "1h", "--log", str(self.log), "--", "true"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_default_log_in_current_directory(self):
        r = subprocess.run([sys.executable, BIN, "--limit", "1", "--window", "1h", "--", "true"],
                           capture_output=True, text=True, cwd=self.tmp.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len((Path(self.tmp.name) / ".rate-gate.jsonl").read_text().splitlines()), 1)

    def test_each_unit_and_the_exact_end_of_the_window(self):
        loader = importlib.machinery.SourceFileLoader("rate_gate", BIN)
        rg = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader)); loader.exec_module(rg)
        self.assertEqual([rg.parse_window(w) for w in ("30s", "15m", "1h", "2d")],
                         [dt.timedelta(seconds=30), dt.timedelta(minutes=15), dt.timedelta(hours=1), dt.timedelta(days=2)])
        now = dt.datetime.now(dt.timezone.utc)
        self.log.parent.mkdir()
        self.log.write_text("".join(json.dumps({"utc": (now - dt.timedelta(seconds=s)).isoformat()}) + "\n" for s in (29, 30, 31)))
        self.assertEqual(rg.used(self.log, now, dt.timedelta(seconds=30)), 1)

    def test_huge_window_is_a_usage_error(self):
        r = gate(self.log, "--", "true", window="1000000000d")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_invalid_utf8_line_counts_as_a_run(self):
        self.log.parent.mkdir()
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        self.log.write_bytes(b"\xff\xfe broken\n" + json.dumps({"utc": now}).encode() + b"\n")
        r = gate(self.log, "--", "true")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_status_reports_and_exits_1_when_full(self):
        gate(self.log, "--", "true")
        r = gate(self.log, "status")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "1/2"))
        gate(self.log, "--", "true")
        r = gate(self.log, "status")
        self.assertEqual((r.returncode, r.stdout.strip()), (1, "2/2"))

    def test_usage_errors_exit_2(self):
        self.assertEqual(gate(self.log, "--", "true", window="1w").returncode, 2)
        self.assertEqual(gate(self.log, "--", "true", limit="0").returncode, 2)
        self.assertEqual(gate(self.log, "true").returncode, 2)
        self.assertEqual(gate(self.log, "--").returncode, 2)

    def test_missing_command_exits_127_and_is_recorded(self):
        self.assertEqual(gate(self.log, "--", "definitely-not-a-command-xyz").returncode, 127)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_reason_is_logged(self):
        gate(self.log, "--reason", "nightly push", "--", "true")
        self.assertEqual(json.loads(self.log.read_text())["reason"], "nightly push")

    def test_concurrent_callers_cannot_exceed_the_limit(self):
        out = Path(self.tmp.name) / "out"
        procs = [subprocess.Popen([sys.executable, BIN, "--limit", "3", "--window", "1h", "--log", str(self.log),
                                   "--", "sh", "-c", f"echo x >> {out}"], stderr=subprocess.DEVNULL)
                 for _ in range(20)]
        codes = [p.wait() for p in procs]
        self.assertEqual(codes.count(0), 3)
        self.assertEqual(codes.count(1), 17)
        self.assertEqual(out.read_text().count("x"), 3)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)

    def test_symlinked_log_paths_share_one_lock(self):
        self.log.parent.mkdir(parents=True)
        self.log.touch()
        links = []
        for name in ("a.jsonl", "b.jsonl"):
            link = Path(self.tmp.name) / name
            link.symlink_to(self.log)
            links.append(link)
        procs = [subprocess.Popen([sys.executable, BIN, "--limit", "3", "--window", "1h", "--log", str(links[i % 2]),
                                   "--", "true"], stderr=subprocess.DEVNULL)
                 for i in range(20)]
        self.assertEqual([p.wait() for p in procs].count(0), 3)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)
        self.assertFalse((Path(self.tmp.name) / "a.jsonl.lock").exists())

    def test_time_is_stored_with_microseconds(self):
        gate(self.log, "--", "true")
        self.assertRegex(json.loads(self.log.read_text())["utc"], r"T\d\d:\d\d:\d\d\.\d{6}\+00:00$")


if __name__ == "__main__":
    unittest.main()
