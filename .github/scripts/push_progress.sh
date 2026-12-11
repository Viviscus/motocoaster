#!/bin/bash
# push_progress.sh <branch> <file>...  -> force-push the files as a one-commit branch (progress logs)
b=$1; shift
tmp=$(mktemp -d)
cp "$@" "$tmp"/ 2>/dev/null || true
cd "$tmp" || exit 0
git init -q -b p && git config user.name motocoaster-bot && git config user.email actions@users.noreply.github.com
git add -A && git commit -qm "progress $(date -u +%T)" && \
  git push -fq "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}" p:refs/heads/"$b" || true
rm -rf "$tmp"
