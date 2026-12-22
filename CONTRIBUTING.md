# Contributing

Thanks for your interest in improving load-gate. Small, focused changes are the easiest to review and merge.

## Requirements

- Python 3.8 or newer (CI uses 3.12)
- Node.js 20.19+ or 22.7+ (CI uses 22)
- Bash

## Setup

```bash
git clone https://github.com/mateopinto56-go/load-gate.git
cd load-gate
```

## Running the tests

```bash
bash tests/run.sh
```

The same command runs in CI on every pull request. Please make sure it passes before you open one.

## Finding something to work on

Issues labelled [good first issue](https://github.com/mateopinto56-go/load-gate/labels/good%20first%20issue) are small and self-contained. Each one says which file to look at and how to check the result. Leave a comment if you want to take one, so nobody duplicates work.

## Pull requests

1. Create a branch from `main`.
2. Keep each pull request to one change, and add or update a test when behaviour changes.
3. Write a short description of what changed and why, and link the issue (`Closes #12`).
4. Make sure the tests pass locally.

Bug reports are welcome too. Please include the command you ran, what you expected and what happened.
