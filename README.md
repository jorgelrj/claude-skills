# claude-skills

A [Claude Code plugin marketplace](https://code.claude.com/docs/en/plugin-marketplaces)
of reusable skills, named `jorgelrj-skills`.

| Plugin | What it does |
|---|---|
| [atlassian-multi](plugins/atlassian-multi/skills/atlassian-multi) | Jira + Confluence Cloud across several Atlassian accounts, routed by project so nothing hits the wrong site. Also a [self-hosted connector](plugins/atlassian-multi/connector) that lets claude.ai read all of them |
| [tempo](plugins/tempo) | Takes a feature request or bug report to an open pull request: triage, spec, parallel builders, review and live QA, stopping only where you are needed. Also runs several tasks at once as a fleet of sessions, QAs anyone's PR, and shows what needs you in a panel beside the chat |

## Install

```sh
claude plugin marketplace add jorgelrj/claude-skills
claude plugin install atlassian-multi@jorgelrj-skills
claude plugin install tempo@jorgelrj-skills
```

Or, inside a session (Claude Code 2.1.275+), in one step:

```
/plugin install atlassian-multi --marketplace jorgelrj/claude-skills
```

The repo is public, so no credentials are needed to add the marketplace.
`claude plugin marketplace update jorgelrj-skills` pulls new versions.

## Layout

```
.claude-plugin/marketplace.json                 # lists every plugin in the repo
plugins/<plugin>/.claude-plugin/plugin.json     # plugin manifest (name must match its marketplace entry)
plugins/<plugin>/skills/<skill>/SKILL.md        # the skill
plugins/<plugin>/skills/<skill>/scripts/        # code the skill runs
plugins/<plugin>/skills/<skill>/tests/          # tests for that code
plugins/<plugin>/commands/, agents/             # slash commands and subagents, when a plugin has them (see tempo)
```

## Adding a plugin

1. Create `plugins/<name>/.claude-plugin/plugin.json` with at least `name`,
   `version` and `description`.
2. Add the skill(s) under `plugins/<name>/skills/<skill>/SKILL.md`.
3. Add an entry to `.claude-plugin/marketplace.json` with the same `name` and
   `"source": "./plugins/<name>"`.
4. Run `claude plugin validate .` and add a row to the table above.

Give the new plugin a starting `version`; after that only a promotion changes it
(see [Branches and releases](#branches-and-releases)).

## Branches and releases

- **`develop`** is where work lands. Every branch starts from `develop`
  and every PR targets it (feature, fix, TEMPO task, fleet or campaign PRs). A PR stacked on
  another one targets that PR's branch, and reaches `develop` with it.
- **`main`** is the released state. Installed copies follow it (the marketplace
  reads `main`, and TEMPO's update check reads `main`'s `plugin.json`), and only a
  promotion moves it.

A PR into `develop`:

- never changes `version` in a `plugin.json`;
- adds its lines under `## Unreleased` in the plugin's `CHANGELOG.md` (tempo), and
  never adds a versioned heading.

No CI runs on pull requests. Before a merge into `develop`, run on your own machine the tests that
match the change, and `scripts/check-no-version-bump.sh origin/develop`, which fails when
either rule above is broken.

### Promoting develop to main

A promotion is manual: it runs when Jorge decides to release, never on a schedule
or after a number of merges, and no agent starts one on its own. In a Claude Code
session in this repo, run `/promote` (the project skill in `.claude/skills/promote`),
which drives `scripts/promote.py`:

1. `scripts/promote.py plan` checks that the tree is clean, that `develop` and
   `main` match `origin`, and that `develop` already holds every commit of `main`
   (else `scripts/promote.py sync` merges `main` into `develop` first). It lists, per
   plugin changed since `main`, the commits, the bump and the next version, and the
   `Unreleased` entries: the changelog of what is coming.
2. The bump is one per plugin per promotion, from the Conventional Commits types of
   its commits: `feat` → minor, anything else → patch, a breaking change (`type!:` or
   `BREAKING CHANGE`) → major (minor while the version is `0.x`).
3. `scripts/promote.py apply --title tempo="..."` commits the bump on `develop`
   (`chore(release): tempo X.Y.Z`), renames `## Unreleased` to `## <title> (X.Y.Z)`
   under a fresh empty `## Unreleased`, merges `develop` into `main` with `--no-ff`,
   and fast-forwards `develop` to `main`, so the two branches never diverge.
4. `git push origin develop main` publishes it.

## Versions and tags

Each plugin release is an annotated git tag `<plugin>-v<version>`
(`tempo-v0.17.2`, `atlassian-multi-v0.1.0`), on the commit that set that
version. Tools that need a fixed copy of a plugin (the TEMPO app pins its skill
folder this way) clone the repo at one of these tags instead of following a
working tree.

The `Tag plugin versions` workflow tags new versions when a `plugin.json`
change lands on `main`, so a promotion makes one tag per bumped plugin. It runs on
Linux and is the repo's only workflow. To tag by hand:

```sh
scripts/tag-plugin-versions.sh          # tag locally
scripts/tag-plugin-versions.sh --push   # tag and push the new tags
```

## Developing

Load a plugin straight from the working tree, with no install:

```sh
claude --plugin-dir plugins/atlassian-multi
TEMPO_CACHE=<scratch folder> claude --plugin-dir plugins/tempo
```

TEMPO needs `TEMPO_CACHE` here: a checkout is refused this machine's store
([why](plugins/tempo/docs/install.md#load-from-a-checkout)).

Unreleased work is tested this way, from a checkout of `develop` (or of a
branch off it); nothing publishes `develop` to installed copies.

Or register this checkout as a local marketplace. Edits then show up at the
next session start or after `/reload-plugins`:

```sh
claude plugin marketplace add ./
claude plugin install atlassian-multi@jorgelrj-skills
```

For tempo, a checkout registered as a local marketplace runs from the checkout
folder, so it is refused this machine's store. Start Claude Code with
`TEMPO_CACHE=<scratch folder>`, or with `TEMPO_CHECKOUT_STORE=1` to use your
real records. The second one lets unreleased code import your real old state
files and then delete them.

Run a plugin's tests:

```sh
python3 -m unittest discover -s plugins/atlassian-multi/skills/atlassian-multi/tests -v
```

The connector's tests need its dependencies; see [its README](plugins/atlassian-multi/connector/README.md#tests).
