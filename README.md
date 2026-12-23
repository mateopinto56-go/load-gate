English | [Español](README.es.md)

# load-gate

A global queue for heavy work, so that many automated agents or CI-like jobs sharing one machine do not saturate it. Zero dependencies.

- `bin/load-gate`: run a command inside a named **class** (`browser`, `tests`, `render`, `lighthouse`, or any name). Slots are `flock` files (freed by the kernel if the process dies). Waiters are served fairly: the project holding the fewest slots goes first, then the oldest. A gate on load average and free memory must also be open.
- `bin/orphan-scan`: lists orphaned processes (parent PID 1, no TTY, at least 30 minutes old unless you change `--age-min`, on an allow-list of names). **Dry run by default**; `--apply` sends SIGTERM, then SIGKILL, to the processes in a list you reviewed, and logs it.
- `plugin/load-gate-plugin.js`: an [OpenCode](https://opencode.ai) plugin that wraps heavy shell commands in `load-gate` automatically.

> **Known problem (22 December 2026):** on macOS, `orphan-scan` in v0.1.0 and in `main` does not recognize most processes started by their full path, such as `/opt/homebrew/bin/node`, so `TOTAL: 0` does not mean that there are no orphans. It can also list a program that is not on the list when its path has a space, for example `/tmp/node things/tool`, which it reads as `node`. `--apply` would terminate it: do not use `--apply` on macOS until this is fixed.

## Install

```sh
git clone https://github.com/mateopinto56-go/load-gate.git && cd load-gate && chmod +x bin/*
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

`orphan-scan` only lists. Open `orphans.json` and remove the processes you want to keep. Then:

```sh
orphan-scan --apply --list orphans.json
```

It only terminates processes in that file that are still the same: same pid, start time and command. If a process has changed, or another one has taken its pid, it is left alone and the output says so. If one could not be ended (no permission, or it is still running), it says which and exits with 1. `--apply` on its own no longer works: without `--list` it exits with 2 and ends nothing. In cron or launchd, chain the two commands (there nobody reviews the list):

```sh
orphan-scan --list "$HOME/orphans.json" && orphan-scan --apply --list "$HOME/orphans.json"
```

Earlier versions missed programs with a long path on macOS, and with a name of more than 15 characters, such as `chrome-headless-shell`, on Linux, so the list can be longer now: read it once before you put the chained command in cron.

`shim` wraps vitest, playwright, lighthouse and chrome-headless-shell.

Exit codes: the command's own; `75` if the wait for a slot timed out (one hour by default; change it with `--timeout SECONDS` or `LOAD_GATE_TIMEOUT`, `0` waits without a limit); `127` if it could not be started. Signals are passed on to the command, except a SIGINT in the foreground of a terminal: Ctrl-C has already reached the command there. To stop it from another terminal, send SIGTERM (`kill PID`), not `kill -INT`. Nested calls (a gated command that calls `load-gate` again) reuse the outer slot.

OpenCode plugin: add `plugin/load-gate-plugin.js` to your OpenCode config. Environment: `LOAD_GATE_BIN` (path to the executable), `LOAD_GATE_OFF` (disable the plugin and shims when the value is `1`/`true`/`yes`/`on`, case-insensitive; `0` or an empty value keeps the gate on), `LOAD_GATE_EXCLUDE_DIRS` (colon-separated prefixes never wrapped).

## Limits

The classifier of the plugin is a regex over the command text, not a process monitor: commands launched indirectly (scripts, `make`) are not wrapped unless the tool inside is called through a shim. `orphan-scan` relies on `ps`, `lsof` and (macOS) `launchctl`; always review the list before `--apply`. By default it only considers processes of **your own uid** (`--all-users` lifts that), matches names exactly or with a version suffix (`python3`, `python3.11`) and never by prefix, takes an empty `ORPHAN_NAMES` or `ORPHAN_EXCLUDE` as the default, and on Linux skips processes whose `/proc/PID/cgroup` contains `.service` (managed by systemd).

## Tests

```sh
bash tests/run.sh
```

## License

MIT, see [LICENSE](LICENSE).
