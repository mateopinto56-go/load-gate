English | [Español](README.es.md)

# load-gate

A global queue for heavy work, so that many automated agents or CI-like jobs sharing one machine do not saturate it. Zero dependencies.

- `bin/load-gate`: run a command inside a named **class** (`browser`, `tests`, `render`, `lighthouse`, or any name made of letters, digits, `_` and `-`). Slots are `flock` files: a command keeps its slot until it ends, even if `load-gate` itself is killed first, and the kernel frees it if both die. Waiters are served fairly: the project holding the fewest slots goes first, then the oldest. The worktrees of a git repository count as one project. A gate on load average and free memory must also be open.
- `bin/orphan-scan`: lists orphaned processes (parent PID 1, no TTY, at least 30 minutes old unless you change `--age-min`, on an allow-list of names). **Dry run by default**; `--apply` sends SIGTERM, then SIGKILL, to the processes in a list you reviewed, and logs it.
- `plugin/load-gate-plugin.js`: an [OpenCode](https://opencode.ai) plugin that wraps heavy shell commands in `load-gate` automatically.

## Try it with one command

```sh
uv run -q --script https://raw.githubusercontent.com/mateopinto56-go/load-gate/v0.5.0/bin/load-gate status
```

This prints whether the machine has room for heavy work now, and the slots in use for each class. In the recording the gate is closed because the load is above the limit. You need [uv](https://docs.astral.sh/uv/); there is nothing to clone.

![Terminal: load-gate status says the gate is closed, load 66.6 over a limit of 15.0](docs/demo.gif)

## Install

```sh
git clone https://github.com/mateopinto56-go/load-gate.git && cd load-gate
export PATH="$PWD/bin:$PATH"
```

Python 3.8+ (macOS or Linux). The plugin needs Node 20.19+ or 22.7+. Configuration: `examples/load-gate.example.conf`.

## We install it for you

Rather not set it up yourself? We can do it for you:

- put `load-gate` in front of the heavy jobs (tests, browsers, renders) on your shared machine or CI runner;
- size the class slots and the load and memory gates for your hardware, and set up `orphan-scan` starting in dry run;
- leave it tested, documented and handed over to your team.

Tell us what you run today and you get scope and timeline before any work starts: [We install it for you](https://github.com/mateopinto56-go/agent-ops-toolkit/blob/main/docs/lo-instalamos.md?utm_source=github&utm_medium=readme&utm_campaign=load-gate).

## Example

```sh
load-gate run --class tests -- npm test
load-gate status
load-gate shim ~/.load-gate-shims && export PATH=~/.load-gate-shims:$PATH
orphan-scan --list orphans.json
```

If there is no room, `load-gate run` waits and says why: at the start, when its place or the reason changes, and once a minute.

```
[load-gate] tests/api: position 1 of 1 in queue (no free slot: 2 in use, the longest for 312s by pid 4121 of web: npm test), waited 0s of 3600s
[load-gate] tests/api: got a slot after 48s
```

- `load-gate status` lists every job, running or waiting. To end one that is running, `kill PID` with the pid it shows.
- Ctrl-C leaves the queue, and the command does not run.
- `--no-gate` skips the check of load and memory and keeps the queue: `load-gate run --class tests --no-gate -- npm test`.

`orphan-scan` only lists. Open `orphans.json` and remove the processes you want to keep. Then:

```sh
orphan-scan --apply --list orphans.json
```

- It only terminates processes in that file that are still the same: same pid, start time and command.
- If a process has changed, or another one has taken its pid, it is left alone and the output says so.
- If one could not be ended (no permission, or it is still running), it says which and exits with 1.
- `--apply` on its own no longer works: without `--list` it exits with 2 and ends nothing. In cron or launchd, chain the two commands (there nobody reviews the list).

cron and launchd do not read the settings of your shell, so set `ORPHAN_EXCLUDE` and the other `ORPHAN_*` variables in the crontab or the launchd file too:

```sh
orphan-scan --list "$HOME/orphans.json" && orphan-scan --apply --list "$HOME/orphans.json"
```

- v0.1.0 missed most programs started by their full path on macOS, such as `/opt/homebrew/bin/node`, and those with a name of more than 15 characters, such as `chrome-headless-shell`, on Linux. They are listed now, so the list can be longer: read it once before you put the chained command in cron. v0.1.0 could also list a program that is not on the list of names when its path had a space: it read `/tmp/node things/tool` as `node`. Now that program is left out.
- Run from cron on macOS, v0.1.0 did not find `lsof`, so it ignored exclusions by folder. If you use v0.1.0 on macOS, update before you use `--apply`.

`shim` wraps vitest, playwright, lighthouse and chrome-headless-shell when they are called by name and found through your `PATH`. It does not catch:

- `npm test`, `npx vitest` and the like, also with pnpm and yarn, if the tool is installed in the project: they run that copy. Put `load-gate` in front: `load-gate run --class tests -- npm test`.
- A program started by its full path, as Playwright and Puppeteer do with the browser they open.

It leaves any other file with one of those names as it is and exits with 1. It does rewrite its own shims, also one you have edited below its first two lines.

Exit codes: the command's own; `2` if a file or a folder of the queue cannot be used, and one line says which (after one run with `sudo` they belong to root); `75` if the wait for a slot timed out and the command did not run (one hour by default; change it with `--timeout SECONDS` or `LOAD_GATE_TIMEOUT`, `0` waits without a limit); `127` if it could not be started. SIGINT, SIGTERM and SIGHUP are passed on to the command, except a SIGINT in the foreground of a terminal: Ctrl-C has already reached the command there. To stop it from another terminal, send SIGTERM (`kill PID`), not `kill -INT`. SIGKILL (`kill -9`) cannot be passed on: the command goes on and keeps its slot until it ends, and what it leaves running can keep it too. `load-gate status` then shows the pid of the command. If the command has ended and only what it left running keeps the slot, another process may have that pid: look at it with `ps -p PID` before you end it. Nested calls (a gated command that calls `load-gate` again) reuse the outer slot.

The OpenCode plugin works in OpenCode 1 (1.18.29 or newer) and in OpenCode 2 (tested with 2.6.7). In OpenCode 1, add `plugin/load-gate-plugin.js` to your OpenCode config. In OpenCode 2, copy that file to `~/.config/opencode/plugins/`, or to `.opencode/plugins/` in one project. Then restart OpenCode. To remove the plugin, undo that step and restart OpenCode.

OpenCode 2 works from a background service. Once it is running, it [does not get the variables of your terminal](https://opencode.ai/docs/troubleshooting): set each of these with `opencode service set env NAME VALUE`, then run `opencode service restart`. If the service is not running, `opencode run` does not read them: it takes the variables of your terminal, so define them there too. If it does not find `load-gate`, the wrapped commands fail: give its full path in `LOAD_GATE_BIN`.

The permission rules of OpenCode see the wrapped command: one that denies `git push *` does not stop `npm test && git push`.

Environment: `LOAD_GATE_BIN` (path to the executable), `LOAD_GATE_OFF` (disable the plugin and shims when the value is `1`/`true`/`yes`/`on`, case-insensitive; `0` or an empty value keeps the gate on), `LOAD_GATE_EXCLUDE_DIRS` (colon-separated prefixes that the plugin never wraps; the shims do not read it).

## Limits

- The classifier of the plugin is a regex over the command text, not a process monitor: commands launched indirectly (scripts, `make`) are not wrapped unless the tool inside is called through a shim.
- `orphan-scan` relies on `ps`, `lsof` and (macOS) `launchctl`; always review the list before `--apply`.
- A name only counts if the program file has it too: a shell script called `ffmpeg` runs as `bash`, so it is not `ffmpeg`.
- When `orphan-scan` is not sure of the name of a process, of its command, of its folder or of whether it is a service, it does not list it, and says so in the error output (`left out PID: ...`).
- By default `orphan-scan` only considers processes of **your own uid** (`--all-users` lifts that), matches names exactly or with a version suffix (`python3`, `python3.11`) and never by prefix, takes an empty `ORPHAN_NAMES` or `ORPHAN_EXCLUDE` as the default, and on Linux skips processes whose `/proc/PID/cgroup` contains `.service` (managed by systemd).

## Also in this repository

- [`rate-gate`](tools/rate-gate/README.md): run a command only if fewer than N runs were recorded in the window you give, such as the last hour.

## Tests

```sh
bash tests/run.sh
```

## License

MIT, see [LICENSE](LICENSE).
