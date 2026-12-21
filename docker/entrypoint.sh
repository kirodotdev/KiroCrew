#!/bin/sh
# KiroCrew container entrypoint.
#
# Responsibilities (deliberately minimal — real logic lives in the product):
#
#   1. Sync channel credentials out of the process environment.
#      Compose/`docker run -e` deliver SLACK_BOT_TOKEN etc. as container
#      env, which would otherwise sit in the gateway's /proc/<pid>/environ
#      for the container's whole life, readable by any same-UID process
#      (execve-time snapshot — runtime scrubs don't clean it). The
#      entrypoint moves each credential into the product's supported
#      credential file (<config dir>/.env, chmod 600) and unsets it BEFORE
#      exec'ing the gateway, so the gateway's environ snapshot never
#      contains a credential. The gateway loads .env natively; process env
#      would have overridden .env anyway, so last-write-wins semantics are
#      preserved for operators who change a value and restart.
#
#   2. Decide the sandbox posture on first run — by PROBING, not assuming.
#      The agent exec guard is fail-closed: with no sandbox backend and no
#      explicit opt-out it refuses to run agent commands. Whether the inner
#      Linux user-namespace backend works INSIDE a container depends on the
#      runtime's seccomp/AppArmor policy (modern Docker default profiles
#      permit unshare; hardened ones don't). So on a genuine first run:
#        - probe the product's own backend detector;
#        - if a backend works: seed NOTHING — the inner sandbox stays ON
#          and agent subprocesses cannot read gateway-owned files/environ;
#        - only if no backend works: seed
#          agent.sandbox_allow_unsandboxed_exec=true (the container itself
#          remains the OS isolation boundary) and say so loudly, including
#          how to get the inner sandbox back (a seccomp profile permitting
#          user namespaces + delete the key).
#      First-run only: an existing config.json is operator-owned — never
#      rewrite it, only print guidance. "First run" means config.json is
#      absent (an EMPTY mounted volume is still a first run).
#
#   3. Print how to mint a dashboard login link. Links are minted via
#      docker exec, never read out of logs: a gateway whose stdout is not a
#      terminal (`docker run -d`, compose) prints its startup URL without the
#      link and names `kirocrew token`, and a link a terminal got expires
#      minutes after minting.
#
# Contract: `docker run <image>` starts the gateway; any explicit args are
# passed through to the kirocrew CLI instead (e.g. `docker run <image>
# doctor`, `docker exec <ctr> kirocrew-entrypoint gateway --slack-only`).

set -eu

# ── Data-home resolution: ask the PRODUCT, never re-implement ────────────
# ensure_data_home() (kiro_crew.config.paths) is the backend's single
# source of truth: KIROCREW_HOME validation (system-dir rejection,
# expanduser) and the default home. A shell mirror of that logic drifted
# from the backend twice in review; delegating closes the entire divergence
# class — the entrypoint writes exactly where the gateway will read, by
# construction. KIROCREW_HOME itself passes through unmodified — the backend
# applies the identical interpretation to it.
if ! ACTIVE_HOME=$(python3 -c 'from kiro_crew.config.paths import ensure_data_home; print(ensure_data_home())' 2>/dev/null) || [ -z "$ACTIVE_HOME" ]; then
    ACTIVE_HOME="$HOME/.kiro/crew"
    echo "[entrypoint] WARNING: could not resolve the data home via kiro_crew" \
         "(broken install?); defaulting to $ACTIVE_HOME." >&2
fi
# The mask is permanent. Its existence alone does not retire config.json.
# Delegate selection to the backend; never seed a restored or redirected file.
LEGACY_CONFIG="$ACTIVE_HOME/config.json"
CONFIG="$LEGACY_CONFIG"
if [ -e "$ACTIVE_HOME/memory-generation" ] || [ -L "$ACTIVE_HOME/memory-generation" ]; then
    CONFIG=$(python3 -c 'from pathlib import Path; import sys; from kiro_crew.config.document_paths import base_config_path; print(base_config_path(Path(sys.argv[1])))' "$ACTIVE_HOME")
    case "$CONFIG" in
        "$LEGACY_CONFIG") ;;
        "$ACTIVE_HOME/memory-generation/active/config.json")
            [ -f "$CONFIG" ] || { echo "[entrypoint] Missing restored base configuration." >&2; exit 1; } ;;
        *) echo "[entrypoint] Unexpected base configuration path." >&2; exit 1 ;;
    esac
fi
if [ -e "$CONFIG" ] && { [ -L "$CONFIG" ] || [ ! -f "$CONFIG" ]; }; then
    echo "[entrypoint] Refusing a redirected or non-regular base configuration." >&2
    exit 1
fi
ENV_FILE="$ACTIVE_HOME/.env"

# ── 1. Credential sync: env -> .env file, then scrub ─────────────────────
# Keys mirror the product's credential key list (config/loader_credentials.py
# CREDENTIAL_KEYS) — a sync test pins the two lists to set equality, so a
# key added to one without the other fails CI. Replace-or-append line-wise so
# operator-added lines and comments in .env survive; grep -v (not sed) avoids
# escaping issues with arbitrary secret bytes.
CRED_KEYS="SLACK_BOT_TOKEN SLACK_APP_TOKEN KIROCREW_OWNER_ID DISCORD_BOT_TOKEN TELEGRAM_BOT_TOKEN WECOM_BOT_ID WECOM_SECRET WEBEX_BOT_TOKEN MICROSOFT_APP_ID MICROSOFT_APP_PASSWORD MICROSOFT_APP_TENANT_ID WEIXIN_TOKEN FEISHU_APP_ID FEISHU_APP_SECRET JIRA_API_TOKEN AZURE_DEVOPS_EXT_PAT BITBUCKET_EMAIL BITBUCKET_API_TOKEN BITBUCKET_ACCESS_TOKEN KIRO_API_KEY"
# Append any per-host Jira tokens (JIRA_TOKEN_<hex>) — dynamic keys not in the
# static list above. Same persist-then-unset treatment in the single loop below.
JIRA_DYNAMIC=$(env | grep -oE '^JIRA_TOKEN_[0-9A-Fa-f]+' 2>/dev/null || true)
# Names only: Settings must not replace a key the container launch owns.
_KIROCREW_LAUNCH_CRED_KEYS=""
for KEY in $CRED_KEYS $JIRA_DYNAMIC; do
    VAL=$(eval "printf '%s' \"\${$KEY:-}\"")
    if [ -n "$VAL" ]; then
        mkdir -p "$ACTIVE_HOME"
        if [ -L "$ENV_FILE" ] || { [ -e "$ENV_FILE" ] && [ ! -f "$ENV_FILE" ]; }; then
            echo "[entrypoint] Refusing a redirected or non-regular credential file." >&2
            exit 1
        fi
        TMP=$(mktemp "$ENV_FILE.tmp.XXXXXXXX")
        if [ -f "$ENV_FILE" ]; then
            # grep exit 1 just means "no line for this key yet" — fine.
            # Exit >=2 is a read/I/O failure: proceeding would replace the
            # whole .env with only this key, destroying every other stored
            # credential. Abort, keep .env untouched, keep the var in the
            # environment (the gateway still reads env directly).
            set +e
            grep -v "^$KEY=" "$ENV_FILE" > "$TMP"
            GREP_RC=$?
            set -e
            if [ "$GREP_RC" -ge 2 ]; then
                rm -f "$TMP"
                echo "[entrypoint] WARNING: could not read $ENV_FILE (grep exit $GREP_RC);" \
                     "leaving it untouched and keeping $KEY in the environment." >&2
                continue
            fi
        else
            : > "$TMP"
        fi
        printf '%s=%s\n' "$KEY" "$VAL" >> "$TMP"
        chmod 600 "$TMP"
        mv "$TMP" "$ENV_FILE"
        _KIROCREW_LAUNCH_CRED_KEYS="${_KIROCREW_LAUNCH_CRED_KEYS:+$_KIROCREW_LAUNCH_CRED_KEYS }$KEY"
        unset "$KEY"
        echo "[entrypoint] Stored $KEY in $ENV_FILE and removed it from the environment."
    fi
done

# Catch-all: unset any remaining JIRA_TOKEN_* vars that didn't match the
# hex-suffix pattern above (e.g. mistyped or non-standard names). These are
# NOT persisted to .env (their names aren't well-formed per-host tokens), but
# they must not linger in /proc/<pid>/environ. Plain unset — no eval needed
# since we only need to remove them, not read their values.
for KEY in $(env | grep -o '^JIRA_TOKEN_[^=]*' 2>/dev/null || true); do
    unset "$KEY"
done

# Signal to the gateway's load_credentials() that credentials were
# deliberately scrubbed from the process environ and must NOT be
# re-injected (which would leak into /proc/<pid>/environ).
export _KIROCREW_CREDS_SCRUBBED=1
export _KIROCREW_LAUNCH_CRED_KEYS

# KIRO_API_KEY reaches Kiro Crew's own engine while agent.kas_api_key_sign_in is
# on, its default (the image carries no kiro-cli to hand it to). Nothing here
# writes the switch: an existing config.json is operator-owned, so one that turns
# it off only gets a note naming the setting.
#
# Ask the PRODUCT, as for the data home: the gateway's own .env parser (which
# trims "KEY = value") and the merged configuration (config.local.json wins over
# config.json) answer "key|nokey on|off|pending local|base|none|overlay-invalid|unreadable",
# the last naming the file that sets the switch. A grep of one file sees none of it.
kas_key_verdict() {
    if ! python3 -c 'import os; from kiro_crew.auth.bridge import container_api_key_verdict as v; print(v(os.environ))' 2>/dev/null; then
        echo "[entrypoint] WARNING: could not read the KIRO_API_KEY setup via kiro_crew" \
             "(an unreadable .env in the data home, or a broken install?); treating the key as unset." >&2
        echo "nokey off none"
    fi
}
KAS_KEY_VERDICT=$(kas_key_verdict)
# The remedy for a key the switch keeps off, from a verdict ($1). A first run
# asks again after seeding: the seed leaves the switch to its default, but a
# config.local.json that sets it false still wins and needs the --local remedy.
kas_key_note() {
    # The overlay wins over config.json, so a switch it sets is changed there.
    KAS_KEY_SET="kirocrew config set agent.kas_api_key_sign_in true"
    case "$1" in
        *" local") KAS_KEY_SET="kirocrew config set --local agent.kas_api_key_sign_in true" ;;
    esac
    case "$1" in
        "key off overlay-invalid")
            echo "[entrypoint] Note: to use KIRO_API_KEY, fix the \"agent\" section of" \
                 "config.local.json: it is not an object, so it replaces every agent setting" \
                 "and chats ignore the key. Then restart, or run: docker exec -it <container> kirocrew kas login."
            ;;
        "key off unreadable")
            echo "[entrypoint] Note: to use KIRO_API_KEY, fix config.json and config.local.json" \
                 "in the data home: one of them, or its \"agent\" section, cannot be read, so" \
                 "chats ignore the key. Then restart, or run: docker exec -it <container> kirocrew kas login."
            ;;
        "key pending base")
            echo "[entrypoint] Note: config.json holds the agent.kas_api_key_sign_in false that a" \
                 "0.17 or older release wrote. The gateway removes it as it starts, and then chats" \
                 "use KIRO_API_KEY. If the gateway cannot rewrite config.json (a file mounted on its" \
                 "own or read-only), remove that line from it and restart, or run:" \
                 "docker exec -it <container> kirocrew kas login."
            ;;
        "key off "*)
            echo "[entrypoint] Note: to use KIRO_API_KEY, run" \
                 "docker exec <container> $KAS_KEY_SET" \
                 "and restart, or run: docker exec -it <container> kirocrew kas login." \
                 "Until then chats ignore the key, because agent.kas_api_key_sign_in is off."
            ;;
    esac
}
# The resolver above has resolved the data home, so $CONFIG is authoritative:
# present means operator-owned state (never rewrite), absent means genuine
# first run. A link whose target is gone is present too: a seed written through
# it would replace the owner's settings, so the unreadable note names it instead.
if [ "$CONFIG" != "$LEGACY_CONFIG" ] || [ -f "$CONFIG" ] || [ -L "$CONFIG" ]; then
    kas_key_note "$KAS_KEY_VERDICT"
    if [ "$CONFIG" != "$LEGACY_CONFIG" ]; then
        echo "[entrypoint] Using restored base configuration at $CONFIG."
    elif [ -r "$LEGACY_CONFIG" ] && ! grep -q sandbox_allow_unsandboxed_exec "$LEGACY_CONFIG"; then
        echo "[entrypoint] Note: agent.sandbox_allow_unsandboxed_exec is not set in $CONFIG." \
             "If agent commands are refused (no sandbox backend under this runtime's" \
             "seccomp profile), either permit user namespaces via a custom seccomp" \
             "profile or set the key to true."
    fi
else
    # Genuine first run (no config.json — fresh container OR empty volume).
    # EVERY branch seeds agent.sandbox="auto": the product default "off"
    # BYPASSES enforcement entirely (wrap_argv returns the raw argv before
    # the fail-closed guard, so nothing would isolate agent commands). Only
    # mode "auto" routes a missing backend into the audited fail-closed
    # refusal, so "auto" is the floor for all three container postures.
    if python3 -c 'from kiro_crew.sandbox import detect_backend; raise SystemExit(0 if detect_backend() != "none" else 1)' 2>/dev/null; then
        mkdir -p "$ACTIVE_HOME"
        (umask 077; set -C; printf '{"agent": {"sandbox": "auto"}}\n' > "$LEGACY_CONFIG")
        echo "[entrypoint] First run: inner sandbox backend available — seeded" \
             "$CONFIG with agent.sandbox=auto so agent subprocesses run" \
             "namespace-isolated from gateway credentials."
    elif [ "${KIROCREW_ALLOW_UNSANDBOXED:-}" = "1" ]; then
        # EXPLICIT operator consent (-e KIROCREW_ALLOW_UNSANDBOXED=1): the
        # opt-out rides WITH mode=auto so the allowance flows through the
        # guard's audited opt-in path (SEL-logged, governance floors apply)
        # instead of mode-off's silent bypass. The container remains the OS
        # isolation boundary, but agent subprocesses share the container
        # user and can read gateway-owned files.
        mkdir -p "$ACTIVE_HOME"
        (umask 077; set -C; printf '{"agent": {"sandbox": "auto", "sandbox_allow_unsandboxed_exec": true}}\n' > "$LEGACY_CONFIG")
        echo "[entrypoint] First run: NO inner sandbox backend under this runtime's" \
             "seccomp policy; KIROCREW_ALLOW_UNSANDBOXED=1 given — seeded $CONFIG" \
             "with sandbox=auto + sandbox_allow_unsandboxed_exec=true. Agent" \
             "subprocesses share the container user and can read files owned by" \
             "the gateway."
    else
        # FAIL-CLOSED default: no working backend and no explicit consent.
        # sandbox=auto (without the opt-out) makes the exec guard REFUSE
        # agent commands; the gateway and channel bots run fine.
        mkdir -p "$ACTIVE_HOME"
        (umask 077; set -C; printf '{"agent": {"sandbox": "auto"}}\n' > "$LEGACY_CONFIG")
        echo "[entrypoint] First run: NO inner sandbox backend under this runtime's" \
             "seccomp policy. Seeded $CONFIG with sandbox=auto: agent command" \
             "execution is DISABLED (fail-closed) until you choose one of:" \
             "(a) permit user namespaces (--security-opt seccomp=<profile permitting" \
             "unshare/clone>) and restart to get the inner sandbox, or" \
             "(b) restart with -e KIROCREW_ALLOW_UNSANDBOXED=1 to explicitly accept" \
             "unsandboxed agent execution (the container is then the only isolation" \
             "boundary)."
    fi
    # Asked again after the seed: only an overlay can still hold the switch off.
    case "$KAS_KEY_VERDICT" in
        "key "*) kas_key_note "$(kas_key_verdict)" ;;
    esac
fi

if [ "${1:-gateway}" = "gateway" ]; then
    PORT="${KIROCREW_PORT:-5476}"
    echo "[entrypoint] Dashboard login: run  docker exec <container> kirocrew token --ttl 2h"
    echo "[entrypoint] then open the printed link, replacing the host with how you reach"
    echo "[entrypoint] this container (e.g. http://localhost:${PORT}/?token=... with -p 127.0.0.1:${PORT}:${PORT})."
    # A KIRO_API_KEY with agent.kas_api_key_sign_in on is the operator's chosen
    # credential: a sign-in made now would come before it, so the sign-in line is
    # printed only without one. Which credential a chat uses is the spawn's answer
    # (a stored sign-in first unless agent.kas_api_key_first), so the line says
    # only that key sign-in is on. A pending switch turns on as the gateway starts,
    # so it gets no sign-in line either; the note above covers a config.json the
    # gateway cannot rewrite. Asked again: a first run has just written config.json.
    case "$(kas_key_verdict)" in
        "key on "*) KAS_KEY_IN_USE=on ;;
        "key pending "*) KAS_KEY_IN_USE=pending ;;
        *) KAS_KEY_IN_USE="" ;;
    esac
    if [ "$KAS_KEY_IN_USE" = on ]; then
        echo "[entrypoint] KIRO_API_KEY sign-in is on. A Kiro Crew sign-in stored in this volume comes first unless agent.kas_api_key_first is true."
    elif [ "$KAS_KEY_IN_USE" = pending ]; then
        echo "[entrypoint] KIRO_API_KEY sign-in turns on as the gateway starts and removes the old false (see the note above). A Kiro Crew sign-in stored in this volume comes first unless agent.kas_api_key_first is true."
    else
        echo "[entrypoint] Chat sessions need Kiro Crew signed in:  docker exec -it <container> kirocrew kas login"
    fi
fi

if [ $# -eq 0 ]; then
    set -- gateway
fi

# tini is exec'd HERE — after the credential scrub — rather than as the
# Dockerfile ENTRYPOINT wrapper. PID 1's /proc/1/environ is an execve-time
# snapshot; a tini born before the scrub would carry every credential for
# the container's lifetime (caught by the docker-smoke environ scan).
# --no-open: no browser in a container. Applies only to the gateway command.
if [ "$1" = "gateway" ]; then
    shift
    exec tini -- kirocrew gateway --no-open "$@"
fi

exec tini -- kirocrew "$@"
