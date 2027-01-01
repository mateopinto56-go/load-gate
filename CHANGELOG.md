# Changelog

What changed in each release, newest first. Versions follow [Semantic Versioning](https://semver.org).

## [v0.5.0](https://github.com/mateopinto56-go/load-gate/releases/tag/v0.5.0) - 2027-01-01

A job that waits says who it is waiting for, and a slot is not given to another job while its command is still running.

- If `load-gate` was killed with SIGKILL, its command went on, but its slot was free and another job started next to it. This is what Python's `subprocess.run(..., timeout=60)` does when the time is up. Now the command keeps the slot until it ends, and `load-gate status` shows the pid of the command.
- While a job waits, it says how many slots are in use, who has had one for longest (pid, project and command) and how long it has waited. If others go first, it says which one is next. Before, it said `no free slot` or `another project's turn`, also when the job ahead was of the same project.
- With the load or the memory over the limit, it wrote a line each time the figure changed. Now it writes one when its place or the reason changes, and one a minute.
- It says when it gets a slot after a wait. If the time runs out, it says that the command did not run and how to wait longer.
- The wait ends on time: it could last up to 12 seconds more than `--timeout`.
- The worktrees of a git repository count as one project. Each one counted as a project, so a repository with many worktrees went ahead of the others.
- `load-gate shim` and the README say what the shims do not catch: `npm test` and `npx vitest` run the copy installed in the project.
- `load-gate status` shows a command of several lines on one line. It no longer fails if macOS has left a `.DS_Store` file in the folder of the slots.
- On Linux, `load-gate status` wrote the free memory with up to 14 decimals. Now it is a whole number.
- If a file or a folder of the queue cannot be used, as after one run with `sudo`, one line says which and the exit code is 2. It was a Python traceback.
- The line that `load-gate shim` prints to copy works in a folder with spaces.

### What you need to do

- Nothing, in most cases. Shims made with v0.2.0 or later do not change.
- If you want each worktree to be a project of its own, set `LOAD_GATE_PROJECT` in each one.
- If a program of yours reads what a waiting job says, the line is the same up to `in queue (`. What comes after is new.

## [v0.4.0](https://github.com/mateopinto56-go/load-gate/releases/tag/v0.4.0) - 2026-12-30

- The OpenCode plugin now works in OpenCode 2 too (tested with 2.6.7). Before, OpenCode 2 skipped it and nothing was queued there. It goes in a different place, and OpenCode 2 needs its variables set in its own way: see the README.
- The plugin queued a command in a folder of `LOAD_GATE_EXCLUDE_DIRS` when that folder was written in another way: as a relative path such as `private`, with `~` or through a link. Now it leaves that command alone.
- `load-gate shim` left a hidden file in the folder if you stopped it with Ctrl-C while it was writing.
- On Linux, `orphan-scan` missed Node 24 and 26 if they were started by their full path and a folder in it has a space, such as `/opt/my tools/node`. The same happened to `chrome-headless-shell`. They were left out without a word, unless they had set a title. The list can be longer: read it once before you leave the chained command in cron.

## [v0.3.0](https://github.com/mateopinto56-go/load-gate/releases/tag/v0.3.0) - 2026-12-28

`load-gate shim` no longer replaces files that are not its own, and `orphan-scan` finds Node 24 and 26 on Linux. **`load-gate shim` can now exit with 1 or 2.**

### What changes

- `load-gate shim DIR` replaced any file in `DIR` with the name of a wrapped tool, such as your own `vitest`, and wrote through links. Now it only rewrites its own shims. It leaves anything else as it is, names it on stderr and exits with 1. If it cannot use `DIR` as a folder, or cannot write a shim, it stops there, says so in one line and exits with 2; a shim that was already there stays whole. It needs write permission on `DIR` itself, not on the shims. Thanks to @mwc0, who proposed a fix in #28 with checks for links; the check of the whole header comes from there.
- On Linux, `orphan-scan` did not find Node 24 or 26 if the program had not set a title. The system shows them as `MainThread` and `node-MainThread`, so they were left out without a word. For those two names, it now looks at the name in the command, and still checks it against the program file. The list can be longer: read it once before you leave the chained command in cron.
- New: [`tools/rate-gate`](tools/rate-gate) limits how often a command runs.

### What you need to do

- If you ran `load-gate shim` with v0.1.0 or v0.2.0 on a folder that already had a `chrome-headless-shell`, `playwright`, `vitest` or `lighthouse` of your own, that file was replaced. If it was a link, the link is still there, but the file it points to was replaced, even in another folder. Put it back from a copy, and keep the shims in a folder of their own.
- With `load-gate shim DIR && export PATH=...`, the second part does not run if something was skipped. Read the message first.
- If `orphan-scan --apply` runs from cron on Linux, read the new list once before you let it go on.

## [v0.2.0](https://github.com/mateopinto56-go/load-gate/releases/tag/v0.2.0) - 2026-12-23

Fixes `orphan-scan --apply`, which in v0.1.0 could end a process that you had not seen in the dry run. **This changes how you call it.**

### What was wrong

- `--apply` made the list again, so it could end a process that was not there when you reviewed it.
- A program inside a folder with a space in its name, such as `/opt/python projects/bin/server`, was read as `python` and could be ended.
- Run from cron on macOS, `orphan-scan` did not find `lsof`, so it ignored exclusions by folder: a process that you had excluded that way could be ended.
- On macOS, most programs started by their full path, such as `/opt/homebrew/bin/node`, were not recognized, so `TOTAL: 0` did not mean that there were no orphans. On Linux, the same happened with names of more than 15 characters.
- An empty `ORPHAN_EXCLUDE` hid every process. Now it means the default.
- `ORPHAN_EXCLUDE` had no quotes in the example configuration. Loading the file ran `colima`, `postgres` and the other names as commands, and the setting was lost.
- `LOAD_GATE_OFF=0` turned the shims off. Any value that was not empty did.
- `LOAD_GATE_LOAD_FACTOR=nan` or `inf` let work start at any load, and `LOAD_GATE_MIN_FREE=nan` ignored low memory. `nan` as a timeout waited for ever.

### What changes

- `orphan-scan --list FILE` writes the list, and `--apply --list FILE` ends only the processes in it that are still the same: pid, start time and command. That is checked again before the first signal; before SIGKILL, only the pid and start time are, because some programs change their command while they close.
- If a process could not be ended, `--apply` says which and exits with 1.
- When `orphan-scan` cannot be sure of the name of a process, of its command, of its folder or of whether it is a service, it leaves it out and says so in the error output.
- A name only counts if the program file has it too. A shell script called `ffmpeg` runs as `bash`, so it is no longer listed.
- `orphan-scan` is slower on macOS, because it asks the system about each candidate. On a very busy Mac, with `--age-min` at 0, it took between 7 and 25 seconds; v0.1.0 took less than one.
- `orphan-scan` refuses an `ORPHAN_EXCLUDE` that is not valid or that matches everything, such as `docker|`, and exits with 2. Before, `docker|` hid every process. It also refuses a few filters that are valid, such as `\D$` and `\W$`, with the same error, which says that they match everything: name what you want to leave out instead.
- `--apply` without `--list` exits with 2 and ends nothing.
- `LOAD_GATE_OFF` turns off the shims and the plugin only with `1`, `true`, `yes` or `on`.
- `orphan-scan` refuses a wrong `ORPHAN_AGE_MIN`, and with `--apply` a wrong `ORPHAN_KILL_WAIT`, with a usage error.
- A nested command that does not exist gives 127, and `status` works when the free memory cannot be read.
- In `LOAD_GATE_LOAD_FACTOR` and `LOAD_GATE_MIN_FREE`, `nan` and `inf` now mean the default. `LOAD_GATE_TIMEOUT=nan` means 3600 seconds, and `--timeout nan` is a usage error.
- `LOAD_GATE_SLOTS_*` is capped at 1000.
- In the foreground of a terminal, `load-gate` no longer passes on a SIGINT, because Ctrl-C has already reached the command. To stop it from another terminal, use `kill PID`, not `kill -INT`.
- A final slash in `LOAD_GATE_EXCLUDE_DIRS` now excludes the folder itself too.
- You can update while jobs wait: the ones that wait with v0.1.0 keep their turn. The exception is a system where `ps` cannot run: there they can lose it, so let them finish first.
- `--help` explains both programs, and says that `load-gate` waits one hour for a slot unless you change it.

### What you need to do

- In cron or launchd, replace `orphan-scan --apply` with `orphan-scan --list FILE && orphan-scan --apply --list FILE`. Read the list once first: it can be longer now, because programs in folders with spaces are found too.
- cron and launchd do not read the settings of your shell. Set `ORPHAN_EXCLUDE` and the other `ORPHAN_*` variables there too.
- If you put the name of a script in `ORPHAN_NAMES`, such as `gunicorn` on Linux, it is no longer found. Writing `python` instead finds every Python program, so read the list before you apply it.
- If you copied the example configuration, put quotes around the value of `ORPHAN_EXCLUDE`.
- Run `load-gate shim` again. Shims made with v0.1.0 keep the old behavior.
- If you used `LOAD_GATE_LOAD_FACTOR=inf` to skip the load check, use a large number such as `1000`.

### Known problem

`load-gate shim DIR` writes over the files that already have those names, also through a link: give it a new folder. Fixed in v0.3.0.

Read the list before you apply it, and look at the `left out` lines: those processes keep running until you end them yourself.

Thanks to @mwc0 for the checks of `ORPHAN_AGE_MIN` and `ORPHAN_KILL_WAIT`, the 127 exit code and the `status` fix, and to @caichinalu for making `LOAD_GATE_OFF` mean the same in the shims and the plugin.

## [v0.1.0](https://github.com/mateopinto56-go/load-gate/releases/tag/v0.1.0) - 2026-12-11

### What's Changed
- Enable Dependabot and fix test command on Node 22 ([#1](https://github.com/mateopinto56-go/load-gate/pull/1))
- Add CONTRIBUTING guide ([#5](https://github.com/mateopinto56-go/load-gate/pull/5))
- fix(load-gate): exit 130 instead of a traceback on Ctrl-C while queued ([#18](https://github.com/mateopinto56-go/load-gate/pull/18))
- fix(load-gate): shim finds the real tool when its PATH entry is not canonical ([#16](https://github.com/mateopinto56-go/load-gate/pull/16))
- fix(orphan-scan): guard invalid ORPHAN_KILL_WAIT in apply ([#20](https://github.com/mateopinto56-go/load-gate/pull/20))
- fix(plugin): only skip commands that invoke load-gate, not paths containing the name ([#14](https://github.com/mateopinto56-go/load-gate/pull/14))
- fix(plugin): match LOAD_GATE_EXCLUDE_DIRS on path boundaries ([#12](https://github.com/mateopinto56-go/load-gate/pull/12))
- chore(deps): bump actions/setup-python from 5 to 7 by dependabot[bot] ([#4](https://github.com/mateopinto56-go/load-gate/pull/4))
- chore(deps): bump actions/checkout from 4 to 7 by dependabot[bot] ([#3](https://github.com/mateopinto56-go/load-gate/pull/3))
- fix(orphan-scan): match ORPHAN_NAMES case-insensitively ([#26](https://github.com/mateopinto56-go/load-gate/pull/26))
- docs: add FUNDING.yml and an install-for-you link ([#30](https://github.com/mateopinto56-go/load-gate/pull/30))
