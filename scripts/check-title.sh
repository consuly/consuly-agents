#!/bin/sh
# Check a Conventional Commit title. Pass the title, or a commit message file.
set -eu
if [ -f "$1" ]; then title=$(head -n 1 "$1"); else title=$1; fi
types='feat|fix|docs|refactor|perf|test|build|ci|chore|revert'
if ! printf '%s\n' "$title" | grep -Eq "^($types)(\([a-z0-9-]+\))?!?: [^ ].*"; then
  echo "Not a Conventional Commit title: $title" >&2
  echo "Expected, for example: fix(ledger): refuse floats" >&2
  exit 1
fi
