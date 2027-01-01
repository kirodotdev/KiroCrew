#!/usr/bin/env bash
# Boot the GUI user-test target on a CI runner: a private Xvfb display, a seeded
# Kiro Crew gateway on the packaged fake ACP backend, and a plain Chromium window
# pointed at the dashboard. Nothing here needs kiro-cli, a login, or a pod.
#
#   GUI_OUT       directory for logs / pids / target.env      (required)
#   GUI_DISPLAY   X display to create                         (default :99)
#   GUI_SCREEN    Xvfb screen WxHxDEPTH                       (default 1600x1000x24)
#   GUI_SEED      KIROCREW_HOME fixture                       (default rich)
#   GUI_MEMBERS   comma-separated crew member slugs to add    (default nova-sky)
#   GUI_CHROME    browser binary override                     (auto-detected)
#
# On success $GUI_OUT/target.env holds GUI_BASE_URL and GUI_DASHBOARD_TOKEN (the
# gateway's one-time token, mode 0600) and $GUI_OUT/pids lists the process
# groups teardown.sh kills. The token is a throwaway CI value for a gateway that
# dies with the job; it never leaves the runner. Three sample markdown notes are
# also staged at the fixed path /tmp/kirocrew-gui-user-test/team-notes -- not
# configurable, because the Knowledge scenarios type that path verbatim.
#
# Local reproduction: docs/build/gui-user-test.md.
set -euo pipefail

: "${GUI_OUT:?GUI_OUT must be set}"
GUI_DISPLAY="${GUI_DISPLAY:-:99}"
GUI_SCREEN="${GUI_SCREEN:-1600x1000x24}"
GUI_SEED="${GUI_SEED:-rich}"
GUI_MEMBERS="${GUI_MEMBERS:-nova-sky}"

case "$GUI_DISPLAY" in
  :0|:1|:0.*|:1.*|*:0|*:1)
    echo "::error::GUI_DISPLAY=$GUI_DISPLAY is a real desktop; use a private display such as :99" >&2
    exit 2 ;;
esac

mkdir -p "$GUI_OUT"
PIDS="$GUI_OUT/pids"
: > "$PIDS"
HOME_DIR="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gui-home.XXXXXX")"
PROFILE_DIR="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gui-chrome.XXXXXX")"
echo "home=$HOME_DIR" > "$GUI_OUT/target.paths"
echo "profile=$PROFILE_DIR" >> "$GUI_OUT/target.paths"

# ---- 1. virtual display ----------------------------------------------------
Xvfb "$GUI_DISPLAY" -screen 0 "$GUI_SCREEN" -nolisten tcp -ac > "$GUI_OUT/xvfb.log" 2>&1 &
echo "$!" >> "$PIDS"
for _ in $(seq 1 50); do
  if DISPLAY="$GUI_DISPLAY" xdpyinfo > /dev/null 2>&1; then break; fi
  sleep 0.2
done
DISPLAY="$GUI_DISPLAY" xdpyinfo | grep -E '^ *dimensions:' || { echo "::error::Xvfb did not come up on $GUI_DISPLAY" >&2; exit 1; }

# ---- 2. seeded home --------------------------------------------------------
member_args=()
IFS=',' read -r -a members <<< "$GUI_MEMBERS"
for m in "${members[@]}"; do
  [ -n "$m" ] && member_args+=(--member "$m")
done
# The seed itself runs after 2c: the pinned starter session is seeded with
# the sample project staged there as its project directory.

# ---- 2b. sample notes folder for the Knowledge scenarios -------------------
# The Knowledge "Add Source > Add folder by path" form takes a typed absolute path
# (the native picker is macOS-only), and the seeded home above lives at a
# mktemp path a scenario's static YAML cannot spell. So the sample notes are
# staged at ONE fixed path the scenario text names verbatim. Fixed means shared
# /tmp, so nothing here deletes a path it cannot prove is its own: a stale tree
# from a crashed run is recognised by the marker file this script writes into
# it (a real directory, owned by this user, marker present as a regular file,
# never a symlink) and only that is dropped; anything else at the path -- a
# symlink, another user's directory, a directory without the marker or with a
# planted symlink in its place -- refuses the boot instead of being removed or
# reused. `mkdir` without -p fails closed if the path is taken again in between.
# teardown.sh applies the same ownership test before it removes the tree.
GUI_NOTES_DIR="/tmp/kirocrew-gui-user-test/team-notes"
notes_root="$(dirname "$GUI_NOTES_DIR")"
notes_marker="$notes_root/.owned-by-gui-user-test"
if [ -e "$notes_root" ] || [ -L "$notes_root" ]; then
  if [ ! -L "$notes_root" ] && [ -d "$notes_root" ] && [ -O "$notes_root" ] \
     && [ ! -L "$notes_marker" ] && [ -f "$notes_marker" ] && [ -O "$notes_marker" ]; then
    rm -rf -- "$notes_root"
  else
    echo "::error::$notes_root exists but was not created by boot.sh (no ownership marker); move it aside" >&2
    exit 2
  fi
fi
mkdir -m 0700 -- "$notes_root"
: > "$notes_marker"
mkdir -m 0700 -- "$GUI_NOTES_DIR"
cp -- "$(dirname "$0")/knowledge-notes/"*.md "$GUI_NOTES_DIR/"
echo "notes=$notes_root" >> "$GUI_OUT/target.paths"

# ---- 2c. sample project for the Files scenario -----------------------------
# The chat's Files view lists a session's project directory, and the fixture's
# sessions carry none (a fixture cannot spell a path that only exists on the
# machine it is seeded on). A small project tree -- a README beside a docs/
# folder holding the same three notes -- is staged under the owned root above
# (same marker, same teardown), and seed_home.py writes it into the metadata of
# the pinned starter session (dashboard_starter.jsonl). Only that one gets it: the
# other seeded chats keep reading as project-less conversations.
GUI_PROJECT_DIR="$notes_root/sample-project"
mkdir -m 0700 -- "$GUI_PROJECT_DIR" "$GUI_PROJECT_DIR/docs"
cp -- "$(dirname "$0")/knowledge-notes/"*.md "$GUI_PROJECT_DIR/docs/"
printf '# Sample project\n\nA small tree the GUI user test browses from the chat Files view.\n' > "$GUI_PROJECT_DIR/README.md"

KIROCREW_HOME="$HOME_DIR" python3 "$(dirname "$0")/seed_home.py" --fixture "$GUI_SEED" "${member_args[@]}" --project "$GUI_PROJECT_DIR"

# ---- 3. gateway ------------------------------------------------------------
# Same shape as kiro_crew.testing.harness.spawn_feature_gateway (the E2E job's
# boot): isolated data + agent homes, the packaged fake ACP backend as the
# "kiro-cli", yolo approval so the tester never meets an approval prompt, no
# crons, and --test-mode (= --port auto --no-open --json-ready) so the READY
# line carries the port and the one-time token. The workspace root is pinned
# inside the scratch home as well: a fresh home has no saved workspace_dir, so
# workspace_root() would fall back to ~/workplace/kirocrew-workspace under the
# real HOME, and an inherited KIROCREW_WORKSPACE names another instance's root.
FAKE_BACKEND="$(python3 "$(dirname "$0")/seed_home.py" --print-fake-backend)"
# Every KAS chat runs Kiro Crew's own engine; this root puts the same fake backend
# behind the engine's install record (kiro_crew.testing.fake_kas_engine).
FAKE_KAS_ENGINE="$(python3 "$(dirname "$0")/seed_home.py" --fake-kas-engine-root "$GUI_OUT/kas-engine")"
GATEWAY_LOG="$GUI_OUT/gateway.log"
env \
  KIROCREW_HOME="$HOME_DIR" \
  KIRO_HOME="$HOME_DIR/kiro" \
  KIROCREW_WORKSPACE="$HOME_DIR/kirocrew-workspace" \
  KIROCREW_FAKE_ACP_TEST_MODE=1 \
  KIROCREW_KIRO_BIN="$FAKE_BACKEND" \
  KIROCREW_BUNDLED_KAS_DIR="$FAKE_KAS_ENGINE" \
  KIROCREW_SKIP_MODEL_DOWNLOAD=1 \
  PYTHONUNBUFFERED=1 \
  setsid python3 -m kiro_crew gateway --test-mode --approval yolo --no-crons \
  > "$GATEWAY_LOG" 2> "$GUI_OUT/gateway.err" &
GW_PID="$!"
echo "$GW_PID" >> "$PIDS"

READY_LINE=""
for _ in $(seq 1 300); do
  if ! kill -0 "$GW_PID" 2> /dev/null; then
    echo "::error::gateway exited before READY; see gateway.err" >&2
    tail -n 40 "$GUI_OUT/gateway.err" >&2 || true
    exit 1
  fi
  READY_LINE="$(grep -m1 '^KIROCREW_READY:' "$GATEWAY_LOG" || true)"
  [ -n "$READY_LINE" ] && break
  sleep 1
done
[ -n "$READY_LINE" ] || { echo "::error::gateway did not print KIROCREW_READY within 300s" >&2; tail -n 40 "$GUI_OUT/gateway.err" >&2 || true; exit 1; }

# Parse port + token in Python (jq is not guaranteed); write target.env 0600 and
# mask the token in the job log before anything else can echo it.
umask 077
printf '%s\n' "${READY_LINE#KIROCREW_READY:}" | python3 -c '
import json, sys
ready = json.loads(sys.stdin.read())
port, token = int(ready["port"]), str(ready["token"])
print(f"GUI_BASE_URL=http://127.0.0.1:{port}")
print(f"GUI_DASHBOARD_TOKEN={token}")
' > "$GUI_OUT/target.env"
umask 022
# shellcheck disable=SC1091
. "$GUI_OUT/target.env"
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  echo "::add-mask::$GUI_DASHBOARD_TOKEN"
fi
echo "gateway ready at $GUI_BASE_URL"

# ---- 3b. session cookie for the harness's title reset ----------------------
# The harness restores seeded session titles between scenarios through the
# gateway, and that call must authenticate. The one-time ``?token=`` link token
# is validated against a 5-minute window (LINK_WINDOW_SECS), so a reset run late
# in a multi-hour run would start failing 401 and silently stop. Exchange the
# link token NOW, while it is valid, for the long-lived session cookie
# (``mc_token_<port>``, pinned to 127.0.0.1 like the harness, good for the
# 20-hour session): one GET of ``/?token=`` returns it as a Set-Cookie. Append
# the full ``name=value`` pair to the 0600 target.env as GUI_DASHBOARD_COOKIE;
# it never enters $GITHUB_ENV or a command line, and the harness reads it from
# the file. Best-effort: a failure here leaves the reset a no-op, not a boot
# failure.
umask 077
cookie_line="$(GUI_BASE_URL="$GUI_BASE_URL" GUI_DASHBOARD_TOKEN="$GUI_DASHBOARD_TOKEN" python3 - <<'PYEOF'
import os, urllib.error, urllib.request
base = os.environ["GUI_BASE_URL"]
token = os.environ["GUI_DASHBOARD_TOKEN"]
# Only the HTTP handler: no file/ftp handler, and no redirect handler, so the
# token response's Set-Cookie is read as-is (a 3xx raises HTTPError, which still
# carries the headers) and nothing can be bounced off this loopback origin.
opener = urllib.request.OpenerDirector()
opener.add_handler(urllib.request.HTTPHandler())


def _cookie_from(headers):
    for key, value in headers:
        if key.lower() == "set-cookie" and value.startswith("mc_token_"):
            # "mc_token_<port>=<value>; Path=/; ..." -- keep the name=value pair.
            return value.split(";", 1)[0].strip()
    return None


try:
    try:
        with opener.open(f"{base}/?token={token}", timeout=20) as resp:
            cookie = _cookie_from(resp.getheaders())
    except urllib.error.HTTPError as exc:
        cookie = _cookie_from(exc.headers.items())
    if cookie:
        print("GUI_DASHBOARD_COOKIE=" + cookie)
except Exception:
    pass
PYEOF
)"
umask 022
if [ -n "$cookie_line" ]; then
  printf '%s\n' "$cookie_line" >> "$GUI_OUT/target.env"
  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    echo "::add-mask::${cookie_line#GUI_DASHBOARD_COOKIE=}"
  fi
  echo "captured gateway session cookie for the title reset"
else
  echo "::warning::could not capture the gateway session cookie; the GUI title reset will no-op" >&2
fi

# ---- 4. browser ------------------------------------------------------------
CHROME="${GUI_CHROME:-}"
if [ -z "$CHROME" ]; then
  for candidate in google-chrome google-chrome-stable chromium chromium-browser; do
    if command -v "$candidate" > /dev/null 2>&1; then CHROME="$(command -v "$candidate")"; break; fi
  done
fi
if [ -z "$CHROME" ]; then
  # Playwright's bundled Chromium (the E2E job caches it).
  CHROME="$(ls -1d "${HOME}"/.cache/ms-playwright/chromium-*/chrome-linux*/chrome 2> /dev/null | sort | tail -n 1 || true)"
fi
[ -n "$CHROME" ] && [ -x "$CHROME" ] || { echo "::error::no Chromium/Chrome binary found; set GUI_CHROME" >&2; exit 1; }

# Managed browser policy: the model can type anything into the omnibox, so the
# browser itself is pinned to the loopback gateway. Everything else -- file://
# (runner env files, credentials), other hosts, downloads, file pickers,
# devtools, extra profiles -- is refused by the browser, independently of the
# key-chord allowlist in x11.py. Chrome and Chromium read different directories;
# write both. Root is needed for the system policy dir; without it (a dev box)
# the lane still runs but says so loudly.
policy_json="$GUI_OUT/browser-policy.json"
python3 - "$GUI_BASE_URL" > "$policy_json" <<'PYEOF'
import json, sys
from urllib.parse import urlsplit
origin = urlsplit(sys.argv[1])
port = origin.port
# The gateway is bound on loopback and canonicalises the host in redirects
# (127.0.0.1 -> localhost), so every loopback spelling of THIS port is the
# same target; nothing else is reachable.
allowed = [f"{origin.scheme}://{host}:{port}" for host in ("127.0.0.1", "localhost", "[::1]")]
print(json.dumps({
    "URLBlocklist": ["*"],
    "URLAllowlist": allowed + ["about:blank"],
    "AllowFileSelectionDialogs": False,
    "DeveloperToolsAvailability": 2,
    "DownloadRestrictions": 3,
    "IncognitoModeAvailability": 1,
    "BrowserAddPersonEnabled": False,
    "BrowserGuestModeEnabled": False,
    "PasswordManagerEnabled": False,
    "AutofillAddressEnabled": False,
    "AutofillCreditCardEnabled": False,
    "DefaultBrowserSettingEnabled": False,
    "MetricsReportingEnabled": False,
    "PromotionsEnabled": False,
    "ExtensionInstallBlocklist": ["*"],
    "PrintingEnabled": False,
}, indent=2))
PYEOF
policy_installed=""
POLICY_PATHS="$GUI_OUT/policy.paths"
: > "$POLICY_PATHS"
for dir in /etc/opt/chrome/policies/managed /etc/chromium/policies/managed /etc/chromium-browser/policies/managed; do
  if sudo -n mkdir -p "$dir" 2> /dev/null && sudo -n cp "$policy_json" "$dir/gui-user-test.json" 2> /dev/null; then
    policy_installed=1
    # teardown.sh removes exactly these files (and nothing else under /etc).
    echo "$dir/gui-user-test.json" >> "$POLICY_PATHS"
  fi
done
if [ -z "$policy_installed" ]; then
  # Without the policy the browser can reach file:// and any host, and a
  # screenshot of what it reaches goes to the model: never launch it unpinned.
  echo "::error::could not install the managed browser policy (needs non-interactive sudo); refusing to launch an unpinned browser" >&2
  exit 1
fi

# --no-sandbox: hosted runners disable unprivileged user namespaces; the private
#   Xvfb display + throwaway profile are the isolation boundary here.
# --test-type: suppresses the "unsupported command-line flag" infobar that
#   --no-sandbox otherwise adds (40px that shifts every coordinate).
# The window fills the screen but keeps the omnibox: the harness navigates
# between scenarios by typing a URL there, like a person would.
screen_w="${GUI_SCREEN%%x*}"
rest="${GUI_SCREEN#*x}"
screen_h="${rest%%x*}"
DISPLAY="$GUI_DISPLAY" setsid "$CHROME" \
  --user-data-dir="$PROFILE_DIR" \
  --no-sandbox --test-type --disable-gpu --disable-dev-shm-usage \
  --no-first-run --no-default-browser-check --disable-infobars \
  --disable-features=TranslateUI,Translate,MediaRouter \
  --disable-background-networking --disable-component-update --disable-sync \
  --password-store=basic --use-mock-keychain \
  --window-position=0,0 --window-size="${screen_w},${screen_h}" \
  --force-device-scale-factor=1 --lang=en-US \
  "${GUI_BASE_URL}/?token=${GUI_DASHBOARD_TOKEN}" \
  > "$GUI_OUT/chrome.log" 2>&1 &
BROWSER_PID="$!"
echo "$BROWSER_PID" >> "$PIDS"

# Wait for a visible browser window, focus it, and give the SPA a moment.
# The wait is bounded by the browser process, not by a stopwatch: on the same
# hosted-runner image Chromium's cold start to its first window has measured
# anywhere from under 2 s to over 30 s between nights with nothing else
# different, so a short fixed cap turns a slow start into a boot failure
# seconds before the window would have appeared. A browser that has EXITED is
# reported at once (a crash is a real boot failure; waiting on it only delays
# the report); one that is still alive gets the full budget.
BROWSER_WINDOW_WAIT_SECS=120
win=""
window_wait_started="$SECONDS"
while :; do
  win="$(DISPLAY="$GUI_DISPLAY" xdotool search --onlyvisible --class 'chrom' 2> /dev/null | head -n 1 || true)"
  [ -n "$win" ] && break
  if ! kill -0 "$BROWSER_PID" 2> /dev/null; then
    echo "::error::browser exited after $((SECONDS - window_wait_started))s without showing a window; see chrome.log" >&2
    tail -n 40 "$GUI_OUT/chrome.log" >&2 || true
    exit 1
  fi
  if [ "$((SECONDS - window_wait_started))" -ge "$BROWSER_WINDOW_WAIT_SECS" ]; then
    # Distinguish "no window yet" from "a window that never mapped": the
    # unmapped count is the one fact chrome.log cannot tell a reader.
    unmapped="$(DISPLAY="$GUI_DISPLAY" xdotool search --class 'chrom' 2> /dev/null | wc -l || true)"
    echo "::error::browser window never appeared within ${BROWSER_WINDOW_WAIT_SECS}s (browser pid $BROWSER_PID still alive, ${unmapped:-0} unmapped browser window(s)); see chrome.log" >&2
    tail -n 40 "$GUI_OUT/chrome.log" >&2 || true
    exit 1
  fi
  sleep 0.5
done
DISPLAY="$GUI_DISPLAY" xdotool windowactivate --sync "$win" > /dev/null 2>&1 || true
DISPLAY="$GUI_DISPLAY" xdotool windowsize "$win" "$screen_w" "$screen_h" > /dev/null 2>&1 || true
DISPLAY="$GUI_DISPLAY" xdotool windowmove "$win" 0 0 > /dev/null 2>&1 || true
sleep 5
echo "target booted: display $GUI_DISPLAY, $GUI_BASE_URL, browser $CHROME (window $win)"
