#!/bin/sh
# Give a linked git worktree its own copy-on-write clone of the main checkout's .data.
#
# Usage: setup_worktree.sh [DIRECTORY]   (default: the current directory)
#
# Does nothing in the main checkout, when the worktree already has .data, or when the
# main checkout has none. Fails rather than fall back to a full copy, because the store
# runs to many gigabytes. Messages go to stderr.
set -eu

cd "${1:-.}"
worktree=$(git rev-parse --show-toplevel)
git_dir=$(git rev-parse --path-format=absolute --git-dir)
common_dir=$(git rev-parse --path-format=absolute --git-common-dir)
[ "$git_dir" != "$common_dir" ] || exit 0

source_data=$(dirname "$common_dir")/.data
target_data=$worktree/.data
[ -d "$source_data" ] || exit 0
[ ! -e "$target_data" ] || exit 0

# Clone under a temporary name, so an interrupted clone is never taken for a whole store.
partial_data=$(mktemp -d "$worktree/.data.partial.XXXXXX")
trap 'rm -rf "$partial_data"' EXIT
trap 'exit 1' HUP INT TERM

clone_store() {
  if [ "$(uname)" = Darwin ]; then
    # cp -c copies in full across volumes, where cloning is impossible.
    [ "$(stat -f %d "$source_data")" = "$(stat -f %d "$worktree")" ] || return 1
    cp -cR "$source_data/." "$partial_data"
  else
    cp -R --reflink=always "$source_data/." "$partial_data"
  fi
}

if ! clone_store; then
  echo "setup_worktree: could not make a copy-on-write clone of $source_data; $worktree has no .data" >&2
  exit 1
fi

# Another process may have finished the same setup during the clone.
[ ! -e "$target_data" ] || exit 0
chmod 755 "$partial_data"
mv "$partial_data" "$target_data"
echo "setup_worktree: cloned $source_data to $target_data" >&2
