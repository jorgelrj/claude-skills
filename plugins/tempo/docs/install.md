[Back to the README](../README.md)

# Install

Read this to install TEMPO, update it, load it from a checkout while you change it, or run its tests.

## What you need

- Claude Code.
- git.
- python3, 3.9 or later. TEMPO's scripts use the standard library, except the config script, which needs PyYAML and jsonschema 4.18 or later. Install [uv](https://docs.astral.sh/uv/) and TEMPO runs the config script with `uv run`, which fetches both by itself. Without uv, install them for the `python3` on your PATH: `pip install pyyaml jsonschema`.
- A fixed Python on the machine: 3.9 or later with SQLite 3.51.3 or later, 3.50.7 or a later 3.50, or 3.44.6 or a later 3.44. Other SQLite versions have the WAL-reset bug, and TEMPO never opens its store with them. [Below](#the-fixed-python) says how to check.
- The GitHub CLI, signed in: `gh auth login`. TEMPO opens PRs, reads checks and posts the QA comment through it.
- For Jira tickets: the atlassian-multi plugin from the same marketplace. TEMPO finds its `atl.py` in the plugin cache.
- On native Windows: Git for Windows. TEMPO runs bash commands through Git Bash (`CLAUDE_CODE_GIT_BASH_PATH`, or the `bash.exe` next to `git`).

### The fixed Python

`python3` itself may be any 3.9 or later. When its SQLite is affected (macOS's own `/usr/bin/python3` can be), TEMPO's scripts and hooks start again on a fixed Python. The scripts look for one and record it in `python.json`, beside `~/.config/tempo/machine.json`; the hooks use only that record.

To check, run the command below. `PYTHON:` names the Python TEMPO uses and its SQLite version.

```bash
python3 <plugin>/skills/orchestrator/scripts/tempo_state.py db status
```

With no fixed Python, every command that uses the store exits 5 before it changes anything, and names one command to run. TEMPO never runs it for you.

| What is on PATH | The command |
| --- | --- |
| uv | `uv python install 3.12`, or `uv python upgrade 3.12` when uv's 3.12 is an affected one |
| Homebrew, no uv | `brew install python`, or `brew upgrade python sqlite` when Homebrew's Python is an affected one |
| neither | install uv from https://docs.astral.sh/uv/getting-started/installation/, then `uv python install 3.12` |

## Install from the marketplace

TEMPO ships in the `jorgelrj-skills` marketplace (this repo):

```bash
claude plugin marketplace add jorgelrj/claude-skills
claude plugin install tempo@jorgelrj-skills
```

Then, in each repo, run `/tempo:init` once ([config.md](config.md)).

## Update

At each session start TEMPO says when a newer version is on GitHub main. Update with:

```bash
claude plugin marketplace update jorgelrj-skills && claude plugin update tempo@jorgelrj-skills
```

Some releases add config keys an older TEMPO rejects; update every machine before such a config lands. The [CHANGELOG](../CHANGELOG.md) says which.

## Load from a checkout

From inside the project you want to test on, with `<claude-skills>` your checkout of this repo:

```bash
# Option A: load straight from the working tree for one session
TEMPO_CACHE=<scratch folder> claude --plugin-dir <claude-skills>/plugins/tempo

# Option B: register the checkout as a local marketplace (persists)
/plugin marketplace add <claude-skills>
/plugin install tempo@jorgelrj-skills
```

Why `TEMPO_CACHE`: a TEMPO that runs from a git checkout does not use this machine's store, so that code you are changing cannot touch your real tasks. Without the variable, every command that would open that store is refused (exit 5). With `TEMPO_CACHE=<scratch folder>` the session keeps its store, `<scratch folder>/tempo.db`, and its records in that folder. It imports only the old files that the folder's records name. Heavy runs of such a session do not share the machine's slots: they are counted in that store.

`TEMPO_CHECKOUT_STORE=1` lifts the refusal: the checkout then uses your real store, and its first command imports and deletes the old files of your real tasks ([safety.md](safety.md#switching-from-0531-or-earlier)). Set it only when you mean that.

**Option B and this machine's store.** A checkout registered as a local marketplace runs from the checkout folder, not from a copy (seen with Claude Code 2.1.358). It is therefore refused this machine's store, like Option A. Start Claude Code with `TEMPO_CACHE=<scratch folder>`, or with `TEMPO_CHECKOUT_STORE=1` to use your real records. The second one lets unreleased code import your real old state files and then delete them.

After editing files, restart Claude Code. Option B needs no reinstall: the folder itself is read.

## Run the tests

From the repo root, run every test in parallel:

```bash
uv run --with pyyaml --with jsonschema python plugins/tempo/tests/run_tests.py
```

Or, with PyYAML and jsonschema importable by `python3`: `python3 plugins/tempo/tests/run_tests.py`.

Either way the Python needs a SQLite without the WAL-reset bug: 3.51.3 or later, 3.50.7 or a later 3.50, or 3.44.6 or a later 3.44. On any other the run starts no test, prints the `uv run` command above and exits with code 2.

It runs the tests `unittest discover` loads. Each job is a test file, or a slice of a slow one, with its own HOME, `TEMPO_CACHE`, lock folder and temp folder. It prints every failure and why tests were skipped, and exits with a code other than 0 when a test fails, a job crashes or passes `--timeout` (900 seconds), or tests are skipped for want of PyYAML or jsonschema (uv is not installed and they cannot be imported, or uv could not fetch them). Ctrl-C, SIGTERM and SIGHUP stop every job, and the run exits 130. On Linux and macOS a job that ends also ends the processes it left behind, known by a `TEMPO_TEST_JOB_…` variable in their environment; a process that only names the job's folder or works in it is left alone. A process started with a new environment that lacks the variable survives, as does one of macOS's own programs, whose environment `ps` hides. On Windows only the job's process tree is ended, on a timeout or a stop. `-j` sets how many jobs run at once (the CPU count, at most 8). Name files to run only those: `run_tests.py test_state test_fold`. `--part K/N` runs part K of N of the files, and each file is in exactly one part. With uv installed, the run first builds the environment of each script that names its own packages, because jobs that built it together in an empty cache broke each other's; when that fails it says so and the tests go on.

### After a change to prompts or docs only

```bash
uv run --with pyyaml --with jsonschema python plugins/tempo/tests/run_tests.py --changed
```

`--changed` compares the working tree, untracked files included, with the merge base of `origin/develop` (or `--changed <base>`). When every changed path is a `.md` file under `plugins/tempo/agents`, `commands`, `docs` or `skills`, or TEMPO's `README.md` or `CHANGELOG.md`, it runs only the tests that read those files, in seconds. Any other path runs every test: code, tests, config, templates (scripts read them), another plugin, or a path it does not know. So does an empty change list, or a git error. `--list` says what would run.

The tests it runs are `FAST` in `run_tests.py`. A full run fails when a test, a `setUpClass` or a file's import opens a prompt or doc file and `FAST` does not list that test, class or file. It does not see a file opened by a script the test starts, so list such a test by hand.

### One at a time

```bash
python3 -m unittest discover -s plugins/tempo/tests -v
```

This takes about 20 minutes. It needs a Python with a fixed SQLite too (above): on any other the store tests fail. Without uv and without the two modules, the config tests do not run and say so on stderr. Some tests (FIFOs, `pgrep`) skip on Windows. Check the plugin's manifest and files with `claude plugin validate .`.

### On GitHub

`.github/workflows/tempo-tests.yml` runs every test on each pull request into `develop`, whatever paths it changes, on `ubuntu-latest` only. The suite runs as three jobs, `--part 1/3` to `3/3`. Nothing in CI runs on macOS or Windows: run the tests there yourself when a change depends on the system. A test file is in exactly one part, and a new test file needs no change to the workflow. The check is not required for merging: it shows green or red on the PR, and `develop` has no branch protection.

It pins what decides the result:

- Python 3.12.16, installed by uv 0.13.13. The uv version decides which build of that Python is installed, and so which SQLite. Some SQLite versions have the WAL-reset bug, so `tests/check_sqlite.py` fails the job before the suite starts unless it is 3.51.3 or later, 3.50.7 or a later 3.50, or 3.44.6 or a later 3.44.
- Node 22, for the `node` tests of the dashboard.
- The `claude` CLI 2.1.357, for the panel tests. `claude plugin test` and `claude plugin validate` need no account.

These tests are skipped on a runner, counted over its three jobs together:

| Skip reason | Runner | Why |
| --- | --- | --- |
| `job objects are Windows only` | both | They test Windows job objects. There is no Windows runner. |
| `osascript is macOS only` | `ubuntu-latest` | Linux has no `osascript`. The macOS job runs these tests. |
| `no Claude Code process above the test run` | both | The runner does not start the tests from Claude Code. `test_reorient.py` still runs that test on a copied tree with a `TEMPO_OWNER` mark. |
| `the disk tells letter cases apart` | `ubuntu-latest` | The test (`test_fleet_scope.py`) needs a disk that ignores letter case. The macOS job runs it. |
