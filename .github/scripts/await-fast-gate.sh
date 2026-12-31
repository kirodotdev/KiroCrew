#!/usr/bin/env bash
# The Fast Gate barrier's poll: read the Fast Gate run for THIS commit and fail
# closed until it concludes success, so ci.yml's heavy matrix never starts on a
# gate that was not confirmed. Invoked from the `await-fast-gate` job in
# .github/workflows/ci.yml with the identity of the commit under test in the
# environment:
#
#   GH_TOKEN REPO SHA EVENT BRANCH HEAD_REPO
#
# and nothing else. The job's step is one line -- `bash
# .github/scripts/await-fast-gate.sh` -- so this file IS the barrier's logic.
#
# The barrier only reads: every `gh api` call below is a GET, and the job's
# token is `actions: read` plus `checks: read` (and `contents: read` for the
# checkout). The one write that a superseded push needs, cancelling this CI
# run, belongs to the `cancel-superseded-run` job, which runs only on a push to
# main and runs this same file as a probe (see cancel-superseded-run.sh and
# SUPERSEDED_FILE below).
#
# ## Why a script and not an inline `run:` body
#
# The barrier is not enforced by GitHub: every property that makes its read
# trustworthy (identify the run by its full identity triple, fail closed in all
# three unreadable directions) is asserted by test_fast_gate_barrier.py. Keeping
# the body in a file lets that test run the WHOLE poll against a stubbed `gh` and
# a fake clock -- every classification case end to end, not just the jq selector
# and conclusion `case` as isolated fragments. The workflow gains nothing from
# carrying the shell inline, and the test gains coverage of the loop's control
# flow rather than its two islands alone.
#
# ## Why `.github/scripts/` and not the repo-root `scripts/`
#
# Root `scripts/` holds product and dev tooling a contributor runs by hand. This
# is workflow-only glue: it reads the commit identity ci.yml resolves from
# `github.event.*` and has exactly one caller. It lives next to the workflow that
# is its only caller, alongside the other extracted workflow scripts.
#
# ## Test seams (production defaults are exact)
#
# Five values are read through `${VAR:-default}` so the test can drive the loop
# without real waits; on the real runner none of them is set:
#
#   APPEAR_BUDGET   180   seconds a missing run is tolerated as the start-up race
#   STALL_BUDGET    720   seconds the barrier waits without news: failed reads in a
#                         row, or a fork run awaiting maintainer approval
#   TOTAL_BUDGET    2100  seconds the whole poll may run while something outside
#                         it still moves: a listed gate run that has not finished,
#                         or a spent rate limit whose reset is known
#   AWAIT_FG_NOW    date +%s   the clock; overridden with a script that prints a
#                              fake, advancing epoch so the budgets are reached in
#                              zero wall-clock time
#   AWAIT_FG_SLEEP  sleep      the wait between polls; overridden with `:` (a
#                              no-op) so the test spins the loop instantly
#
# `gh` and `jq` are found on PATH, which is also how the test substitutes a stub
# `gh`.
#
# ## Why two budgets
#
# A push to main can wait a long time for its gate through no fault of the code:
# fast-gate.yml keeps one running and one pending run per ref, so a gate run sits
# `pending` behind the one before it, then `queued` for a runner. Such a run
# usually goes on to pass, or is evicted by the next push (the supersession path
# below, which ends `cancelled`), and a spent installation rate limit can take
# most of an hour to reset. Failing at a short ceiling there reports a green
# commit red. So the long budget covers waits whose end the barrier can see
# coming, and the short one still ends a wait that has no news. The long budget
# is held so the job's timeout-minutes stays at 40: changes (15) plus
# backend-lint (25) already set that length at the head of ci.yml's longest
# needs chain, which merge-queue-readiness.yml's poll budget is sized to.
#
# ## The probe switch
#
# SUPERSEDED_FILE is unset in the barrier job. cancel-superseded-run.sh sets it
# to a path when it runs this file as a probe: a proven supersession is then
# written to that file and the probe exits 1 at once instead of waiting. Every
# other outcome is the barrier's own, so the probe and the barrier reach their
# verdicts by the same code. The switch can only end the script with a non-zero
# exit; it never reaches the `success)` arm.

set -euo pipefail

# Both workflows start from the same webhook, so Fast Gate's run may not
# be visible for the first few seconds. APPEAR_BUDGET covers that race;
# after it, a missing run is a real misconfiguration and fails.
APPEAR_BUDGET="${APPEAR_BUDGET:-180}"
STALL_BUDGET="${STALL_BUDGET:-720}"
TOTAL_BUDGET="${TOTAL_BUDGET:-2100}"
# Seconds between listing reads once the run is listed and still pending. Each
# read is one call against the repository's shared REST quota, paid by every CI
# run for as long as its gate run takes, so the interval is the barrier's whole
# steady-state cost. The price of a longer one is that a finished gate is seen
# up to one interval after it concludes.
POLL_INTERVAL=60
# The same wait when this file runs as the probe (see "The probe switch"). The
# barrier proves a supersession and then waits CANCEL_WAIT for the cancel; the
# probe finds the same proof up to one of its own intervals later, and the
# cancel it sends may take LAND_BUDGET (cancel-superseded-run.sh) to land. So
# CANCEL_WAIT has to cover this interval plus LAND_BUDGET, and the probe keeps
# the shorter wait. Only a push to main runs the probe.
PROBE_POLL_INTERVAL=30
# A failed read is retried after 10s, doubling to this cap, so an API outage is
# not hammered for the STALL budget it may last.
READ_RETRY_CAP=60

# The clock and the wait, read through a seam that defaults to the real tools.
# `now` is a function so the test can point it at a fake-clock command; without
# an override it is `date +%s`, unchanged.
now() { ${AWAIT_FG_NOW:-date +%s}; }
nap() { ${AWAIT_FG_SLEEP:-sleep} "$1"; }

# How long the barrier waits, once it has proven its gate run superseded, for
# the cancel-superseded-run job to cancel this run before it fails closed; and
# how far past a gate run's cancellation the run that evicted it may report its
# start, which is also how long a gate run that never started is re-listed for
# that run (see prove_superseded). The job's timeout-minutes covers
# TOTAL_BUDGET plus SUPERSEDE_SLACK plus CANCEL_WAIT.
CANCEL_WAIT=150
SUPERSEDE_SLACK=60
SUPERSEDE_RELIST=10
SUPERSEDED_FILE="${SUPERSEDED_FILE:-}"
if [ -n "$SUPERSEDED_FILE" ]; then
  POLL_INTERVAL="$PROBE_POLL_INTERVAL"
fi

# A cancelled gate on a push to main that was SUPERSEDED, not judged.
#
# On a push, fast-gate.yml and ci.yml each keep one running and one pending run
# per ref, and a run entering the group evicts the pending one as `cancelled`
# before any of its jobs start. The two groups drain independently, so this CI
# run can be running while its Fast Gate run still waits; the next push to main,
# or a re-run of an older Fast Gate run, then evicts it. Nothing judged this
# commit, so the outcome that fits is the one a CI run evicted from its own
# group gets: `cancelled`. The cancel-superseded-run job makes the same proof
# and cancels the run; this job waits for that while it is still running, so it
# ends `cancelled` rather than `failure`. The heavy matrix is never released on
# this path.
#
# Supersession is proven from two reads, never assumed:
#   1. the cancelled gate run's attempt has no jobs, so it never started; and
#   2. another Fast Gate push run on this branch started between the gate run's
#      creation and its cancellation (plus SUPERSEDE_SLACK seconds); the one
#      that started closest to the cancellation is named as the run whose entry
#      into the group evicted it.
# Proven, EVICTOR names that run; a read that fails, or a proof that does not
# hold, leaves EVICTOR empty and the caller fails closed as for any other
# cancelled gate. Only a push reaches this: a pull request's CI run is cancelled
# together with its gate run, and a merge group's ref is unique to the group.
EVICTOR=""
prove_superseded() {
  local gate="$1" gid attempt created cancelled_at jobs njobs others
  EVICTOR=""
  gid="$(printf '%s' "$gate" | jq -r '.id')"
  attempt="$(printf '%s' "$gate" | jq -r '.run_attempt // 1')"
  created="$(printf '%s' "$gate" | jq -r '.created_at // ""')"
  cancelled_at="$(printf '%s' "$gate" | jq -r '.updated_at // ""')"
  if [ -z "$created" ] || [ -z "$cancelled_at" ]; then
    echo "::warning::Cannot tell whether the cancelled Fast Gate run was superseded" \
         "(missing run timestamps)."
    return 0
  fi

  if ! jobs="$(gh api --method GET \
    "repos/$REPO/actions/runs/$gid/attempts/$attempt/jobs" -f per_page=1 2>/dev/null)"; then
    echo "::warning::Could not read the jobs of the cancelled Fast Gate run $gid," \
         "so it is not treated as superseded."
    return 0
  fi
  njobs="$(printf '%s' "$jobs" | jq -r '.total_count // "unknown"' 2>/dev/null || echo unknown)"
  if [ "$njobs" != "0" ]; then
    # It started (or its jobs could not be counted): a gate that ran on this
    # commit and was then cancelled is a verdict, and it fails closed.
    return 0
  fi

  # The run that evicted the gate enters the group at the moment of the cancel,
  # and the workflow-runs listing can show it (or its run_started_at) only
  # seconds later. A gate that never started is therefore re-listed every
  # SUPERSEDE_RELIST seconds for up to SUPERSEDE_SLACK seconds before the proof
  # is given up, so the probe, which reads right after the cancel, and the
  # barrier, which may read a poll later, reach the same verdict.
  local relist_until
  relist_until=$(( $(now) + SUPERSEDE_SLACK ))
  while :; do
    if ! others="$(gh api --method GET \
      "repos/$REPO/actions/workflows/fast-gate.yml/runs" \
      -f "event=push" -f "branch=$BRANCH" -f per_page=100 2>/dev/null)"; then
      echo "::warning::Could not list Fast Gate runs on $BRANCH, so the cancelled" \
           "run $gid is not treated as superseded."
      return 0
    fi
    find_evictor "$others" "$gid" "$created" "$cancelled_at"
    if [ -n "$EVICTOR" ] || [ "$(now)" -ge "$relist_until" ]; then
      return 0
    fi
    nap "$SUPERSEDE_RELIST"
  done
}

# Names the run in a Fast Gate listing that started inside the gate run's
# eviction window, or leaves EVICTOR empty.
find_evictor() {
  local others="$1" gid="$2" created="$3" cancelled_at="$4"
  EVICTOR="$(printf '%s' "$others" \
    | jq -r --arg branch "$BRANCH" --arg repo "$HEAD_REPO" --argjson gid "$gid" \
        --arg from "$created" --arg to "$cancelled_at" --argjson slack "$SUPERSEDE_SLACK" \
        '(.workflow_runs // [])
         | map(select(.id != $gid
                      and .event == "push"
                      and .head_branch == $branch
                      and .head_repository.full_name == $repo
                      and (.run_started_at // "") != ""))
         | map(select((.run_started_at | fromdateiso8601) as $t
                      | $t >= ($from | fromdateiso8601)
                        and $t <= (($to | fromdateiso8601) + $slack)))
         | if length == 0 then ""
           else (min_by((.run_started_at | fromdateiso8601) - ($to | fromdateiso8601)
                        | if . < 0 then -. else . end)
                 | "\(.html_url) (\(.head_sha[0:10]))") end' \
        2>/dev/null || echo "")"
}

# A proven supersession. As the probe, record it and stop: the cancel job acts
# on the file. As the barrier, wait while the cancel job cancels this run, and
# fail closed if that does not happen within CANCEL_WAIT.
on_superseded() {
  local gurl="$1" proof waited_from
  proof="Fast Gate run $gurl never started: it was evicted from its concurrency group when $EVICTOR entered it."
  if [ -n "$SUPERSEDED_FILE" ]; then
    printf '%s\n' "$proof" > "$SUPERSEDED_FILE"
    exit 1
  fi
  echo "::warning::$proof Nothing judged this commit, so the Cancel Superseded Run" \
       "job cancels this CI run, and this job waits for that instead of reporting" \
       "a failure. For a verdict on this commit, re-run that Fast Gate run, then this run."
  waited_from="$(now)"
  while [ $(( $(now) - waited_from )) -lt "$CANCEL_WAIT" ]; do
    nap 10
  done
  echo "::error::This run was not cancelled within ${CANCEL_WAIT}s of proving its" \
       "Fast Gate run superseded (see the Cancel Superseded Run job), so it fails" \
       "closed and the matrix stays unreleased."
  exit 1
}

# A run whose status lags its jobs. GitHub rolls finished jobs up into the run
# asynchronously, and the run-level status has been seen reading `in_progress`
# for over 30 minutes after every job of it concluded `success`. So once at the
# STALL budget (for a run reading `in_progress`) and again at the TOTAL budget,
# before failing closed, the barrier reads the run's jobs: when the
# run is on its first attempt, the attempt has jobs, every one is `completed`
# with `success` or `skipped`, at
# least one is `success`, and the newest finished at least ROLLUP_SETTLE seconds
# ago (so a job that `needs:` the others has had time to be created), the gate
# is green in fact and the matrix is released with a warning saying why. Any
# read failure, an unfinished or failed job, or a run awaiting fork approval
# keeps the fail-closed exit, and says in the log which condition it was: a
# decline is otherwise indistinguishable from the barrier never having looked,
# which leaves the only error naming the run-level status that is not what
# withheld the release. Read only, like every other call here.
ROLLUP_SETTLE=60
JOBS_SEEN=""
jobs_all_passed() {
  local gate="$1" gid attempt jobs verdict
  JOBS_SEEN=""
  gid="$(printf '%s' "$gate" | jq -r '.id')"
  attempt="$(printf '%s' "$gate" | jq -r '.run_attempt // 1')"
  # A later attempt lists only the jobs it ran again, so one green job there
  # says nothing about another job that failed in an earlier attempt. Only a
  # first attempt holds every job of the run.
  if [ "$attempt" != "1" ]; then
    echo "::warning::Fast Gate run $gid is on attempt $attempt; a later attempt's job list leaves out earlier attempts, so its status is taken as read."
    return 1
  fi
  if ! jobs="$(gh api --method GET \
    "repos/$REPO/actions/runs/$gid/attempts/$attempt/jobs" -f per_page=100 2>/dev/null)"; then
    echo "::warning::Could not read the jobs of Fast Gate run $gid, so its status is taken as read."
    return 1
  fi
  # Every answer carries its reason, because a bare "no" is indistinguishable in
  # the log from never having consulted the jobs at all. The conditions are the
  # ones above and the verdict they produce is unchanged; only the text is new.
  #
  # Two guards on the text itself, both so the reason survives to be read:
  #   * the whole verdict is collapsed onto one line (`gsub`, applied to every
  #     branch rather than to the job names alone, so no field interpolated
  #     here or added later can reopen it). `jq -r` prints an embedded newline
  #     as a real break, which would cut the annotation short and let the
  #     remainder be read as another runner command -- the one thing a
  #     diagnostic must not do. Names are workflow-authored, so on a fork PR
  #     they are the fork's text (which already supplies this step's own run:,
  #     so this is legibility, not a trust boundary).
  #   * a `completed_at` jq cannot parse drops out of $done (`try ... catch`)
  #     instead of erroring the whole program, which would have reported the
  #     catch-all "could not be parsed" over the real reason. Dropping it still
  #     trips the count check below, so no input changes verdict.
  verdict="$(printf '%s' "$jobs" \
    | jq -r --argjson now "$(now)" --argjson settle "$ROLLUP_SETTLE" \
        '(.jobs // []) as $j
         | ($j | map(select(.status != "completed"
                            or (.conclusion != "success" and .conclusion != "skipped"))))
             as $bad
         | ($j | map(.completed_at // "" | select(. != "")
                     | (try fromdateiso8601 catch empty))) as $done
         | if (.total_count // -1) <= 0 or ($j | length) != .total_count
           then "no the attempt lists \($j | length) job(s) against total_count=\(.total_count // -1)"
           elif ($bad | length) > 0
           then "no \($bad | length) of \($j | length) job(s) are not completed-green: "
                + ($bad
                   | map("\(.name // .id)=\(.status)/\(.conclusion // "null")")
                   | join(", "))
           elif ($j | any(.conclusion == "success")) | not
           then "no all \($j | length) job(s) were skipped, so no gate ran"
           elif ($done | length) != ($j | length)
           then "no \(($j | length) - ($done | length)) of \($j | length) job(s) report no completed_at"
           elif ($now - ($done | max)) < $settle
           then "no the newest job finished \($now - ($done | max))s ago, inside the \($settle)s settle"
           else "yes \($j | length)" end
         | gsub("[\r\n]+"; " ")' 2>/dev/null \
    || echo "no the jobs read could not be parsed")"
  case "$verdict" in
    yes\ *)
      JOBS_SEEN="${verdict#yes }"
      return 0
      ;;
  esac
  echo "::warning::Fast Gate run $gid: its jobs do not prove it green, so its status is taken as read -- ${verdict#no }"
  return 1
}

# Release the matrix, with the warning that says why, when a run that still
# reads unfinished has every job completed green (see jobs_all_passed); return
# otherwise. Reads $url, $status and $elapsed from the poll below.
release_if_jobs_green() {
  if jobs_all_passed "$1"; then
    echo "::warning::Fast Gate run $url still reads '$status' after ${elapsed}s, but all" \
         "$JOBS_SEEN of its jobs completed green at least ${ROLLUP_SETTLE}s ago: GitHub has" \
         "not rolled them up into the run yet. Releasing the heavy jobs."
    exit 0
  fi
}

# Prints the newest run of listing $1 that carries this commit's whole identity,
# or `null` when it holds none.
#
# `branch=` is passed to the API as a narrowing hint, but the match is
# re-asserted here: a filter the server silently ignores would hand
# back another PR's run, and selecting max_by(.id) out of an unfiltered
# list would pick the NEWEST such run -- the most likely one to be a
# different PR's. Filter first, collapse second.
select_latest() {
  printf '%s' "$1" \
    | jq -c --arg branch "$BRANCH" --arg repo "$HEAD_REPO" \
        '[(.workflow_runs // [])[]
          | select(.head_branch == $branch)
          | select(.head_repository.full_name == $repo)]
         | if length == 0 then null else max_by(.id) end'
}

# Wraps the run objects on stdin, one JSON each, as a listing of this commit's
# own Fast Gate runs for this event, so a fallback answer reaches the selector
# in the shape the listing would have had.
as_listing() {
  jq -cs --arg sha "$SHA" --arg event "$EVENT" \
    '{workflow_runs: [.[] | select(.path == ".github/workflows/fast-gate.yml"
                                   and .event == $event and .head_sha == $sha)]}'
}

# The Fast Gate run id a fallback found: later polls read just that run, so one
# still pending past the appear budget costs one read per poll, not a walk.
FALLBACK_FG_ID=""
FALLBACK_LISTING=""

# The head_sha listing is a filtered search that can answer no runs for a
# commit whose runs exist, so an empty listing is read through the commit's
# check-runs (every row, filter=all) before it becomes a verdict: an Actions
# job's check-run names its run as `details_url` =
# .../<repo>/actions/runs/<run id>/job/<job id>. Sets FALLBACK_LISTING to the
# Fast Gate runs those name for this event on $SHA, in the listing's shape; the
# selector re-asserts the branch and head repository as for the listing. A
# named run that cannot be read fails the read, so the poll counts it
# unreadable, never missing. It sets globals instead of printing, so the caller
# runs it in this shell, not in a $(...) subshell that would drop the memo.
runs_from_check_runs() {
  local ids id run found=""
  if [ -n "$FALLBACK_FG_ID" ]; then
    run="$(gh api --method GET "repos/$REPO/actions/runs/$FALLBACK_FG_ID")" || return 1
    FALLBACK_LISTING="$(printf '%s' "$run" | as_listing)" || return 1
    return 0
  fi
  ids="$(gh api --method GET --paginate \
    "repos/$REPO/commits/$SHA/check-runs?per_page=100&filter=all" \
    | jq -rs --arg repo "$REPO" '
      [.[].check_runs[]? | (.details_url // "")
       | select(contains("/" + $repo + "/actions/runs/"))
       | split("/actions/runs/")[1] | split("/")[0]
       | select(test("^[0-9]+$"))]
      | unique | .[]')" || return 1
  for id in $ids; do
    run="$(gh api --method GET "repos/$REPO/actions/runs/$id")" || return 1
    found="$found$run"$'\n'
  done
  FALLBACK_LISTING="$(printf '%s' "$found" | as_listing)" || return 1
  FALLBACK_FG_ID="$(select_latest "$FALLBACK_LISTING" 2>/dev/null | jq -r '.id? // empty')"
}

started="$(now)"
seen=false
# When the barrier last learned something: a listing read that answered, or the
# end of a wait for a known rate-limit reset. Failed reads are bounded by the
# STALL budget counted from here, so one failure after a long, informed wait is
# retried instead of ending the job at once.
informed="$started"
retry_nap=10
stall_checked=false

while :; do
  loop_at="$(now)"
  elapsed=$(( loop_at - started ))

  # A read that ERRORS is not a run that is absent. The listing call's stderr
  # is kept, so a rate limit or 5xx is named in the log, and a failed read
  # never spends the APPEAR budget: it only proves the barrier could not look.
  # Failed reads in a row are retried with backoff and bounded by the STALL
  # budget (and the TOTAL one), so an API that stays down fails closed -- with
  # a message that says the code was never judged.
  read_err=""
  if ! runs="$(gh api --method GET \
    "repos/$REPO/actions/workflows/fast-gate.yml/runs" \
    -f "head_sha=$SHA" -f "event=$EVENT" -f "branch=$BRANCH" \
    -f per_page=100 2>"${TMPDIR:-/tmp}/await-fg-err.$$")"; then
    read_err="$(head -c 300 "${TMPDIR:-/tmp}/await-fg-err.$$" 2>/dev/null | tr '\n' ' ')"
    runs=""
  # A listing holding no run of THIS commit's identity (none, or only another
  # PR's or fork's run on this head) is read through the check-runs, but only
  # from the APPEAR budget on: before it an empty answer is the start-up race,
  # and a walk spends one paginated check-runs read plus one read per named run
  # of the shared quota (one read once the id is known). A failed fallback read
  # is a failed read; an unparseable listing skips it.
  elif [ "$elapsed" -ge "$APPEAR_BUDGET" ] \
      && [ "$(select_latest "$runs" 2>/dev/null)" = "null" ]; then
    if runs_from_check_runs 2>"${TMPDIR:-/tmp}/await-fg-err.$$"; then
      runs="$FALLBACK_LISTING"
    else
      read_err="check-runs read failed: $(head -c 300 "${TMPDIR:-/tmp}/await-fg-err.$$" 2>/dev/null | tr '\n' ' ')"
      runs=""
    fi
  fi
  rm -f "${TMPDIR:-/tmp}/await-fg-err.$$"

  if [ -n "$read_err" ] || [ -z "$runs" ]; then
    echo "::warning::Fast Gate listing read failed after ${elapsed}s: ${read_err:-empty response}"
    blind=$(( loop_at - informed ))
    if [ "$blind" -ge "$STALL_BUDGET" ] || [ "$elapsed" -ge "$TOTAL_BUDGET" ]; then
      echo "::error::CI infrastructure, not a test failure: Fast Gate listing unreadable" \
           "after ${elapsed}s (${read_err:-empty response}). The gates were never judged," \
           "so the matrix is not cleared to run; this is not a verdict on the code --" \
           "re-run this job."
      exit 1
    fi
    # A spent PRIMARY limit cannot clear in seconds, so retrying at that pace
    # only repeats the failure. Read when the REST bucket resets (`/rate_limit`
    # is not counted against the quota): wait for it when it falls inside what
    # is left of the TOTAL budget, and fail at once naming it when it does not.
    # A secondary limit, or a reset that cannot be read, keeps the backoff retry.
    if printf '%s' "$read_err" | grep -qi 'rate limit'; then
      reset="$(gh api --method GET rate_limit \
        --jq '.resources.core | select(.remaining == 0) | .reset' 2>/dev/null || true)"
      if [[ "$reset" =~ ^[0-9]+$ ]]; then
        delay=$(( reset - $(now) + 5 ))
        [ "$delay" -ge 10 ] || delay=10
        left=$(( TOTAL_BUDGET - elapsed ))
        if [ "$delay" -gt "$left" ]; then
          echo "::error::CI infrastructure, not a test failure: the installation API rate" \
               "limit is spent and resets in ${delay}s, past the ${left}s left of this job's" \
               "${TOTAL_BUDGET}s budget. The gates were never judged, so the matrix is not" \
               "cleared to run; this is not a verdict on the code -- re-run this job after" \
               "the reset."
          exit 1
        fi
        echo "::warning::The installation API rate limit is spent; waiting ${delay}s for the reset."
        nap "$delay"
        informed="$(now)"
        retry_nap=10
        continue
      fi
    fi
    nap "$retry_nap"
    retry_nap=$(( retry_nap * 2 ))
    [ "$retry_nap" -le "$READ_RETRY_CAP" ] || retry_nap="$READ_RETRY_CAP"
    continue
  fi
  informed="$loop_at"
  retry_nap=10

  # A selector that FAILS is not a listing with no match, and the difference is
  # the whole diagnosis: the read above already succeeded, so "no run found"
  # would send the author hunting for a missing Fast Gate run when the response
  # was simply unparseable. Kept apart the way the read-failure branch above
  # keeps its own cause.
  select_err=""
  if ! latest="$(select_latest "$runs" 2>/dev/null)"; then
    select_err="the listing read back but jq could not select a run from it"
    latest=null
  fi

  if [ "$latest" = "null" ] || [ -z "$latest" ]; then
    if [ -n "$select_err" ]; then
      echo "::warning::Fast Gate listing unusable after ${elapsed}s: $select_err"
    fi
    if [ "$elapsed" -ge "$APPEAR_BUDGET" ]; then
      if [ -n "$select_err" ]; then
        echo "::error::The Fast Gate listing for $SHA on $HEAD_REPO@$BRANCH" \
             "($EVENT) could not be parsed after ${elapsed}s, so no run could be" \
             "named: $select_err. The gates cannot be confirmed, so the matrix" \
             "is not cleared to run; this is not a verdict on the code."
      else
        echo "::error::No Fast Gate run found for $SHA on $HEAD_REPO@$BRANCH" \
             "($EVENT) after ${elapsed}s. The gates cannot be confirmed, so the" \
             "matrix is not cleared to run."
      fi
      exit 1
    fi
    nap 10
    continue
  fi

  status="$(printf '%s' "$latest" | jq -r '.status')"
  conclusion="$(printf '%s' "$latest" | jq -r '.conclusion // ""')"
  url="$(printf '%s' "$latest" | jq -r '.html_url')"

  if [ "$seen" = false ]; then
    echo "Fast Gate run: $url"
    seen=true
  fi

  if [ "$status" = "completed" ]; then
    # A push's gate run evicted before it started is superseded, not decided:
    # proven, this job waits to be cancelled (or, as the probe, records the
    # proof) and never returns; otherwise the case below fails closed on
    # `cancelled` like any other non-success.
    if [ "$conclusion" = "cancelled" ] && [ "$EVENT" = "push" ]; then
      prove_superseded "$latest"
      if [ -n "$EVICTOR" ]; then
        on_superseded "$url"
      fi
    fi
    case "$conclusion" in
      success)
        echo "Fast Gate passed. Releasing the heavy jobs."
        exit 0
        ;;
      action_required)
        # A fork run still awaiting maintainer approval is reported as
        # completed/action_required. That is pending, not decided, so keep
        # polling under STALL_BUDGET -- otherwise which of the two pending
        # runs a maintainer approves first decides whether the matrix runs.
        status="awaiting maintainer approval"
        ;;
      *)
        echo "::error::Fast Gate concluded '$conclusion' ($url)." \
             "Fix the gate it reports; the heavy jobs are skipped on purpose."
        exit 1
        ;;
    esac
  fi

  # A run awaiting approval moves only when a person acts, so it gets the STALL
  # budget; a run that is pending, queued or in progress moves on its own (or is
  # evicted, which the supersession path above turns into `cancelled`), so it
  # gets the TOTAL budget.
  deadline="$TOTAL_BUDGET"
  if [ "$status" = "awaiting maintainer approval" ]; then
    deadline="$STALL_BUDGET"
    [ "$deadline" -le "$TOTAL_BUDGET" ] || deadline="$TOTAL_BUDGET"
  fi

  if [ "$elapsed" -ge "$deadline" ]; then
    if [ "$status" != "completed" ] && [ "$status" != "awaiting maintainer approval" ]; then
      release_if_jobs_green "$latest"
    fi
    echo "::error::CI infrastructure, not a test failure: Fast Gate still '$status' after" \
         "${elapsed}s ($url). Failing closed rather than starting the matrix unverified." \
         "This is not a verdict on the code: re-run this job once that run completes."
    exit 1
  fi

  # A run whose status lags its jobs is read once at the STALL budget too, so a
  # gate that finished green is not held for the whole TOTAL budget.
  if [ "$stall_checked" = false ] && [ "$status" = "in_progress" ] \
      && [ "$elapsed" -ge "$STALL_BUDGET" ]; then
    stall_checked=true
    release_if_jobs_green "$latest"
  fi

  # The steady-state wait, while the run is listed but not decided: this is
  # the nap that sets how many listing reads every CI run spends against the
  # repository's shared REST quota. It is clamped to the time left before the
  # deadline, so the budget is checked at the deadline rather than up to one
  # interval past it, which keeps TOTAL_BUDGET plus CANCEL_WAIT inside the job's
  # timeout-minutes. It is clamped the same way to the STALL budget while the
  # jobs read there is still owed, so a gate whose status lags its green jobs is
  # released at that budget and not up to one interval after it. The start-up
  # race keeps a 10s wait, a failed read backs off from 10s, and the cancel wait
  # makes no API call.
  wait="$POLL_INTERVAL"
  left=$(( deadline - elapsed ))
  if [ "$left" -gt 0 ] && [ "$left" -lt "$wait" ]; then
    wait="$left"
  fi
  if [ "$stall_checked" = false ]; then
    left=$(( STALL_BUDGET - elapsed ))
    if [ "$left" -gt 0 ] && [ "$left" -lt "$wait" ]; then
      wait="$left"
    fi
  fi
  nap "$wait"
done
