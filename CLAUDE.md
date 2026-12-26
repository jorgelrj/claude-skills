# claude-skills

## Branches and versions

- Start every branch from `develop` and open every PR against `develop`, never `main`. `main` is the released state and moves only at a promotion.
- Never change `version` in a `plugin.json`, and never rename or add a versioned `CHANGELOG.md` heading. Add your lines under `## Unreleased` in the plugin's `CHANGELOG.md`. CI (`No version bump on develop`) fails a PR that does either.
- The version is bumped once per plugin when Jorge promotes `develop` to `main` with `/promote` (`scripts/promote.py`). Never run a promotion unless Jorge asks for one.
- The GitHub default branch is `develop`, so `Closes #N` in a PR into `develop` closes the issue on merge. Do not change it back without Jorge asking.
- Test unreleased work locally: `claude --plugin-dir plugins/<name>` from a checkout of `develop` or a branch off it. For tempo: `TEMPO_CACHE=<scratch folder> claude --plugin-dir plugins/tempo`, so that the session does not use this machine's store.

README "Branches and releases" has the full flow.
