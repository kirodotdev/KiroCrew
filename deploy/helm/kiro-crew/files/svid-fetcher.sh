# Fetch-only JWT-SVID sidecar (busybox sh + grpcurl).
#
# Calls SpiffeWorkloadAPI/FetchJWTSVID for the audience on the Workload API
# socket and nothing else: no FetchJWTBundles, so no trust-bundle lookup and
# no local signature check (Kiro verifies the SVID server-side). Writes the
# token atomically (temp file, then rename) as a 0440 file the Crew reads
# through its group, refreshes it at half its remaining lifetime and never
# later than 5 minutes before exp, and retries errors with backoff.
#
# The token is never printed: it stays in shell variables and the file, and
# only its exp is logged.
#
# Environment: SVID_FILE, SVID_REQUEST (the JSON request body), AGENT_ADDRESS
# (used when SPIFFE_ENDPOINT_SOCKET is unset), LOG_LEVEL, PROTO_DIR.

set -u
umask 077

sock="${SPIFFE_ENDPOINT_SOCKET:-}"
sock="${sock#unix://}"
sock="${sock#unix:}"
[ -n "$sock" ] || sock="$AGENT_ADDRESS"
dir="${SVID_FILE%/*}"
tmp="$dir/.${SVID_FILE##*/}.tmp"
exp=0

log() { printf '%s svid-fetcher: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }

trap 'rm -f "$tmp"; exit 0' TERM INT

fetch() {
  # unix://<path> target: grpc-go's unix resolver. grpcurl 1.9.3's -unix flag
  # dials TCP instead, so it is not used.
  resp=$(grpcurl -plaintext -connect-timeout 5 -max-time 20 \
    -import-path "$PROTO_DIR" -proto workload.proto \
    -H 'workload.spiffe.io: true' -d "$SVID_REQUEST" \
    "unix://$sock" SpiffeWorkloadAPI/FetchJWTSVID) || { resp=""; return 1; }
  tok=$(printf '%s\n' "$resp" \
    | sed -n 's/^[[:space:]]*"svid":[[:space:]]*"\([A-Za-z0-9_.-]*\)".*/\1/p' | head -n 1)
  resp=""
  if ! printf '%s' "$tok" | grep -Eq '^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$'; then
    tok=""
    log "FetchJWTSVID answered without a JWT-SVID"
    return 1
  fi
  payload=$(printf '%s' "$tok" | cut -d. -f2 | tr '_-' '/+')
  case $(( ${#payload} % 4 )) in
    2) payload="$payload==" ;;
    3) payload="$payload=" ;;
  esac
  exp=$(printf '%s' "$payload" | base64 -d 2>/dev/null \
    | sed -n 's/.*"exp"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p')
  payload=""
  if [ -z "$exp" ] || [ "$exp" -le "$(date +%s)" ]; then
    tok=""
    exp=0
    log "FetchJWTSVID answered with a JWT-SVID that has no future exp"
    return 1
  fi
  rm -f "$tmp"
  if ! { printf '%s' "$tok" > "$tmp" && chmod 0440 "$tmp" && mv -f "$tmp" "$SVID_FILE"; }; then
    tok=""
    rm -f "$tmp"
    log "could not write $SVID_FILE"
    return 1
  fi
  tok=""
  return 0
}

log "fetch-only: FetchJWTSVID on $sock, writing $SVID_FILE"
[ "$LOG_LEVEL" = debug ] && log "request: $SVID_REQUEST"

backoff=2
while :; do
  if fetch; then
    left=$(( exp - $(date +%s) ))
    next=$(( left / 2 ))
    [ $(( left - 300 )) -lt "$next" ] && next=$(( left - 300 ))
    [ "$next" -lt 10 ] && next=10
    log "wrote the JWT-SVID (exp $exp, ${left}s left); next fetch in ${next}s"
    backoff=2
  else
    next=$backoff
    log "fetch failed; retrying in ${next}s"
    backoff=$(( backoff * 2 ))
    [ "$backoff" -gt 60 ] && backoff=60
  fi
  sleep "$next" &
  wait $!
done
