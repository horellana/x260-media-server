#!/usr/bin/env bash
# Usage: commit-kernel-update.sh PATCH VERSION OUT_BUNDLE
# Runs check-kernel-update.sh, commits exactly the tree it checked on top of
# HEAD, writes that one commit to OUT_BUNDLE and prints its id.  The commit is
# not signed: nothing authenticates this repository.  No ref, index or file of
# the repository changes, and no hook runs.
set -euo pipefail
export LC_ALL=C

die() {
  echo "error: $*" >&2
  exit 1
}

(($# == 3)) || { echo "usage: ${0##*/} PATCH VERSION OUT_BUNDLE" >&2; exit 2; }
patch=$1 version=$2
out=$(realpath -m -- "$3")
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

# the bot's identity and the commit do not depend on the caller's settings
unset "${!GIT_@}"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_NO_REPLACE_OBJECTS=1
g() { git -C "$repo" -c core.hooksPath=/dev/null "$@"; }

base=$(g rev-parse --verify 'HEAD^{commit}') || die "cannot read HEAD"
checked=$("$repo/kernel/scripts/check-kernel-update.sh" "$patch" "$version") || exit
tree=${checked#tree }
[[ $tree =~ ^[0-9a-f]{40}$ ]] || die "unexpected output of the check: $checked"
[[ $(g rev-parse HEAD) == "$base" ]] || die "HEAD moved during the check"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

name="Kernel update bot"
email="kernel-update-bot@noreply.invalid"
commit=$(GIT_AUTHOR_NAME=$name GIT_AUTHOR_EMAIL=$email \
  GIT_COMMITTER_NAME=$name GIT_COMMITTER_EMAIL=$email \
  g commit-tree \
  -p "$base" -m "chore(kernel): actualizar a Linux $version" "$tree" </dev/null) ||
  die "cannot make the commit"

# A bundle needs a ref; it is made in a scratch repository that borrows the
# objects, so the refs of this one stay as they are.
objects=$(g rev-parse --path-format=absolute --git-path objects)
git init -q --bare --template= "$tmp/repo"
echo "$objects" >"$tmp/repo/objects/info/alternates"
git -C "$tmp/repo" update-ref refs/heads/kernel-update "$commit"
git -C "$tmp/repo" bundle create -q "$out" refs/heads/kernel-update "^$base" ||
  die "cannot write $out"
echo "$commit"
