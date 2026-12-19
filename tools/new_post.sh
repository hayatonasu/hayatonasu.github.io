#!/usr/bin/env bash
# One command from an Obsidian note to a ready-to-review branch.
#
#   tools/new_post.sh /path/to/note.md --slug my-post [--push]
#   tools/new_post.sh /path/to/note-ja.md --slug my-post --lang ja \
#       --original-lang en --translated-by claude --date 2026-12-18
#
# Everything except --push and --base is passed to tools/obsidian_to_post.py.
# It never touches the public branch: the post goes on its own branch,
# post/<slug>, cut from the base branch (default: public). Merging that
# branch into public is what publishes it, and stays your decision.
set -euo pipefail

BASE=public
PUSH=0
SLUG=""
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --push) PUSH=1 ;;
    --base) BASE="$2"; shift ;;
    --slug) SLUG="$2"; ARGS+=("$1" "$2"); shift ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done
[ -n "$SLUG" ] || { echo "error: pass --slug my-post-title" >&2; exit 1; }
SLUG="${SLUG%-ja}"
BRANCH="post/$SLUG"

cd "$(git rev-parse --show-toplevel)"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "error: you have uncommitted changes; commit or stash them first." >&2
  exit 1
fi

# Reuse the branch if it exists (e.g. adding the Japanese version of a post
# whose English version is already on it); otherwise cut it from the base.
if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
  git checkout "$BRANCH"
else
  git fetch origin "$BASE" 2>/dev/null || true
  START="origin/$BASE"
  git show-ref --verify --quiet "refs/remotes/$START" || START="$BASE"
  git checkout -b "$BRANCH" "$START"
fi

OUT="$(python3 tools/obsidian_to_post.py "${ARGS[@]}" | tee /dev/stderr)"
FILES="$(printf '%s\n' "$OUT" | sed -n 's/^wrote //p')"
[ -n "$FILES" ] || { echo "error: nothing was written" >&2; exit 1; }

# shellcheck disable=SC2086
git add -- $FILES
git commit -m "Add blog post: $(basename "$(printf '%s\n' "$FILES" | head -n1)" .md)"

if [ "$PUSH" = 1 ]; then
  git push -u origin "$BRANCH"
  echo "Pushed $BRANCH. Open a pull request into $BASE when you want it live."
else
  echo "Committed on $BRANCH. Review it, then: git push -u origin $BRANCH"
fi
