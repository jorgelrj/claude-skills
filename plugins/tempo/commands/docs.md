---
description: Build, update or check this repo's project docs and ADRs (architecture, conventions, domain, API, workflow, decisions), from the code and git history. Proposes every change before writing it, never invents a fact, and never commits.
argument-hint: [build | update | check] [--product] [--repo <path>] [--yes]
---

Keep the project docs current: $ARGUMENTS

1. Load the TEMPO `docs` skill (listed as `tempo:docs` when installed as a plugin). `<docs>` is its script (0.1). Load the `config` skill for `<cfg>` (its §3.1).
2. The repo: `--repo <path>` when given, else the git repository of the working directory. In a workspace root that is not a repo, ask me which repo: one repo per run.
3. Run `<cfg> docs --repo <repo> --format json` for `home` and `adr` (repo-relative), `adr_areas`, `home_active` and `files`. Write `files` one per line to a scratch file outside the repo (`<list>`). Run `<docs> status --repo <repo> --home <home> --adr <adr> [--adr <area folder> ...] --docs-file <list>` (skill §0.3). Config `docs.update` does not matter here: it only governs task flows.
4. The action is the first word above. With none: `update` when INDEX is MARKED (the home is ACTIVE), else `build` (INDEX BUILDING: build resumes, skill §4.0.2).
   - 4.0 `build` with INDEX MARKED: tell me to run `/tempo:docs update`, and stop, unless I confirm in words that I want build over the existing docs; `--yes` does not cover it (skill §4.0.1).
   - 4.1 `update` with no MARKED index: tell me to run `/tempo:docs build` first, and stop.
   - 4.2 `check` with no home and no `files`: tell me there are no docs to check, and stop.
5. `build`: skill §4, the moves and ADR merges I accept included (skill §4.2.1, §4.6). `--product` adds the `product/` docs and their own question rounds (skill §4.2.2). Ask me every question with AskUserQuestion, in rounds of up to 4, each with options and a recommendation first, as many rounds as the docs need (skill §4.2, §4.2.5); never end on a list of questions for me to answer in text.
6. `update`: skill §5. `--product` includes `product/`; without it, leave `product/` as it is; a STALE or GONE doc there means no new stamp (skill §5.4).
7. `check`: skill §6. It writes nothing.
8. Config (build, skill §4.0.5). The plan asks my yes to save `docs.home` when the run's home differs from the config's, `docs.adr` when the run's ADR folder is not `<home>/adr` or areas were set, and each kept group or ADR folder (skill §4.2.1) not yet in `docs.paths`, added there. `--yes` does not cover it. With my yes, before anything is written: IF `.tempo/config.yaml` is missing, THEN create it with `version: 1`; write the keys, record them with `<cfg> record --source answered <key> ...`, then run `<cfg> check`. Without my yes to the home or ADR save, stop before writing anything.
9. Report in a short list: the files written, changed or moved, the ADRs added or merged, the `TO BE COMPLETED` count per doc, every `REF` and `LEFT` line of the moves and merges (references to fix by hand), the `not linked from the index` groups (update, skill §5.6), kept groups left out of `docs.paths`, the docs update left for the next run (skill §5.4), the last `<docs> status` line, and "commit them when you are ready".
10. Never commit, push or open a PR. Never write a secret or invent a fact (skill §2). Never overwrite a foreign index.md (skill §1.4). Never touch `.tempo/` task files or `.tempo/rules.md`. Never run inside a TEMPO task: a task keeps docs current through skill §7.
