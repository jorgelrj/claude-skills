---
description: Build, update or check this repo's project docs and ADRs (architecture, conventions, domain, API, workflow, decisions), from the code and git history. Proposes every change before writing it, never invents a fact, and never commits.
argument-hint: [build | update | check] [--product] [--repo <path>] [--yes]
---

Keep the project docs current: $ARGUMENTS

1. Load the TEMPO `docs` skill (listed as `tempo:docs` when installed as a plugin). `<docs>` is its script (0.1). Load the `config` skill for `<cfg>` (its §3.1).
2. The repo: `--repo <path>` when given, else the git repository of the working directory. In a workspace root that is not a repo, ask me which repo: one repo per run.
3. Run `<cfg> docs --repo <repo> --format json` for `home` and `adr` (repo-relative), `home_active` and `files`. Write `files` one per line to a scratch file outside the repo (`<list>`). Run `<docs> status --repo <repo> --home <home> --adr <adr> --docs-file <list>`. Config `docs.update` does not matter here: it only governs task flows.
4. The action is the first word above. With none: `update` when INDEX is MARKED (the home is ACTIVE), else `build`.
   - 4.1 `update` with no MARKED index: tell me to run `/tempo:docs build` first, and stop.
   - 4.2 `check` with no home and no `files`: tell me there are no docs to check, and stop.
5. `build`: skill §4. `--product` adds the `product/` docs and their own question rounds (skill §4.2.1).
6. `update`: skill §5. `--product` includes `product/`; without it, leave `product/` as it is.
7. `check`: skill §6. It writes nothing.
8. Config. IF build used a home other than the config's (skill §4.0) or adopted an ADR folder other than its `adr` (skill §4.2), THEN offer to write `docs.home` (and `docs.adr`) to `.tempo/config.yaml` and record them with `<cfg> record --source answered`; write them only with my yes, which `--yes` does not cover. Once stamped, the home is ACTIVE and the config lists every doc under it and the ADR folder by itself: `docs.paths` needs no change.
9. Report in a short list: the files written or changed, the ADRs added, the `TO BE COMPLETED` count per doc, the last `<docs> status` line, and "commit them when you are ready".
10. Never commit, push or open a PR. Never write a secret or invent a fact (skill §2). Never overwrite a foreign index.md (skill §1.4). Never touch `.tempo/` task files or `.tempo/rules.md`. Never run inside a TEMPO task: a task keeps docs current through skill §7.
