---
description: Set up atlassian-multi on this machine and in this repo. Checks the `atl` shim, PATH, plugin version and accounts, tells you the one command to run for anything that needs your terminal, and writes the repo's .atlassian.json project defaults.
argument-hint: [project KEY] [space KEY] [account alias]
---

Set up atlassian-multi here: $ARGUMENTS

Load the `atlassian-multi` skill. `atl` below is `atl` if it is on the Bash PATH, else `python3 <skill-dir>/scripts/atl.py`.

1. Check first. Run `atl doctor` and read every line: shim, what it resolves to, `atl` on PATH, accounts, project file. Do not change anything yet.
2. Machine setup, which only the user can do. Never run `atl init` without `--no-shim --no-accounts` here, never ask for a token in the chat, and never put one in a command line.
   - IF the shim is not installed, `atl` is not on PATH, or `doctor` reports a legacy symlink, THEN tell the user to run `! atl init` (or `! python3 <skill-dir>/scripts/atl.py init` when `atl` is not found). It installs `~/.local/bin/atl`, warns if that directory is not on PATH and prints the line that fixes it.
   - IF there is no account, THEN tell the user to run `! atl accounts add <alias> --site <site> --email <email>`. It prompts for the API token with hidden input.
   - IF an account fails, THEN name it and the failing product from `doctor`, and say to re-run `! atl accounts add` for that alias with a fresh token.
   - IF a foreign `atl` shadows ours, THEN say which file and that it must be removed or `~/.local/bin` put first on PATH.
3. Repo setup, only inside a git repository and only when at least one account works.
   - IF `.atlassian.json` already exists, THEN run `atl config show`, show it, and change it only if the user asked in the arguments above.
   - ELSE take the Jira project from the arguments, else from the guess `atl init --no-shim --no-accounts` prints (the project most branch names carry), else ask. Take the Confluence space from the arguments, else ask, and accept "none".
   - Show the values and the account each one routes to, then write them with `atl init --no-shim --no-accounts --project <KEY> --space <KEY>`. The file holds no secrets and is safe to commit.
4. Check again with `atl doctor` and `atl config show`. Report what you changed and what is left for the user, each as one exact command.
