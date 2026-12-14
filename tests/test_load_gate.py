import contextlib, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tempfile, time, unittest
from unittest import mock
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(BIN / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


lg = load("load-gate")
orph = load("orphan-scan")


def run(*args, env=None, timeout=60):
    e = {**os.environ, "LOAD_GATE_DIR": tempfile.mkdtemp(), **(env or {})}
    return subprocess.run([sys.executable, str(BIN / "load-gate"), *args], capture_output=True, text=True, env=e, timeout=timeout)


class Gate(unittest.TestCase):
    def test_open_when_resources_ok(self):
        self.assertIsNone(lg.gate(min_free=20, load_factor=2, free=50, load=1, ncpu=4))

    def test_closed_by_load(self):
        self.assertIn("load", lg.gate(min_free=20, load_factor=1, free=50, load=9, ncpu=4))

    def test_closed_by_memory(self):
        self.assertIn("free memory", lg.gate(min_free=20, load_factor=3, free=5, load=1, ncpu=4))

    def test_unknown_memory_does_not_block(self):
        orig = lg.mem_free_pct
        lg.mem_free_pct = lambda: None
        try:
            self.assertIsNone(lg.gate(min_free=20, load_factor=3, load=0, ncpu=4))
        finally:
            lg.mem_free_pct = orig

    def test_status_says_unknown_when_memory_unreadable(self):
        orig = lg.mem_free_pct
        lg.mem_free_pct = lambda: None
        out = io.StringIO()
        old_dir = os.environ.get("LOAD_GATE_DIR")
        os.environ["LOAD_GATE_DIR"] = tempfile.mkdtemp()  # keep live jobs out of the output
        try:
            with contextlib.redirect_stdout(out):
                lg.cmd_status(None)
        finally:
            lg.mem_free_pct = orig
            if old_dir is None:
                del os.environ["LOAD_GATE_DIR"]
            else:
                os.environ["LOAD_GATE_DIR"] = old_dir
        self.assertIn("free memory unknown", out.getvalue())
        self.assertNotIn("None", out.getvalue())


class Fairness(unittest.TestCase):
    def test_project_with_fewer_slots_goes_first(self):
        ts = [{"pid": 1, "project": "a", "ts": 1.0}, {"pid": 2, "project": "b", "ts": 2.0}]
        self.assertEqual(lg.order(ts, {"a": 2})[0]["project"], "b")

    def test_oldest_first_on_tie(self):
        ts = [{"pid": 2, "project": "b", "ts": 2.0}, {"pid": 1, "project": "a", "ts": 1.0}]
        self.assertEqual(lg.order(ts, {})[0]["pid"], 1)


class Slots(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["LOAD_GATE_DIR"] = self.d
        os.environ["LOAD_GATE_SLOTS_DEMO"] = "1"

    def tearDown(self):
        os.environ.pop("LOAD_GATE_DIR"); os.environ.pop("LOAD_GATE_SLOTS_DEMO")

    def test_second_taker_gets_none_until_released(self):
        fd = lg.try_slot(self.d, "demo", {"pid": 1, "project": "p"})
        self.assertIsNotNone(fd)
        child = subprocess.run([sys.executable, "-c",
                                "import fcntl,os,sys;fd=os.open(sys.argv[1],os.O_RDWR);\ntry:\n fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);print('got')\nexcept OSError:\n print('busy')",
                                lg.slot_path(self.d, "demo", 0)], capture_output=True, text=True)
        self.assertEqual(child.stdout.strip(), "busy")
        os.close(fd)
        self.assertIsNotNone(lg.try_slot(self.d, "demo", {"pid": 1, "project": "p"}))

    def test_in_use_reports_holder(self):
        fd = lg.try_slot(self.d, "demo", {"pid": 7, "project": "proj"})
        info = lg.in_use(self.d, "demo")[0][1]
        os.close(fd)
        self.assertEqual(info["project"], "proj")


class Cli(unittest.TestCase):
    def test_class_name_is_restricted(self):
        for bad in ("../x", "a/b", "a b", "", "x;y"):
            self.assertEqual(run("run", "--class", bad, "--no-gate", "--", "true").returncode, 2, bad)
        self.assertEqual(run("run", "--class", "ok-class_1", "--no-gate", "--", "true").returncode, 0)

    def test_exit_code_is_propagated(self):
        self.assertEqual(run("run", "--class", "demo", "--no-gate", "--", "sh", "-c", "exit 3").returncode, 3)

    def test_missing_command_is_usage_error(self):
        self.assertEqual(run("run", "--class", "demo", "--no-gate").returncode, 2)

    def test_timeout_returns_75_while_slot_is_busy(self):
        d = tempfile.mkdtemp()
        env = {"LOAD_GATE_DIR": d, "LOAD_GATE_SLOTS_DEMO": "1", "PYTHONUNBUFFERED": "1"}
        holder = subprocess.Popen([sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--no-gate", "--", "sleep", "20"],
                                  env={**os.environ, **env})
        try:
            os.environ["LOAD_GATE_SLOTS_DEMO"] = "1"
            deadline = time.time() + 10
            while time.time() < deadline and not any(i for _, i in lg.in_use(d, "demo")):
                time.sleep(0.1)
            os.environ.pop("LOAD_GATE_SLOTS_DEMO")
            time.sleep(0.5)
            r = subprocess.run([sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "true"],
                               env={**os.environ, **env}, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 75, r.stderr)
        finally:
            holder.terminate(); holder.wait()

    def test_nested_runs_without_a_second_slot(self):
        r = run("run", "--class", "demo", "--no-gate", "--", sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--", "echo", "inner")
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("inner", r.stdout)

    def test_nested_missing_command_exits_127(self):
        r = run("run", "--class", "demo", "--", "no-such-command-xyz", env={"LOAD_GATE_ACTIVE": "demo"})
        self.assertEqual(r.returncode, 127, r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_interrupt_while_queued_exits_cleanly(self):
        import signal
        d = tempfile.mkdtemp()
        env = {**os.environ, "LOAD_GATE_DIR": d, "LOAD_GATE_SLOTS_INTQ": "1", "LOAD_GATE_MIN_FREE": "0", "LOAD_GATE_LOAD_FACTOR": "1000"}
        cmd = [sys.executable, str(BIN / "load-gate"), "run", "--class", "intq", "--"]
        holder = subprocess.Popen(cmd + ["sleep", "20"], env=env)
        try:
            time.sleep(1.5)
            waiter = subprocess.Popen(cmd + ["true"], env=env, stderr=subprocess.PIPE, text=True)
            time.sleep(1.5)
            waiter.send_signal(signal.SIGINT)
            err = waiter.communicate(timeout=10)[1]
        finally:
            holder.kill(); holder.wait()
        self.assertNotIn("Traceback", err)
        self.assertEqual(waiter.returncode, 130)

    def test_status_runs(self):
        r = run("status")
        self.assertEqual(r.returncode, 0); self.assertIn("browser:", r.stdout)

    def test_shim_creates_executables(self):
        d = tempfile.mkdtemp()
        r = run("shim", d)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(os.access(os.path.join(d, "vitest"), os.X_OK))

    def test_shim_keeps_foreign_files_and_is_idempotent(self):
        d = tempfile.mkdtemp()
        foreign = os.path.join(d, "vitest")
        Path(foreign).write_text("#!/bin/sh\necho real\n")
        r = run("shim", d)
        self.assertNotEqual(r.returncode, 0); self.assertIn("skip (exists, not a shim)", r.stderr)
        self.assertEqual(Path(foreign).read_text(), "#!/bin/sh\necho real\n")
        os.unlink(foreign)
        self.assertEqual(run("shim", d).returncode, 0)
        self.assertEqual(run("shim", d).returncode, 0)

    def test_shim_leaves_a_symlink_to_another_shim_alone(self):
        d = tempfile.mkdtemp()
        self.assertEqual(run("shim", d).returncode, 0)
        target, link = os.path.join(d, "playwright"), os.path.join(d, "vitest")
        before = Path(target).read_text()
        os.unlink(link); os.symlink(target, link)
        for n in ("chrome-headless-shell", "lighthouse"):
            os.unlink(os.path.join(d, n))
        r = run("shim", d)
        self.assertEqual(r.returncode, 1); self.assertIn("skip (exists, not a shim): %s" % link, r.stderr)
        self.assertTrue(os.path.islink(link)); self.assertEqual(os.readlink(link), target)
        self.assertEqual(Path(target).read_text(), before)
        for n in ("chrome-headless-shell", "lighthouse"):
            self.assertTrue(os.access(os.path.join(d, n), os.X_OK))

    def test_shim_dir_that_is_a_dangling_symlink_exits_2(self):
        d = tempfile.mkdtemp(); link = os.path.join(d, "shims")
        os.symlink(os.path.join(d, "missing"), link)
        for arg in (link, link + "/"):
            r = run("shim", arg)
            self.assertEqual(r.returncode, 2, arg); self.assertNotIn("Traceback", r.stderr)

    def test_shim_dir_that_is_a_file_exits_2(self):
        f = os.path.join(tempfile.mkdtemp(), "afile"); Path(f).write_text("x")
        for arg in (f, f + "/"):
            r = run("shim", arg)
            self.assertEqual(r.returncode, 2, arg); self.assertNotIn("Traceback", r.stderr)

    def test_shim_is_skipped_when_path_entry_is_not_canonical(self):
        d = tempfile.mkdtemp()
        shims, real = os.path.join(d, "shims"), os.path.join(d, "real")
        os.makedirs(real)
        self.assertEqual(run("shim", shims).returncode, 0)
        tool = os.path.join(real, "vitest")
        Path(tool).write_text("#!/bin/sh\necho REAL\n"); os.chmod(tool, 0o755)
        for entry, tail in ((shims + "/", real + ":/usr/bin:/bin"), (os.path.join(shims, "..", "shims"), real + ":/usr/bin:/bin"),
                            (shims, "/usr/bin:/bin:" + real)):
            env = {k: v for k, v in os.environ.items() if k != "LOAD_GATE_ACTIVE"}
            env.update(PATH=entry + ":" + tail, LOAD_GATE_DIR=os.path.join(d, "st"),
                       LOAD_GATE_MIN_FREE="0", LOAD_GATE_LOAD_FACTOR="1000")
            try:
                r = subprocess.run([os.path.join(shims, "vitest")], env=env, capture_output=True, text=True, timeout=10)
            except subprocess.TimeoutExpired:
                self.fail("shim re-invoked itself for PATH entry %r" % entry)
            self.assertEqual(r.stdout.strip(), "REAL", entry)

    def test_shim_off_switch_matches_plugin_semantics(self):
        d = tempfile.mkdtemp()
        shims, realbin = os.path.join(d, "shims"), os.path.join(d, "real")
        os.makedirs(realbin)
        tool = os.path.join(realbin, "vitest")
        Path(tool).write_text("#!/bin/sh\necho \"${LOAD_GATE_ACTIVE:-none}\"\n")
        os.chmod(tool, 0o755)
        self.assertEqual(run("shim", shims).returncode, 0)

        base = {k: v for k, v in os.environ.items() if k != "LOAD_GATE_ACTIVE"}
        base.update(PATH=realbin + ":" + shims + ":/usr/bin:/bin",
                    LOAD_GATE_DIR=os.path.join(d, "st"),
                    LOAD_GATE_MIN_FREE="0", LOAD_GATE_LOAD_FACTOR="1000",
                    LOAD_GATE_SLOTS_TESTS="1")
        # off values 1/true/yes/on (case-insensitive, exact token) run the real
        # tool directly; padded/0/empty/other keep the gate
        for off, expected in (("1", "none"), ("true", "none"), ("yes", "none"), ("on", "none"),
                              (" 1 ", "tests"), (" true ", "tests"), ("0", "tests"),
                              ("false", "tests"), (" no ", "tests"), ("", "tests")):
            env = {**base, "LOAD_GATE_OFF": off}
            r = subprocess.run([os.path.join(shims, "vitest")], env=env,
                                capture_output=True, text=True, timeout=10)
            self.assertEqual(r.stdout.strip(), expected, "LOAD_GATE_OFF=%r" % off)


class Orphans(unittest.TestCase):
    def main_with_env(self, argv, **env):
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    orph.main(argv)
            return cm.exception.code
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_bad_age_env_is_a_usage_error_not_a_traceback(self):
        self.assertEqual(self.main_with_env([], ORPHAN_AGE_MIN="abc"), 2)
        self.assertEqual(self.main_with_env([], ORPHAN_AGE_MIN="-5"), 2)

    def test_bad_age_env_does_not_break_help(self):
        self.assertEqual(self.main_with_env(["--help"], ORPHAN_AGE_MIN="abc"), 0)

    def test_bad_kill_wait_env_is_a_usage_error(self):
        # mocked so a regression in the validation can never reach real processes
        with mock.patch.object(orph, "list_processes", return_value=[]) as lp, \
             mock.patch.object(orph, "launchd_pids", return_value=set()), \
             mock.patch.object(orph, "apply") as ap:
            for bad in ("soon", "-1", "inf", "nan"):
                self.assertEqual(self.main_with_env(["--apply"], ORPHAN_AGE_MIN="30", ORPHAN_KILL_WAIT=bad), 2, bad)
            lp.assert_not_called()
            ap.assert_not_called()

    P = {"uid": os.getuid(), "pid": 10, "ppid": 1, "tty": "??", "age": 7200, "rss_mb": 100.0, "cpu": 0.0, "comm": "node", "cmd": "node server.js"}

    def classify(self, p, **kw):
        base = dict(cwd_fn=lambda pid: "/work/app", service_fn=lambda pid: False, me=999)
        base.update(kw)
        return orph.classify([p], **base)

    def test_old_parentless_node_is_candidate(self):
        self.assertEqual(len(self.classify(self.P)), 1)

    def test_young_process_skipped(self):
        self.assertEqual(self.classify({**self.P, "age": 60}), [])

    def test_has_parent_or_tty_skipped(self):
        self.assertEqual(self.classify({**self.P, "ppid": 500}), [])
        self.assertEqual(self.classify({**self.P, "tty": "ttys001"}), [])

    def test_unlisted_name_skipped(self):
        self.assertEqual(self.classify({**self.P, "comm": "vim"}), [])

    def test_service_and_excluded_skipped(self):
        self.assertEqual(self.classify(self.P, service_fn=lambda pid: True), [])
        self.assertEqual(self.classify(self.P, launchd={10}), [])
        self.assertEqual(self.classify({**self.P, "cmd": "node docker-proxy"}), [])
        self.assertEqual(self.classify(self.P, cwd_fn=lambda pid: "/srv/postgres"), [])

    def test_other_users_skipped_unless_all_users(self):
        other = {**self.P, "uid": 4242}
        self.assertEqual(self.classify(other, uid=1000), [])
        self.assertEqual(len(self.classify(other, uid=1000, all_users=True)), 1)
        self.assertEqual(len(self.classify({**self.P, "uid": 1000}, uid=1000)), 1)

    def test_names_match_exactly_or_with_version_suffix_only(self):
        self.assertEqual(len(self.classify({**self.P, "comm": "python3.11"}, names=["python"])), 1)
        self.assertEqual(len(self.classify({**self.P, "comm": "python3"}, names=["python"])), 1)
        self.assertEqual(self.classify({**self.P, "comm": "node-exporter"}, names=["node"]), [])
        self.assertEqual(self.classify({**self.P, "comm": "pythonista"}, names=["python"]), [])
        self.assertEqual(self.classify({**self.P, "comm": "ffmpegx"}, names=["ffmpeg"]), [])

    def test_names_match_case_insensitively(self):
        """User-configured ORPHAN_NAMES with uppercase should still match lowercase comm."""
        self.assertEqual(len(self.classify({**self.P, "comm": "node"}, names=["Node"])), 1)
        self.assertEqual(len(self.classify({**self.P, "comm": "node3.11"}, names=["Node"])), 1)
        self.assertEqual(len(self.classify({**self.P, "comm": "node"}, names=["NODE"])), 1)

    def test_systemd_service_cgroup_is_skipped(self):
        orig = orph.in_systemd_service
        orph.in_systemd_service = lambda pid: True
        try:
            self.assertEqual(self.classify(self.P), [])
        finally:
            orph.in_systemd_service = orig

    def test_in_systemd_service_is_false_for_missing_pid(self):
        self.assertFalse(orph.in_systemd_service(2 ** 22 + 99))

    def test_never_lists_itself(self):
        self.assertEqual(self.classify(self.P, me=10), [])

    def test_parse_etime(self):
        self.assertEqual(orph.parse_etime("1-02:03:04"), 86400 + 7384)
        self.assertEqual(orph.parse_etime("05:10"), 310)

    def test_cli_dry_run_exits_zero(self):
        r = subprocess.run([sys.executable, str(BIN / "orphan-scan")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0); self.assertIn("dry run", r.stdout)

    def test_apply_skips_changed_process_and_logs(self):
        log = os.path.join(tempfile.mkdtemp(), "l.tsv")
        gone = ({**self.P, "pid": 2 ** 22 + 12345}, "x")
        orph.apply([gone], wait=0, log=log)
        self.assertIn("skipped", Path(log).read_text())

    def test_apply_invalid_orphan_kill_wait_env_falls_back(self):
        # an invalid ORPHAN_KILL_WAIT must not crash apply() with a ValueError traceback
        os.environ["ORPHAN_KILL_WAIT"] = "abc"
        try:
            log = os.path.join(tempfile.mkdtemp(), "k.tsv")
            gone = ({**self.P, "pid": 2 ** 22 + 12345}, "x")
            orph.apply([gone], log=log)  # wait=None: reads ORPHAN_KILL_WAIT from the env
            self.assertIn("skipped", Path(log).read_text())
        finally:
            os.environ.pop("ORPHAN_KILL_WAIT")
    def test_apply_with_bare_log_filename_does_not_crash(self):
        # ORPHAN_LOG may be a bare file name with no directory component;
        # os.makedirs("") must not raise a FileNotFoundError traceback.
        import shutil
        d = tempfile.mkdtemp()
        orig = os.getcwd()
        try:
            os.chdir(d)
            log = orph.apply([({**self.P, "pid": 2 ** 22 + 9999}, "x")], wait=0, log="plain.tsv")
            self.assertTrue(os.path.exists(log))
        finally:
            os.chdir(orig)
            shutil.rmtree(d, ignore_errors=True)


class ExampleConfig(unittest.TestCase):
    def test_example_values_match_code_defaults(self):
        text = (BIN.parent / "examples" / "load-gate.example.conf").read_text()
        vals = {}
        for line in text.splitlines():
            line = line.split("#")[0].strip()
            if "=" in line:
                k, v = line.split("=", 1); vals[k] = v
        for cls, n in lg.CLASSES.items():
            self.assertEqual(int(vals["LOAD_GATE_SLOTS_" + cls.upper()]), n, cls)
        self.assertEqual(float(vals["LOAD_GATE_MIN_FREE"]), 25)
        self.assertEqual(float(vals["LOAD_GATE_LOAD_FACTOR"]), 1.5)
        self.assertEqual(float(vals["LOAD_GATE_TIMEOUT"]), 3600)


if __name__ == "__main__":
    unittest.main()
