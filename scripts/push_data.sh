#!/usr/bin/env bash
# Commit data/ and push it to main. Needs GH_TOKEN. Fails if the push does not succeed.
set -euo pipefail

[ -d data ] || exit 0
git add data
git diff --cached --quiet && exit 0
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit -q -m "$1"

# The credential helper reads GH_TOKEN when git asks, so the token is not written to disk.
gh auth setup-git
for attempt in 1 2 3 4 5; do
  git push -q origin HEAD:main && exit 0
  sleep "$((attempt * ${PUSH_DELAY:-5}))"
  # An unfinished rebase would make the next push succeed without this commit.
  git pull -q --rebase origin main || git rebase --abort || true
done
echo "push failed" >&2
exit 1
