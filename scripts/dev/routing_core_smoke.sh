#!/usr/bin/env bash
# Real-gateway smoke test of the event-routing core (routing.core=on).
#
# Boots THIS worktree's gateway on 127.0.0.1 only, with a throwaway KIROCREW_HOME
# whose config turns routing.core on, drives one event per source and prints one
# PASS / FAIL / SKIP line per step. Exit status is the number of FAIL lines.
#
#   scripts/dev/routing_core_smoke.sh            # from the worktree root
#   KEEP_HOME=1 scripts/dev/routing_core_smoke.sh  # keep the temp home for a look
#
# Needs the worktree's .venv (see CONTRIBUTING.md) and an OS sandbox backend for
# the agent turns (Linux user namespaces or macOS sandbox-exec). It never widens
# the sandbox: on a host without one, the routing steps still pass and the
# "turn completed" steps FAIL with the sandbox message. Two steps start a real
# model turn (the Run Now job and the webhook), so the run spends two turns.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PORT="${SMOKE_PORT:-6797}"
HOME_DIR="$(mktemp -d "${TMPDIR:-/tmp}/routing-core-smoke.XXXXXX")"
BASE="http://127.0.0.1:$PORT"
# Every request here is to this host's own loopback gateway: no proxy may see it,
# the owner token included.
export no_proxy='*' NO_PROXY='*'
LOG="$HOME_DIR/gateway.log"
OUT="$HOME_DIR/stdout.log"
FAILS=0

step() { # step <PASS|FAIL|SKIP> <name> [detail]
  printf '%-4s %-44s %s\n' "$1" "$2" "${3:-}"
  [ "$1" = FAIL ] && FAILS=$((FAILS + 1))
  return 0
}

cleanup() {
  [ -n "${GW_PID:-}" ] && kill "$GW_PID" 2>/dev/null && wait "$GW_PID" 2>/dev/null
  rm -f "$HOME_DIR/.smoke-token" "$HOME_DIR/.smoke-jar"
  if [ -z "${KEEP_HOME:-}" ]; then rm -rf "$HOME_DIR"; else echo "home kept: $HOME_DIR"; fi
}
trap cleanup EXIT

cat >"$HOME_DIR/config.json" <<'JSON'
{"routing": {"core": "on"}, "agent": {"log_level": "info"}}
JSON

cd "$ROOT"
KIROCREW_BIND=127.0.0.1 KIROCREW_HOME="$HOME_DIR" KIROCREW_PORT="$PORT" \
  ./dev-backend.sh --no-open --json-ready --headless --approval reads >"$OUT" 2>&1 &
GW_PID=$!

for _ in $(seq 1 120); do
  grep -q KIROCREW_READY "$OUT" 2>/dev/null && break
  kill -0 "$GW_PID" 2>/dev/null || break
  sleep 1
done
if ! grep -q KIROCREW_READY "$OUT"; then
  step FAIL "gateway boot" "no KIROCREW_READY in 120 s; see $OUT"
  exit "$FAILS"
fi
step PASS "gateway boot" "port $PORT, home $HOME_DIR"

# The startup token is traded once for a session cookie (the dashboard's own sign-in);
# both stay in 0600 files under the temp home and are never printed.
( umask 077; grep -o 'KIROCREW_READY:.*' "$OUT" | sed 's/KIROCREW_READY://' |
  "$ROOT/.venv/bin/python" -c 'import json,sys;print(json.load(sys.stdin)["token"])' \
  >"$HOME_DIR/.smoke-token"; : >"$HOME_DIR/.smoke-jar" )
JAR="$HOME_DIR/.smoke-jar"
# The token reaches curl on stdin as a config line (printf is a builtin), never in
# a process argument list another local user can read.
signin="$(printf 'url = "%s/api/status?token=%s"\n' "$BASE" "$(cat "$HOME_DIR/.smoke-token")" |
  curl -s -c "$JAR" -b "$JAR" -o /dev/null -w '%{http_code}' -K -)"
api() { # api <METHOD> <path> [json]
  curl -s -c "$JAR" -b "$JAR" -X "$1" -H 'Content-Type: application/json' -H "Origin: $BASE" \
    ${3:+-d "$3"} "$BASE$2"
}
json() { "$ROOT/.venv/bin/python" -c "import json,sys;d=json.load(sys.stdin);print($1)"; }
wait_log() { # wait_log <regex> <secs>
  for _ in $(seq 1 "$2"); do grep -qE "$1" "$LOG" 2>/dev/null && return 0; sleep 1; done
  return 1
}

# 1. Loopback only.
[ "$signin" = 200 ] && step PASS "answers on 127.0.0.1" || step FAIL "answers on 127.0.0.1" "HTTP $signin"
other="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [ -n "$other" ] && [ "$other" != 127.0.0.1 ]; then
  if curl -s -m 3 -o /dev/null "http://$other:$PORT/api/status"; then
    step FAIL "refuses $other" "reachable off loopback"
  else
    step PASS "refuses $other"
  fi
else
  step SKIP "refuses a non-loopback address" "no other address on this host"
fi

# 2. The boot really wired the router with the core on.
if wait_log 'routing\.core=on: cron router bound 4 handlers' 30; then
  step PASS "boot: cron router bound, core on" "$(grep -oE 'cron router bound 4 handlers \([^)]*\)' "$LOG" | tail -1)"
else
  step FAIL "boot: cron router bound, core on" "no 'routing.core=on: cron router bound' line"
fi

# 3. Run Now goes through the router, inside the run claim.
resp="$(api POST /api/crons '{"name":"routing-smoke","message":"Reply with the single word ok.","every":3600}')"
job="$(printf '%s' "$resp" | json 'd.get("id","")' 2>/dev/null)"
if [ -z "$job" ]; then
  step FAIL "cron: create job" "${resp:0:160}"
else
  api POST "/api/crons/$job/run" >/dev/null
  # A line names the firing (<job>@<time>) and, in parentheses, the job itself.
  routed="cron router: manual [^ ]+ \\($job\\) via automation -> "
  if wait_log "$routed" 60; then
    step PASS "cron: Run Now routed" "$(grep -oE "${routed}[a-z]+" "$LOG" | tail -1)"
  else
    step FAIL "cron: Run Now routed" "no 'cron router: manual $job' line"
  fi
  # The router line says the handler returned; a gate can deny the turn and still
  # return, so the turn itself is read from the job's own recorded status.
  status=""
  for _ in $(seq 1 240); do
    status="$(api GET /api/crons | json "next((j.get('last_status') or '') for j in d.get('jobs',[]) if j.get('id')=='$job')" 2>/dev/null)"
    [ -n "$status" ] && break
    sleep 1
  done
  if [ "$status" = ok ]; then
    step PASS "cron: turn completed"
  else
    step FAIL "cron: turn completed" "last_status=${status:-none}"
  fi
fi

# 4. A Bot check-in: a managed goal job routes through the checkin binding.
checkin="$(api GET /api/crons | json '",".join(j["id"] for j in d.get("jobs",[]) if str(j.get("managed_by","")).startswith("goal-"))')"
if [ -n "$checkin" ]; then
  id="${checkin%%,*}"
  api POST "/api/crons/$id/run" >/dev/null
  if wait_log "cron router: manual [^ ]+ \\($id\\) via checkin -> " 60; then
    step PASS "check-in: routed via checkin"
  else
    step FAIL "check-in: routed via checkin"
  fi
else
  step SKIP "check-in: routed via checkin" "no Bot with check-ins in a fresh home; covered by test_cron_routing_core.py"
fi

# 5. A webhook routes after its own auth, claim and permit.
api POST /api/webhooks/switch '{"enabled": true}' >/dev/null
resp="$(api POST /api/webhooks/tokens '{"label":"smoke","require_signature":false,"agent":"kirocrew"}')"
hook="$(printf '%s' "$resp" | json 'd.get("token") or ""' 2>/dev/null)"
resp="$(printf '%s' "$resp" | json 'd.get("error") or ""' 2>/dev/null)"
if [ -z "$hook" ]; then
  step FAIL "webhook: token" "${resp:0:160}"
else
  # The bearer reaches curl on stdin as a config line, not in its argument list.
  code="$(printf 'header = "Authorization: Bearer %s"\n' "$hook" |
    curl -s -K - -o "$HOME_DIR/hook.json" -w '%{http_code}' -X POST \
    -H 'Content-Type: application/json' "$BASE/api/hooks/agent" \
    -d '{"message":"Reply with the single word ok.","sessionKey":"hook:smoke","deliver":false}')"
  [ "$code" = 200 ] && step PASS "webhook: accepted" || step FAIL "webhook: accepted" "HTTP $code"
  if wait_log 'webhooks router: .* \(hook:smoke\) via hook_agent -> ' 60; then
    step PASS "webhook: routed via hook_agent"
  else
    step FAIL "webhook: routed via hook_agent"
  fi
fi

# 6. A watch: the per-watch service arms and lists a loop on a new chat's slot.
slot="$(api POST /api/chat/slots '{}' | json 'd.get("key","")' 2>/dev/null)"
resp="$(api POST /api/autonudge "{\"slot_key\":\"$slot\",\"message\":\"check in\",\"idle_secs\":3600}")"
loop="$(printf '%s' "$resp" | json '(d.get("loop") or d).get("id","")' 2>/dev/null)"
if [ -n "$loop" ] && api GET /api/autonudge | grep -q "$loop"; then
  step PASS "watch: armed and listed" "loop $loop"
else
  step FAIL "watch: armed and listed" "${resp:0:160}"
fi

# 7. Slack v2 on the fake Slack: the channel host and its events shim end to end.
# GNU timeout bounds the driver where it exists (gtimeout on macOS with coreutils);
# without either it runs unbounded rather than failing to start.
TIMEOUT=""
if command -v timeout >/dev/null 2>&1; then TIMEOUT="timeout 300"
elif command -v gtimeout >/dev/null 2>&1; then TIMEOUT="gtimeout 300"; fi
if "$ROOT/.venv/bin/python" -c 'import mcp' 2>/dev/null; then
  if KIROCREW_HOME="$HOME_DIR" SERVER_PYTHON="$ROOT/.venv/bin/python" PYTHONPATH="$ROOT/src" \
    $TIMEOUT "$ROOT/.venv/bin/python" scripts/channel_slack/e2e_fake_slack.py --out "$HOME_DIR/slack" \
    >"$HOME_DIR/slack.log" 2>&1; then
    # The fake-Slack driver starts its own ChannelHost with no live config, so it
    # runs the legacy poll: this proves the server and shim, not the routed path
    # (that is test_inbound_routing_core.py).
    step PASS "slack v2 (fake, legacy poll): message delivered"
  else
    step FAIL "slack v2 (fake, legacy poll): message delivered" "see $HOME_DIR/slack.log"
  fi
else
  step SKIP "slack v2 (fake, legacy poll): message delivered" "the venv has no mcp package"
fi

echo "failures: $FAILS"
exit "$FAILS"
