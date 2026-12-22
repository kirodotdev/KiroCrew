#!/usr/bin/env bash
# BENCH ONLY (crew/kirocrew-v2-test/ci-speed-bench) -- do not ship.
# Waits until every workflow run that PR Readiness aggregates has completed for
# this pull request head, then dispatches pr-readiness.yml once, so the verdict
# does not wait for the readiness sweep. Advisory lanes are not waited for.
# Env: GH_TOKEN, PR, SHA.
set -euo pipefail
repo="$GITHUB_REPOSITORY"
lanes='["CI","Fast Gate","Build","Code Review","PR Hygiene","Issue Gate","PR Policy","Opus 5.5 Review","GPT 6.1 Review","Design Review","UX Review","First Principles Review","Security Scope Review","CodeQL","Internal Content Scan Gate","Sensitive Change Review"]'
for _ in $(seq 1 180); do
  sleep 20
  state="$(gh api "repos/$repo/actions/runs?head_sha=$SHA&per_page=100" --jq \
    "[.workflow_runs[] | select(.name as \$n | $lanes | index(\$n))] | [length, (map(select(.status != \"completed\")) | length)] | @tsv")"
  total="${state%%$'\t'*}"
  open="${state##*$'\t'}"
  if [ "$total" -gt 0 ] && [ "$open" -eq 0 ]; then
    gh workflow run pr-readiness.yml -R "$repo" --ref main -f pr="$PR" -f sha="$SHA"
    echo "bench-nudge: dispatched pr-readiness for #$PR at $(date -u +%FT%TZ)"
    exit 0
  fi
done
echo "::warning::bench-nudge: a readiness lane was still running after 60 minutes; nothing dispatched."
exit 1
