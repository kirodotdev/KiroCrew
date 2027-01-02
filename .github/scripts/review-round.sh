# shellcheck shell=bash
# Plan one AI review round: read the lane's memory and what the author changed since.
#
# Sourced, not executed, by the "Plan the review round" step of the GPT, Opus, Design and
# First Principles lanes, from the copy that step staged off the BASE commit together with
# review_rounds.py, which makes every decision. This file only fetches its inputs. The
# step that posts the comment sources it again for `round_save`.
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
# leaves its markers on the old side, because how it was resolved is the author's too. When
# one side deleted a file that the other modified, the old side takes what the base has: its
# file, or no file, so that a file only the author still has shows in full. In any other
# conflict, such as a rename, nothing shows what the author chose, so that fails.
round_delta() (
  . "$1/review-merge-base.sh"
  need "${2%%..*}"
  need "${2##*..}"
  need "$BASE_SHA"
  export LC_ALL=C GIT_INDEX_FILE="$1/merged.index"
  merged="$(git --attr-source="$BASE_SHA" merge-tree --write-tree --messages \
    --merge-base="${2%%..*}" "${RANGE%%..*}" "${2##*..}")" || [ "$?" -eq 1 ] || exit 1
  [ -z "$(grep '^CONFLICT (' <<< "$merged" | grep -vE '^CONFLICT \((content|add/add|modify/delete)\)')" ] || exit 1
  git read-tree "$(head -n 1 <<< "$merged")" || exit 1
  # `<mode> <object> <stage>TAB<path>`: stage 2 is the base's file, stage 3 the author's. Git
  # left the author's file in the tree when there is no stage 2. It quotes an odd path on both
  # ends of this pipe.
  awk -F '\t' '/^$/ { exit } $1 ~ / 2$/ { base[$2] } $1 ~ / 3$/ && !($2 in base) { print $2 }' \
    <<< "$merged" | git update-index --force-remove --stdin || exit 1
  tree="$(git write-tree)" || exit 1
  round_patch "$tree" "${RANGE##*..}" > "$1/delta.patch"
)

# round_fork DIR: where the pull request's own patch starts. RANGE starts there too, except
# in a checkout of GitHub's merge commit: that range starts at the tip of the base, and
# `<tip>..<head>` would hold the reverse of every base commit the branch does not have.
round_fork() (
  [ "${RANGE##*..}" != "$HEAD" ] || { printf '%s\n' "${RANGE%%..*}"; exit 0; }
  . "$1/review-merge-base.sh" >&2
  merge_base "${RANGE%%..*}" "$HEAD"
)

# round_memory DIR INTENT_FILE: the recorded decisions and running projects near this change,
# in DIR/memory.md. Only a lane that staged the script gets them, and a review runs without
# them when this fails.
round_memory() {
  local dir="$1" intent="$2"
  # An override makes no patch: nobody reads the list then.
  [ -s "$dir/project_memory.py" ] && [ -f "$dir/current.patch" ] || return 0
  if ! python3 -I "$dir/project_memory.py" --base "$BASE_SHA" --intent "$intent" \
    --patch "$dir/current.patch" --guide "$dir/project-memory.md" --out "$dir/memory" \
    > "$dir/memory.md"; then
    echo "::warning::Could not pick the recorded decisions near this change; the review runs without them."
    rm -f "$dir/memory.md"
  fi
}

# round_decided DIR INTENT_FILE: the docs/decisions/ entries that the description links and
# the base commit carries, as lines of the RFC status list that First Principles reads. The
# script is not in the lane's own files, so the lane gets no other record.
round_decided() {
  git show "$BASE_SHA:.github/scripts/project_memory.py" > "$1/decided.py" \
    && python3 -I "$1/decided.py" --linked --base "$BASE_SHA" --intent "$2" --out "$1/decided" \
    || echo "::warning::Could not read the decisions the description links; the RFC status list is without them." >&2
}

# round_plan DIR LANE MARKER INTENT_FILE: writes DIR/plan.json and the step outputs.
round_plan() {
  local dir="$1" lane="$2" marker="$3" intent="$4" outputs="$GITHUB_OUTPUT" previous="" delta=""
  round_comments > "$dir/comments.json" || return 1
  round_fork "$dir" > "$dir/fork" || return 1
  # An override runs no model, so no step may read a plan. A lane with one verdict still
  # writes one, to remember the goal and the size of the change the person released.
  if [ "${HUMAN_OVERRIDE:-}" = "true" ]; then
    case "$lane" in design | first-principles) outputs=/dev/null ;; *) return 0 ;; esac
  fi
  round_patch "${RANGE%%..*}" "${RANGE##*..}" > "$dir/current.patch" || return 1
  [ "$outputs" = /dev/null ] \
    || previous="$(python3 -I "$dir/review_rounds.py" previous --lane "$lane" --marker "$marker" \
      --comments "$dir/comments.json")" || return 1
  if [ -n "$previous" ]; then
    if round_delta "$dir" "$previous"; then
      delta="$dir/delta.patch"
    else
      echo "::warning::Could not compare with the change reviewed at $previous; this run reviews the whole diff as a first review."
    fi
  fi
  python3 -I "$dir/review_rounds.py" plan --lane "$lane" --marker "$marker" \
    --head "$HEAD" --fork "$(cat "$dir/fork")" \
    --comments "$dir/comments.json" --patch "$dir/current.patch" --delta "$delta" \
    --intent "$intent" --out "$dir" | tee -a "$outputs" || return 1
}

# round_carry DIR LANE: when this run has nothing to read, write the review text in the
# shape of a model transcript and name it as `exec_file`, so the steps that parse, scrub
# and post a review need no second path.
round_carry() {
  local dir="$1" lane="$2"
  [ -f "$dir/plan.json" ] || return 0
  [ "$(jq -r '.mode' "$dir/plan.json")" = "carry" ] || return 0
  python3 -I "$dir/review_rounds.py" carry --lane "$lane" --head "$HEAD" --out "$dir" \
    > "$dir/carry.md" || return 1
  jq -n --rawfile text "$dir/carry.md" '{type: "result", subtype: "success", result: $text}' \
    > "$dir/carry.json" || return 1
  echo "exec_file=$dir/carry.json" | tee -a "$GITHUB_OUTPUT"
}

# round_save DIR LANE MARKER OUTCOME FILE [REVIEW]: put this run's memory on the second
# line of the comment in FILE. OUTCOME is the lane's verdict word, or `override`. Call it
# last: the line is encoded text, which a check for credential shapes reads as one. A
# failure only warns, because without the line the next push gets a full review.
round_save() {
  local dir="$1" lane="$2" marker="$3" outcome="$4" file="$5" review="${6:-/dev/null}" line
  [ -f "$dir/comments.json" ] && [ -f "$file" ] || return 0
  [ "$(head -n 1 "$file")" = "$marker" ] || return 0
  case "$outcome" in
    PASS | clear) outcome="clear" ;;
    BLOCK | blocked) outcome="blocked" ;;
    override) ;;
    *) outcome="none" ;;
  esac
  # A notice that took a verdict's place names no reviewed head, so there is no pass in it.
  [ "$outcome" != "clear" ] || grep -Fq -- "-REVIEWED] $HEAD" "$file" || outcome="none"
  if ! line="$(python3 -I "$dir/review_rounds.py" record --lane "$lane" --marker "$marker" \
    --head "$HEAD" --comments "$dir/comments.json" --review "$review" --out "$dir" \
    --fork "$(cat "$dir/fork")" --outcome "$outcome")"; then
    echo "::warning::This lane's memory could not be written; the next push gets a full review."
    return 0
  fi
  [ -n "$line" ] || return 0
  {
    printf '%s\n%s\n' "$marker" "$line"
    tail -n +2 "$file"
    python3 -I "$dir/review_rounds.py" footer --lane "$lane" --out "$dir" <<< "$line" || true
  } > "$dir/comment.md"
  cp "$dir/comment.md" "$file"
}
