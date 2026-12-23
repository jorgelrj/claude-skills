# atlassian-multi

A Claude skill for Jira and Confluence Cloud that works with several Atlassian
accounts at once. Each command is routed by the project or space it names. It's a single Python
script with no dependencies (Python 3.8+) and runs on macOS, Linux and
Windows/WSL.

To give claude.ai and the Claude apps the same accounts, read-only, host the
[connector](../../connector).

## Install

From the [jorgelrj-skills](../../../../README.md) marketplace:

```sh
claude plugin marketplace add jorgelrj/claude-skills
claude plugin install atlassian-multi@jorgelrj-skills
```

Then ask Claude to "add a Jira account". It gives you the exact `accounts add`
command for where the plugin is installed. Run that command in your own
terminal, because it prompts for the API token.

While the plugin is enabled, Claude Code puts the plugin's `bin/` folder on the
Bash tool's PATH, so `atl` works in every Claude session with no setup. To use
`atl` in your own terminal (and to be sure sessions that don't load the plugin
find it), run once:

```sh
python3 <plugin dir>/skills/atlassian-multi/scripts/atl.py init
```

`atl init` installs a small `atl` shim (`~/.local/bin/atl`, or
`%LOCALAPPDATA%\atl\bin` on Windows). The shim looks up the newest installed
plugin version every time it runs, so plugin updates never break it. It warns
when that folder isn't on your PATH and prints the line to add for zsh, bash or
fish, and it offers to add an account when there is none. `atl doctor` (or
`atl init --check`) reports whether `atl` is on PATH, which plugin version the
shim resolves to, and whether each account's credentials work.

In Claude Code, `/atlassian-multi:init` does the checking for you: it runs
`atl doctor`, gives you the exact command to run in your terminal for anything
that needs your hands (the shim, an account token), and writes the repo's
`.atlassian.json` defaults. It never asks for a token in the chat.

## Accounts

Each account is an alias plus a site, a login email and an API token. Use a
classic token from
<https://id.atlassian.com/manage-profile/security/api-tokens> (**Create API
token**, not the scoped kind). The same token works for both Jira and
Confluence.

```sh
atl accounts add work   --site acme.atlassian.net   --email me@acme.com     # prompts for the token
atl accounts add client --site client.atlassian.net --email me@client.com
atl accounts list
atl accounts which DB-12         # which account a key routes to
atl accounts test --all          # checks Jira and Confluence for every account
atl accounts edit work --prompt-token     # rotate an expired token
atl accounts remove client
```

There is **no default account**, so a command can't land on the wrong site by
accident (a project file, below, can name a default project, never a default account). `add` checks the credentials and indexes every project and space key
the account can see, and each command picks its account from what it names:

- `atl jira get DB-12` and `atl jira search -p DB` go to whichever account owns `DB`.
- `atl conf search --space ENG …` goes to the account that owns the `ENG` space.
- Pasted URLs go to the account for that site.
- Commands that name no project (`jira projects`, `conf spaces`, `api`, a bare
  page id) need `-a <alias>`.

The command fails instead of guessing when a key is unknown, a key is on
several accounts, or `-a` contradicts the key. Run `accounts sync` after new
projects or spaces appear.

### Per-project defaults

A repo that always works in the same Jira project (and Confluence space) can
say so in a `.atlassian.json`, found by walking up from the current directory
like `.git`. It holds no secrets, so it is safe to commit:

```json
{
  "account": "work",
  "jira": { "project": "AV" },
  "confluence": { "space": "ENG" }
}
```

Every key is optional. `account` only has to agree with where the project and
space route; it never replaces the routing.

Precedence: an explicit target (an issue key, `-p`, `--space`, a URL, `-a`)
always wins; then the project file; then the command refuses as before. The
default applies only where a command needs `-p` or `--space` and has none
(`jira search`, `jira create`, `conf search`, `conf create`). It goes through
the same routing checks, so a project or space that is on no account, on
several, or on a different account than `account` is refused, never guessed.
When a default is used, `atl` says so on stderr (`atl: using project AV from
/repo/.atlassian.json`), and every result line still ends in its `[alias]`.

`atl config show` (or `atl accounts which` with no keys) prints the resolved
defaults and the file they came from. `atl init --project AV --space ENG`
writes the file at the repo root (it checks the keys against your accounts;
with no flags it suggests the project your branch names mention).

The format is JSON, not YAML, because the script is standard-library only.
A repo's `.tempo/config.yaml` tracker is not read as a fallback, since that
would need a YAML parser; `atl init` writes the file once instead.

### Where tokens live

The config is `${XDG_CONFIG_HOME:-~/.config}/atlassian-multi/accounts.json`
(override with `ATL_CONFIG`). Its folder is mode 0700 and the file 0600, the
same model as `gh` or `~/.netrc`. To keep tokens out of the file entirely:

```sh
atl accounts add work ... --token-cmd "op read op://Private/jira-work/credential"   # 1Password
atl accounts add work ... --token-cmd "pass show atlassian/work"                    # pass
atl accounts add work ... --token-cmd "secret-tool lookup service atlassian-work"   # GNOME keyring
atl accounts add work ... --token-cmd "security find-generic-password -s atlassian-work -w"  # macOS
atl accounts add ci   ... --token-env ATLASSIAN_TOKEN                                # CI
```

## Usage

Run `atl --help` and `atl <group> <command> --help`. [SKILL.md](SKILL.md) has
the full command reference Claude follows.

## Tests

```sh
python3 -m unittest discover -s plugins/atlassian-multi/skills/atlassian-multi/tests -v
```

The tests run the CLI end to end against two fake Atlassian sites on
localhost. No network access or real accounts needed.
