#!/usr/bin/env bash
# BENCH ONLY (crew/kirocrew-v2-test/ci-speed-bench) -- do not ship.
# Waits until every other job of this workflow run attempt has completed, then
# dispatches pr-readiness.yml for this pull request head, so the verdict does not
# wait for the 5-minute readiness sweep.
# Env: GH_TOKEN, PR, SHA, SELF (this job's name).
set -euo pipefail
repo="$GITHUB_REPOSITORY"
for _ in $(seq 1 240); do
  left="$(gh api --paginate \
    "repos/$repo/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT/jobs?per_page=100" \
    --jq ".jobs[] | select(.status != \"completed\" and .name != \"$SELF\") | .name" | wc -l)"
  if [ "$left" -eq 0 ]; then
    break
  fi
  sleep 15
done
gh workflow run pr-readiness.yml -R "$repo" --ref main -f pr="$PR" -f sha="$SHA"
echo "bench-nudge: dispatched pr-readiness for #$PR at $(date -u +%FT%TZ)"
