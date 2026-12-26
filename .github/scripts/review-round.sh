# shellcheck shell=bash
# Plan one AI review round: read the lane's memory and what the author changed since.
#
# Sourced, not executed, by the "Plan the review round" step of codex-review.yml and
# fork-gpt-review.yml, from the copy that step staged off the BASE commit together with
# review_rounds.py, which makes every decision. This file only fetches its inputs.
#
# Inputs, environment variables: GH_TOKEN, REPO, PR, HEAD (the pull request's head),
# BASE_SHA, RANGE (the two-dot range of the current patch) and, when a person overrode
# this lane, HUMAN_OVERRIDE=true.

# round_patch OLD NEW: the patch as git has it, with attributes read from the base commit.
round_patch() {
  git --attr-source="$BASE_SHA" diff --no-color --no-ext-diff --no-textconv --full-index "$1" "$2" 2>/dev/null \
    || git diff --no-color --no-ext-diff --no-textconv --full-index --text "$1" "$2"
}

# round_comments: the pull request's comments, as pages. A read that fails is not "no memory".
round_comments() {
  local attempt all
  for attempt in 1 2 3; do
    all="$(gh api "repos/$REPO/issues/$PR/comments?per_page=100" --paginate --slurp)" \
      && printf '%s\n' "$all" && return 0
    [ "$attempt" -eq 3 ] || sleep "$attempt"
  done
  echo "::error::Could not read this pull request's comments, so the lane cannot tell what it already reviewed. Failing closed; re-run this job." >&2
  return 1
}

# round_delta DIR RANGE: what the author changed since the last review, which read RANGE.
# Git merges the change of RANGE onto the base of this run. What then differs from the code
# of this run is the author's: a rebase, or a base that moved, leaves nothing. A conflict
# leaves its markers on the old side, because how it was resolved is the author's too. Only
# a conflict in the text leaves markers. In another one, such as a file the base deleted, git
# keeps one side and nothing shows what the author chose, so that fails.
round_delta() (
  . "$1/review-merge-base.sh"
  need "${2%%..*}"
  need "${2##*..}"
  need "$BASE_SHA"
  merged="$(LC_ALL=C git --attr-source="$BASE_SHA" merge-tree --write-tree --messages \
    --merge-base="${2%%..*}" "${RANGE%%..*}" "${2##*..}")" || [ "$?" -eq 1 ] || exit 1
  ! grep '^CONFLICT (' <<< "$merged" | grep -qvE '^CONFLICT \((content|add/add)\)' || exit 1
  round_patch "$(head -n 1 <<< "$merged")" "${RANGE##*..}" > "$1/delta.patch"
)

# round_fork DIR: where the pull request's own patch starts. RANGE starts there too, except
# in a checkout of GitHub's merge commit: that range starts at the tip of the base, and
# `<tip>..<head>` would hold the reverse of every base commit the branch does not have.
round_fork() (
  [ "${RANGE##*..}" != "$HEAD" ] || { printf '%s\n' "${RANGE%%..*}"; exit 0; }
  . "$1/review-merge-base.sh" >&2
  merge_base "${RANGE%%..*}" "$HEAD"
)

# round_plan DIR LANE MARKER INTENT_FILE: writes DIR/plan.json and the step outputs.
round_plan() {
  local dir="$1" lane="$2" marker="$3" intent="$4" previous fork delta=""
  round_comments > "$dir/comments.json" || return 1
  # An override runs no model, so there is nothing to plan; the memory is still needed.
  [ "${HUMAN_OVERRIDE:-}" != "true" ] || return 0
  round_patch "${RANGE%%..*}" "${RANGE##*..}" > "$dir/current.patch" || return 1
  fork="$(round_fork "$dir")" || return 1
  previous="$(python3 -I "$dir/review_rounds.py" previous --lane "$lane" --marker "$marker" \
    --comments "$dir/comments.json")" || return 1
  if [ -n "$previous" ]; then
    if round_delta "$dir" "$previous"; then
      delta="$dir/delta.patch"
    else
      echo "::warning::Could not compare with the change reviewed at $previous; this run reviews the whole diff as a first review."
    fi
  fi
  python3 -I "$dir/review_rounds.py" plan --lane "$lane" --marker "$marker" \
    --head "$HEAD" --fork "$fork" \
    --comments "$dir/comments.json" --patch "$dir/current.patch" --delta "$delta" \
    --intent "$intent" --out "$dir" | tee -a "$GITHUB_OUTPUT"
}
