# claude-skills

## Branches and versions

- Start every branch from `develop` and open every PR against `develop`, never `main` (a stacked PR targets the branch of the PR below it). `main` is the released state and moves only at a promotion.
- Never change `version` in a `plugin.json`, and never rename or add a versioned `CHANGELOG.md` heading. Add your lines under `## Unreleased` in the plugin's `CHANGELOG.md`. `scripts/check-no-version-bump.sh origin/develop` fails when a branch does either: run it before a merge.
- No CI runs on pull requests, and none is to be added. The only workflow tags released versions on `main`, on Linux. Run the tests that match the change locally, and merge only when they pass.
- The version is bumped once per plugin when Jorge promotes `develop` to `main` with `/promote` (`scripts/promote.py`). Never run a promotion unless Jorge asks for one.
- The GitHub default branch is `develop`, so `Closes #N` in a PR into `develop` closes the issue on merge. Do not change it back without Jorge asking.
- Test unreleased work locally: `claude --plugin-dir plugins/<name>` from a checkout of `develop` or a branch off it. For tempo: `TEMPO_CACHE=<scratch folder> claude --plugin-dir plugins/tempo`, so that the session does not use this machine's store.

README "Branches and releases" has the full flow.
