[Back to the README](../README.md)

# Install

Read this to install TEMPO, update it, load it from a checkout while you change it, or run its tests.

## What you need

- Claude Code.
- git.
- python3. TEMPO's scripts use the standard library, except the config script, which needs PyYAML and jsonschema 4.18 or later. Install [uv](https://docs.astral.sh/uv/) and TEMPO runs the config script with `uv run`, which fetches both by itself. Without uv, install them for the `python3` on your PATH: `pip install pyyaml jsonschema`.
- The GitHub CLI, signed in: `gh auth login`. TEMPO opens PRs, reads checks and posts the QA comment through it.
- For Jira tickets: the atlassian-multi plugin from the same marketplace. TEMPO finds its `atl.py` in the plugin cache.
- On native Windows: Git for Windows. TEMPO runs bash commands through Git Bash (`CLAUDE_CODE_GIT_BASH_PATH`, or the `bash.exe` next to `git`).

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
claude --plugin-dir <claude-skills>/plugins/tempo

# Option B: register the checkout as a local marketplace (persists)
/plugin marketplace add <claude-skills>
/plugin install tempo@jorgelrj-skills
```

After editing files, restart Claude Code (Option A), or run `/plugin marketplace update jorgelrj-skills` and reinstall (Option B).

## Run the tests

From the repo root:

```bash
uv run --with pytest --with pyyaml --with jsonschema python -m pytest plugins/tempo/tests -q
```

Or, with PyYAML and jsonschema importable by `python3`:

```bash
python3 -m unittest discover -s plugins/tempo/tests -v
```

Without uv and without those modules, the config tests do not run and say so on stderr. Some tests (FIFOs, `pgrep`) skip on Windows. Check the plugin's manifest and files with `claude plugin validate .`.
