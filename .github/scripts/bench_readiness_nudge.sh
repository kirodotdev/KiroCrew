#!/usr/bin/env bash
# BENCH ONLY (crew/kirocrew-v2-test/ci-speed-bench) -- do not ship.
# Waits until every workflow run that PR Readiness aggregates (plus Sensitive
# Change Review) has completed for this pull request head, then dispatches
# pr-readiness.yml once, so the verdict does not wait for the readiness sweep.
# A round that re-runs the head counts only runs that started in this round:
# CI, Fast Gate, Build and CodeQL must each have a run started at most ten
# minutes before this run. A failed read is retried; on the 60-minute deadline nothing is
# dispatched.
# Env: GH_TOKEN, PR, SHA.
set -uo pipefail
repo="$GITHUB_REPOSITORY"
# The round starts when this run's attempt started (the push, or the re-run
# request), less a minute for lanes the same request started a moment sooner.
started="$(timeout 30 gh api "repos/$repo/actions/runs/$GITHUB_RUN_ID" --jq .run_started_at)" || exit 1
# Ten minutes back: the driver re-runs the nudge first and the lanes within
# seconds, while the round before started at least 35 minutes earlier.
ROUND_START="$(date -u -d "$started - 600 seconds" +%FT%TZ)"
deadline=$(( SECONDS + 3600 ))
echo "bench-nudge: round start $ROUND_START"
lanes='["CI","Fast Gate","Build","Code Review","PR Hygiene","Issue Gate","PR Policy","Opus 5.5 Review","GPT 6.1 Review","Design Review","UX Review","First Principles Review","Security Scope Review","CodeQL","Internal Content Scan Gate","Sensitive Change Review"]'
fresh='["CI","Fast Gate","Build","CodeQL"]'
while [ "$SECONDS" -lt "$deadline" ]; do
  sleep 20
  # One line: "<fresh lanes started this round> <open lanes>", or nothing on a failed read.
  state="$(timeout 30 gh api "repos/$repo/actions/runs?head_sha=$SHA&per_page=100" --jq "
    [.workflow_runs[] | select(.name as \$n | $lanes | index(\$n))] as \$runs
    | ([\$runs[] | select(.name as \$n | $fresh | index(\$n)) | select(.run_started_at >= \"$ROUND_START\") | .name] | unique | length) as \$fresh
    | ([\$runs[] | select(.status != \"completed\")] | length) as \$open
    | \"\(\$fresh) \(\$open)\"")" || { echo "read failed; retrying"; continue; }
  fresh_n="${state%% *}"
  open_n="${state##* }"
  if [ "$fresh_n" = 4 ] && [ "$open_n" = 0 ] && [ "$SECONDS" -lt "$deadline" ]; then
    if timeout 30 gh workflow run pr-readiness.yml -R "$repo" --ref main -f pr="$PR" -f sha="$SHA"; then
      echo "bench-nudge: dispatched pr-readiness for #$PR at $(date -u +%FT%TZ)"
      exit 0
    fi
    echo "dispatch failed; retrying"
  fi
done
echo "::warning::bench-nudge: a readiness lane was still running after 60 minutes; nothing dispatched."
exit 1
