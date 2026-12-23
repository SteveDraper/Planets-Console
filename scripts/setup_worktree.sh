#!/bin/sh
# Give the current linked git worktree its own copy-on-write clone of the main
# checkout's .data.
#
# Does nothing in the main checkout, when the worktree already has .data, or when the
# main checkout has none. Fails rather than fall back to a full copy, because the store
# runs to many gigabytes. Messages go to stderr.
set -eu

fail() {
  echo "setup_worktree: $1; this worktree has no .data" >&2
  exit 1
}

cd "$(git rev-parse --show-toplevel)"
git_dir=$(git rev-parse --path-format=absolute --git-dir)
common_dir=$(git rev-parse --path-format=absolute --git-common-dir)
[ "$git_dir" != "$common_dir" ] || exit 0

source_data=$(dirname "$common_dir")/.data
[ -d "$source_data" ] || exit 0
[ ! -e .data ] || exit 0

# Clone under another name, so an interrupted clone is never taken for a whole store.
# Creating that directory also claims the setup: only the claim's holder creates .data.
if ! mkdir .data.partial; then
  [ ! -d .data.partial ] ||
    fail "another setup is running, or one was killed and left $PWD/.data.partial to delete"
  fail "could not create $PWD/.data.partial"
fi
trap 'rm -rf .data.partial' EXIT
trap 'exit 1' HUP INT TERM
[ ! -e .data ] || exit 0

if [ "$(uname)" = Darwin ]; then
  # cp -c silently copies in full where cloning is impossible, so rule that out first.
  # The trailing /. follows a symlinked store to the volume that holds it.
  [ "$(stat -f %d "$source_data/.")" = "$(stat -f %d .)" ] ||
    fail "$source_data is on another volume, so it cannot be cloned"
  df -T apfs . >/dev/null 2>&1 || fail "cloning $source_data needs an APFS volume"
  cp -cR "$source_data/." .data.partial || fail "could not clone $source_data"
else
  cp -R --reflink=always "$source_data/." .data.partial || fail "could not clone $source_data"
fi

mv .data.partial .data
echo "setup_worktree: cloned $source_data to $PWD/.data" >&2
