---
name: promote
description: Promote develop to main in this repo. Bumps each changed plugin's version once, writes its CHANGELOG release entry from the Unreleased lines, merges develop into main and pushes. Use only when Jorge asks to promote or release; never on your own initiative.
disable-model-invocation: true
---

# Promote develop to main

Work lands on `develop` with no version change. A promotion is the one place a plugin's version moves (README "Branches and releases"). Jorge decides when; run this only because he asked.

Run every step from the repo root. `scripts/promote.py` does the git work; you check its output, write the release notes and get Jorge's yes.

## 1. Plan

Run `scripts/promote.py plan`.

- `REFUSED: the working tree has changes`, or `local <branch> differs from origin/<branch>`: show the message and stop. Do not stash, reset or pull for Jorge.
- `MAIN-AHEAD`: `main` got commits that `develop` lacks (a PR merged into `main` directly). Run `scripts/promote.py sync`. On a conflict, resolve it on `develop` (in a `CHANGELOG.md`: `## Unreleased` stays first, then `main`'s released heading, then the older ones; in a `plugin.json`: take `main`'s version), commit, and run `plan` again. A sync is local: it is pushed with the release in step 5.
- `NOTHING`: tell Jorge there is nothing to release and stop.

## 2. Write the changelog of what is coming

For each `PLUGIN` line:

- Read its commits (`git show <sha>` when a subject is not enough) and its `Unreleased` section.
- Check the `Unreleased` lines cover every commit that changes behaviour. A missing entry, or an empty `Unreleased`: write the entries in the CHANGELOG's own style (a bold one-sentence lead, what was wrong, what changes now, the issue number) into a notes file in the scratchpad, with the existing lines kept, and pass it as `--notes <plugin>=<file>` in step 4.
- Write a title for the release heading: a short phrase naming the main changes, like the existing headings (`Slack per project, a status line of your own in workers, a project-only panel, and campaign fixes`). No version in it; the script adds `(X.Y.Z)`.
- Check the bump. The script takes it from the commit types (`feat` minor, else patch, breaking major, or minor while `0.x`). If a `fix:` commit actually ships a feature, or a squash subject has the wrong type, propose `--bump <plugin>=minor|patch|major` and say why.

## 3. Ask Jorge

Show, per plugin: `<name> <old> -> <new> (<kind>)`, the heading title, the release notes as they will read in the CHANGELOG, and the PRs it ships (the `(#N)` in the subjects). List the `REPO` lines (changes outside `plugins/`) too: they ship with the merge, with no version. Then ask: "Promote develop to main as <summary> and push both branches?" Change nothing until he says yes; apply his edits to the notes, titles or bumps first.

## 4. Apply

Run:

```sh
scripts/promote.py apply --title <plugin>="<title>" [--notes <plugin>=<file>] [--bump <plugin>=<kind>]
```

with one `--title` for each plugin that has a `CHANGELOG.md`. It commits `chore(release): ...` on `develop`, merges `develop` into `main` with `--no-ff`, and fast-forwards `develop` to `main`. Any `REFUSED:` line: show it, fix what it names, and run it again; nothing was committed.

Before pushing, for tempo, run its full suite once, as `uv run --quiet --with pyyaml --with jsonschema python -m unittest discover -s tests` from `plugins/tempo`, output to a file (about 6 minutes). Red: stop and show the failures; the release is still local, and `git switch main && git reset --hard origin/main && git switch develop && git reset --hard origin/develop` undoes it (ask Jorge first).

## 5. Push

Run `git push origin develop main`. If the push is blocked by a permission check, give Jorge the line to run himself: `! git push origin develop main`.

Then:

- The `Tag plugin versions` workflow tags each bumped plugin (`<plugin>-v<version>`) on `main`. Check with `gh run list --workflow tag-plugin-versions.yml --limit 1` and `git fetch --tags && git tag -l '<plugin>-v<version>'`.
- Tell Jorge the new versions, the tags, and the PRs and issues the release shipped.
