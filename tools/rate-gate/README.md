# rate-gate

Run a command only if fewer than N runs were recorded in the window you give, such as the last hour. Each run is recorded just before its command starts. One file, Python 3 standard library, no dependencies.

Useful in front of anything that must not be spammed: `git push`, `gh pr create`, a webhook, an email script. When several scripts or jobs share one budget, they all point at the same log and the limit holds across them.

## See it

![Terminal: with a limit of 2 per hour, the command runs twice and the third time it is not run, exit 1](docs/demo.gif)

## Usage

```
bin/rate-gate --limit 6 --window 1h --log budget.jsonl --reason "nightly push" -- git push origin main
bin/rate-gate --limit 6 --window 1h --log budget.jsonl status
```

```
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl -- echo hi     # runs
hi
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl -- echo hi     # runs
hi
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl -- echo hi     # blocked
rate-gate: budget 2 per 1h used (2); not running
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl status
2/2
```

- `--window` takes `30s`, `15m`, `1h`, `2d`. Default log: `.rate-gate.jsonl` in the current directory.
- Exit code: the command's own code when it runs; `1` budget used up (command not run); `2` usage error; `127` command not found. `status` exits `1` when no budget is left.

## Behaviour you can rely on

- **Counted before running.** A failed or crashed attempt still uses a slot, so a retry loop cannot bypass the limit.
- **Fails closed.** A damaged line in the log counts as a run inside the window.
- **No races.** The check and the write happen under a file lock, so two callers cannot both take the last slot (POSIX `flock`; Linux and macOS, not Windows).

## Limits

- It is a sliding window over a local file: it limits one machine, not a fleet. Symlinks to the log are resolved, so they share one lock; a hard link under another name is not detected.
- It counts recorded runs, not completions or successes. A run is recorded just before its command starts; if the process is paused between the two, actual starts can bunch up.
- A lock file that is a symlink is refused (usage error), so it cannot be used to overwrite another file.
- The log grows forever. Only lines older than the window can be removed; deleting a line still inside the window gives that slot back and lets an extra run through.
- The log stores the first arguments of each command: do not pass secrets as arguments.

## Tests

```
bash tests/run.sh
```

MIT, see [LICENSE](../../LICENSE).
