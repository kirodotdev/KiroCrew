# shellcheck shell=bash
# The wide discovery of a GPT review: several passes with different lenses, one output.
#
# Sourced, not executed, by the discovery step of codex-review.yml and
# fork-gpt-review.yml, from the copy the "Plan the review round" step staged off the
# BASE commit. It needs `gpt_call` (each lane's gpt-model-fallback.sh) in scope.
#
# One pass finds only part of the defects in a change, and a pass repeated later finds
# another part. So a review that reads a lot of new code runs two waves of four passes;
# the second wave gets the titles the first one reported and looks for what is missing.
# The passes only propose candidates: the falsification pass that follows judges all of
# them.

# gpt_discovery_wave DIR WAVE UNTIL PROMPT_FILE COMMAND...
# Runs the wave's four passes at once, and a failed one once more. UNTIL is epoch seconds.
gpt_discovery_wave() {
  local dir="$1" wave="$2" until="$3" base="$4" attempt lens pass left
  shift 4
  for attempt in 1 2; do
    left=$(( until - $(date +%s) ))
    [ "$left" -ge 60 ] || return 0
    for lens in 1 2 3 4; do
      pass=$(( (wave - 1) * 4 + lens ))
      [ -s "$dir/pass-$pass.md" ] && continue
      [ "$attempt" -eq 1 ] || echo "Discovery pass $pass gave no answer; running it once more."
      python3 -I "$dir/review_rounds.py" lens --lane gpt --out "$dir" \
        --lens "$lens" --wave "$wave" > "$dir/pass-$pass.lens" || return 1
      (
        gpt_call "pass 1.$pass" "$dir/pass-$pass.md" "$dir/pass-$pass.log" "${left}s" \
          "$@" --output-last-message "$dir/pass-$pass.md" \
          "$(cat "$base" "$dir/pass-$pass.lens")" > /dev/null 2>&1 || rm -f "$dir/pass-$pass.md"
      ) &
    done
    wait
  done
}

# gpt_discover DIR OUT LOG PROMPT_FILE COMMAND...
# Writes every pass's candidates to OUT. Returns non-zero when fewer than 6 of the 8 passes
# answered: a review that saw less is incomplete. LOG gets the end of every failed pass's
# log, short enough that all eight fit in the 4,000 bytes the caller searches for a refusal.
# Both waves together stay under 50 minutes, inside the one-hour model session.
gpt_discover() {
  local dir="$1" out="$2" log="$3" base="$4" pass answered=0 start
  shift 4
  start="$(date +%s)"
  rm -f "$dir"/pass-*.md "$out"
  gpt_discovery_wave "$dir" 1 $(( start + 1500 )) "$base" "$@" || return 1
  gpt_discovery_wave "$dir" 2 $(( start + 3000 )) "$base" "$@" || return 1
  : > "$log"
  for pass in 1 2 3 4 5 6 7 8; do
    if [ -s "$dir/pass-$pass.md" ]; then
      answered=$((answered + 1))
    elif [ -s "$dir/pass-$pass.log" ]; then
      echo "--- discovery pass $pass gave no answer:"
      tail -c 2000 "$dir/pass-$pass.log"
      { echo; tail -c 450 "$dir/pass-$pass.log"; } >> "$log"
    fi
  done
  echo "Discovery: $answered of 8 passes answered."
  python3 -I "$dir/review_rounds.py" models --lane gpt --file "$GPT_MODELS_USED" || true
  [ "$answered" -ge 6 ] || return 1
  python3 -I "$dir/review_rounds.py" candidates --lane gpt --out "$dir" > "$out"
}
