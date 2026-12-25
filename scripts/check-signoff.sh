#!/bin/sh
# Check that each commit in a range is signed off by its author: check-signoff.sh BASE..HEAD
set -eu
commits=$(git rev-list --no-merges "$1")
failed=0
for commit in $commits; do
  email=$(git show -s --format=%ae "$commit")
  if ! git show -s --format='%(trailers:key=Signed-off-by,valueonly)' "$commit" | grep -Fqi "<$email>"; then
    echo "Missing the author's sign-off: $(git show -s --format='%h %s' "$commit")" >&2
    failed=1
  fi
done
[ "$failed" -eq 0 ] || echo "Fix with: git rebase --signoff <base>" >&2
exit "$failed"
