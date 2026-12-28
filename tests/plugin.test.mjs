import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import plugin, { wrap } from "../plugin/load-gate-plugin.js";

test("heavy commands are wrapped in their class", () => {
  assert.match(wrap("npx playwright test"), /run --class browser -- \/bin\/bash -c/);
  assert.match(wrap("ffmpeg -i a b"), /--class render/);
  assert.match(wrap("pnpm test"), /--class tests/);
  assert.match(wrap("npx lighthouse https://example.test"), /--class lighthouse/);
});

test("light commands and empty input are left alone", () => {
  assert.equal(wrap("ls -la"), null);
  assert.equal(wrap(""), null);
  assert.equal(wrap(undefined), null);
});

test("already wrapped commands are not wrapped twice", () => {
  assert.equal(wrap("load-gate run --class tests -- pytest"), null);
});

test("a path that merely contains load-gate is still wrapped", () => {
  assert.match(wrap("cd ~/code/load-gate && npm test"), /--class tests/);
  assert.equal(wrap("'/opt/lg/load-gate' run --class tests -- pytest"), null);
});

test("quotes are escaped", () => {
  assert.ok(wrap("pytest -k 'a b'").includes("'\\''"));
});

test("off switch accepts 1/true/yes/on and leaves the gate on otherwise", () => {
  for (const v of ["1", "true", "TRUE", "yes", "on"]) {
    assert.equal(wrap("pytest", [], { LOAD_GATE_OFF: v }), null, v);
  }
  for (const v of ["0", "false", "no", "off", "", undefined, " 1 ", " true ", " no "]) {
    assert.ok(wrap("pytest", [], { LOAD_GATE_OFF: v }), v);
  }
});

test("excluded directories", () => {
  assert.equal(wrap("pytest", ["/srv/private/app"], { LOAD_GATE_EXCLUDE_DIRS: "/srv/private" }), null);
  assert.ok(wrap("pytest", ["/srv/open/app"], { LOAD_GATE_EXCLUDE_DIRS: "/srv/private" }));
});

test("excluded directory prefixes respect path boundaries", () => {
  const env = { LOAD_GATE_EXCLUDE_DIRS: "/work/app" };
  assert.equal(wrap("pytest", ["/work/app"], env), null);
  assert.equal(wrap("pytest", ["/work/app/sub"], env), null);
  assert.ok(wrap("pytest", ["/work/app2"], env));
});

test("an excluded directory may end in a slash", () => {
  const env = { LOAD_GATE_EXCLUDE_DIRS: "/work/app/" };
  assert.equal(wrap("pytest", ["/work/app"], env), null);
  assert.equal(wrap("pytest", ["/work/app/sub"], env), null);
  assert.ok(wrap("pytest", ["/work/app2"], env));
  assert.equal(wrap("pytest", ["/x"], { LOAD_GATE_EXCLUDE_DIRS: "/" }), null);
});

test("an excluded directory may start with ~", () => {
  const env = { LOAD_GATE_EXCLUDE_DIRS: "/x:~/private" };
  assert.equal(wrap("pytest", [join(homedir(), "private/app")], env), null);
  assert.ok(wrap("pytest", [join(homedir(), "open")], env));
});

test("an excluded directory may be reached through a link", () => {
  const dir = mkdtempSync(join(tmpdir(), "lg-"));
  try {
    mkdirSync(join(dir, "real/app"), { recursive: true }); symlinkSync("real", join(dir, "link"));
    assert.equal(wrap("pytest", [join(dir, "real/app")], { LOAD_GATE_EXCLUDE_DIRS: join(dir, "link") }), null);
    assert.equal(wrap("pytest", [join(dir, "link/app")], { LOAD_GATE_EXCLUDE_DIRS: join(dir, "real") }), null);
    assert.ok(wrap("pytest", [join(dir, "link")], { LOAD_GATE_EXCLUDE_DIRS: join(dir, "real/app") }));
  } finally { rmSync(dir, { recursive: true }); }
});

test("custom binary path", () => {
  assert.ok(wrap("pytest", [], { LOAD_GATE_BIN: "/opt/lg/load-gate" }).startsWith("'/opt/lg/load-gate' run"));
});

test("plugin hook rewrites the bash command in place", async () => {
  const hooks = await plugin.server({ directory: "/tmp/x" });
  const out = { args: { command: "pytest -q" } };
  await hooks["tool.execute.before"]({ tool: "bash" }, out);
  assert.match(out.args.command, /load-gate/);
  const other = { args: { command: "pytest" } };
  await hooks["tool.execute.before"]({ tool: "read" }, other);
  assert.equal(other.args.command, "pytest");
});

test("a relative workdir is read from the project folder", async () => {
  const before = (await plugin.server({ directory: "/srv/app" }))["tool.execute.before"];
  try {
    for (const excluded of ["/srv/app/private", "private", "./private/", "/x:../app/private"]) for (const [workdir, left] of [["private", true], ["./private/x", true], ["../app/private", true], ["private/..", false], ["privateer", false]]) {
      process.env.LOAD_GATE_EXCLUDE_DIRS = excluded;
      const out = { args: { command: "pytest", workdir } };
      await before({ tool: "bash" }, out);
      assert.equal(out.args.command === "pytest", left, `${workdir} with ${excluded}`);
    }
  } finally { delete process.env.LOAD_GATE_EXCLUDE_DIRS; }
});

// OpenCode 2 calls setup(ctx), and its shell tool is "shell".
test("OpenCode 2: setup wraps the same commands as server", async () => {
  const hooks = {};
  await plugin.setup({ location: { directory: "/tmp/x/sub", project: { directory: "/tmp/x", canonical: "/srv/main" } }, tool: { hook: async (name, fn) => { hooks[name] = fn; } } });
  const after = async (tool, input) => { const event = { tool, input }; await hooks["execute.before"](event); return event.input.command; };
  assert.equal(await after("shell", { command: "pytest -q" }), wrap("pytest -q"));
  assert.equal(await after("shell", { command: "ls" }), "ls");
  assert.equal(await after("read", { command: "pytest" }), "pytest");
  for (const excluded of ["/tmp/x/sub", "/tmp/x", "/srv/app"]) {
    process.env.LOAD_GATE_EXCLUDE_DIRS = excluded;
    try { assert.equal(await after("shell", { command: "pytest", workdir: "/srv/app" }), "pytest", excluded); } finally { delete process.env.LOAD_GATE_EXCLUDE_DIRS; }
  }
  // the main checkout is another folder: leaving it out does not leave out this worktree
  process.env.LOAD_GATE_EXCLUDE_DIRS = "/srv/main";
  try { assert.notEqual(await after("shell", { command: "pytest" }), "pytest"); } finally { delete process.env.LOAD_GATE_EXCLUDE_DIRS; }
});
