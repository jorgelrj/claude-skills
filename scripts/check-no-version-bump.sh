#!/usr/bin/env bash
# Fail when a change into develop bumps a plugin's version or releases a CHANGELOG
# heading. Versions move only when develop is promoted to main (scripts/promote.py).
#
# Usage: scripts/check-no-version-bump.sh <base-ref>   (e.g. origin/develop)
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
base="${1:?usage: $0 <base-ref>}"
fail=0

for manifest in plugins/*/.claude-plugin/plugin.json; do
  new=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$manifest")
  old=$(git show "${base}:${manifest}" 2>/dev/null \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])' 2>/dev/null || echo "")
  if [[ -n "$old" && "$old" != "$new" ]]; then
    echo "::error file=${manifest}::version changed ${old} -> ${new}. Versions move only at promotion to main (scripts/promote.py); leave it at ${old}."
    fail=1
  fi
done

for changelog in plugins/*/CHANGELOG.md; do
  [[ -f "$changelog" ]] || continue
  added=$(git diff "${base}...HEAD" -- "$changelog" | grep -E '^\+## .*\([0-9]+\.[0-9]+\.[0-9]+\)' || true)
  if [[ -n "$added" ]]; then
    echo "::error file=${changelog}::adds a released heading (${added#+}). Put entries under '## Unreleased'; promotion names the version."
    fail=1
  fi
  if ! grep -qx '## Unreleased' "$changelog"; then
    echo "::error file=${changelog}::has no '## Unreleased' heading. Keep it as the first entry."
    fail=1
  fi
done

if (( fail )); then exit 1; fi
echo "OK: no version bump against ${base}"
