#!/bin/sh
# Install scripts/git_hooks into this clone. All of its worktrees share them.
set -eu

cd "$(dirname "$0")/.."
hooks_directory=$(git rev-parse --path-format=absolute --git-path hooks)
mkdir -p "$hooks_directory"

for source_hook in scripts/git_hooks/*; do
  installed_hook=$hooks_directory/$(basename "$source_hook")
  if [ -e "$installed_hook" ] && ! grep -q "Planets Console git hook" "$installed_hook"; then
    echo "install_git_hooks: $installed_hook is not one of ours; merge $source_hook into it by hand" >&2
    exit 1
  fi
  cp "$source_hook" "$installed_hook"
  chmod 755 "$installed_hook"
  echo "installed $installed_hook"
done
