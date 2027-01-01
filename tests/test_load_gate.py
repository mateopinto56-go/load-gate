import contextlib, fcntl, importlib.machinery, importlib.util, io, json, os, pty, re, resource, select, shutil, signal, subprocess, sys, tempfile, time, unittest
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


def fake_tools(**bodies):
    """A PATH where these programs come first, so no test looks at the real processes."""
    d = Path(tempfile.mkdtemp())
    for name, body in {"ps": ":", "lsof": ":", "launchctl": "echo PID", **bodies}.items():
        (d / name).write_text("#!/bin/sh\n%s\n" % body); (d / name).chmod(0o755)
    return str(d) + os.pathsep + os.environ["PATH"]


def fake_ps(*rows):
    """A subprocess.run that answers as ps does. Each row gives only what matters to its test."""
    def answer(argv, **kw):
        fields, lines = argv[-1].rstrip("=").split("=,"), []
        for row in rows:
            row = {"uid": "501", "ppid": "1", "tty": "??", "etime": "05:00:00", "rss": "2048", "pcpu": "0.0", **row}
            if fields[-1] != "comm": row["comm"] = row["comm"][:16]  # macOS cuts it unless it is the last column
            lines.append(" ".join(str(row[f]) for f in fields) + "\n")
        return subprocess.CompletedProcess(argv, 0, "".join(lines), "")
    return answer


def run(*args, env=None, timeout=60):
    e = {**os.environ, "LOAD_GATE_DIR": tempfile.mkdtemp(), **(env or {})}
    return subprocess.run([sys.executable, str(BIN / "load-gate"), *args], capture_output=True, text=True, env=e, timeout=timeout)


class Gate(unittest.TestCase):
    def test_open_when_resources_ok(self):
        self.assertIsNone(lg.gate(min_free=20, load_factor=2, free=50, load=1, ncpu=4))

    def test_non_finite_thresholds_use_the_default(self):
        for bad in ("nan", "inf", "-inf"):
            with mock.patch.dict(os.environ, {"LOAD_GATE_LOAD_FACTOR": bad, "LOAD_GATE_MIN_FREE": bad}):
                self.assertIn("load", lg.gate(free=50, load=9999, ncpu=4) or "open")
                self.assertIn("free memory", lg.gate(free=1, load=0, ncpu=4) or "open")
                self.assertIsNone(lg.gate(free=50, load=0, ncpu=4))

    def test_closed_by_load(self):
        self.assertIn("load", lg.gate(min_free=20, load_factor=1, free=50, load=9, ncpu=4))

    def test_at_the_exact_limit_it_is_open(self):
        self.assertIsNone(lg.gate(min_free=20, load_factor=1, free=20, load=4, ncpu=4))

    def test_the_load_is_the_one_of_the_last_minute(self):
        for loads, closed in (((9, 0, 0), True), ((0, 9, 9), False)):
            with mock.patch.object(os, "getloadavg", lambda: loads):
                self.assertEqual(lg.gate(min_free=20, load_factor=1, free=50, ncpu=4) is not None, closed)

    def test_free_memory_is_read_from_memory_pressure(self):
        out = "The system has 17179869184 (1048576 pages)\nSystem-wide memory free percentage: 42%\n"
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, out, "")):
            self.assertEqual(lg.mem_free_pct(), 42)

    def test_closed_by_memory(self):
        self.assertIn("free memory", lg.gate(min_free=20, load_factor=3, free=5, load=1, ncpu=4))

    def test_unknown_memory_does_not_block(self):
        with mock.patch.object(lg, "mem_free_pct", return_value=None):
            self.assertIsNone(lg.gate(min_free=20, load_factor=3, load=0, ncpu=4))

    def test_status_says_unknown_when_memory_unreadable(self):
        out = io.StringIO()
        with mock.patch.object(lg, "mem_free_pct", return_value=None), contextlib.redirect_stdout(out), \
             mock.patch.dict(os.environ, LOAD_GATE_DIR=tempfile.mkdtemp()):  # keep live jobs out of the output
            lg.cmd_status(None)
        self.assertIn("free memory unknown", out.getvalue())
        self.assertNotIn("None", out.getvalue())

    def test_status_rounds_the_free_memory(self):  # on Linux it is a division
        out = io.StringIO()
        with mock.patch.object(lg, "mem_free_pct", return_value=95.42913649301339), contextlib.redirect_stdout(out), \
             mock.patch.dict(os.environ, LOAD_GATE_DIR=tempfile.mkdtemp()):
            lg.cmd_status(None)
        self.assertIn("cores | free memory 95%\n", out.getvalue())


class Fairness(unittest.TestCase):
    def test_project_with_fewer_slots_goes_first(self):
        ts = [{"pid": 1, "project": "a", "ts": 1.0}, {"pid": 2, "project": "b", "ts": 2.0}]
        self.assertEqual(lg.order(ts, {"a": 2})[0]["project"], "b")

    def test_oldest_first_on_tie(self):
        ts = [{"pid": 2, "project": "b", "ts": 2.0}, {"pid": 1, "project": "a", "ts": 1.0}]
        self.assertEqual(lg.order(ts, {})[0]["pid"], 1)

    def test_a_project_without_slots_goes_before_one_that_has_one(self):
        ts = [{"pid": 1, "project": "a", "ts": 1.0}, {"pid": 2, "project": "a", "ts": 2.0}, {"pid": 3, "project": "b", "ts": 3.0}]
        self.assertEqual([t["pid"] for t in lg.order(ts, {"a": 1})], [3, 1, 2])


class Project(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def project_in(self, folder, name=""):
        folder.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(lg.os, "getcwd", return_value=str(folder)), mock.patch.dict(os.environ, {"LOAD_GATE_PROJECT": name}):
            return lg.project()

    def test_it_is_the_folder_of_the_repository(self):
        (self.d / "repo/.git").mkdir(parents=True)
        self.assertEqual(self.project_in(self.d / "repo"), "repo")
        self.assertEqual(self.project_in(self.d / "repo/src/deep"), "repo")

    def test_outside_git_it_is_the_folder(self):
        self.assertEqual(self.project_in(self.d / "plain/src"), "src")
        self.assertEqual(self.project_in(Path("/")), "root")

    def test_the_variable_wins(self):
        (self.d / "repo/.git").mkdir(parents=True)
        self.assertEqual(self.project_in(self.d / "repo", "mine"), "mine")
        self.assertEqual(self.project_in(self.d / "plain", "mine"), "mine")

    def test_a_worktree_counts_as_its_repository(self):
        repo, git = self.d / "repo", ["git", "-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "commit.gpgsign=false"]
        for args in (["init", "-q", str(repo)], ["-C", str(repo), "commit", "-q", "--allow-empty", "-m", "x"],
                     ["-C", str(repo), "worktree", "add", "-q", str(self.d / "fix-login")]):
            subprocess.run(git + args, check=True, capture_output=True)
        self.assertEqual(self.project_in(self.d / "fix-login/src"), "repo")
        for args in (["clone", "-q", "--bare", str(repo), str(self.d / "shop.git")],
                     ["-C", str(self.d / "shop.git"), "worktree", "add", "-q", "-b", "pay", str(self.d / "pay")]):
            subprocess.run(git + args, check=True, capture_output=True)
        self.assertEqual(self.project_in(self.d / "pay/src"), "shop")

    def test_what_the_git_file_of_a_folder_says(self):
        for text, name in (("gitdir: ../repo/.git/worktrees/x\n", "repo"), ("gitdir: /a/repo/.git/worktrees/x\n", "repo"),
                           ("gitdir: ../repo/.git/modules/here\n", "here"),  # a submodule is a repository of its own
                           ("gitdir: /a/shop/.bare/worktrees/x\n", "shop"), ("gitdir: ../shop.git/worktrees/x\n", "shop"), ("", "here")):
            with self.subTest(text):
                (self.d / "here").mkdir(exist_ok=True); (self.d / "here/.git").write_text(text)
                self.assertEqual(self.project_in(self.d / "here"), name)


class Wait(unittest.TestCase):
    """What a job says while it waits, with a clock of its own."""
    def wait(self, reasons, timeout=0):
        clock, log = mock.Mock(), io.StringIO()
        clock.now = 1000.0
        clock.time.side_effect = lambda: clock.now
        clock.sleep.side_effect = lambda s: setattr(clock, "now", clock.now + s)
        with mock.patch.dict(os.environ, {"LOAD_GATE_DIR": tempfile.mkdtemp()}), mock.patch.object(lg, "time", clock), \
             mock.patch.object(lg, "gate", side_effect=reasons):
            fd, waited = lg.acquire("demo", "p", "true", timeout, log=log)
        if fd is not None: os.close(fd)
        return fd, waited, log.getvalue().splitlines()

    def test_a_job_that_does_not_wait_says_nothing(self):
        self.assertEqual(self.wait([None])[2], [])

    def test_it_says_when_it_gets_a_slot(self):
        lines = self.wait(["load 20.0 > 15.0", None])[2]
        self.assertEqual(lines, ["[load-gate] demo/p: position 1 of 1 in queue (load 20.0 > 15.0), waited 0s",
                                 "[load-gate] demo/p: got a slot after 0s"])

    def test_the_same_reason_is_said_once_a_minute(self):  # the load is another one every time
        fd, waited, lines = self.wait(("load %d.0 > 15.0" % n for n in range(20, 999)), timeout=150)
        self.assertIsNone(fd); self.assertEqual(len(lines), 4, lines)
        self.assertRegex(lines[1], r"waited [67]\ds of 150s$"); self.assertRegex(lines[3], r"waited 150s of 150s$")

    def test_another_reason_is_said_at_once(self):
        lines = self.wait(["load 20.0 > 15.0", "load 19.0 > 15.0", "free memory 9% < 25%", None])[2]
        self.assertEqual([re.search(r"\((\w+)|got", x)[0] for x in lines], ["(load", "(free", "got"])

    def test_the_wait_ends_on_time(self):
        for timeout in (0.5, 5, 60):
            self.assertAlmostEqual(self.wait(iter(lambda: "load 20.0 > 15.0", None), timeout)[1], timeout, places=3)


class Slots(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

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
            deadline = time.time() + 10
            while time.time() < deadline and not any(i for _, i in lg.in_use(d, "demo")):
                time.sleep(0.1)
            time.sleep(0.5)
            r = subprocess.run([sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "true"],
                               env={**os.environ, **env}, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 75, r.stderr)
        finally:
            holder.terminate(); holder.wait()

    def hold(self, d, *command):
        """A job with the slot of the class demo, once status lists it."""
        job = subprocess.Popen([sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--no-gate", "--", *command],
                               env={**os.environ, "LOAD_GATE_DIR": d, "LOAD_GATE_PROJECT": "web"}, stdout=subprocess.PIPE, text=True)
        self.addCleanup(job.stdout.close); self.addCleanup(job.wait); self.addCleanup(job.terminate)
        limit = time.time() + 10
        while time.time() < limit and not any("child" in (i or {}) for _, i in lg.in_use(d, "demo")): time.sleep(0.05)
        return job

    def test_a_command_keeps_its_slot_if_load_gate_is_killed(self):
        env, other = {"LOAD_GATE_DIR": tempfile.mkdtemp()}, ("run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "echo", "ran")
        job = self.hold(env["LOAD_GATE_DIR"], "sh", "-c", "echo $$; exec sleep 30")
        command = int(job.stdout.readline())
        try:
            self.assertIn("RUNNING pid=%d project=web" % job.pid, run("status", env=env).stdout)
            job.kill()  # SIGKILL, as a program does with what takes too long: it cannot be passed on
            limit = time.time() + 10  # it has ended, but until somebody waits for it its pid is still there: a zombie
            while time.time() < limit and "Z" not in subprocess.run(["ps", "-p", str(job.pid), "-o", "stat="], capture_output=True, text=True).stdout: time.sleep(0.05)
            self.assertIn("demo: 1/1 slots\n  RUNNING pid=%d project=web" % command, run("status", env=env).stdout)
            job.wait()
            r = run(*other, env=env)
            self.assertEqual((r.returncode, r.stdout), (75, ""), r.stderr); self.assertIn("by pid %d of web: sh -c" % command, r.stderr)
        finally:
            os.kill(command, signal.SIGTERM)
        self.assertEqual(run(*other, env=env).stdout, "ran\n")

    def test_status_does_not_show_a_pid_that_is_another_process_by_now(self):
        command = subprocess.Popen(["sleep", "30"]); self.addCleanup(command.wait); self.addCleanup(command.kill)
        other = subprocess.Popen(["sleep", "30"]); self.addCleanup(other.wait); self.addCleanup(other.kill)
        self.assertEqual(lg.pid_to_end({"pid": other.pid, "child": command.pid}), command.pid)
        self.assertEqual(lg.pid_to_end({"pid": os.getpid(), "child": command.pid}), os.getpid())
        with mock.patch.object(lg.subprocess, "run", side_effect=FileNotFoundError):  # a small container without ps
            self.assertEqual(lg.pid_to_end({"pid": os.getpid(), "child": command.pid}), command.pid)
        self.assertEqual(lg.pid_to_end({"pid": 7}), 7)  # the command has not started yet

    def test_what_a_command_leaves_running_does_not_keep_the_slot(self):
        env = {"LOAD_GATE_DIR": tempfile.mkdtemp()}
        left = run("run", "--class", "demo", "--no-gate", "--", "sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!", env=env)
        try:
            r = run("run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "echo", "ran", env=env)
        finally:
            os.kill(int(left.stdout), signal.SIGTERM)
        self.assertEqual((r.returncode, r.stdout), (0, "ran\n"), r.stderr)

    def test_the_wait_says_who_has_the_slot(self):
        d = tempfile.mkdtemp()
        job = self.hold(d, "sleep", "30")
        r = run("run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "echo", "ran", env={"LOAD_GATE_DIR": d, "LOAD_GATE_PROJECT": "api"})
        self.assertEqual((r.returncode, r.stdout), (75, ""), r.stderr)
        self.assertRegex(r.stderr.splitlines()[0], r"\A\[load-gate\] demo/api: position 1 of 1 in queue \(no free slot: 1 in use, "
                         r"the longest for \d+s by pid %d of web: sleep 30\), waited 0s of 1s\Z" % job.pid)
        self.assertIn("timeout after 1s waiting for demo: the command did not run. To wait longer: --timeout", r.stderr.splitlines()[-1])

    def test_the_wait_says_who_goes_first(self):
        d = tempfile.mkdtemp(); self.hold(d, "sleep", "30")
        with open(d + "/queue/demo/1.000000-7.json", "w") as ticket:
            fcntl.flock(ticket, fcntl.LOCK_EX); json.dump({"pid": 7, "project": "api", "ts": 1.0, "cmd": "npm test"}, ticket); ticket.flush()
            r = run("run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "true", env={"LOAD_GATE_DIR": d, "LOAD_GATE_PROJECT": "api"})
        self.assertIn("demo/api: position 2 of 2 in queue (pid 7 of api goes first)", r.stderr)

    def test_abandoned_ticket_whose_pid_was_reused_does_not_block(self):
        d = tempfile.mkdtemp(); q = Path(d, "queue", "demo"); q.mkdir(parents=True)
        (q / "1.000000-1.json").write_text(json.dumps({"pid": 1, "project": "gone", "ts": 1.0, "cmd": "gone"}))  # pid 1 is always alive
        r = run("run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "echo", "in", env={"LOAD_GATE_DIR": d})
        self.assertEqual((r.returncode, r.stdout), (0, "in\n"), r.stderr)

    def test_a_job_that_waits_with_version_0_1_0_keeps_its_turn(self):
        d = tempfile.mkdtemp(); q = Path(d, "queue", "demo"); q.mkdir(parents=True)
        Path(d, "slots", "demo").mkdir(parents=True)  # status lists a class of your own once it has had a slot
        old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "/opt/bin/load-gate", "run", "--class", "demo"])
        try:
            time.sleep(0.5)
            ticket = q / ("1.000000-%d.json" % old.pid)  # that version does not lock it
            ticket.write_text(json.dumps({"pid": old.pid, "project": "old", "ts": 1.0, "cmd": "npm test"}))
            self.assertIn("QUEUED #1 pid=%d" % old.pid, run("status", env={"LOAD_GATE_DIR": d}).stdout)
            job = ("run", "--class", "demo", "--no-gate", "--timeout", "1", "--", "true")
            r = run(*job, env={"LOAD_GATE_DIR": d})
            self.assertEqual(r.returncode, 75, r.stderr); self.assertIn("position 2 of 2", r.stderr); self.assertTrue(ticket.exists())
        finally:
            old.kill(); old.wait()
        self.assertEqual(run(*job, env={"LOAD_GATE_DIR": d}).returncode, 0); self.assertFalse(ticket.exists())

    def test_a_waiting_job_keeps_its_ticket(self):
        env = {"LOAD_GATE_DIR": tempfile.mkdtemp()}
        cmd = [sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--no-gate", "--"]
        jobs = []
        try:
            for want in ("RUNNING pid=%d", "QUEUED #1 pid=%d", "QUEUED #2 pid=%d"):
                jobs.append(subprocess.Popen(cmd + ["sleep", "20"], env={**os.environ, **env}, stderr=subprocess.DEVNULL))
                limit, out = time.time() + 10, ""
                while time.time() < limit and want % jobs[-1].pid not in out: out = run("status", env=env).stdout
                self.assertIn(want % jobs[-1].pid, out)
        finally:
            for j in reversed(jobs): j.terminate(); j.wait()

    def test_nan_timeout_is_a_usage_error_and_nothing_runs(self):
        marker = os.path.join(tempfile.mkdtemp(), "ran")
        r = run("run", "--class", "demo", "--no-gate", "--timeout", "nan", "--", "touch", marker)
        self.assertEqual(r.returncode, 2, r.stderr); self.assertIn("number of seconds", r.stderr)
        self.assertFalse(os.path.exists(marker))

    def timeout_from_env(self, value):
        with mock.patch.dict(os.environ, {"LOAD_GATE_TIMEOUT": value}), mock.patch.object(lg, "acquire", return_value=(None, 0)) as acq, \
             contextlib.redirect_stderr(io.StringIO()):
            os.environ.pop("LOAD_GATE_ACTIVE", None)
            self.assertEqual(lg.main(["run", "--class", "demo", "--", "true"]), 75)
        return acq.call_args[0][3]

    def test_timeout_from_the_environment(self):
        self.assertEqual(self.timeout_from_env("nan"), 3600)
        self.assertEqual(self.timeout_from_env("abc"), 3600)
        self.assertEqual(self.timeout_from_env("inf"), float("inf"))  # wait without a limit, like 0
        self.assertEqual(self.timeout_from_env("90"), 90)

    def test_slot_count_is_a_plain_number_with_a_ceiling(self):
        for value, n in (("1", 1), ("3", 3), ("1000000000", 1000), ("\u00b2", 2), ("0", 2), ("-4", 2), ("abc", 2), ("", 2)):
            with self.subTest(value), mock.patch.dict(os.environ, {"LOAD_GATE_SLOTS_TESTS": value}):
                self.assertEqual(lg.slots("tests"), n)

    def test_help_says_how_long_it_waits(self):
        self.assertIn("load-gate run --class NAME", run("--help").stdout)
        self.assertIn("3600", run("run", "--help").stdout)

    def test_missing_command_exits_127(self):
        self.assertEqual(run("run", "--class", "demo", "--no-gate", "--", "no-such-command-here").returncode, 127)

    def test_state_folder_without_load_gate_dir(self):
        home = tempfile.mkdtemp()
        for xdg, folder in (("", home + "/.local/state/load-gate"), (home + "/state", home + "/state/load-gate")):
            with mock.patch.dict(os.environ, {"HOME": home, "XDG_STATE_HOME": xdg, "LOAD_GATE_DIR": ""}):
                self.assertEqual(lg.state_dir(), folder)

    def test_nested_runs_without_a_second_slot(self):
        r = run("run", "--class", "demo", "--no-gate", "--", sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--", "echo", "inner")
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("inner", r.stdout)

    def test_nested_missing_command_exits_127(self):
        r = run("run", "--class", "demo", "--", "no-such-command-xyz", env={"LOAD_GATE_ACTIVE": "demo"})
        self.assertEqual(r.returncode, 127, r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_interrupt_while_queued_exits_cleanly(self):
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

    def test_status_leaves_out_a_file_that_is_not_a_class(self):
        d = Path(tempfile.mkdtemp()); (d / "slots/build").mkdir(parents=True)
        (d / "slots/.DS_Store").write_text("")  # macOS leaves this one in the folders you open
        r = run("status", env={"LOAD_GATE_DIR": str(d)})
        self.assertEqual((r.returncode, r.stderr), (0, "")); self.assertTrue(r.stdout.endswith("lighthouse: 0/1 slots\nbuild: 0/1 slots\n"), r.stdout)

    def test_status_shows_each_command_on_one_line(self):
        d = tempfile.mkdtemp()
        fd = lg.try_slot(d, "demo", {"pid": 7, "project": "p", "cmd": "bash -c cd app\nnpm test"})
        try:
            self.assertIn(": bash -c cd app npm test\n", run("status", env={"LOAD_GATE_DIR": d}).stdout)
        finally:
            os.close(fd)

    def test_status_shows_a_command_that_is_not_utf8(self):
        d = tempfile.mkdtemp()
        fd = lg.try_slot(d, "demo", {"pid": 7, "project": "p", "cmd": "convert caf\udce9.mp4"})  # as Python reads the byte E9
        try:
            r = run("status", env={"LOAD_GATE_DIR": d, "PYTHONIOENCODING": "utf-8"})
        finally:
            os.close(fd)
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("convert caf\\udce9.mp4", r.stdout)

    def test_shim_creates_executables(self):
        d = tempfile.mkdtemp()
        r = run("shim", d)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(os.access(os.path.join(d, "vitest"), os.X_OK))
        self.assertIn("load-gate run --class tests -- npm test", r.stdout)  # what the shims do not catch

    def test_shim_leaves_files_of_others_alone(self):
        d = tempfile.mkdtemp()
        own, target = os.path.join(d, "vitest"), os.path.join(d, "target")
        Path(own).write_text("#!/bin/sh\necho mine\n"); os.chmod(own, 0o644)
        Path(target).write_text("keep\n")
        os.symlink(target, os.path.join(d, "playwright"))
        os.symlink(os.path.join(d, "missing"), os.path.join(d, "lighthouse"))
        r = run("shim", d)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(Path(own).read_text(), "#!/bin/sh\necho mine\n")
        self.assertEqual(os.stat(own).st_mode & 0o777, 0o644)
        self.assertEqual(Path(target).read_text(), "keep\n")
        self.assertFalse(os.path.exists(os.path.join(d, "missing")))
        for n in ("vitest", "playwright", "lighthouse"):
            self.assertIn("skip (exists, not a shim): " + os.path.join(d, n), r.stderr)
        self.assertTrue(os.access(os.path.join(d, "chrome-headless-shell"), os.X_OK))

    def test_shim_leaves_files_that_only_look_like_ours_alone(self):
        d = tempfile.mkdtemp()
        looks = {"chrome-headless-shell": "#!/bin/bash\n# load-gate shim for chrome-headless-shell (class browser)\n",
                 "vitest": "#!/bin/sh\n# load-gate shim for vitest (class tests), with my changes\necho mine\n",
                 "playwright": "#!/bin/sh\n# load-gate shim for vitest (class tests)\n",
                 "lighthouse": "#!" + "x" * 198 + "# load-gate shim for lighthouse (class lighthouse)\necho mine\n"}
        for n, text in looks.items():
            Path(d, n).write_text(text)
        r = run("shim", d)
        self.assertEqual(r.returncode, 1, r.stderr)
        for n, text in looks.items():
            self.assertEqual(Path(d, n).read_text(), text)

    def test_shim_rewrites_its_own_files(self):
        d = tempfile.mkdtemp()
        self.assertEqual(run("shim", d).returncode, 0)
        p = Path(d, "vitest")
        new = p.read_text()
        p.write_text("\n".join(new.split("\n")[:2]) + "\nold version\n")
        r = run("shim", d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(p.read_text(), new)

    def test_shim_dir_that_is_a_file(self):
        f = os.path.join(tempfile.mkdtemp(), "file")
        Path(f).write_text("keep\n")
        for d in (f, os.path.join(f, "sub")):
            r = run("shim", d)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        self.assertEqual(Path(f).read_text(), "keep\n")

    def test_shim_line_to_copy_works_in_a_folder_with_spaces(self):
        d = os.path.join(tempfile.mkdtemp(), "my shims")
        line = run("shim", d).stdout.split("To enable: ")[1].split("  (LOAD_GATE_OFF")[0]
        r = subprocess.run(["bash", "-c", line + '; printf %s "$PATH"'], capture_output=True, text=True, env={**os.environ, "PATH": "/usr/bin:/bin:/a b"})
        self.assertEqual((r.stdout, r.stderr), (d + ":/usr/bin:/bin:/a b", ""))

    def test_state_folder_that_cannot_be_used(self):
        f = Path(tempfile.mkdtemp(), "file"); f.write_text("keep\n")
        folders = [str(f), str(f / "sub")]
        if os.geteuid() != 0:  # root can write anywhere
            locked = tempfile.mkdtemp(); os.chmod(locked, 0o500); self.addCleanup(os.chmod, locked, 0o700)
            folders += [locked, os.path.join(locked, "sub")]
        for d in folders:
            for command in (["status"], ["run", "--class", "test", "--", "echo", "ran"]):
                r = run(*command, env={"LOAD_GATE_DIR": d})
                self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr)
                self.assertRegex(r.stderr, r"\Aload-gate: cannot use %s: .+\n\Z" % re.escape(d))
        self.assertEqual(f.read_text(), "keep\n")

    def test_file_of_the_queue_that_cannot_be_used(self):
        d = Path(tempfile.mkdtemp())
        lock = d / "slots/test/0.lock"; lock.mkdir(parents=True)  # what cannot be opened, also for root
        queue = d / "queue/job"; queue.parent.mkdir(); queue.write_text("keep\n")
        cases = [(d, lock, "test"), (d, queue, "job")]
        if os.geteuid() != 0:
            other = Path(tempfile.mkdtemp(), "slots/test/0.lock")  # as after one run with sudo
            other.parent.mkdir(parents=True); other.touch(0o444)
            cases.append((other.parents[2], other, "test"))
            for name in ("queue", "queue/job", "slots", "slots/job"):
                folder = Path(tempfile.mkdtemp())
                (folder / name).mkdir(parents=True); (folder / name).chmod(0o500)
                self.addCleanup((folder / name).chmod, 0o700)
                cases.append((folder, folder / name, "job"))
        for folder, culprit, cls in cases:
            for command in (["run", "--class", cls, "--", "echo", "ran"], ["status"]):
                if command[0] == "status" and cls == "job":
                    continue  # status only looks at the classes that have slots
                r = run(*command, env={"LOAD_GATE_DIR": str(folder)})
                self.assertEqual((r.returncode, r.stdout.count("ran")), (2, 0), r.stderr)
                self.assertRegex(r.stderr, r"\Aload-gate: cannot use %s: .+\n\Z" % re.escape(str(culprit)))
        self.assertEqual(queue.read_text(), "keep\n")

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_shim_that_cannot_be_written(self):
        for mode in (0o555, 0o600):
            d = tempfile.mkdtemp()
            os.chmod(d, mode)
            self.addCleanup(os.chmod, d, 0o700)
            r = run("shim", d)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)

    def test_shim_cut_short_keeps_the_old_one(self):
        d = tempfile.mkdtemp()
        self.assertEqual(run("shim", d).returncode, 0)
        before = {p.name: p.read_text() for p in Path(d).iterdir()}
        r = subprocess.run([sys.executable, str(BIN / "load-gate"), "shim", d], capture_output=True, text=True, timeout=60,
                           preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (10, 10)))  # as a full disk
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertRegex(r.stderr, r"\Ashim: cannot write .*: File too large\n\Z")
        self.assertEqual({p.name: p.read_text() for p in Path(d).iterdir()}, before)

    def test_shim_stopped_with_ctrl_c_leaves_no_temporary_file(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(os, "replace", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            load("load-gate").main(["shim", d])
        self.assertEqual(os.listdir(d), [])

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


class CtrlC(unittest.TestCase):
    CHILD = """import os, signal, sys, time
n = [0]
def f(*a): n[0] += 1
signal.signal(signal.SIGINT, f)
if "own-session" in sys.argv: os.setsid()
print("READY", flush=True)
t = time.time()
while time.time() - t < 2: time.sleep(0.05)
print("SIGINT=%d" % n[0], flush=True)
"""

    def command(self, *args):
        env = {**os.environ, "LOAD_GATE_DIR": tempfile.mkdtemp()}; env.pop("LOAD_GATE_ACTIVE", None)
        return [sys.executable, str(BIN / "load-gate"), "run", "--class", "demo", "--no-gate", "--", sys.executable, "-c", self.CHILD, *args], env

    def in_terminal(self, *args):
        """Press Ctrl-C once in a terminal of its own; returns what was printed."""
        argv, env = self.command(*args)
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe(argv[0], argv, env)
        out, limit, pressed = b"", time.time() + 20, False
        while time.time() < limit and b"SIGINT=" not in out:
            if select.select([fd], [], [], 0.1)[0]:
                try: out += os.read(fd, 4096)
                except OSError: break
            if b"READY" in out and not pressed:
                time.sleep(0.3); os.write(fd, b"\x03"); pressed = True
        os.close(fd); os.waitpid(pid, 0)
        return out

    def test_one_ctrl_c_reaches_the_command_once(self):  # a second one makes test runners skip their cleanup
        self.assertIn(b"SIGINT=1", self.in_terminal())

    def test_a_command_in_its_own_session_still_gets_it(self):  # the terminal does not reach it
        self.assertIn(b"SIGINT=1", self.in_terminal("own-session"))

    def test_without_a_terminal_it_is_passed_on(self):
        argv, env = self.command()
        p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, start_new_session=True)
        self.assertEqual(p.stdout.readline(), b"READY\n"); time.sleep(0.2)
        p.send_signal(signal.SIGINT)
        self.assertIn(b"SIGINT=1", p.communicate(timeout=20)[0])


class Orphans(unittest.TestCase):
    def main_with_env(self, argv, **env):
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                orph.main(argv)
        return cm.exception.code

    def test_bad_age_env_is_a_usage_error_not_a_traceback(self):
        self.assertEqual(self.main_with_env([], ORPHAN_AGE_MIN="abc"), 2)
        self.assertEqual(self.main_with_env([], ORPHAN_AGE_MIN="-5"), 2)

    def test_empty_names_or_exclusions_mean_the_default(self):
        with mock.patch.dict(os.environ, ORPHAN_NAMES="", ORPHAN_EXCLUDE=""):
            self.assertEqual(len(self.classify(self.P)), 1)
            self.assertEqual(self.classify({**self.P, "cmd": "node docker-proxy"}), [])
            self.assertEqual(self.classify({**self.P, "comm": "vim"}), [])

    def test_exclusion_that_is_broken_or_matches_everything_is_a_usage_error(self):
        with mock.patch.object(orph, "list_processes", return_value=[]), mock.patch.object(orph, "launchd_pids", return_value=set()):
            for bad in ("(", "docker|", "|docker", "a||b", "docker|$", ".*", ".", "(docker|)", "(|docker)", "(.*)", "x*", r"\S", r"\W"):
                with self.subTest(bad): self.assertEqual(self.main_with_env([], ORPHAN_AGE_MIN="30", ORPHAN_EXCLUDE=bad), 2)
            for good in ("docker", "", "docker|^$",  # ^$: a process whose folder cannot be read
                         "^(?!.*miproy)", "^[^/]",  # list only my project; only what was started with a full path
                         "[^ -~]", r"[^\w/ .-]",  # only what has a letter outside ASCII; only what has an unusual character
                         "[|]", "[||]", r"a\|", "x(a|)", "(a||b)c"):  # a literal |, or an empty option inside a group
                with self.subTest(good), mock.patch.dict(os.environ, ORPHAN_AGE_MIN="30", ORPHAN_EXCLUDE=good), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(orph.main([]), 0)

    def test_bad_age_env_does_not_break_help(self):
        self.assertEqual(self.main_with_env(["--help"], ORPHAN_AGE_MIN="abc"), 0)

    def test_help_names_the_variables_and_the_default_age(self):
        out = subprocess.run([sys.executable, str(BIN / "orphan-scan"), "--help"], capture_output=True, text=True, timeout=60).stdout
        self.assertIn("ORPHAN_NAMES", out); self.assertIn("or 30)", " ".join(out.split())); self.assertNotIn("prefix", out)

    def test_bad_kill_wait_env_is_a_usage_error(self):
        # mocked so a regression in the validation can never reach real processes
        with mock.patch.object(orph, "list_processes", return_value=[]) as lp, \
             mock.patch.object(orph, "launchd_pids", return_value=set()), \
             mock.patch.object(orph, "apply") as ap, tempfile.NamedTemporaryFile("w") as lst:
            lst.write("[]"); lst.flush()  # a good list: without one, --apply is a usage error anyway
            for bad in ("soon", "-1", "inf", "nan"):
                self.assertEqual(self.main_with_env(["--apply", "--list", lst.name], ORPHAN_AGE_MIN="30", ORPHAN_KILL_WAIT=bad), 2, bad)
            lp.assert_not_called()
            ap.assert_not_called()

    P = {"uid": os.getuid(), "pid": 10, "ppid": 1, "tty": "??", "age": 7200, "rss_mb": 100.0, "cpu": 0.0, "comm": "node", "cmd": "node server.js"}

    def classify(self, p, **kw):
        base = dict(cwd_fn=lambda pid: "/work/app", service_fn=lambda pid: False, cmd_fn=lambda p: p["cmd"], me=999)
        base.update(kw)
        with mock.patch.object(orph, "own_name", return_value=p["comm"]):
            return orph.classify([p], **base)

    def test_old_parentless_node_is_candidate(self):
        self.assertEqual(len(self.classify(self.P)), 1)

    def test_young_process_skipped(self):
        self.assertEqual(self.classify({**self.P, "age": 60}), [])

    def test_the_exact_age_is_enough(self):
        self.assertEqual([len(self.classify({**self.P, "age": age}, age_min=10)) for age in (599, 600)], [0, 1])

    def test_age_in_days_from_one_day_on(self):
        self.assertEqual([orph.fmt_age(s) for s in (0, 86399, 86400, 86400 + 5 * 3600)], ["0h00m", "23h59m", "1d00h", "1d05h"])

    def test_log_without_orphan_log_goes_to_the_state_folder(self):
        with mock.patch.dict(os.environ, {"HOME": "/h", "ORPHAN_LOG": ""}):
            self.assertEqual(orph.log_path(), "/h/.local/state/orphan-scan/log.tsv")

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
        with mock.patch.object(orph, "in_systemd_service", return_value=True):
            self.assertEqual(self.classify(self.P), [])

    def test_in_systemd_service_reads_the_cgroup(self):
        for text, service in (("0::/system.slice/x.service\n", True), ("0::/user.slice/session-1.scope\n", False)):
            with mock.patch("builtins.open", mock.mock_open(read_data=text)) as op:
                self.assertIs(orph.in_systemd_service(1), service, text)
            op.assert_called_once_with("/proc/1/cgroup")

    def test_in_systemd_service_is_false_for_missing_pid(self):
        self.assertFalse(orph.in_systemd_service(2 ** 22 + 99))

    def test_never_lists_itself(self):
        self.assertEqual(self.classify(self.P, me=10), [])

    def test_parse_etime(self):
        self.assertEqual(orph.parse_etime("1-02:03:04"), 86400 + 7384)
        self.assertEqual(orph.parse_etime("05:10"), 310)

    def scan(self, argv, children, terminal=False):
        """Run main() seeing only processes started by the test; returns (exit code, output)."""
        procs = [{**self.P, "pid": c.pid, "cmd": "node child-%d" % c.pid} for c in children]
        out, env = io.StringIO(), {"ORPHAN_LOG": os.path.join(tempfile.mkdtemp(), "l.tsv"), "ORPHAN_KILL_WAIT": "2", "ORPHAN_AGE_MIN": "30"}
        with mock.patch.object(orph, "list_processes", return_value=procs), \
             mock.patch.object(orph, "launchd_pids", return_value=set()), \
             mock.patch.object(orph, "in_systemd_service", return_value=False), \
             mock.patch.object(orph, "own_name", return_value="node"), \
             mock.patch.object(orph.sys, "stdin", mock.Mock(isatty=lambda: terminal)), \
             mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = orph.main(argv)
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue()

    def child(self):
        c = subprocess.Popen(["sleep", "120"], env={"PATH": os.environ["PATH"]})
        self.addCleanup(c.wait); self.addCleanup(c.kill)
        return c

    def test_apply_in_a_terminal_does_not_end_what_nobody_reviewed(self):
        seen, unseen = self.child(), self.child()
        self.assertEqual(self.scan([], [seen], terminal=True)[0], 0)
        rc, out = self.scan(["--apply"], [seen, unseen], terminal=True)
        self.assertIsNone(unseen.poll(), "ended a process that was not in the reviewed list")
        self.assertIsNone(seen.poll()); self.assertEqual(rc, 2); self.assertIn("--list", out)

    def test_apply_without_a_list_never_ends_anything(self):
        for terminal in (True, False):
            c = self.child()
            rc, out = self.scan(["--apply"], [c], terminal=terminal)
            time.sleep(0.2)
            self.assertIsNone(c.poll(), "ended a process that was not in a list")
            self.assertEqual(rc, 2, out); self.assertIn("--list", out)

    def test_apply_right_after_the_list_works_without_a_terminal(self):
        c = self.child(); lst = os.path.join(tempfile.mkdtemp(), "orphans.json")
        Path(lst).write_text("old"); os.chmod(lst, 0o644)
        self.assertEqual(self.scan(["--list", lst], [c])[0], 0)
        self.assertEqual(os.stat(lst).st_mode & 0o777, 0o600)
        rc, out = self.scan(["--apply", "--list", lst], [c])
        self.assertEqual(rc, 0, out); self.assertEqual(c.wait(5), -15)

    def test_list_to_a_pipe_works_and_leaves_its_permissions_alone(self):
        r, w = os.pipe()
        try:
            try: os.fchmod(w, 0o640)  # macOS does not allow it on a pipe
            except OSError: pass
            before = os.fstat(r).st_mode
            p = subprocess.run([sys.executable, str(BIN / "orphan-scan"), "--list", "/dev/stdout"], stdout=w, stderr=subprocess.PIPE,
                               text=True, timeout=60, env=dict(os.environ, PATH=fake_tools()))
            self.assertEqual(p.returncode, 0, p.stderr); self.assertEqual(os.fstat(r).st_mode, before)
            self.assertTrue(os.read(r, 65536).startswith(b"[]"))
        finally:
            os.close(r); os.close(w)

    def test_an_empty_list_name_is_an_error(self):  # an unset variable in a script gives an empty one
        c = self.child()
        for argv in (["--apply", "--list", ""], ["--list", ""]):
            rc, out = self.scan(argv, [c]); time.sleep(0.2)
            self.assertIsNone(c.poll(), "ended a process that was not in a list"); self.assertEqual(rc, 2, out)

    def test_a_list_does_not_survive_a_change_of_parent(self):
        c = self.child(); lst = os.path.join(tempfile.mkdtemp(), "orphans.json")
        self.assertEqual(self.scan(["--list", lst], [c])[0], 0)
        rows = json.loads(Path(lst).read_text())
        parts = rows[0]["id"].split(" "); parts[parts.index(str(os.getpid()))] = "1"  # on macOS the parent comes first
        rows[0]["id"] = " ".join(parts); Path(lst).write_text(json.dumps(rows))
        rc, out = self.scan(["--apply", "--list", lst], [c]); time.sleep(0.2)
        self.assertEqual(rc, 0); self.assertIsNone(c.poll()); self.assertIn("skipped %d" % c.pid, out); self.assertIn("--age-min", out)

    def test_name_is_not_cut_when_the_path_is_long(self):
        path = "/Volumes/A-Long-Disk-Name/tools/bin/node"
        with mock.patch.object(orph.subprocess, "run", side_effect=fake_ps({"pid": 10, "comm": path, "command": path + " --serve"})):
            self.assertEqual([p["comm"] for p in orph.list_processes()], ["node"])

    def test_apply_with_a_list_only_ends_the_same_processes(self):
        seen, unseen, removed, reused = (self.child() for _ in range(4))
        lst = os.path.join(tempfile.mkdtemp(), "orphans.json")
        rc, out = self.scan(["--list", lst], [seen, removed, reused], terminal=True)
        self.assertEqual(rc, 0, out)
        rows = [r for r in json.loads(Path(lst).read_text()) if r["pid"] != removed.pid]
        for r in rows:
            if r["pid"] == reused.pid: r["id"] = "an earlier start " + r["id"]
        Path(lst).write_text(json.dumps(rows))
        rc, out = self.scan(["--apply", "--list", lst], [seen, unseen, removed, reused], terminal=True)
        self.assertEqual(rc, 0, out); self.assertEqual(seen.wait(5), -15)
        for c in (unseen, removed, reused): self.assertIsNone(c.poll(), out)
        self.assertIn("skipped %d" % reused.pid, out)

    def test_apply_without_permission_is_reported_and_exits_1(self):
        c = self.child(); lst = os.path.join(tempfile.mkdtemp(), "orphans.json")
        self.assertEqual(self.scan(["--list", lst], [c])[0], 0)
        with mock.patch.object(orph.os, "kill", side_effect=PermissionError):  # no signal reaches any process
            rc, out = self.scan(["--apply", "--list", lst], [c])
        self.assertEqual(rc, 1, out); self.assertIn("not ended, no permission: %d" % c.pid, out)

    def test_identity_tells_two_runs_of_the_same_command_apart(self):
        a = self.child(); first = orph.identity(a.pid)
        self.assertEqual(orph.identity(a.pid), first); self.assertIn("sleep 120", first)
        time.sleep(1.1)  # ps on macOS gives the start time in seconds
        self.assertNotEqual(orph.identity(self.child().pid), first)
        a.kill(); limit = time.time() + 5
        while orph.identity(a.pid) and time.time() < limit: time.sleep(0.05)  # finished, but not collected: a zombie
        self.assertEqual(orph.identity(a.pid), "")

    def test_apply_checks_again_right_before_each_signal(self):
        c = self.child(); p = {**self.P, "pid": c.pid, "id": orph.identity(c.pid)}
        log = os.path.join(tempfile.mkdtemp(), "l.tsv")
        with mock.patch.object(orph, "list_processes", return_value=[p]), mock.patch.object(orph, "identity", return_value="another process"):
            orph.apply([(p, "x")], wait=0, log=log)
        self.assertIsNone(c.poll()); self.assertIn("skipped", Path(log).read_text())
        with mock.patch.object(orph, "list_processes", return_value=[p]), mock.patch.object(orph.os, "kill") as kill, \
             mock.patch.object(orph, "identity", side_effect=[p["id"], "another process"]):
            orph.apply([(p, "x")], wait=0, log=log)
        self.assertNotIn(mock.call(c.pid, orph.signal.SIGKILL), kill.mock_calls); self.assertIn("not forced", Path(log).read_text())

    def test_apply_spares_what_a_new_listing_shows_changed_or_gone(self):
        # the last look at the process still says it is the same: the listing alone has to stop it
        c = self.child(); p = {**self.P, "pid": c.pid, "id": "same"}; log = os.path.join(tempfile.mkdtemp(), "l.tsv")
        for now in ([], [{**p, "cmd": "docker-proxy"}], [{**p, "ppid": 500}]):
            with self.subTest(now=now), mock.patch.object(orph, "list_processes", return_value=now), \
                 mock.patch.object(orph, "identity", return_value="same"), mock.patch.object(orph.os, "kill") as kill:
                orph.apply([(p, "x")], wait=0, log=log)
                kill.assert_not_called()

    def test_apply_ends_a_process_that_changes_its_command_while_it_closes(self):
        ready = os.path.join(tempfile.mkdtemp(), "ready")
        code = ("import os, signal, sys, time\n"
                "if sys.argv[1] == 'closing': signal.signal(15, signal.SIG_IGN)\n"
                "else: signal.signal(15, lambda *a: os.execv(sys.executable, [sys.executable, '-c', CODE, 'closing']))\n"
                "open(%r, 'a').write('x')\ntime.sleep(60)\n" % ready)
        c = subprocess.Popen([sys.executable, "-c", "CODE = %r\nexec(CODE)" % code, "working"]); self.addCleanup(c.wait); self.addCleanup(c.kill)
        limit = time.time() + 10
        while not os.path.exists(ready) and time.time() < limit: time.sleep(0.05)
        p = {**self.P, "pid": c.pid, "id": orph.identity(c.pid)}; log = os.path.join(tempfile.mkdtemp(), "l.tsv")
        with mock.patch.object(orph, "list_processes", return_value=[p]):
            orph.apply([(p, "x")], wait=2, log=log)
        self.assertEqual(Path(ready).read_text(), "xx")  # it did change its command
        try: rc = c.wait(3)
        except subprocess.TimeoutExpired: rc = "still running"
        self.assertEqual(rc, -9, Path(log).read_text()); self.assertIn("forced", Path(log).read_text())

    def test_apply_says_what_it_could_not_end_and_exits_1(self):
        c = self.child(); lst = os.path.join(tempfile.mkdtemp(), "orphans.json")
        self.assertEqual(self.scan(["--list", lst], [c])[0], 0)
        with mock.patch.object(orph.os, "kill"):  # no signal reaches it
            rc, out = self.scan(["--apply", "--list", lst], [c])
        self.assertEqual(rc, 1, out); self.assertIn("not ended, still running: %d" % c.pid, out)
        same = orph.identity(c.pid)
        with mock.patch.object(orph, "identity", side_effect=[same, same + " changed"]):  # between the list and the signal
            rc, out = self.scan(["--apply", "--list", lst], [c])
        self.assertEqual(rc, 1, out); self.assertIn("not ended, changed its command: %d" % c.pid, out); self.assertIsNone(c.poll())

    def test_a_list_that_cannot_be_used_is_an_error(self):
        c = self.child(); d = tempfile.mkdtemp(); bad = os.path.join(d, "bad.json")
        for text in (None, "{", "{}", "[1]", '[{"pid": %d}]' % c.pid, '[{"pid": %d, "id": ""}]' % c.pid):
            if text is not None: Path(bad).write_text(text)
            self.assertEqual(self.scan(["--apply", "--list", bad], [c])[0], 2, text); self.assertIsNone(c.poll())
        self.assertEqual(self.scan(["--list", os.path.join(d, "no", "x.json")], [c])[0], 2)

    def test_cli_dry_run_exits_zero(self):
        r = subprocess.run([sys.executable, str(BIN / "orphan-scan")], capture_output=True, text=True, timeout=60, env=dict(os.environ, PATH=fake_tools()))
        self.assertEqual(r.returncode, 0); self.assertIn("dry run", r.stdout)

    def test_apply_skips_changed_process_and_logs(self):
        log = os.path.join(tempfile.mkdtemp(), "l.tsv")
        gone = ({**self.P, "pid": 2 ** 22 + 12345}, "x")
        with mock.patch.object(orph, "list_processes", return_value=[]), mock.patch.object(orph.os, "kill") as kill:  # never the real list, never a signal
            orph.apply([gone], wait=0, log=log)
        kill.assert_not_called()
        self.assertIn("skipped", Path(log).read_text())

    def test_apply_with_bare_log_filename_does_not_crash(self):
        # ORPHAN_LOG may be a bare file name with no directory component;
        # os.makedirs("") must not raise a FileNotFoundError traceback.
        d = tempfile.mkdtemp()
        orig = os.getcwd()
        try:
            os.chdir(d)
            with mock.patch.object(orph, "list_processes", return_value=[]), mock.patch.object(orph.os, "kill") as kill:  # never the real list, never a signal
                log = orph.apply([({**self.P, "pid": 2 ** 22 + 9999}, "x")], wait=0, log="plain.tsv")
            self.assertTrue(os.path.exists(log))
        finally:
            os.chdir(orig)
            shutil.rmtree(d, ignore_errors=True)


class NotUtf8(unittest.TestCase):
    def test_bytes_that_are_not_utf8_hide_no_process_and_lift_no_protection(self):
        path = fake_tools(ps=r"""case "$*" in
*eww*) printf 'node caf\351.mp4 XPC_SERVICE_NAME=com.example.job\n' ;;
*pid=,comm=) printf '4242 node\n' ;;
*) printf '501 4242 1 ?? 05:00:00 1024 0.0 node caf\351.mp4\n' ;;
esac""", lsof=r"printf 'p4242\nn/srv/docker/caf\351\n'", launchctl=r"printf 'PID\tStatus\tLabel\n77\t0\tcaf\351\n'")
        with mock.patch.dict(os.environ, PATH=path):
            with self.subTest("listing"): self.assertEqual([p["pid"] for p in orph.list_processes()], [4242])
            with self.subTest("service"): self.assertTrue(orph.is_service_env(4242))
            with self.subTest("folder"): self.assertIn("docker", orph.cwd_of(2 ** 22 + 4242))  # no such pid in /proc
            with self.subTest("launchd"): self.assertEqual(orph.launchd_pids(), {77})


class LongNames(unittest.TestCase):
    """Linux keeps 15 characters of a name, so chrome-headless-shell is read as chrome-headless."""
    CHROME = "/opt/chrome-headless-shell --headless"
    ROWS = {1: ("chrome-headless-shell", CHROME), 2: ("chrome-headless-shell", CHROME + " --user-data-dir=/srv/docker/x"),
            3: ("chrome-headless-shell", CHROME), 4: ("chrome-headless-shell", CHROME), 5: ("chrome-headless-shell", CHROME), 6: ("chrome-headless-shell", CHROME),
            7: ("chrome-headless-other", "/opt/chrome-headless-other"), 8: ("python-projects-server", "/opt/python-projects-server"),
            9: ("postgres-exporter-x", "/opt/postgres-exporter-x node"), 10: ("vim", "vim chrome-headless-shell")}

    def found(self, names=None):
        rows = [{"uid": os.getuid(), "pid": pid, "comm": name[:15], "command": cmd} for pid, (name, cmd) in self.ROWS.items()]
        with mock.patch.object(orph.subprocess, "run", side_effect=fake_ps(*rows)):
            procs = orph.list_processes()
        with mock.patch.object(orph, "in_systemd_service", side_effect=lambda pid: pid == 5), \
             mock.patch.object(orph, "own_name", side_effect=lambda pid: self.ROWS[pid][0]):
            return [p["pid"] for p, _ in orph.classify(procs, launchd={3}, service_fn=lambda pid: pid == 4, names=names,
                                                       cwd_fn=lambda pid: "/srv/postgres" if pid == 6 else "/work", cmd_fn=lambda p: p["cmd"], me=999)]

    def test_a_long_name_is_found_and_every_protection_still_applies(self):
        with mock.patch.dict(os.environ):
            for k in ("ORPHAN_NAMES", "ORPHAN_EXCLUDE"): os.environ.pop(k, None)
            self.assertEqual(self.found(), [1])  # the others: excluded command, launchd, service, systemd, excluded folder, other names

    def test_a_name_written_already_cut_still_works(self):
        self.assertEqual(self.found(["chrome-headless"]), [1, 7])


class Doubts(unittest.TestCase):
    """When the name, the folder or the service of a process is not certain, it is not listed, and the output says so.
    ps, lsof and launchctl are fake here. The only real processes are children of the test, and nothing is ever applied."""

    def scan(self, rows, own="node", exclude="protected", names="", **tools):
        """Run main() over rows of (pid, comm, command) with fake tools; returns (pids listed, stderr)."""
        listing = lambda f: "".join("printf '%%s\\n' '%s'\n" % f(*r) for r in rows)
        bodies = {"ps": 'case "$*" in\n*eww*) %s ;;\n*lstart*|*ppid=,command=*) echo S 1 5 x ;;\n*pid=,comm=) %s ;;\n*) %s ;;\nesac' % (
                      tools.pop("eww", "echo XPC_SERVICE_NAME=0"), listing(lambda p, c, _: "%d %s" % (p, c)),
                      listing(lambda p, c, cmd: "%d %d 1 ?? 05:00:00 1024 0.0 %s" % (os.getuid(), p, cmd))),
                  "lsof": "echo n/work", "launchctl": "echo PID"}
        bodies.update(tools)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, PATH=fake_tools(**bodies), ORPHAN_EXCLUDE=exclude, ORPHAN_AGE_MIN="30", ORPHAN_NAMES=names), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(orph, "own_name", return_value=own):
            self.assertEqual(orph.main([]), 0)
        return [int(l.split()[0]) for l in out.getvalue().splitlines() if l.split()[0].isdigit()], err.getvalue()

    PID = 2 ** 22 + 100  # no system gives this pid: /proc has nothing about it
    NODE = [(PID, "node", "node server.js")]

    def test_a_folder_that_cannot_be_read_is_a_doubt(self):
        for what, lsof in (("fails", "exit 1"), ("says nothing", ":"), ("gives no path", "echo n"), ("is not allowed", "echo 'n/proc/10/cwd (readlink: Permission denied)'")):
            with self.subTest(what):
                found, err = self.scan(self.NODE, lsof=lsof)
                self.assertEqual(found, []); self.assertIn("folder", err); self.assertIn(str(self.PID), err)
        self.assertEqual(self.scan(self.NODE), ([self.PID], ""))
        self.assertEqual(self.scan(self.NODE, lsof="echo n/srv/protected"), ([], ""))  # excluded: not a doubt
        self.assertEqual(self.scan([(self.PID, "node", "node protected.js")], lsof="exit 1"), ([], ""))

    def test_a_folder_that_takes_too_long_is_a_doubt(self):
        with mock.patch.object(orph.subprocess, "run", side_effect=subprocess.TimeoutExpired("lsof", 10)):
            self.assertEqual(orph.cwd_of(self.PID), "")

    def test_a_folder_that_was_deleted_is_still_excluded_by_its_name(self):
        self.assertEqual(self.scan(self.NODE, exclude="/protected$", lsof="echo 'n/srv/protected (deleted)'"), ([], ""))
        self.assertEqual(self.scan(self.NODE, exclude="/protected$", lsof="echo 'n/srv/other (deleted)'")[0], [self.PID])

    def test_an_accent_is_the_same_in_one_character_or_in_two(self):
        one, two = "ma\u00f1ana", "man\u0303ana"
        for exclude, seen in ((one, two), (two, one)):
            with self.subTest(ascii(exclude)):
                self.assertEqual(self.scan(self.NODE, exclude=exclude, lsof="echo 'n/srv/%s'" % seen), ([], ""))
                self.assertEqual(self.scan([(self.PID, "node", "node %s.js" % seen)], exclude=exclude), ([], ""))

    def test_lsof_is_found_with_the_path_of_cron(self):
        """cron on macOS uses PATH=/usr/bin:/bin, and lsof is in /usr/sbin. Without /proc here, so that it can also fail on Linux."""
        with mock.patch.object(orph.os, "readlink", side_effect=OSError), mock.patch.object(orph.shutil, "which", return_value=None), \
             mock.patch.object(orph.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "p1\nn/work\n", "")) as ran:
            self.assertEqual(orph.cwd_of(self.PID), "/work")
        self.assertEqual(ran.call_args[0][0][0], "/usr/sbin/lsof")

    def test_the_folder_of_a_real_process_is_read_with_the_path_of_cron(self):
        """With the real lsof on macOS. Linux reads /proc, so there it says nothing about lsof."""
        d = os.path.realpath(tempfile.mkdtemp())
        c = subprocess.Popen(["sleep", "60"], cwd=d); self.addCleanup(c.wait); self.addCleanup(c.kill)
        if not (os.path.isdir("/proc/self") or os.path.exists("/usr/sbin/lsof")): self.skipTest("needs /proc or lsof")
        with mock.patch.dict(os.environ, PATH="/usr/bin:/bin"):
            self.assertEqual(orph.cwd_of(c.pid), d)

    def test_a_title_that_only_mentions_a_name_is_not_that_name(self):
        for title in ("supervisor of /srv/bin/node", "worker for /srv/python", "transcode with /usr/bin/ffmpeg", "tail -f /var/log/node"):
            for own in ("perl", "node", ""):
                with self.subTest(title, own=own): self.assertEqual(self.scan([(self.PID, title, title)], own=own)[0], [])

    def test_a_name_that_the_program_file_does_not_confirm_is_a_doubt(self):
        for title in ("node (vitest 1)", "/tmp/node things/tool", "/usr/bin/supervisor of /srv/bin/node", "/opt/homebrew/bin/node", "/opt/my tools/bin/node"):
            for own in ("perl", ""):
                with self.subTest(title, own=own):
                    found, err = self.scan([(self.PID, title, title + " x.js")], own=own)
                    self.assertEqual(found, []); self.assertIn("name", err); self.assertIn(str(self.PID), err)

    def test_a_name_that_the_program_file_confirms_is_listed(self):
        for title, own in (("node (vitest 1)", "node"), ("/opt/homebrew/bin/node", "node"), ("/opt/my tools/bin/node", "node"), ("/opt/homebrew/bin/python3.12", "Python"),
                           ("/opt/x/chrome-headless-shell", "chrome-headless-shell"), ("node", "node"), ("node", "node22"),
                           ("python", "Python"), ("python3", "python3.12"), ("/usr/bin/ffmpeg", "ffmpeg")):
            with self.subTest(title): self.assertEqual(self.scan([(self.PID, title, title + " x")], own=own), ([self.PID], ""))

    def test_an_empty_entry_in_the_names_matches_nothing(self):
        for names in ("node,", ",node", "node, ,ffmpeg"):
            for title in ("2.1.0", "/Users/a/.local/share/tool/versions/2.1.0"):
                with self.subTest(names, title=title): self.assertEqual(self.scan([(self.PID, title, title + " x")], own="2.1.0", names=names), ([], ""))
            self.assertEqual(self.scan(self.NODE, names=names)[0], [self.PID])

    def test_a_long_name_that_macos_cuts_is_read_whole(self):
        """ps gives 16 characters there: chrome-headless-shell and chrome-headless-other look the same."""
        for path, own, listed in (("/x/chrome-headless-shell", "chrome-headless-shell", True), ("/x/chrome-headless-other", "chrome-headless-other", False),
                                  ("", "", False), ("/x/exactly-16-chars", "exactly-16-chars", False)):
            def fake(argv, **kw):
                out = (os.path.basename(path)[:16] or "chrome-headless-") + "\n" if argv[-1] == "ucomm=" else "p10\nftxt\nn%s\nftxt\nn/usr/lib/dyld\n" % path if path else ""
                return subprocess.CompletedProcess(argv, 0, out, "")
            with self.subTest(path), mock.patch.object(orph.os.path, "isdir", return_value=False), mock.patch.object(orph.subprocess, "run", side_effect=fake):
                self.assertEqual(orph.own_name(self.PID), own)
                title = "/a link/chrome-headless-shell"  # a link gives any program this title
                p = {"pid": self.PID, "comm": os.path.basename(title), "title": title, "cmd": title}
                self.assertEqual(orph.is_named(p, ["chrome-headless-shell"]), True if listed else None)

    def test_a_short_name_is_checked_too(self):
        """A shell script called ffmpeg, a title of just "node", or one that ends in /node."""
        for title, own in (("ffmpeg", "bash"), ("python", "bash"), ("node", "perl"), ("cache:/srv/node", "redis-server"), ("node", ""), ("/bin/node", "")):
            with self.subTest(title, own=own):
                found, err = self.scan([(self.PID, title, title + " x")], own=own)
                self.assertEqual(found, []); self.assertIn("name", err); self.assertIn(str(self.PID), err)

    def test_a_name_cut_by_linux_needs_the_program_file_too(self):
        row = [(self.PID, "chrome-headless", "/opt/chrome-headless-shell --x")]
        self.assertEqual(self.scan(row, own="chrome-headless-shell"), ([self.PID], ""))
        for own in ("perl", ""):
            with self.subTest(own=own):
                found, err = self.scan(row, own=own); self.assertEqual(found, []); self.assertIn("name", err)

    def test_the_folder_of_the_program_may_have_spaces(self):
        """ps joins the arguments with spaces. /proc/PID/cmdline keeps them apart, but Chrome writes its whole command as the first one."""
        for title, name in (("MainThread", "node"), ("node-MainThread", "node"), ("chrome-headless", "chrome-headless-shell")):
            p = {"pid": self.PID, "comm": title, "title": title, "cmd": "/opt/my tools/%s x.js" % name}
            raw = b"/opt/my tools/%s\0x.js\0" % name.encode()
            with self.subTest(title), mock.patch("builtins.open", mock.mock_open(read_data=raw)), mock.patch.object(orph, "own_name", return_value=name):
                self.assertIs(orph.is_named(p, [name]), True)
        for folder in ("/opt/chrome", "/opt/my tools"):
            cmd = folder + "/chrome-headless-shell --type=renderer /x"
            for own, found in (("chrome-headless-shell", True), ("perl", None if folder == "/opt/chrome" else False)):
                with self.subTest(cmd, own=own), mock.patch("builtins.open", mock.mock_open(read_data=cmd.encode())), mock.patch.object(orph, "own_name", return_value=own):
                    self.assertIs(orph.is_named({"pid": self.PID, "comm": "chrome-headless", "title": "chrome-headless", "cmd": cmd}, ["chrome-headless-shell"]), found)

    def test_the_program_file_that_cannot_be_read_gives_no_name(self):
        for fail in (subprocess.TimeoutExpired("ps", 10), OSError()):
            with mock.patch.object(orph.subprocess, "run", side_effect=fail): self.assertEqual(orph.own_name(self.PID), "")

    def test_a_service_that_cannot_be_ruled_out_is_a_doubt(self):
        for what, tools in (("ps fails", {"eww": "exit 1"}), ("launchctl fails", {"launchctl": "exit 1"})):
            with self.subTest(what):
                found, err = self.scan(self.NODE, **tools)
                self.assertEqual(found, []); self.assertIn("service", err)
        for name in ("is_service_env", "launchd_pids"):
            with self.subTest(name), mock.patch.object(orph.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 10)):
                self.assertIsNone(getattr(orph, name)(*[self.PID][:name == "is_service_env"]))
        with mock.patch.object(orph.subprocess, "run", side_effect=FileNotFoundError):  # Linux has no launchctl
            self.assertEqual(orph.launchd_pids(), set())

    def test_ps_is_asked_for_whole_commands_in_utf8(self):
        """Also without a language, as in cron, and with one that is not installed."""
        for env in ({"LC_ALL": ""}, {"LC_ALL": "xx_XX.UTF-8"}, {"LC_ALL": "", "LC_CTYPE": "UTF-8"}):
            with self.subTest(env), mock.patch.dict(os.environ, env), mock.patch.object(orph.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as ran:
                orph.ps_lines("pid=,command=")
                self.assertIn("-ww", ran.call_args[0][0]); self.assertIn(ran.call_args[1]["env"]["LC_ALL"], ("C.UTF-8", "en_US.UTF-8"))

    def test_an_exclusion_sees_what_ps_cannot_write(self):
        if not os.path.isdir("/proc/self"): self.skipTest("needs /proc")
        c = subprocess.Popen(["sleep", "60"], env={"PATH": os.environ["PATH"]}); self.addCleanup(c.wait); self.addCleanup(c.kill)
        c2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "pi\u00f1ata"]); self.addCleanup(c2.wait); self.addCleanup(c2.kill)
        rows = [(x.pid, "node", "node pi??ata") for x in (c, c2)]
        with mock.patch.object(orph, "in_systemd_service", return_value=False):
            self.assertEqual(self.scan(rows, exclude="pi\u00f1ata")[0], [c.pid])

    def test_a_command_that_cannot_be_read_is_a_doubt(self):
        with mock.patch("builtins.open", side_effect=PermissionError): self.assertEqual(orph.whole_command({"pid": self.PID, "cmd": "node"}), "")
        doubts = []
        with mock.patch.object(orph, "own_name", return_value="node"), mock.patch.object(orph, "in_systemd_service", return_value=False):
            self.assertEqual(orph.classify([{**Orphans.P, "title": "node"}], names=["node"], me=999, cwd_fn=lambda pid: "/", service_fn=lambda pid: False, cmd_fn=lambda p: "", doubts=doubts), [])
        self.assertIn("command", doubts[0][1])


class ExampleConfig(unittest.TestCase):
    def test_example_loads_in_sh_without_running_anything(self):
        r = subprocess.run(["/bin/sh", "-c", 'set -a; . "$1"; printf %s "$ORPHAN_EXCLUDE"', "sh",
                            str(BIN.parent / "examples" / "load-gate.example.conf")],
                           capture_output=True, text=True, env={"HOME": "/nonexistent", "PATH": "/nonexistent"}, timeout=10)
        self.assertEqual((r.stdout, r.stderr), (orph.EXCLUDE_DEFAULT, ""))

    def test_example_values_match_code_defaults(self):
        text = (BIN.parent / "examples" / "load-gate.example.conf").read_text()
        vals = {}
        for line in text.splitlines():
            line = line.split("#")[0].strip()
            if "=" in line:
                k, v = line.split("=", 1); vals[k] = v
        for cls, n in lg.CLASSES.items():
            self.assertEqual(int(vals["LOAD_GATE_SLOTS_" + cls.upper()]), n, cls)
        with mock.patch.object(lg, "env_f", side_effect=lambda name, default: default) as env_f:
            lg.gate(free=50, load=0, ncpu=4)
        self.assertEqual({k: float(vals[k]) for k in ("LOAD_GATE_MIN_FREE", "LOAD_GATE_LOAD_FACTOR")}, dict(c[0] for c in env_f.call_args_list))
        self.assertEqual(float(vals["LOAD_GATE_TIMEOUT"]), 3600)
        self.assertEqual(vals["ORPHAN_NAMES"], orph.NAMES)
        with mock.patch.dict(os.environ), mock.patch.object(orph, "list_processes", return_value=[]), mock.patch.object(orph, "launchd_pids", return_value=set()), \
             mock.patch.object(orph, "classify", return_value=[]) as classify, contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop("ORPHAN_AGE_MIN", None); os.environ.pop("ORPHAN_EXCLUDE", None); orph.main([])
        self.assertEqual(classify.call_args.kwargs["age_min"], int(vals["ORPHAN_AGE_MIN"]))



class ProcessListing(unittest.TestCase):
    def test_executable_paths_with_spaces(self):
        rows = [{"pid": pid, "comm": path, "command": path + " --serve"} for pid, path in ((10, "/opt/python projects/bin/server"), (11, "/Users/a/My Tools/bin/node"))]
        with mock.patch.object(orph.subprocess, "run", side_effect=fake_ps(*rows)):
            procs = {p["pid"]: p for p in orph.list_processes()}
        self.assertEqual(procs[10]["comm"], "server")
        self.assertEqual(procs[11]["comm"], "node")
        self.assertEqual(procs[11]["cmd"], "/Users/a/My Tools/bin/node --serve")

    def test_a_program_that_changes_its_title_is_still_found(self):
        """node and vitest workers do it: the system then shows "node (vitest 1)" as the name."""
        node = shutil.which("node")
        if not node: self.skipTest("needs node")
        for title in ("node (vitest 1)", "node /srv/app/x.js"):
            c = subprocess.Popen([node, "-e", "process.title = process.argv[1]; setTimeout(() => {}, 60000)", title])
            try:
                limit, p = time.time() + 10, {}
                only = lambda fields: orph.output(["ps", "-ww", "-p", str(c.pid), "-o", fields]).splitlines()  # this child, not the whole machine
                while time.time() < limit and not p.get("cmd", "").startswith(title):
                    with mock.patch.object(orph, "ps_lines", only): p = next(iter(orph.list_processes()), {})
                with self.subTest(title), mock.patch.object(orph, "in_systemd_service", return_value=False):  # GitHub runs its jobs inside one
                    found = orph.classify([{**p, "ppid": 1, "tty": "?", "age": 7200}], names=["node"], exclude="nothing", cwd_fn=lambda pid: "/", service_fn=lambda pid: False)
                    self.assertEqual(len(found), 1, p)
            finally:
                c.kill(); c.wait()

    def test_node_is_found_when_linux_shows_the_name_of_its_main_thread(self):
        """Linux shows the name of the main thread: "MainThread" with Node 24 and "node-MainThread" with Node 26."""
        for comm, own, found in (("MainThread", "node", True), ("node-MainThread", "node", True), ("MainThread", "python3.12", False)):
            ps = fake_ps({"pid": 10, "comm": comm, "command": "/usr/bin/node server.js"})
            with self.subTest(comm, own=own), mock.patch.object(orph.subprocess, "run", side_effect=ps), mock.patch.object(orph, "own_name", return_value=own):
                p, = orph.list_processes()
                self.assertEqual(len(orph.classify([p], names=["node"], exclude="nothing", cwd_fn=lambda pid: "/", service_fn=lambda pid: False, cmd_fn=lambda p: p["cmd"], all_users=True)), found)

    def test_a_script_that_linux_names_after_its_file_is_not_taken_for_its_interpreter(self):
        ps = fake_ps({"pid": 10, "comm": "supervisord", "command": "/v/bin/python3 /v/bin/supervisord"})
        with mock.patch.object(orph.subprocess, "run", side_effect=ps), mock.patch.object(orph, "own_name", return_value="python3.12"):
            p, = orph.list_processes()
            self.assertIs(orph.is_named(p, ["python"]), False)

    def test_a_program_whose_own_name_has_a_space_is_not_taken_for_another(self):
        ps = fake_ps({"pid": 10, "comm": "node helper", "command": "node helper --serve"})
        for own, found in (("node helper", False), ("python3.12", False), ("node", True), ("node22", True), ("", False)):  # "": it cannot be read
            with self.subTest(own), mock.patch.object(orph.subprocess, "run", side_effect=ps), mock.patch.object(orph, "own_name", return_value=own, create=True):
                p, = orph.list_processes()
                self.assertEqual(len(orph.classify([p], names=["node"], exclude="nothing", cwd_fn=lambda pid: "/", service_fn=lambda pid: False, cmd_fn=lambda p: p["cmd"], all_users=True)), found)

if __name__ == "__main__":
    unittest.main()
