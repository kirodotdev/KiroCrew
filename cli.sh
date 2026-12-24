#!/bin/sh
# ──────────────────────────────────────────────────────────────────────
# KiroCrew CLI installer (channel / wheel based).
#
#   curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
#   curl -fsSL https://download.crew.kiro.dev/cli.sh | sh -s -- --channel nightly
#
# Installs the prebuilt `kirocrew` wheel for a release channel. It resolves the
# channel feed, verifies its RSA-SHA256 signature against the public key pinned
# below, downloads the wheel over HTTPS from CloudFront, verifies its SHA-256
# against the signed digest, then installs it (pipx if available, else a managed
# venv). No unsigned/checksum-only fallback exists. Unlike install.sh (which
# builds from a git clone), this pulls the published wheel.
#
# Python: provisions a python-build-standalone CPython via a SHA-256-pinned uv
# into a user-owned directory (the default) — no package manager, no sudo,
# works on old-glibc distros (CentOS 7). Opt out with --system-python to run on
# a system interpreter (>=3.12) instead; the choice is recorded and survives
# updates. If the managed default cannot be provisioned (no network), the run
# falls back to a usable system interpreter rather than failing.
#
# Dependencies: installed from prebuilt wheels ONLY (`pip --only-binary=:all:`),
# so the install never needs a C compiler or -dev headers. A host no wheel of a
# dependency can run on fails with a supported-platform message before any
# build starts; KIROCREW_ALLOW_SOURCE_BUILDS=1 opts back into compiling.
#
# Options / env: `cli.sh --help` prints them (the text is in the argument loop).
#
# --bundle: Python and every dependency from one signed bundle on the download host.
#
# KAS engine: after the wheel is installed, the new `kirocrew kas install` runs
# (the step near the end says how it can fail). --no-kas skips it, for this run only.
# ──────────────────────────────────────────────────────────────────────
set -eu

# Isolate the managed venv from any inherited PYTHONPATH/PYTHONHOME. If the
# caller's environment points these at foreign site-packages (e.g. another
# app's interpreter on a different Python version), pip treats those packages
# as already satisfied and silently skips installing our dependencies into the
# venv -- producing a broken install (ImportError: No module named 'aiohttp').
unset PYTHONPATH PYTHONHOME

# The app expands a leading ~ in KIROCREW_HOME, and a quoted value reaches this
# script unexpanded, so expand it once here for every read and child below.
case "${KIROCREW_HOME:-}" in "~" | "~/"*) KIROCREW_HOME="$HOME${KIROCREW_HOME#?}" ;; esac

# The URL contract splits by class: FEED_BASE serves the mutable pointers
# (latest-cli.json), ARTIFACT_BASE serves the bytes (wheels, cli-manifest.json).
# Both are aliases of the same distribution today; --cdn / KIROCREW_CDN_BASE
# overrides BOTH (test / alternate-CDN escape hatch).
FEED_BASE="${KIROCREW_CDN_BASE:-https://updates.crew.kiro.dev}"
ARTIFACT_BASE="${KIROCREW_CDN_BASE:-https://download.crew.kiro.dev}"
CHANNEL="${KIROCREW_CHANNEL:-stable}"; _CHANNEL_NAMED="${KIROCREW_CHANNEL:-}"
PIN_VERSION=""
# Three states: "" = undecided (fall back to the persisted python-mode marker,
# then to the managed default), "1" = managed, "0" = system. An explicit env
# value or flag always outranks the marker, so an operator can override a
# sticky choice.
MANAGED_PYTHON="${KIROCREW_MANAGED_PYTHON:-}"
# 1 = run `kirocrew kas install` after the wheel is installed (the default);
# 0 = skip it (--no-kas).
INSTALL_KAS="${KIROCREW_INSTALL_KAS:-1}"
# 1 = install from the signed bundle (--bundle), 0 = never, "" = undecided (the
# persisted python-mode marker decides).
BUNDLE="${KIROCREW_INSTALL_BUNDLE:-}"
_BUNDLE_PY=""  # the Python this run unpacked from a bundle, until the install is committed

# Pinned uv release used to provision a managed Python interpreter when the
# system has none (or when --managed-python asks for one). uv is only ever
# fetched as a tarball and verified against these SHA-256 digests — the
# astral.sh install script is never piped into a shell, keeping the signed
# installer's no-unsigned-third-party-script invariant. Bump the version and
# all four digests together (each uv release publishes <asset>.tar.gz.sha256
# files beside the tarballs). Linux pins the musl builds: they are fully
# static, so they run on any glibc age — old distros are the whole point of
# this path.
UV_VERSION="0.10.11"
UV_PYTHON_SERIES="cpython-3.12"
UV_SHA_LINUX_X64="d78246139dc6cf3ed6d03c84da762686bced7ad1de67977ee372a45b95a1f6d0"
UV_SHA_LINUX_ARM64="5d80a7f6343d2676dfde1e5126582070a2bbc62df6f60d5527a169be3788532a"
UV_SHA_MACOS_X64="ff90020b554cf02ef8008535c9aab6ef27bb7be6b075359300dec79c361df897"
UV_SHA_MACOS_ARM64="437a7d498dd6564d5bf986074249ba1fc600e73da55ae04d7bd4c24d5f149b95"

# Offline trust root for CLI artifact manifests. These two values are replaced
# together during the operational KMS-key enablement documented in
# packaging/signing/README.md, and must stay in lockstep with
# packaging/signing/cli-manifest-public.pem -- KEY_ID is the SHA-256 of that
# PEM's DER encoding, so a mismatched pair fails closed before any network I/O.
# Never edit these in place to rotate: schema v1 pins exactly one key, so an
# in-place swap breaks every already-deployed installer. Rotation requires the
# dual-trust sequence in packaging/signing/README.md.
CLI_MANIFEST_KEY_ID="sha256:d3a83f0c1ff84a2cbee6bd34d889d8725af34358148a6c18ed3ecbbbcceec06b"
CLI_MANIFEST_PUBLIC_KEY_B64="LS0tLS1CRUdJTiBQVUJMSUMgS0VZLS0tLS0KTUlJQm9qQU5CZ2txaGtpRzl3MEJBUUVGQUFPQ0FZOEFNSUlCaWdLQ0FZRUF0MnR0NnZ3ZFZ4Z0tWbTRGQVdkeApwZjZFckx3Y2ljUHlHUGh2SXdXRTRqNmg1YjlwMzFiaktMaWlEakxvK3VpQUJPL21vUjdJUUtoaUNSaXY0d0dTCk1mYnd2ZnNhLy8xNlVBbkNURkRDb1pId0IwVm93cTRYWjZ1NHBrdTFqNlBlRXBMNjVqRXZvcjd1a29HS2xiOVMKQlBva01aN0VtYlpWbmJiSWJBVXYrZ0NWajRCWDRpam5GWkJEMmNPcmtkQWdGR3UraU9jRHVlRDNqTExicXVhUwp0K0tLWXltQ2VxaitPazZ0OFBMQ2VRZmYrWVc4YS9wRU03Wm1tMTJ0Y3BRdEF0OHVCSVdkZE9qaTN1c3BhVlA3CkZJUlhzNnJIajIwTDd0dE9kMGpmKzRWQ0ZtV09FWE4rNWc0YS8rNkcrc3lxeDk4VlR2RVF5cDZVdWZnb0FoQkMKLzFVNG5XajdmMVRFQkV4dXBSRXFUK1lmUmp6aFJUR2NGN0czRUp3MmZjUU1taElIdFpVanM3endVY3NmblhDMwpGQzJBR3pBZnExSGV0WHU5amFOQWZSdjdLZXYxT2hvVmMzYUlONEd3UkpZRDNPNUFSQk5SRGpQUVFWUHBaVW5rCjB1WVdpZExSVDVRUVZMYnlSLzJFKytqTWFyRXBkVXRkZGY1anlwZW5pbFhUQWdNQkFBRT0KLS0tLS1FTkQgUFVCTElDIEtFWS0tLS0tCg=="

while [ $# -gt 0 ]; do
  case "$1" in
    --channel) CHANNEL="${2:?--channel needs a value}"; _CHANNEL_NAMED=1; shift 2 ;;
    --channel=*) CHANNEL="${1#*=}"; _CHANNEL_NAMED=1; shift ;;
    --version) PIN_VERSION="${2:?--version needs a value}"; shift 2 ;;
    --version=*) PIN_VERSION="${1#*=}"; shift ;;
    --cdn) FEED_BASE="${2:?--cdn needs a value}"; ARTIFACT_BASE="$2"; shift 2 ;;
    --cdn=*) FEED_BASE="${1#*=}"; ARTIFACT_BASE="${1#*=}"; shift ;;
    --managed-python) MANAGED_PYTHON=1; BUNDLE=0; shift ;;
    --system-python) MANAGED_PYTHON=0; BUNDLE=0; shift ;;
    --bundle) BUNDLE=1; MANAGED_PYTHON=""; shift ;;
    --no-kas) INSTALL_KAS=0; shift ;;
    --kas) INSTALL_KAS=1; shift ;;
    -h|--help)
      cat <<'EOF'
KiroCrew CLI installer (channel / wheel based).

  curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
  curl -fsSL https://download.crew.kiro.dev/cli.sh | sh -s -- --channel nightly

Installs the prebuilt `kirocrew` wheel for a release channel: resolves the
channel feed, verifies its signature against the installer-pinned public key,
downloads the wheel over HTTPS, verifies its SHA-256 against the signed digest,
then installs it (pipx if available, else a managed venv BESIDE the data home —
"$KIROCREW_HOME"-venv or ~/.kiro/crew-venv, never inside the data home itself).
Records the channel in the data home. There is no unsigned fallback.

Options / env:
  --channel <nightly|insider|stable|lts>   (default: stable; env KIROCREW_CHANNEL)
  --version <X.Y.Z>                    pin an exact version, verified against
                                       its immutable signed CLI manifest
  --cdn <base-url>                     (default CloudFront; env KIROCREW_CDN_BASE)
  --managed-python                     force the managed default back on after
                                       a recorded --system-python opt-out
                                       (env KIROCREW_MANAGED_PYTHON=1)
  --system-python                      run on the system interpreter (>=3.12)
                                       instead of the managed default (sticky:
                                       later runs and updates keep the choice)
                                       (env KIROCREW_MANAGED_PYTHON=0)
  --bundle                             Linux: install Python and every dependency
                                       from one signed bundle on the download host
                                       and contact no other host (sticky: later
                                       runs and updates keep the choice; needs a
                                       release that has a bundle)
                                       (env KIROCREW_INSTALL_BUNDLE=1)
  --no-kas                             skip downloading the KAS engine
                                       this release pins now; by default the
                                       installer runs `kirocrew kas install`
                                       once the wheel is in, and with this flag
                                       the gateway installs it when it starts
                                       (env KIROCREW_INSTALL_KAS=0)
  KIROCREW_VENV                        override the managed venv location
  KIROCREW_PYTHON_DIR                  override where uv-provisioned interpreters
                                       are stored (default: beside the data home,
                                       ~/.kiro/crew-python)
  KIROCREW_UV_URL                      mirror base for the uv release tarballs
                                       (default: the uv GitHub release tree; the
                                       SHA-256 pin is enforced either way)
  UV_PYTHON_INSTALL_MIRROR             mirror for the python-build-standalone
                                       interpreter downloads (read by uv)
  KIROCREW_ALLOW_SOURCE_BUILDS=1       let pip compile a dependency that has no
                                       prebuilt wheel for this host (needs a C
                                       toolchain and -dev headers); by default
                                       the install refuses instead of building
  KIROCREW_INSTALL_PLAIN=1             plain one-line-per-step output on a
                                       terminal (no redrawn progress line)
EOF
      exit 0 ;;
    *) echo "kirocrew-install: unknown argument '$1'" >&2; exit 2 ;;
  esac
done
FEED_BASE="${FEED_BASE%/}"
ARTIFACT_BASE="${ARTIFACT_BASE%/}"
# Relative locations are joined to the physical directory the installer runs in
# (pwd -P, not $PWD: the ${VENV}-current writer's os.path.abspath drops `..` as
# text), and a KIROCREW_HOME of ~ or ~/... is taken from $HOME as kirocrew
# expands it, so the ~/.local/bin/kirocrew symlink made from them never resolves
# against ~/.local/bin.
case "${KIROCREW_HOME:-/}" in
  /*) ;;
  '~'|'~/'*) KIROCREW_HOME="$HOME${KIROCREW_HOME#?}" ;;
  *) _KC_CWD="$(pwd -P)"; KIROCREW_HOME="${_KC_CWD%/}/$KIROCREW_HOME" ;;
esac
case "${KIROCREW_VENV:-/}" in
  /*) ;;
  *) _KC_CWD="$(pwd -P)"; KIROCREW_VENV="${_KC_CWD%/}/$KIROCREW_VENV" ;;
esac

err() { echo "kirocrew-install: $*" >&2; exit 1; }

# Git Bash, MSYS2 and Cygwin are where a Windows user pastes this one-liner,
# and none of them can run what it installs: there is no managed Python for
# them and the gateway is not supported there. Say so before any network I/O,
# instead of failing later with advice to install Python and re-run.
case "$(uname -s 2>/dev/null || true)" in
  MINGW*|MSYS*|CYGWIN*)
    err "this installer does not support Git Bash, MSYS2 or Cygwin ($(uname -s)).
On Windows, install the desktop app: https://download.crew.kiro.dev/desktop/stable/latest/KiroCrew-Setup.exe
Windows guide: https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md
Or run this command inside WSL." ;;
esac

# ── Progress output ──────────────────────────────────────────────────────────
# The slow steps (the wheel download, pip, `python -m venv`) take a minute or
# more, and silence reads as a hang. Under `curl ... | sh` only STDIN is the pipe,
# so stdout still tells a terminal from a log.
#
#   _tty            1 when stdout is a terminal that can take a redrawn line.
#   CURL_PROGRESS   curl's flag for artifact downloads: a bar on a terminal,
#                   silent in a log.
#   _run_step LOG MSG CMD...
#                   runs CMD with stdout+stderr captured to LOG. A terminal gets
#                   one redrawn line (spinner, MSG, seconds, CMD's last line), a
#                   log one heartbeat line every 30 s. Ends with a "done"/"FAILED"
#                   line and returns CMD's exit status; the caller reads LOG.
#                   Ctrl-C or TERM stops CMD and everything it forked: CMD runs
#                   asynchronously, and POSIX starts an async child of a
#                   non-interactive shell with SIGINT ignored, so without this pip
#                   would keep writing the venv. The status is then 128+N, so the
#                   caller's restore path runs unchanged.
#   _rs_optional=1  set before a _run_step whose failure the caller tolerates:
#                   the closing line is a warning. Consumed by the call.
#   _tolerate RC    for such a step: swallow an ordinary failure, but an
#                   interrupt (RC > 128) still ends the install.
_tty=0
if [ -t 1 ] && [ "${TERM:-dumb}" != "dumb" ] && [ -z "${KIROCREW_INSTALL_PLAIN:-}" ]; then
  _tty=1
fi
CURL_PROGRESS="-s"
if [ "$_tty" = 1 ]; then CURL_PROGRESS="--progress-bar"; fi
_rs_optional=0

_rs_interrupt() {
  # Runs from the INT/TERM trap while the step's child is alive: stop the
  # whole step and let the wait below collect its signal status. The child
  # was started as its own process group (see _run_step), so the negative
  # pid reaches its descendants too -- `python -m venv` forks ensurepip and
  # pip forks build helpers, and a survivor would keep writing into the tree
  # the caller is about to replace.
  _rs_sig="$1"
  # Before the fork there is no child yet; _run_step stops it once it exists.
  [ -n "$_rs_pid" ] || return 0
  # `kill -s SIG -- -PGID`: the one spelling both bash and dash accept for a
  # process group. Fall back to the pid alone if the group is refused.
  kill -s TERM -- "-$_rs_pid" 2>/dev/null || kill -s TERM "$_rs_pid" 2>/dev/null || true
}

# Runs an external command for _run_step's loop while the step owns INT:
# started in the background and collected with the `wait` builtin, never in
# the foreground. bash 3.2 (macOS /bin/sh) decides whether a SIGINT owes the
# trap a run at the moment it reaps a foreground child; one that lands after
# that, before the shell's own handler is back, is recorded and then cleared
# by the next foreground wait, so the trap never runs. `wait` hands a trapped
# SIGINT to the trap at any point. An interrupted wait is waited again, so
# the command's output and status are those of a finished command.
_rs_bg() {
  "$@" &
  wait "$!" || wait "$!"
}

# The last line the step's command wrote, cut to $1 columns; a function so
# the pipeline runs through _rs_bg as one background job.
_rs_last_line() {
  tail -n 1 "$_rs_log" 2>/dev/null | tr -d '\r' | sed 's/^[[:space:]]*//' | cut -c1-"$1"
}

# The venv rebuild's rollback, run from the EXIT trap it arms for its whole
# span: an exit for ANY reason after the move-aside -- a signal (the INT,
# TERM and HUP traps in that span just exit), `set -e`, or a fatal shell
# error -- puts the previous install back. Gated on _VENV_MOVED, which is set
# only once the rename actually succeeded, so a stop before that never
# touches a venv this run did not move. A failure branch restores through
# _venv_restore_after_failure, which disarms this once its restore returns.
_venv_rollback_on_exit() {
  # A second Ctrl-C or TERM must not abort the restore between its delete and
  # its rename: that would leave no venv at all. The restore is short; an
  # escalating supervisor still has SIGKILL.
  trap '' INT TERM HUP
  if [ "${_VENV_MOVED:-0}" = 1 ] && [ -d "${_VENV_BACKUP:-}" ]; then
    if _restore_tree "$_VENV_BACKUP" "$VENV"; then
      echo "interrupted; the previous install was restored and keeps working." >&2
    else
      echo "interrupted, and the previous install could not be restored from $_VENV_BACKUP." >&2
    fi
  fi
  # A first install that stopped short leaves no half-built venv behind.
  if [ "${_VENV_FRESH:-0}" = 1 ]; then rm -rf "$VENV" 2>/dev/null || true; fi
  if [ -n "${_BUNDLE_PY:-}" ]; then rm -rf "$_BUNDLE_PY"; fi
  rm -rf "$TMP"
}

# A failure branch's restore of the moved-aside venv; reports and exits. The
# delete-then-rename runs with INT, TERM and HUP ignored, as in
# _venv_rollback_on_exit: a stop that exited between the two would leave no
# venv at all and the backup stranded. The EXIT rollback stands down only once
# this restore has returned, so it is never disarmed while the backup is out.
_venv_restore_after_failure() {
  trap '' INT TERM HUP
  # $1 reports a restore that worked, $2 one that did not.
  _restore_tree "$_VENV_BACKUP" "$VENV" || shift
  _VENV_MOVED=0
  err "$1"
}

_tolerate() {
  [ "$1" -le 128 ] && return 0
  # An interrupt in a tolerated step still ends the install; the rebuild's
  # EXIT trap puts the moved-aside venv back.
  exit "$1"
}

_run_step() {
  _rs_log="$1"; _rs_msg="$2"; shift 2
  _rs_opt=$_rs_optional; _rs_optional=0
  : > "$_rs_log"
  # The command gets its own process group, so an interrupt stops everything it
  # forked too. setsid(1) does that on Linux; where it is missing (macOS) job
  # control does, switched off again straight away. dash off a tty cannot enable
  # job control and says so; that message is dropped and _rs_interrupt's pid-only
  # kill covers the step.
  # INT/TERM/HUP are taken BEFORE the fork, so no signal reaches the caller's
  # handler while a child is writing, and given back afterwards. The trap list goes
  # through a file because dash prints nothing for `trap` inside `$(...)`; a signal
  # the caller does not trap gets an explicit reset appended.
  _rs_sig=""
  _rs_pid=""
  _rs_traps="$TMP/.traps.$$"
  trap > "$_rs_traps"
  for _rs_s in INT TERM HUP; do
    # bash outside POSIX mode prints SIGINT, every other shell INT.
    grep -Eq " (SIG)?$_rs_s\$" "$_rs_traps" 2>/dev/null || echo "trap - $_rs_s" >> "$_rs_traps"
  done
  # Start time and terminal width are read before the takeover, while a
  # foreground command still cannot swallow the step's interrupt.
  _rs_out="$TMP/.rs_out.$$"
  date +%s > "$_rs_out" 2>/dev/null || :
  IFS= read -r _rs_start < "$_rs_out" || :
  { tput cols 2>/dev/null || echo "${COLUMNS:-80}"; } > "$_rs_out"
  IFS= read -r _rs_cols < "$_rs_out" || :
  case $_rs_cols in ''|*[!0-9]*) _rs_cols=80 ;; esac
  trap '_rs_interrupt INT' INT
  trap '_rs_interrupt TERM' TERM
  trap '_rs_interrupt HUP' HUP
  if command -v setsid >/dev/null 2>&1; then
    setsid "$@" > "$_rs_log" 2>&1 < /dev/null &
  else
    set -m 2>/dev/null || true
    "$@" > "$_rs_log" 2>&1 < /dev/null &
    set +m 2>/dev/null || true
  fi
  _rs_pid=$!
  # A signal that landed between the takeover and the fork found no child to
  # stop; stop the one that now exists.
  if [ -n "$_rs_sig" ]; then _rs_interrupt "$_rs_sig"; fi
  # No command substitution while the step owns INT: bash drops a trapped
  # SIGINT that lands while it waits on a `$(...)`, so a Ctrl-C there would
  # stop nothing. Each value goes through a scratch file and `read` instead,
  # and every external command goes through _rs_bg.
  _rs_i=0
  _rs_beat=0
  while kill -0 "$_rs_pid" 2>/dev/null; do
    _rs_bg date +%s > "$_rs_out" 2>/dev/null || :
    IFS= read -r _rs_now < "$_rs_out" || :
    _rs_el=$(( _rs_now - _rs_start ))
    if [ "$_tty" = 1 ]; then
      case $((_rs_i % 4)) in
        0) _rs_f='|' ;; 1) _rs_f='/' ;; 2) _rs_f='-' ;; *) _rs_f='\' ;;
      esac
      # Everything on the redrawn line is trimmed to the terminal: a line
      # that wraps is not replaced by the next \r, it stacks up a new row
      # per redraw. Width comes from tput, then $COLUMNS, then 80. The
      # prefix is cut to fit first (a very narrow terminal), and the tail
      # gets whatever room the prefix leaves.
      printf "%.$((_rs_cols - 1))s\n" "$_rs_f $_rs_msg (${_rs_el}s)" > "$_rs_out"
      IFS= read -r _rs_head < "$_rs_out" || :
      _rs_room=$(( _rs_cols - 1 - ${#_rs_head} - 2 ))
      _rs_last=""
      if [ "$_rs_room" -ge 8 ]; then
        _rs_bg _rs_last_line "$_rs_room" > "$_rs_out" || :
        IFS= read -r _rs_last < "$_rs_out" || :
      fi
      printf '\r\033[K%s%s' "$_rs_head" "${_rs_last:+  $_rs_last}"
      _rs_i=$((_rs_i + 1))
      # Fractional sleep is not POSIX; sleep 1 when this sleep lacks it.
      _rs_bg sleep 0.25 2>/dev/null || _rs_bg sleep 1
    else
      if [ $((_rs_el - _rs_beat)) -ge 30 ]; then
        _rs_beat=$_rs_el
        echo "$_rs_msg ... still running (${_rs_el}s)"
      fi
      _rs_bg sleep 1
    fi
  done
  _rs_rc=0
  wait "$_rs_pid" || _rs_rc=$?
  . "$_rs_traps"
  rm -f "$_rs_traps" "$_rs_out"
  _rs_el=$(( $(date +%s) - _rs_start ))
  if [ "$_tty" = 1 ]; then printf '\r\033[K'; fi
  if [ -n "$_rs_sig" ]; then
    echo "$_rs_msg ... interrupted (SIG$_rs_sig) after ${_rs_el}s" >&2
    # A child that exited by signal reports 128+N; make sure an interrupt
    # never reads as success even if the child swallowed the TERM.
    [ "$_rs_rc" -gt 128 ] || _rs_rc=130
  elif [ "$_rs_rc" -eq 0 ]; then
    echo "$_rs_msg ... done (${_rs_el}s)"
  elif [ "$_rs_opt" = 1 ]; then
    echo "$_rs_msg ... skipped (exit $_rs_rc after ${_rs_el}s; continuing)" >&2
  else
    echo "$_rs_msg ... FAILED after ${_rs_el}s (exit $_rs_rc)" >&2
  fi
  return "$_rs_rc"
}

# Dependencies come from prebuilt wheels only. Left to itself, pip BUILDS a
# dependency with no wheel for this host, which needs a C toolchain the host was
# never required to have and fails deep in a compiler run, after the working venv was
# moved aside. Each dependency's wheels carry their own glibc floor (the manylinux
# tag). `--only-binary=:all:` takes the newest release with a wheel this host can run
# and otherwise fails before any build, which _report_pip_failure explains.
# KIROCREW_ALLOW_SOURCE_BUILDS=1 opts back into compiling.
PIP_BINARY_ONLY="--only-binary=:all:"
if [ "${KIROCREW_ALLOW_SOURCE_BUILDS:-0}" = "1" ]; then
  PIP_BINARY_ONLY=""
fi

# "<OS> <arch>, <libc>" for the failure message. getconf answers on glibc;
# `ldd --version` covers a libc without it (musl prints its own banner); an
# unknown libc is simply left out rather than guessed.
_platform_description() {
  _plat="$(uname -s) $(uname -m)"
  _libc="$(getconf GNU_LIBC_VERSION 2>/dev/null || true)"
  if [ -z "$_libc" ] && command -v ldd >/dev/null 2>&1; then
    _libc="$(ldd --version 2>&1 | head -n 1 || true)"
  fi
  [ -n "$_libc" ] && _plat="$_plat, $_libc"
  printf '%s' "$_plat"
}

# A failed step whose log ($1) shows the disk filled up says so in plain words,
# after the step's own output, and names where to free space (_SPACE_DIR is set
# by the free-space check before the first download).
_report_disk_full() {
  grep -q 'No space left on device' "$1" 2>/dev/null || return 0
  echo "kirocrew-install: the disk filled up during the install (No space left on device). Free some space where Kiro Crew installs ($_SPACE_DIR) and in the temp directory (${TMP%/*}), then re-run this installer." >&2
}

# Report a failed pip/pipx install from its captured log ($1), pip's own words first.
# Under binary-only resolution, "No matching distribution found" means no release has
# a wheel this host can run, OR the index does not carry it or could not be reached:
# pip prints "(from versions: none)" for all of these. So the report names the
# platform, the packages, the usual cause (a host older than the wheels' floor), the
# other possibility and the way out, without claiming a verdict.
_report_pip_failure() {
  if [ -s "$1" ]; then
    echo "----- pip output (tail) -----" >&2
    tail -n 30 "$1" >&2
    echo "-----------------------------" >&2
  fi
  _report_disk_full "$1"
  [ -n "$PIP_BINARY_ONLY" ] || return 0
  grep -q 'No matching distribution found for' "$1" 2>/dev/null || return 0
  _missing="$(grep 'No matching distribution found for' "$1" \
    | sed 's/.*No matching distribution found for //' | head -n 5 | tr '\n' ' ')"
  echo "kirocrew-install: pip found no prebuilt wheel it may install on this platform ($(_platform_description)) for: ${_missing:-a required dependency}" >&2
  echo "kirocrew-install: Kiro Crew installs prebuilt wheels only and never compiles a dependency. Usually this means the host is older than the wheels' floor: the current dependency set needs a newer Linux (Amazon Linux 2023, RHEL/Rocky 8+, Ubuntu 22.04+, Debian 12+) on x86_64/aarch64, or macOS. It can also mean the package index could not be reached or does not carry these releases; pip's output above shows the retries or the versions it saw. To compile on this host instead, install a C/C++ toolchain and the -dev headers the packages above need, then re-run with KIROCREW_ALLOW_SOURCE_BUILDS=1." >&2
}

# Take the install lock held open on fd 9 (the caller has already run
# `exec 9>>"$lockfile"`), waiting up to $1 seconds. Two runs against one pipx venv
# must not interleave: each copies the venv aside and on failure puts ITS copy
# back, which could undo the other's finished update, and pipx locks only its own
# step. flock(2), not a lock directory: the kernel drops it when the holder exits,
# and it lives on the open file, so the shell keeps what this child took. Only
# "already locked" is waited on; any other error fails the call. Exit 3 is a timeout.
_wait_install_lock() {
  "$PY" -c '
import fcntl, sys, time
deadline = time.monotonic() + float(sys.argv[1])
told = False
while True:
    try:
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if time.monotonic() >= deadline:
            sys.exit(3)
        if not told:
            print("Another kirocrew installer run is working on this install; waiting for it to finish ...", flush=True)
            told = True
        time.sleep(0.5)
    else:
        sys.exit(0)
' "$1"
}

# Put a backup tree ($1) back at its original path ($2). Rename-first: the
# half-built tree at $2 is RENAMED aside, the backup renamed into place, and
# only then is the discarded tree deleted. Both renames are metadata-only, so
# a SIGKILL during the slow delete (a network home directory) leaves a
# working install plus a stray `.failed.*` sibling, never no install at all.
# If the rename aside is refused, fall back to deleting $2 in place.
# Succeeds only when the original path is GONE before the move: `mv` onto a
# directory that survived (an immutable file, a read-only remount after an
# I/O error, a mount point) nests the backup INSIDE it and still exits 0,
# which would read as a restore that never happened while `kirocrew` stays
# broken. A dangling symlink at the path fails `-e` yet would still make `mv`
# rename beside it, so `-L` is checked too. The caller reports the outcome.
_restore_tree() {
  _rt_discard=""
  if [ -e "$2" ] || [ -L "$2" ]; then
    _rt_discard="${2%/}.failed.$$"
    _rt_n=0
    while [ -e "$_rt_discard" ] || [ -L "$_rt_discard" ]; do
      _rt_n=$((_rt_n + 1))
      _rt_discard="${2%/}.failed.$$.$_rt_n"
    done
    mv "${2%/}" "$_rt_discard" 2>/dev/null || { _rt_discard=""; rm -rf "$2" 2>/dev/null || true; }
  fi
  if [ -e "$2" ] || [ -L "$2" ]; then
    return 1
  fi
  mv "$1" "$2" 2>/dev/null || return 1
  if [ -n "$_rt_discard" ]; then
    rm -rf "$_rt_discard" 2>/dev/null || true
  fi
  return 0
}

# The channel name IS the storage path segment: publish-cli.yml writes
# feed/<channel>/latest-cli.json and cli/<channel>/<version>/ using the literal
# channel, and "beta" was renamed to "insider" everywhere including the path
# segment (docs/build/release.md -> "Deliberately not built"). So there is
# no name-to-prefix mapping. Reject anything outside the known set here: a
# typo'd channel otherwise reaches the CDN and surfaces as an opaque 403.
# lts is the LTS edition's own channel (release-lts.yml); it installs that
# edition's distribution, kirocrew-lts, built for it alone.
case "$CHANNEL" in
  nightly|insider|stable|lts) ;;
  *) err "unknown channel '$CHANNEL' (expected one of: nightly, insider, stable, lts)" ;;
esac
CHANNEL_PATH="$CHANNEL"

# Canonical physical path of an EXISTING directory (symlinks and `..` resolved),
# or empty output when it cannot be resolved. Used to compare two directory
# paths for identity rather than string equality. Kept POSIX (`cd` + `pwd -P`)
# because `realpath`/`readlink -f` are not portable to macOS's base install.
# CDPATH is cleared because a hit through it makes `cd` echo the directory too.
_canon_dir() {
  ( CDPATH=''; cd "$1" 2>/dev/null && pwd -P ) 2>/dev/null || printf ''
}

# True when canonical path $1 IS $2 or is nested beneath it. Used to reject any
# overlap between the old and new venv trees before removing one of them:
# equality alone is not enough, because a nested override (KIROCREW_VENV pointing
# INSIDE the old venv) leaves the paths unequal while making `rm -rf` on the
# parent destroy the new installation. The prefix strip is quoted so the
# comparison stays literal rather than glob-matching a path with metacharacters.
_is_within() {
  [ "$1" = "$2" ] && return 0
  _within_rest="${1#"$2"/}"
  [ "$_within_rest" != "$1" ]
}

[ "$CLI_MANIFEST_KEY_ID" != "UNCONFIGURED" ] \
  && [ "$CLI_MANIFEST_PUBLIC_KEY_B64" != "UNCONFIGURED" ] \
  || err "manifest signing trust root is not configured; refusing unsigned installation"

# A minimal image can lack any of these tools (Amazon Linux 2023 ships no
# openssl binary), so each refusal names the package that provides it.
_err_missing() {
  err "$1. Install the $2 package (Debian/Ubuntu: 'sudo apt-get install -y $2'; Fedora/RHEL/Amazon Linux: 'sudo dnf install -y $2'), then re-run this installer."
}
command -v curl    >/dev/null 2>&1 || _err_missing "curl is required" curl
command -v openssl >/dev/null 2>&1 || _err_missing "openssl is required to verify the signed manifest" openssl
if command -v sha256sum >/dev/null 2>&1; then SHA_CMD="sha256sum"
elif command -v shasum  >/dev/null 2>&1; then SHA_CMD="shasum -a 256"
else _err_missing "need sha256sum or shasum to verify the download" coreutils; fi

# A bare `mktemp -d` on macOS creates under the per-user temp directory and
# does not read TMPDIR, so a TMPDIR that is set is named in the template: the
# free-space message below tells the user to point TMPDIR at another disk.
if [ -n "${TMPDIR:-}" ]; then
  TMP="$(mktemp -d "${TMPDIR%/}/kirocrew-install.XXXXXX")" \
    || err "could not create a scratch directory in $TMPDIR, the directory TMPDIR names. Create it, point TMPDIR at a directory you can write to, or unset TMPDIR, then re-run this installer. Nothing was changed."
else
  TMP="$(mktemp -d)"
fi
trap 'rm -rf "$TMP"' EXIT INT TERM

# ── Free space ───────────────────────────────────────────────────────────────
# Stop before the first download when a disk cannot hold the least an install
# writes: the venv (~350 MiB) and the managed Python (~110 MiB) beside the data
# home, uv and the wheel in the temp directory. A directory df cannot report on
# is not checked. _free_mb DIR prints the free MiB on DIR's filesystem, or
# nothing; _require_free_mb DIR MB HINT stops when that is under MB.
_free_mb() {
  df -Pk "$1" 2>/dev/null | awk 'NR == 2 && $4 ~ /^[0-9]+$/ { print int($4 / 1024) }'
}
_require_free_mb() {
  _rf_free="$(_free_mb "$1")"
  [ -z "$_rf_free" ] || [ "$_rf_free" -ge "$2" ] \
    || err "Kiro Crew needs about $2 MB free in $1, and that disk has $_rf_free MB. Free some space there$3, then re-run this installer. Nothing was changed."
}
# The venv goes beside the data home, which a first install has not created
# yet, so the nearest directory that exists is measured.
_SPACE_DIR="${KIROCREW_HOME:-$HOME/.kiro/crew}"
_SPACE_DIR="${KIROCREW_VENV:-${_SPACE_DIR%/}-venv}"
until [ -d "$_SPACE_DIR" ]; do _SPACE_DIR="$(dirname -- "$_SPACE_DIR")"; done
_require_free_mb "$_SPACE_DIR" 500 ""
_require_free_mb "${TMP%/*}" 100 " (or point TMPDIR at a disk with room)"

# Kiro Crew needs Python >=3.12 at runtime: every release artifact bundles it, CI
# tests only it, and older published wheels' METADATA claimed a lower floor, so pip
# would install fine and crash on first run. 3.12 comes first; 3.13 is untested.
# A version-manager shim (mise, pyenv, asdf) can wedge instead of answering, so each
# probe is bounded to 5s and a wedged candidate fails over to the next. `timeout` is
# absent from a stock macOS, where the probe must still work.
_PY_PROBE_TIMEOUT=""
if command -v timeout >/dev/null 2>&1; then
  _PY_PROBE_TIMEOUT="timeout 5"
fi

_py_usable() {
  command -v "$1" >/dev/null 2>&1 || return 1
  if [ -n "$_PY_PROBE_TIMEOUT" ]; then
    # Unquoted on purpose: expands to two words, or to nothing when unavailable.
    # shellcheck disable=SC2086
    $_PY_PROBE_TIMEOUT "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,12) else 1)' 2>/dev/null
    return $?
  fi
  # No `timeout` binary (stock macOS): emulate the same 5s bound with a POSIX
  # watchdog, so a wedged version-manager shim still fails over to the next
  # candidate instead of hanging the install on its first probe.
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,12) else 1)' >/dev/null 2>&1 &
  _py_pid=$!
  (
    # On TERM from the fast-exit path below, kill our own in-flight `sleep`
    # before exiting: a plain kill on this subshell cannot reach its child,
    # which would otherwise linger for up to a second. kill -9 is untrappable,
    # so the parent must TERM us for this cleanup to run.
    trap 'kill "${_wd_sleep:-}" 2>/dev/null || true; exit 0' TERM
    _i=0
    while [ "$_i" -lt 5 ]; do
      sleep 1 & _wd_sleep=$!
      wait "$_wd_sleep" 2>/dev/null || true
      kill -0 "$_py_pid" 2>/dev/null || exit 0
      _i=$((_i + 1))
    done
    kill -9 "$_py_pid" 2>/dev/null || true
  ) &
  _watchdog_pid=$!
  # Capture the probe's real exit status: a plain `wait ... || true` would
  # overwrite $? and report every candidate as usable. 137 (killed by the
  # watchdog) and 1 (version too old) must both read as "not usable".
  _py_status=0
  wait "$_py_pid" 2>/dev/null || _py_status=$?
  kill "$_watchdog_pid" 2>/dev/null || true
  wait "$_watchdog_pid" 2>/dev/null || true
  return "$_py_status"
}

# Resolve the newest supported interpreter into PY (left empty if none found).
_resolve_python() {
  for _c in python3.12 python3.13 python3; do
    if _py_usable "$_c"; then PY="$_c"; return 0; fi
  done
  return 1
}

# ── Managed-Python provisioning (uv + python-build-standalone) ──────────────
# Provision a CPython interpreter without touching the system: uv is a static,
# dependency-free binary, and the interpreters it installs are prebuilt
# python-build-standalone archives that unpack into a user-owned directory —
# no package manager, no sudo, and they run on old-glibc distros (CentOS 7)
# whose base repos never reach 3.10. The pinned uv release is downloaded and
# verified against the SHA-256 digests above before it runs -- an installed
# `uv` on PATH is never consulted (see the note inside).
# Sets PY on success. Network/platform failures return 1 so the caller can
# print guidance; a digest mismatch is a security stop and errs immediately.
# When a download failed, _uv_why says which one and what to do about it, for
# the caller's last line; it is empty for every other failure.
_provision_python_via_uv() {
  [ "${BUNDLE:-}" != 1 ] || err "the bundled Python cannot be used, and --bundle contacts no other host"
  _uv_bin=""
  _uv_why=""
  # An installed `uv` on PATH is deliberately NOT consulted. With managed as
  # the default, every install and update run reaches this function, and PATH
  # commonly leads with user-writable directories (~/.local/bin) that an agent
  # session can write -- a planted `uv` shim would be executed by the user's
  # own unattended update run. The pinned, SHA-256-verified tarball is the
  # only uv this script runs. The download recurs on every managed run; a
  # failure degrades to a usable system interpreter unless managed was
  # explicitly requested this run (see the mode block below).
  # GNU tar's -z shells out to gzip, so both must exist before downloading.
  for _uv_tool in tar gzip; do
    if ! command -v "$_uv_tool" >/dev/null 2>&1; then
      echo "kirocrew-install: $_uv_tool is required to unpack uv" >&2
      return 1
    fi
  done
  case "$(uname -s)/$(uname -m)" in
    Linux/x86_64)              _uv_target="x86_64-unknown-linux-musl";  _uv_sha="$UV_SHA_LINUX_X64" ;;
    Linux/aarch64|Linux/arm64) _uv_target="aarch64-unknown-linux-musl"; _uv_sha="$UV_SHA_LINUX_ARM64" ;;
    Darwin/x86_64)             _uv_target="x86_64-apple-darwin";        _uv_sha="$UV_SHA_MACOS_X64" ;;
    Darwin/arm64)              _uv_target="aarch64-apple-darwin";       _uv_sha="$UV_SHA_MACOS_ARM64" ;;
    *)
      echo "kirocrew-install: no pinned uv build for $(uname -s)/$(uname -m)" >&2
      return 1 ;;
  esac
  echo "Downloading uv $UV_VERSION ($_uv_target) ..."
  # -L: GitHub release assets redirect to a storage host; --proto-redir keeps
  # every hop on HTTPS (curl's redirect default would also allow plain http).
  # KIROCREW_UV_URL points air-gapped / proxied hosts at a mirror of the uv
  # release tree; the SHA-256 pin below still applies, so a mirror can serve
  # the bytes but never substitute them. (uv's own python-build-standalone
  # download honors UV_PYTHON_INSTALL_MIRROR, which inherits through env.)
  _uv_base="${KIROCREW_UV_URL:-https://github.com/astral-sh/uv/releases/download}"
  # shellcheck disable=SC2086
  if ! curl -f $CURL_PROGRESS -S -L --proto '=https' --proto-redir '=https' \
    "${_uv_base%/}/$UV_VERSION/uv-$_uv_target.tar.gz" \
    -o "$TMP/uv.tar.gz"; then
    # A mirror is named by its variable: its URL can carry a password.
    _uv_from="github.com"
    [ -z "${KIROCREW_UV_URL:-}" ] || _uv_from="the KIROCREW_UV_URL mirror"
    _uv_why="the download of uv, the tool that installs Python, from $_uv_from failed. Check the network or proxy, or set KIROCREW_UV_URL (for uv) and UV_PYTHON_INSTALL_MIRROR (for Python) to mirrors this computer can reach."
    return 1
  fi
  _uv_got="$($SHA_CMD "$TMP/uv.tar.gz" | awk '{print $1}')"
  [ "$_uv_got" = "$_uv_sha" ] \
    || err "uv download SHA-256 mismatch (expected $_uv_sha, got $_uv_got) — refusing to continue"
  ( cd "$TMP" && tar -xzf uv.tar.gz ) || return 1
  _uv_bin="$TMP/uv-$_uv_target/uv"
  [ -x "$_uv_bin" ] || return 1
  # The interpreter store lives BESIDE the data home, like the managed venv and
  # for the same blast-radius reason: no data-home-wide operation may ever
  # reach the interpreter that the venv's shebangs point at.
  _uv_data_home="${KIROCREW_HOME:-$HOME/.kiro/crew}"
  _uv_py_dir="${KIROCREW_PYTHON_DIR:-${_uv_data_home%/}-python}"
  # uv draws its own download progress on a terminal and reuses an already
  # installed interpreter without a download, so it is not wrapped in _run_step.
  # --no-bin: the interpreter is found below with `python find`, so uv must not
  # also link a python3.12 into ~/.local/bin and warn that it is off PATH.
  echo "Installing Python ($UV_PYTHON_SERIES) into $_uv_py_dir via uv ..."
  _uv_why="uv could not download and install Python (its error is above). Check the network or proxy, or set UV_PYTHON_INSTALL_MIRROR to a mirror this computer can reach."
  if ! UV_PYTHON_INSTALL_DIR="$_uv_py_dir" "$_uv_bin" python install --no-bin "$UV_PYTHON_SERIES"; then
    # uv trusts its own bundled CA roots, not the system store curl uses, so
    # behind a TLS-intercepting proxy it fails (UnknownIssuer) where curl got
    # through. Retry once on the system store unless the user set UV_NATIVE_TLS
    # (the pinned uv's name); uv pins the archive's SHA-256 either way.
    [ -z "${UV_NATIVE_TLS:-}" ] || return 1
    echo "Retrying the Python download with the system certificate store (UV_NATIVE_TLS=1) ..."
    UV_NATIVE_TLS=1 UV_PYTHON_INSTALL_DIR="$_uv_py_dir" "$_uv_bin" python install --no-bin "$UV_PYTHON_SERIES" \
      || return 1
  fi
  _uv_why=""
  # only-managed: resolve the interpreter just installed, never a system one
  # that happens to satisfy the series (matters under --managed-python, where
  # a usable system 3.12 may exist but was explicitly opted out of).
  _cand="$(UV_PYTHON_INSTALL_DIR="$_uv_py_dir" UV_PYTHON_PREFERENCE=only-managed \
    "$_uv_bin" python find "$UV_PYTHON_SERIES" 2>/dev/null || true)"
  if [ -n "$_cand" ] && _py_usable "$_cand"; then
    PY="$_cand"
    echo "Provisioned managed Python: $_cand"
    return 0
  fi
  return 1
}

# ── The signed bundle (--bundle) ─────────────────────────────────────────────
# Sets PY from the bundle, PIN_VERSION to its version, WHEEL_TAG and _BUNDLE_WHL_SHA.
# There is no Python yet, so the signed bytes (sorted compact JSON of string
# fields, the form the check below verifies) are rebuilt with sed and handed to
# openssl, and every field is read from those verified bytes, never from the file.
_bundle_field() { sed -n "s/.*\"$1\":\"\([^\"]*\)\".*/\1/p" "$TMP/bundle-payload.json"; }
_provision_bundle() {
  _b_glibc="$(getconf GNU_LIBC_VERSION 2>/dev/null | sed -n 's/^glibc 2\.\([0-9][0-9]*\).*/\1/p')"
  case "$(uname -s)/$(uname -m)" in
    Linux/x86_64) WHEEL_TAG=manylinux_2_28_x86_64 ;;
    Linux/aarch64|Linux/arm64) WHEEL_TAG=manylinux_2_28_aarch64 ;;
    *) _b_glibc="" ;;
  esac
  [ "${_b_glibc:-0}" -ge 28 ] \
    || err "--bundle needs Linux on x86_64 or aarch64 with glibc 2.28 or newer (this is $(_platform_description)). Nothing was changed."
  for _b_tool in tar gzip; do command -v "$_b_tool" >/dev/null 2>&1 || _err_missing "$_b_tool is required to unpack the bundle" "$_b_tool"; done
  _b_venvs="$(pipx environment --value PIPX_LOCAL_VENVS 2>/dev/null || true)"
  if [ -n "$_b_venvs" ]; then
    for _b_name in kirocrew kirocrew-lts; do
      [ ! -f "$_b_venvs/$_b_name/pyvenv.cfg" ] \
        || err "this account has a pipx install of Kiro Crew, and --bundle would add a second one. Run 'pipx uninstall $_b_name' first. Nothing was changed."
    done
  fi
  _require_free_mb "$_SPACE_DIR" 1300 ""  # the venv with the engine takes about 1,100, Python 90
  _require_free_mb "${TMP%/*}" 600 " (or point TMPDIR at a disk with room)"
  _b_url="$ARTIFACT_BASE/feed/$CHANNEL_PATH/latest-cli-bundle-$WHEEL_TAG.json"
  [ -z "$PIN_VERSION" ] || _b_url="$ARTIFACT_BASE/cli/$CHANNEL_PATH/$PIN_VERSION/cli-bundle-manifest-$WHEEL_TAG.json"
  echo "Resolving the Kiro Crew bundle ($CHANNEL channel) ..."
  curl -fsS --proto '=https' --max-filesize 65536 "$_b_url" -o "$TMP/bundle-manifest.json" \
    || err "no signed bundle found on the $CHANNEL channel (${_b_url##*/}). This release may have none; --bundle never falls back to other hosts. Nothing was changed."
  sed -n 's/^  "signature": "\([A-Za-z0-9+/=]*\)",\{0,1\}$/\1/p' "$TMP/bundle-manifest.json" \
    | openssl base64 -d -A > "$TMP/bundle-signature.bin" 2>/dev/null || true
  printf '{%s}\n' "$(sed -n 's/^  \("[a-z0-9_]*"\): \("[^"\\]*"\),\{0,1\}$/\1:\2/p' "$TMP/bundle-manifest.json" \
    | grep -v '^"signature":' | paste -sd, -)" > "$TMP/bundle-payload.json"
  openssl dgst -sha256 -verify "$TMP/cli-manifest-public.pem" -signature "$TMP/bundle-signature.bin" \
    "$TMP/bundle-payload.json" >/dev/null 2>&1 || err "bundle manifest signature verification failed — refusing to install"
  _b_ver="$(_bundle_field version)"; _b_sha="$(_bundle_field bundle_sha256)"; _b_size="$(_bundle_field bundle_size)"
  _BUNDLE_WHL_SHA="$(_bundle_field sha256)"
  case "$_b_ver" in *[!A-Za-z0-9._+]*) _b_ver="" ;; esac
  case "$_b_size" in 0*|*[!0-9]*|??????????*) _b_size="" ;; esac
  _b_url="$ARTIFACT_BASE/cli/$CHANNEL_PATH/$_b_ver/kirocrew-bundle-$_b_ver-$WHEEL_TAG.tar.gz"
  { [ -n "$_b_ver" ] && [ -n "$_b_size" ] && [ "${PIN_VERSION:-$_b_ver}" = "$_b_ver" ] \
    && [ "$(_bundle_field schema)" = kirocrew-cli-bundle-manifest-v1 ] \
    && [ "$(_bundle_field channel)" = "$CHANNEL" ] && [ "$(_bundle_field bundle_url)" = "$_b_url" ]; } \
    || err "signed bundle manifest does not match the requested channel/version/CPU/artifact host"
  PIN_VERSION="$_b_ver"
  echo "Downloading the bundle for kirocrew $_b_ver ($(( _b_size / 1048576 )) MB) ..."
  # shellcheck disable=SC2086
  curl -f $CURL_PROGRESS -S --proto '=https' --max-filesize "$_b_size" "$_b_url" -o "$TMP/bundle.tar.gz" \
    || err "failed to download the bundle ${_b_url##*/}. Nothing was changed."
  { [ "$(( $(wc -c < "$TMP/bundle.tar.gz") ))" = "$_b_size" ] \
    && [ "$($SHA_CMD "$TMP/bundle.tar.gz" | awk '{print $1}')" = "$_b_sha" ]; } \
    || err "bundle size or SHA-256 mismatch — refusing to install"
  # Known top-level names, no absolute path or `..`, only files, directories and
  # links, and a link names a file in its own directory (the release gate's rule).
  { tar -tvzf "$TMP/bundle.tar.gz" > "$TMP/bundle.list" && awk '
    { t = substr($1, 1, 1); ok = t ~ /^[-dl]$/ && $6 ~ /^[A-Za-z0-9._+\/@-]+$/ && $6 !~ /(^|\/)\.\.(\/|$)/ \
        && $6 ~ /^(python|wheels|requirements\.txt|THIRD-PARTY-NOTICES\.txt)(\/|$)/
      if (t == "l") { if (NF != 8 || $7 != "->" || $8 !~ /^[A-Za-z0-9._+-]+$/ || $8 ~ /^\.\.?$/) ok = 0 }
      else if (NF != 6) ok = 0
      if (!ok) bad = 1 }
    END { exit bad || NR == 0 }' "$TMP/bundle.list"; } || err "the bundle holds an entry that is not safe to unpack — refusing to install"
  # Always a new directory: an existing one may be in use, or changed by an agent.
  # shortcut: a re-run leaves the Python before it (90 MB); another venv may run on it.
  _b_store="${KIROCREW_PYTHON_DIR:-${_DATA_HOME%/}-python}"
  mkdir -p "$_b_store" && _b_dir="$(mktemp -d "$_b_store/bundle-$_b_ver.XXXXXX")" \
    || err "could not create a directory for Python in $_b_store. Nothing was changed."
  _BUNDLE_PY="$_b_dir"
  trap '[ -z "$_BUNDLE_PY" ] || rm -rf "$_BUNDLE_PY"; rm -rf "$TMP"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  # Held in a variable: a full disk could not take a log. The bundle goes first.
  _b_rc=0
  _b_out="$({ chmod 755 "$_b_dir" && mkdir "$TMP/bundle" \
    && tar -xzf "$TMP/bundle.tar.gz" --no-same-owner -C "$_b_dir" python \
    && tar -xzf "$TMP/bundle.tar.gz" --no-same-owner -C "$TMP/bundle" wheels requirements.txt; } 2>&1)" || _b_rc=$?
  rm -f "$TMP/bundle.tar.gz"
  if [ "$_b_rc" -ne 0 ]; then
    printf '%s\n' "$_b_out" | tail -n 5 | tee "$TMP/unpack.log" >&2
    _report_disk_full "$TMP/unpack.log"
    err "unpacking the bundle failed. Nothing was changed."
  fi
  PY="$_b_dir/python/bin/python3.12"
  _py_usable "$PY" || err "the bundled Python does not run on this host. Nothing was changed."
  echo "Verified the signed bundle; using its Python."
}

# Materialize and self-check the embedded trust root. The key id is the
# SHA-256 fingerprint of SubjectPublicKeyInfo DER, so an accidental edit to
# either pinned value fails before the network is consulted. This runs BEFORE
# the interpreter block below -- the managed-Python default may download uv,
# and the fail-before-network guarantee must not depend on how the
# interpreter is provisioned -- so it uses openssl (a hard prerequisite
# checked above) rather than an interpreter to decode the key.
printf '%s' "$CLI_MANIFEST_PUBLIC_KEY_B64" \
  | openssl base64 -d -A > "$TMP/cli-manifest-public.pem" 2>/dev/null || true
if ! [ -s "$TMP/cli-manifest-public.pem" ] \
    || ! openssl pkey -pubin -in "$TMP/cli-manifest-public.pem" \
      -outform DER -out "$TMP/cli-manifest-public.der" 2>/dev/null; then
  err "embedded CLI manifest public key is invalid"
fi
PINNED_KEY_SHA="$($SHA_CMD "$TMP/cli-manifest-public.der" | awk '{print $1}')"
[ "$CLI_MANIFEST_KEY_ID" = "sha256:$PINNED_KEY_SHA" ] \
  || err "embedded CLI manifest public key fingerprint mismatch"

# Install under a umask that masks group/other WRITE: `kirocrew service install`
# refuses to attach its AppArmor profile to a launcher whose file or any parent
# directory another local user could write, and a permissive umask (002, Ubuntu's
# default) would create such directories on every install. It starts HERE because
# on a fresh account the Python step is what creates ~/.kiro. Set at birth, not
# with a later chmod, so there is no window, and no directory the user already had
# is touched. ORed with 022, so a stricter umask is kept. The install branches
# below restore it once their tree is built.
_KC_PREV_UMASK="$(umask)"
umask "$(printf '%03o' "$(( $(umask) | 022 ))")"

PY=""
# The interpreter choice is STICKY: a completed install records its mode in
# the data home (next to `channel`), and a later run without an explicit flag
# or env value reuses it. Without this, every re-run of the one-liner -- most
# importantly the one `kirocrew update` performs -- would silently flip the
# interpreter under an existing install.
#
# Managed is the DEFAULT: with no flag, no env value, and no recorded pin,
# the installer provisions a python-build-standalone CPython via uv. Opt out
# with --system-python (or KIROCREW_MANAGED_PYTHON=0), which records a
# `system-pinned` marker so the choice survives updates. A bare `system`
# marker is NOT an opt-out: earlier installers recorded it for every default
# install, so it only says "an old default ran here" -- such installs migrate
# onto the managed default at their next update.
_DATA_HOME="${KIROCREW_HOME:-$HOME/.kiro/crew}"
# The marker is agent-writable state, so the READ is guarded like the write:
# only a plain regular file counts (a planted symlink -- e.g. to /dev/zero --
# or a FIFO would wedge an unbounded read or spoof the mode), and the read is
# bounded to the first bytes rather than slurping the file.
_py_mode_file="$_DATA_HOME/python-mode"
# Tracks whether the resolved mode was ASKED FOR in THIS run (flag or env
# value). Only an explicit managed request fails hard when uv cannot
# provision. A `managed` marker records a DEFAULTED choice, so marker-driven
# runs keep the degrade-to-system fallback below -- otherwise the first
# successful default install would turn every later update into a hard
# network dependency on the uv download.
PY_MODE_EXPLICIT=0
PY_MODE_FALLBACK=0
[ -n "$MANAGED_PYTHON" ] && PY_MODE_EXPLICIT=1
[ "$BUNDLE" != 1 ] || [ -z "$MANAGED_PYTHON" ] \
  || err "KIROCREW_INSTALL_BUNDLE=1 brings its own Python; unset KIROCREW_MANAGED_PYTHON"
if [ "$BUNDLE" != 1 ] && [ -z "$MANAGED_PYTHON" ] && [ -f "$_py_mode_file" ] && [ ! -L "$_py_mode_file" ]; then
  case "$(head -c 16 "$_py_mode_file" 2>/dev/null || true)" in
    managed)
      echo "Reusing the recorded managed-python choice (override with --system-python)."
      MANAGED_PYTHON=1 ;;
    bundle)
      if [ "$BUNDLE" != 0 ]; then
        echo "Reusing the recorded bundle choice (override with --managed-python)."
        BUNDLE=1
      fi ;;
    system-pinned)
      echo "Reusing the recorded system-python choice (override with --managed-python)."
      MANAGED_PYTHON=0; PY_MODE_EXPLICIT=1 ;;
  esac
fi
[ -n "$MANAGED_PYTHON" ] || MANAGED_PYTHON=1

if [ "$BUNDLE" = 1 ]; then
  # Few channels have bundles, so a run that names none stays on the saved one.
  if [ -z "$_CHANNEL_NAMED" ] && [ -f "$_DATA_HOME/channel" ] && [ ! -L "$_DATA_HOME/channel" ]; then
    case "$(head -c 16 "$_DATA_HOME/channel" 2>/dev/null || true)" in nightly) CHANNEL=nightly ;; insider) CHANNEL=insider ;; lts) CHANNEL=lts ;; esac
    CHANNEL_PATH="$CHANNEL"
  fi
  _provision_bundle
elif [ "$MANAGED_PYTHON" = "1" ]; then
  echo "Using a managed Python (the default; opt out with --system-python)."
  # Interpreters in the store are ALWAYS resolved through the pinned,
  # SHA-256-verified uv binary (`uv python install` is idempotent, so a
  # healthy interpreter is reused without a re-download). The store is never
  # scanned or executed directly: it lives on an agent-writable disk, and a
  # planted executable there would otherwise run inside the user's own
  # unattended update.
  if ! _provision_python_via_uv; then
    if [ "$PY_MODE_EXPLICIT" = "1" ]; then
      [ -z "$_uv_why" ] \
        || err "could not provision a managed Python via uv: $_uv_why Or re-run with --system-python to use a system interpreter instead."
      err "could not provision a managed Python via uv. Check the network connection, or re-run with --system-python to use a system interpreter instead."
    fi
    _resolve_python || true
    if [ -n "$PY" ]; then
      echo "kirocrew-install: WARNING: could not provision a managed Python (network?); using the system interpreter $PY for this run. The next run retries the managed default." >&2
      MANAGED_PYTHON=0
      PY_MODE_FALLBACK=1
    fi
  fi
else
  _resolve_python || true
  if [ -z "$PY" ]; then
    echo "No system Python >=3.12 found; provisioning one via uv ..."
    _provision_python_via_uv || true
  fi
fi
[ -n "$PY" ] || [ -z "$_uv_why" ] \
  || err "Python >=3.12 is required, none was found, and $_uv_why Or install Python 3.12+ yourself (your distro's packages, or https://www.python.org/downloads/), then re-run."
[ -n "$PY" ] || err "Python >=3.12 is required and could not be found or provisioned. Install Python 3.12+ yourself (your distro's packages, or https://www.python.org/downloads/), then re-run."

# The trust root was materialized and self-checked BEFORE the interpreter
# block above: the managed-Python default may download uv, and a corrupted
# trust root must fail before any network I/O.
if [ -n "$PIN_VERSION" ]; then
  case "$PIN_VERSION" in
    *[!A-Za-z0-9._+]*) err "invalid pinned version '$PIN_VERSION'" ;;
  esac
  MANIFEST_URL="$ARTIFACT_BASE/cli/$CHANNEL_PATH/$PIN_VERSION/cli-manifest.json"
  [ "$BUNDLE" != 1 ] || MANIFEST_URL="${MANIFEST_URL%.json}-$WHEEL_TAG.json"
  echo "Resolving KiroCrew $PIN_VERSION ($CHANNEL channel, pinned) ..."
else
  MANIFEST_URL="$FEED_BASE/feed/$CHANNEL_PATH/latest-cli.json"
  echo "Resolving KiroCrew ($CHANNEL channel) ..."
fi
# The platform wheel this host takes: the pure wheel plus the pinned KAS engine
# (wheel_engine_platform.host_wheel_tag; glibc 2.28 is the bundled Node's floor).
# Empty for every other host, and for a pinned version, which installs the pure
# wheel. Its signed manifest is latest-cli-<tag>.json; when that is absent, the
# install falls back to latest-cli.json and downloads the engine after pip.
[ "$BUNDLE" = 1 ] || WHEEL_TAG=""
if [ -z "$PIN_VERSION" ]; then
  WHEEL_TAG="$("$PY" -I -c '
import platform
s, m = platform.system(), platform.machine().lower()
tags = {("Linux", "x86_64"): "manylinux_2_28_x86_64", ("Linux", "aarch64"): "manylinux_2_28_aarch64",
        ("Linux", "arm64"): "manylinux_2_28_aarch64", ("Darwin", "arm64"): "macosx_11_0_arm64",
        ("Darwin", "x86_64"): "macosx_11_0_x86_64"}
tag = tags.get((s, m), "")
if s == "Darwin" and tag:
    try:
        tag = tag if int(platform.mac_ver()[0].split(".")[0]) >= 11 else ""
    except ValueError:
        tag = ""
if s == "Linux" and tag:
    lib, ver = platform.libc_ver()
    try:
        ok = lib == "glibc" and tuple(int(x) for x in ver.split(".")[:2]) >= (2, 28)
    except ValueError:
        ok = False
    tag = tag if ok else ""
print(tag)
' 2>/dev/null || true)"
fi
# A pinned miss is policy far more often than it is a broken CDN: releases
# published before manifest signing was enabled carry no signed manifest and are
# permanently unpinnable. The URL alone reads as infrastructure failure, which
# sends an operator whose rollback runbook names such a release to file a CDN bug
# instead of to the migration path. There is deliberately no version arithmetic
# here: stock macOS sort has no -V, so the numeric floor lives in the
# documentation this points at and the immutable manifest stays the only thing
# this script enforces. Kept as a helper so the fetch below stays a bare `curl`
# line, which is what test_installer_fetches_authenticated_urls_without_redirects
# scans for when it proves every authenticated fetch refuses redirects.
manifest_miss() {
  # 22 is what `curl -f` returns when the host answered with an HTTP error, so
  # it is the only status that means the manifest is genuinely absent rather
  # than unreachable. On a connect, DNS or timeout failure curl has already
  # printed the transport error and the cutoff is not the operator's problem, so
  # claiming it there would blame policy for an outage.
  if [ "$1" = 22 ] && [ -n "$PIN_VERSION" ]; then
    echo "kirocrew-install: '$PIN_VERSION' cannot be pinned: it either predates signed CLI manifests or was never published." >&2
    echo "kirocrew-install: Pinning policy and the minimum pinnable release: https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/install.md#pinning-an-exact-version" >&2
    echo "kirocrew-install: Re-run without --version to install the current $CHANNEL release." >&2
  fi
  err "signed CLI manifest not found at $MANIFEST_URL"
}
# Bound unauthenticated metadata before it reaches disk. curl 7.58+ enforces
# --max-filesize against received bytes even without a Content-Length header.
curl -fsS --proto '=https' --max-filesize 65536 "$MANIFEST_URL" \
  -o "$TMP/cli-manifest.json" \
  || manifest_miss $?
# The platform manifest replaces it only when it names the same version: a
# promoted stable or a mirrored insider publishes no platform wheels, so there it
# still names the previous release. Either file is then verified in full below;
# comparing the versions before that check trusts nothing a replayed, still
# validly signed manifest could not already claim.
if [ -n "$WHEEL_TAG" ] && [ "$BUNDLE" != 1 ]; then
  if curl -fsS --proto '=https' --max-filesize 65536 "$FEED_BASE/feed/$CHANNEL_PATH/latest-cli-$WHEEL_TAG.json" \
      -o "$TMP/cli-manifest-platform.json" 2>/dev/null \
    && "$PY" -I -c 'import json,sys; a,b=(json.load(open(p)).get("version") for p in sys.argv[1:]); sys.exit(0 if isinstance(a,str) and a==b else 1)' \
      "$TMP/cli-manifest.json" "$TMP/cli-manifest-platform.json" 2>/dev/null; then
    mv -f "$TMP/cli-manifest-platform.json" "$TMP/cli-manifest.json"
  else
    WHEEL_TAG=""
    rm -f "$TMP/cli-manifest-platform.json"
  fi
fi

# The signature covers canonical JSON containing every field except the
# signature itself. Reject duplicate/extra/missing keys, decode into bounded
# files, and only parse artifact metadata AFTER OpenSSL authenticates those
# canonical bytes against the offline key above.
if ! "$PY" - "$TMP/cli-manifest.json" "$TMP/signed-payload.json" \
    "$TMP/manifest-signature.bin" "$CLI_MANIFEST_KEY_ID" <<'PY'
import base64
import json
import sys

manifest_path, payload_path, signature_path, pinned_key_id = sys.argv[1:]
expected = {
    "algorithm", "channel", "key_id", "pub_date", "python_requires",
    "schema", "sha256", "signature", "version", "wheel_url",
}
# Signed-but-optional: a breaking release adds a fleet floor. The signature
# still covers it (it stays in the canonical payload below), so the set check
# tolerates exactly this key and nothing else.
optional = {"min_version"}

def no_duplicates(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value

try:
    raw = open(manifest_path, "rb").read(65537)
    if len(raw) > 65536:
        raise ValueError("oversized manifest")
    manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates)
    if not isinstance(manifest, dict):
        raise ValueError("unexpected fields")
    if not expected <= set(manifest) or set(manifest) - expected - optional:
        raise ValueError("unexpected fields")
    if not all(isinstance(value, str) and value for value in manifest.values()):
        raise ValueError("invalid field type")
    if manifest["schema"] != "kirocrew-cli-artifact-manifest-v1":
        raise ValueError("unsupported schema")
    if manifest["algorithm"] != "RSASSA_PKCS1_V1_5_SHA_256":
        raise ValueError("unsupported algorithm")
    if manifest["key_id"] != pinned_key_id:
        raise ValueError("untrusted key id")
    signature = base64.b64decode(manifest.pop("signature"), validate=True)
    if not signature or len(signature) > 1024:
        raise ValueError("invalid signature size")
    canonical = (
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii")
    if len(canonical) > 16384:
        raise ValueError("oversized payload")
    open(payload_path, "xb").write(canonical)
    open(signature_path, "xb").write(signature)
except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
    raise SystemExit(1)
PY
then
  err "malformed signed manifest — refusing to install"
fi

if ! openssl dgst -sha256 -verify "$TMP/cli-manifest-public.pem" \
    -signature "$TMP/manifest-signature.bin" "$TMP/signed-payload.json" \
    >/dev/null 2>&1; then
  err "manifest signature verification failed — refusing to install"
fi
echo "Verified signed manifest."

# Validate the authenticated fields against the request. In particular, the
# wheel URL must be the one canonical URL implied by the selected byte host,
# channel, and signed version; a valid signer cannot redirect this installer to
# an unrelated origin by accident.
if ! "$PY" - "$TMP/signed-payload.json" "$CHANNEL" "$PIN_VERSION" \
    "$ARTIFACT_BASE" "${WHEEL_TAG:-any}" <<'PY'
import json
import re
import sys

path, expected_channel, pinned_version, artifact_base, wheel_tag = sys.argv[1:]
payload = json.load(open(path, encoding="ascii"))
expected_fields = {
    "algorithm", "channel", "key_id", "pub_date", "python_requires",
    "schema", "sha256", "version", "wheel_url",
}
optional_fields = {"min_version"}
try:
    if not expected_fields <= set(payload) or set(payload) - expected_fields - optional_fields:
        raise ValueError
    if payload["channel"] != expected_channel:
        raise ValueError
    version = payload["version"]
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+]{0,127}", version) is None:
        raise ValueError
    if pinned_version and version != pinned_version:
        raise ValueError
    # The floor is metadata for RUNNING installs; this installer always
    # installs the signed version itself, so format is all it checks.
    if "min_version" in payload and re.fullmatch(
        r"[0-9]+(?:\.[0-9]+)*", payload["min_version"]
    ) is None:
        raise ValueError
    if re.fullmatch(r"[0-9a-f]{64}", payload["sha256"]) is None:
        raise ValueError
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", payload["pub_date"]) is None:
        raise ValueError
    if len(payload["python_requires"]) > 128 or any(
        ord(char) < 0x20 or ord(char) > 0x7E for char in payload["python_requires"]
    ):
        raise ValueError
    stem = "kirocrew_lts" if expected_channel == "lts" else "kirocrew"
    wheel_name = f"{stem}-{version}-py3-none-{wheel_tag}.whl"
    expected_url = f"{artifact_base}/cli/{expected_channel}/{version}/{wheel_name}"
    if payload["wheel_url"] != expected_url:
        raise ValueError
except (KeyError, TypeError, ValueError):
    raise SystemExit(1)
PY
then
  err "signed manifest does not match the requested channel/version/artifact host"
fi

read_field() {
  "$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' \
    "$TMP/signed-payload.json" "$1"
}
WHEEL_URL="$(read_field wheel_url)"
SHA="$(read_field sha256)"
VER="$(read_field version)"
[ "$BUNDLE" != 1 ] || [ "$SHA" = "$_BUNDLE_WHL_SHA" ] || err "the bundle was built for another wheel — refusing to install"
if [ "$CHANNEL" = lts ]; then _WHEEL_STEM=kirocrew_lts; else _WHEEL_STEM=kirocrew; fi
WHEEL_NAME="${_WHEEL_STEM}-${VER}-py3-none-${WHEEL_TAG:-any}.whl"
WHL="$TMP/$WHEEL_NAME"

echo "Downloading kirocrew $VER ..."
# $CURL_PROGRESS is one word (-s or --progress-bar), unquoted on purpose.
# shellcheck disable=SC2086
curl -f $CURL_PROGRESS -S --proto '=https' "$WHEEL_URL" -o "$WHL" || err "failed to download wheel from $WHEEL_URL"
_whl_kb=$(( $(wc -c < "$WHL") / 1024 ))
echo "Downloaded $WHEEL_NAME (${_whl_kb} KB); verifying SHA-256 ..."

GOT="$($SHA_CMD "$WHL" | awk '{print $1}')"
[ "$GOT" = "$SHA" ] || err "SHA-256 mismatch (expected $SHA, got $GOT) — refusing to install"
echo "Verified SHA-256."
[ "$BUNDLE" != 1 ] || "$PY" -I -m zipfile -l "$WHL" | grep '^kiro_crew/platform/wheel_engine_bundle\.py ' >/dev/null \
  || err "kirocrew $VER is older than --bundle: it could be installed but never updated. Use a newer release. Nothing was changed."

# The umask was tightened before the interpreter block (see there); each
# branch below restores it once its tree is built.
#
# _KC_REPLACED_INSTALL turns 1 when this run writes over an existing install
# (both branches install into the same tree a running gateway was loaded
# from); the closing restart hint is printed only then, and only a run without
# it ends with exit 3 on a host that cannot run the KAS engine.
# _KC_VENV_PER_HOME turns 1 when that tree is the data home's own managed venv,
# so the hint asks which home a running unit serves (see _rg_unit_up).
_KC_REPLACED_INSTALL=0
_KC_VENV_PER_HOME=0
# The memory index (memory.index.mode) needs the memory-index extra, whose
# usearch wheels need glibc 2.28+ on Linux, so it is never a core dependency.
# Each branch calls this once its install is committed, with the pip command
# that reaches the new tree: it adds the extra from wheels only, and with none
# for this host the install goes on and recall keeps reading every memory.
_add_memory_index_extra() {
  # shellcheck disable=SC2086
  if "$@" install --quiet --progress-bar off $PIP_BINARY_ONLY "$WHL[memory-index]" >/dev/null 2>&1; then
    echo "Installed the memory index (memory-index extra)."
  else
    echo "Note: no memory-index wheel for this host; recall keeps reading every memory." >&2
  fi
}
# A venv --bundle made (its .bundle record) stays after a switch: a pipx copy would leave a service on it.
_MANAGED_VENV="${KIROCREW_VENV:-${_DATA_HOME%/}-venv}"
if [ "$BUNDLE" != 1 ] && { [ ! -d "$_MANAGED_VENV" ] || [ ! -e "${_MANAGED_VENV%/}.bundle" ]; } && command -v pipx >/dev/null 2>&1; then
  echo "Installing with pipx ..."
  # `pipx install --force` over an existing venv removes the whole venv when pip
  # fails, which would take a WORKING `kirocrew` down with it. So the venv is copied
  # aside first, restored if pipx fails and dropped on success. A copy, not a
  # rename: --force installs INTO the venv, which is what keeps `pipx inject`ed
  # packages. pipx's launchers point into the venv path, so a restored tree needs no
  # relink. pyvenv.cfg proves the target is a venv; a symlinked root is left alone;
  # with no venv dir to name, the install runs without a copy. The whole sequence
  # holds one lock (_wait_install_lock). Its file sits beside the venv and is never
  # deleted, or a waiter would lock a file nobody else opens.
  _PIPX_VENV_BACKUP=""
  _PIPX_VENV="$(pipx environment --value PIPX_LOCAL_VENVS 2>/dev/null || true)"
  # pipx names the venv after the distribution: kirocrew-lts on the lts channel.
  if [ "$CHANNEL" = lts ]; then _PIPX_PKG=kirocrew-lts; else _PIPX_PKG=kirocrew; fi
  _PIPX_VENV="${_PIPX_VENV:+${_PIPX_VENV%/}/${_PIPX_PKG}}"
  if [ -n "$_PIPX_VENV" ]; then
    _PIPX_LOCK="$_PIPX_VENV.install.lock"
    mkdir -p "${_PIPX_VENV%/*}" 2>/dev/null || true
    if ! : >> "$_PIPX_LOCK" 2>/dev/null; then
      err "could not create the install lock $_PIPX_LOCK (is ${_PIPX_VENV%/*} writable?). Nothing was changed."
    fi
    exec 9>>"$_PIPX_LOCK"
    _wait_install_lock 900 && _st=0 || _st=$?
    if [ "$_st" -ne 0 ]; then
      [ "$_st" -eq 3 ] \
        && err "another kirocrew installer run has been working on $_PIPX_VENV for 15 minutes (lock $_PIPX_LOCK). Nothing was changed. Wait for it to finish, or stop it, then re-run this installer." \
        || err "could not take the install lock $_PIPX_LOCK. Nothing was changed."
    fi
  fi
  if [ -n "$_PIPX_VENV" ] && [ -f "$_PIPX_VENV/pyvenv.cfg" ]; then
    _KC_REPLACED_INSTALL=1
  fi
  if [ -n "$_PIPX_VENV" ] && [ -f "$_PIPX_VENV/pyvenv.cfg" ] && [ ! -L "$_PIPX_VENV" ]; then
    _PIPX_VENV_BACKUP="$_PIPX_VENV.pre-rebuild.$$"
    _n=0
    while [ -e "$_PIPX_VENV_BACKUP" ]; do
      _n=$((_n + 1))
      _PIPX_VENV_BACKUP="$_PIPX_VENV.pre-rebuild.$$.$_n"
    done
    # -R -p (not -a, not -L): symlinks inside the venv stay symlinks, modes
    # and times are kept; portable to macOS's base cp. If the copy cannot be
    # made (no space -- the same condition that makes the install itself
    # likely to fail), stop HERE: running pipx without a rollback would let
    # a pip failure delete the working install, which is what this copy
    # exists to prevent. Nothing has been changed at this point.
    if ! cp -R -p "$_PIPX_VENV" "$_PIPX_VENV_BACKUP" 2>/dev/null; then
      rm -rf "$_PIPX_VENV_BACKUP" 2>/dev/null || true
      err "could not copy the existing install aside for rollback ($_PIPX_VENV -> $_PIPX_VENV_BACKUP; out of disk space?). Nothing was changed and the current kirocrew keeps working. Free space (or remove the existing install with 'pipx uninstall kirocrew' to install fresh) and re-run this installer."
    fi
  fi
  # pipx forwards --pip-args to the pip install it drives, so the binary-only
  # policy reaches the dependency resolution here exactly as in the venv
  # branch. The `${...:+...}` form adds the flag as one word when the policy
  # is on and nothing at all when it is off (no empty argument for pipx to
  # trip on). The output is captured so a failure can be explained; pipx's
  # own words are replayed by _report_pip_failure.
  # shellcheck disable=SC2086
  if ! _run_step "$TMP/pip-install.log" "Installing kirocrew $VER and its dependencies with pipx" \
      pipx install --force --python "$PY" \
      ${PIP_BINARY_ONLY:+"--pip-args=$PIP_BINARY_ONLY"} "$WHL"; then
    _report_pip_failure "$TMP/pip-install.log"
    if [ -n "$_PIPX_VENV_BACKUP" ] && [ -d "$_PIPX_VENV_BACKUP" ]; then
      _restore_tree "$_PIPX_VENV_BACKUP" "$_PIPX_VENV" \
        && err "installing the wheel with pipx failed (see the output above). The previous install was restored and keeps working; re-run this installer to retry." \
        || err "installing the wheel with pipx failed and the previous install could not be restored: $_PIPX_VENV could not be removed, so the working copy was left intact at $_PIPX_VENV_BACKUP. Remove $_PIPX_VENV by hand (check for read-only or immutable files), move the copy back to that path, then re-run this installer."
    fi
    err "installing the wheel with pipx failed."
  fi
  if [ -n "$_PIPX_VENV_BACKUP" ] && [ -d "$_PIPX_VENV_BACKUP" ]; then
    rm -rf "$_PIPX_VENV_BACKUP" 2>/dev/null || true
  fi
  # `pipx install --force` rebuilt the venv, so the extra is added every run.
  _add_memory_index_extra pipx runpip "$_PIPX_PKG"
  # The transaction is complete; let a waiting installer run proceed. (On
  # every failure path above, `err` exits and the kernel drops the lock.)
  if [ -n "$_PIPX_VENV" ]; then exec 9>&-; fi
  umask "$_KC_PREV_UMASK"
  BIN="$(pipx environment --value PIPX_BIN_DIR 2>/dev/null || echo "$HOME/.local/bin")"
else
  # The managed venv lives BESIDE the data home, never inside it. Nesting the
  # interpreter in the data home would put the runtime and the user's data in
  # one blast radius: any home-wide operation (a bulk delete, a backup restore,
  # a relocation) could reach the live interpreter — a non-relocatable venv with
  # absolute shebangs — and leave a dangling ~/.local/bin/kirocrew and no working
  # CLI. Keeping the venv out of the data home means no home-wide operation can
  # ever reach the interpreter.
  VENV="$_MANAGED_VENV"
  if [ -z "${KIROCREW_VENV:-}" ]; then _KC_VENV_PER_HOME=1; fi
  _OLD_VENV="${_DATA_HOME%/}/venv"
  echo "Installing into managed venv at $VENV ..."
  # One update lease for this layout. The shadow-venv update engine
  # (`kirocrew update`, and the gateway's automatic and approved updates)
  # takes this same lock file before it builds or promotes a tree beside
  # $VENV, so this run and an engine apply never interleave a rebuild with a
  # promotion. Held on fd 9 until this branch ends; the kernel drops it on any
  # exit. Never deleted, for the reason the pipx branch's lock is not.
  _VENV_LOCK="${VENV%/}.update.lock"
  mkdir -p "${VENV%/*}" 2>/dev/null || true
  if ! : >> "$_VENV_LOCK" 2>/dev/null; then
    err "could not create the update lock $_VENV_LOCK (is ${VENV%/*} writable?). Nothing was changed."
  fi
  exec 9>>"$_VENV_LOCK"
  _wait_install_lock 900 && _st=0 || _st=$?
  if [ "$_st" -ne 0 ]; then
    [ "$_st" -eq 3 ] \
      && err "another kirocrew update has been working on $VENV for 15 minutes (lock $_VENV_LOCK). Nothing was changed. Wait for it to finish, or stop it, then re-run this installer." \
      || err "could not take the update lock $_VENV_LOCK. Nothing was changed."
  fi
  # The rebuild below installs the wheel into a FRESH venv, so it carries the
  # declared optional extras the install being replaced has (every extra of
  # that install's kiro_crew.extras.REQUIREMENTS whose distributions are all
  # installed there, the rule the in-app update uses). Read with that tree's
  # OWN interpreter, before the move-aside: after an in-app update the live
  # tree is the versioned sibling ${VENV}-current names, not $VENV. The second
  # line drops an extra whose packages are all base requirements of this
  # wheel, which no uninstall stops carrying. Any failure of the read (no
  # interpreter, a release without kiro_crew.extras) carries nothing.
  _LIVE_TREE=""
  _LIVE_IS_VENV=0
  _CARRIED_EXTRAS=""
  _CARRIED_NAMED=""
  if [ -L "${VENV%/}-current" ] && [ -f "${VENV%/}-current/pyvenv.cfg" ] \
     && [ -x "${VENV%/}-current/bin/python" ]; then
    _LIVE_TREE="$(_canon_dir "${VENV%/}-current")"
  elif [ -f "$VENV/pyvenv.cfg" ]; then
    _LIVE_TREE="$(_canon_dir "$VENV")"
  fi
  if [ -n "$_LIVE_TREE" ]; then
    [ "$_LIVE_TREE" = "$(_canon_dir "$VENV")" ] && _LIVE_IS_VENV=1
    _carried_read="$("$_LIVE_TREE/bin/python" -I -c '
import importlib.metadata as metadata
import sys
import zipfile
from kiro_crew import extras
def name(requirement):
    out = ""
    for c in requirement:
        if not (c.isalnum() or c in "-_."):
            break
        out += c
    return out.lower().replace("_", "-").replace(".", "-")
base = set()
try:
    with zipfile.ZipFile(sys.argv[1]) as wheel:
        for entry in wheel.namelist():
            if entry.count("/") == 1 and entry.endswith(".dist-info/METADATA"):
                for line in wheel.read(entry).decode("utf-8", "replace").splitlines():
                    if line.startswith("Requires-Dist:"):
                        requirement = line.split(":", 1)[1].strip()
                        if "extra" not in requirement.partition(";")[2]:
                            base.add(name(requirement))
except (OSError, zipfile.BadZipFile):
    pass
if len(sys.argv) > 2:
    base.update(name(line) for line in open(sys.argv[2], encoding="utf-8"))
carried, named = [], []
for extra, requirements in sorted(extras.REQUIREMENTS.items()):
    try:
        for requirement in requirements:
            metadata.distribution(name(requirement))
    except metadata.PackageNotFoundError:
        continue
    carried.append(extra)
    if not {name(r) for r in requirements} <= base:
        named.append(extra)
print(",".join(carried))
print(",".join(named))
' "$WHL" ${_BUNDLE_PY:+"$TMP/bundle/requirements.txt"} 2>/dev/null)" || _carried_read=""
    _CARRIED_EXTRAS="$(printf '%s\n' "$_carried_read" | sed -n 1p)"
    _CARRIED_NAMED="$(printf '%s\n' "$_carried_read" | sed -n 2p)"
    case "$_CARRIED_EXTRAS$_CARRIED_NAMED" in
      *[!a-z0-9,-]*) _CARRIED_EXTRAS=""; _CARRIED_NAMED="" ;;
    esac
  fi
  if [ "$BUNDLE" = 1 ]; then
    [ -z "$_CARRIED_NAMED" ] || err "the existing install has the optional extras $_CARRIED_NAMED, which the bundle does not hold. Uninstall their packages from $_LIVE_TREE to install without them. Nothing was changed."
    _CARRIED_EXTRAS=memory-index
    mv "$WHL" "$TMP/bundle/wheels/"
    echo "$(echo "$_WHEEL_STEM" | tr _ -)[memory-index]==$VER --hash=sha256:$SHA" >> "$TMP/bundle/requirements.txt"
  fi
  # Debian/Ubuntu ship the base `python3` WITHOUT the venv/ensurepip module (it
  # lives in the separate `python3-venv` / `python3.X-venv` package), so
  # `python3 -m venv` there dies with "ensurepip is not available" and, under
  # `set -eu`, aborts the whole install with a raw stack trace. Rather than
  # driving the system package manager with sudo, fall back to a managed
  # interpreter: python-build-standalone bundles venv and pip, so the re-probe
  # always passes on it.
  if ! "$PY" -c 'import ensurepip, venv' >/dev/null 2>&1; then
    echo "$PY cannot create a virtual environment (venv/ensurepip missing); provisioning a managed Python via uv instead ..."
    _provision_python_via_uv \
      || err "$PY cannot create a virtual environment (the venv/ensurepip module is missing) and a managed Python could not be provisioned${_uv_why:+: ${_uv_why%.}}. On Debian/Ubuntu install the module with 'sudo apt-get install python3-venv', then re-run."
  fi
  # Rebuilding over an EXISTING venv must not keep the old interpreter: the venv
  # module leaves an existing bin/python* link in place, a hybrid that claims the
  # new one. And until the wheel lands, a failed download would leave a venv that
  # cannot import the CLI. So the working venv is moved aside (a rename), a fresh one
  # built, and the original restored on failure. pyvenv.cfg proves the target IS a
  # venv, and a symlinked root is left as it is. If the rename fails, only the stale
  # interpreter links are removed.
  #
  # The rollback is armed BEFORE the move and held until the wheel lands: the EXIT
  # trap restores (_venv_rollback_on_exit) and INT, TERM and HUP just exit, so a stop
  # anywhere in between puts the previous install back. _run_step owns the signals
  # while a step runs and puts these back.
  _VENV_BACKUP=""
  _VENV_MOVED=0
  # Nothing at $VENV yet: everything there is this run's, removed on failure.
  _VENV_FRESH=0
  if [ ! -e "$VENV" ] && [ ! -L "${VENV%/}" ]; then _VENV_FRESH=1; fi
  trap '_venv_rollback_on_exit' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  if [ -f "$VENV/pyvenv.cfg" ]; then
    _KC_REPLACED_INSTALL=1
  fi
  if [ -f "$VENV/pyvenv.cfg" ] && [ ! -L "${VENV%/}" ]; then
    _VENV_BACKUP="${VENV%/}.pre-rebuild.$$"
    # A tree already at the backup path (a crashed earlier run whose PID was
    # recycled) would make `mv` nest the venv INSIDE it instead of renaming.
    # That tree may be the only WORKING install left -- a run interrupted
    # between its move-aside and its restore parks the good venv exactly
    # there -- so it is never deleted: pick the next free sibling instead.
    _n=0
    while [ -e "$_VENV_BACKUP" ]; do
      _n=$((_n + 1))
      _VENV_BACKUP="${VENV%/}.pre-rebuild.$$.$_n"
    done
    # Set BEFORE the rename: a TERM whose trap runs right after `mv` returns
    # must still restore. Until the rename lands the backup path is unused,
    # so the EXIT rollback's `-d "$_VENV_BACKUP"` check keeps it a no-op.
    _VENV_MOVED=1
    if ! mv "$VENV" "$_VENV_BACKUP" 2>/dev/null; then
      _VENV_MOVED=0
      _VENV_BACKUP=""
      rm -f "$VENV/bin/python" "$VENV/bin/python3" "$VENV/bin"/python3.* 2>/dev/null || true
    fi
  fi
  # EVERY failure after the move-aside must restore the backup -- under
  # `set -eu` an unguarded command would exit past the restore and leave the
  # working install orphaned at the backup path.
  if ! _run_step "$TMP/venv-create.log" "Creating virtual environment" "$PY" -m venv "$VENV"; then
    if [ -s "$TMP/venv-create.log" ]; then tail -n 20 "$TMP/venv-create.log" >&2; fi
    _report_disk_full "$TMP/venv-create.log"
    if [ -n "$_VENV_BACKUP" ] && [ -d "$_VENV_BACKUP" ]; then
      _venv_restore_after_failure \
        "creating the venv at $VENV failed (disk full?). The previous install was restored and keeps working; re-run this installer to retry." \
        "creating the venv at $VENV failed and the previous install could not be restored from $_VENV_BACKUP."
    fi
    # `python -m venv` swallows ensurepip's own output, so a full disk often
    # reaches this line with nothing above naming it.
    err "creating the venv at $VENV failed (disk full?)."
  fi
  if [ "${BUNDLE:-}" != 1 ]; then
    _rs_optional=1
    _run_step "$TMP/pip-upgrade.log" "Updating pip" "$VENV/bin/pip" install --quiet --upgrade pip || _tolerate $?
  fi
  # On failure, put the pre-rebuild venv back so the previous install keeps
  # working -- then name the retry instead of dying with a raw pip trace. The
  # binary-only flag is unquoted on purpose: it is one word or nothing. Not
  # --quiet: pip's "Collecting"/"Downloading" lines are what _run_step shows
  # on the progress line, and they are the context _report_pip_failure needs.
  # The carried extras ride on the wheel argument (`<wheel>[e1,e2]`), so they
  # resolve in the same step and a carried extra that cannot be installed
  # fails it like any other dependency.
  _pip_rc=0
  if [ "${BUNDLE:-}" = 1 ]; then
    # --isolated ignores user settings; /dev/null also excludes system and venv config.
    _run_step "$TMP/pip-install.log" "Installing kirocrew $VER from the bundle" \
      /usr/bin/env PIP_CONFIG_FILE=/dev/null "$VENV/bin/python" -I -m pip --isolated install --progress-bar off --no-index --require-hashes \
      --only-binary=:all: --find-links "$TMP/bundle/wheels" -r "$TMP/bundle/requirements.txt" || _pip_rc=$?
  else
    # shellcheck disable=SC2086
    _run_step "$TMP/pip-install.log" "Installing kirocrew $VER and its dependencies" \
      "$VENV/bin/pip" install --progress-bar off $PIP_BINARY_ONLY "$WHL${_CARRIED_EXTRAS:+[$_CARRIED_EXTRAS]}" || _pip_rc=$?
  fi
  if [ "$_pip_rc" -ne 0 ]; then
    _report_pip_failure "$TMP/pip-install.log"
    if [ -n "${_CARRIED_NAMED:-}" ]; then
      echo "kirocrew-install: this install carries the optional extras $_CARRIED_NAMED because the existing install has them; uninstalling an extra's packages from the existing install (${_LIVE_TREE:-$VENV}) stops the installer carrying it." >&2
    fi
    if [ -n "$_VENV_BACKUP" ] && [ -d "$_VENV_BACKUP" ]; then
      _venv_restore_after_failure \
        "installing the wheel into $VENV failed (see the pip output above). The previous install was restored and keeps working; re-run this installer to retry." \
        "installing the wheel into $VENV failed and the previous install could not be restored from $_VENV_BACKUP. Re-run this installer to complete the install."
    fi
    err "installing the wheel into $VENV failed. Re-run this installer to complete the install; until then the previous 'kirocrew' command may be unusable."
  fi
  # A zero exit from pip is not proof the install is usable: a pip that reports
  # success but lands a venv with no importable `kiro_crew` and no
  # `bin/kirocrew` console script (observed in the field as a rebuilt venv
  # holding only pip) would otherwise be COMMITTED here -- the rollback
  # disarmed and the pre-rebuild backup, the one working copy left, deleted --
  # leaving a dangling ~/.local/bin/kirocrew and a service that will not start.
  # Verify the rebuilt venv the same way install.sh verifies its own before
  # committing, while the rollback is STILL armed, so a bad rebuild restores
  # the previous install instead of destroying it. `-I` isolates the import
  # from an inherited PYTHONPATH, as every other interpreter call here does.
  if [ ! -x "$VENV/bin/kirocrew" ] || ! "$VENV/bin/python" -I -c 'import kiro_crew' >/dev/null 2>&1; then
    if [ -n "$_VENV_BACKUP" ] && [ -d "$_VENV_BACKUP" ]; then
      _venv_restore_after_failure \
        "the wheel install into $VENV reported success but left no usable kirocrew (no importable kiro_crew or bin/kirocrew). The previous install was restored and keeps working; re-run this installer to retry." \
        "the wheel install into $VENV reported success but left no usable kirocrew, and the previous install could not be restored from $_VENV_BACKUP. Re-run this installer to complete the install."
    fi
    err "the wheel install into $VENV reported success but left no usable kirocrew (no importable kiro_crew or bin/kirocrew). Re-run this installer to complete the install; until then the previous 'kirocrew' command may be unusable."
  fi
  # Committed: the wheel landed and imports, so the rebuilt venv is the install now.
  # Disarm the rollback BEFORE deleting the backup: a restore during that
  # delete would replace the finished venv with a half-deleted tree.
  _VENV_MOVED=0
  trap 'rm -rf "$TMP"' EXIT INT TERM
  _BUNDLE_PY=""
  [ "$BUNDLE" != 1 ] || touch "${VENV%/}.bundle" 2>/dev/null || true
  trap - HUP
  # A carried memory-index extra already rode on the wheel argument above.
  case ",$_CARRIED_EXTRAS," in
    *,memory-index,*) ;;
    *) _add_memory_index_extra "$VENV/bin/pip" ;;
  esac
  # Name, once, what the previous tree had that the rebuild did not carry (a
  # package that is not a declared extra), with the command that adds it
  # back. A note only: it installs nothing and never fails the install.
  _PREV_TREE="$_LIVE_TREE"
  [ "$_LIVE_IS_VENV" = 1 ] && _PREV_TREE="$_VENV_BACKUP"
  if [ -n "$_PREV_TREE" ] && [ -d "$_PREV_TREE" ]; then
    "$VENV/bin/python" -I -m kiro_crew.extras --python "$VENV/bin/python" \
      "$_PREV_TREE" "$VENV" 2>/dev/null || true
  fi
  if [ -n "$_VENV_BACKUP" ] && [ -d "$_VENV_BACKUP" ]; then
    rm -rf "$_VENV_BACKUP" 2>/dev/null || true
  fi
  # Venv tree is fully built and born non-group-writable; restore the caller's
  # umask so the launcher symlinks below follow it.
  umask "$_KC_PREV_UMASK"
  # Keep the stable launch path (`${VENV}-current`) naming the tree that holds
  # the LAST-INSTALLED version. The gateway's shadow-venv updater
  # (kiro_crew/platform/wheel_engine.py) promotes this same symlink to a fresh
  # versioned tree; a later re-run of this installer writes into the fixed
  # $VENV again, so without this repoint the stable link would keep naming the
  # older versioned tree and a gateway restart would resurrect it. Replaced
  # atomically (sibling symlink + rename) via the interpreter because POSIX
  # `mv` onto a symlink-to-directory moves INTO the target and `ln -sfn` has
  # an unlink/create window. A real directory at the stable name is corrupt
  # state and is left alone — the updater refuses it too, so nothing consumes
  # it. Failure is non-fatal: the stable link is an optimization layer, and
  # the direct launcher symlink below keeps working without it.
  _VENV_CURRENT="${VENV%/}-current"
  if [ -L "$_VENV_CURRENT" ] || [ ! -e "$_VENV_CURRENT" ]; then
    "$PY" -c 'import os,sys
target, link = os.path.abspath(sys.argv[1]), sys.argv[2]
tmp = f"{link}.{os.getpid()}.new"
try:
    # PID reuse can leave a stale tmp from a killed installer at this exact
    # name; without removing it first os.symlink raises EEXIST, os.replace is
    # skipped, and the restart stays pinned to the old version. Mirrors the
    # pre-unlink the wheel-engine promote/launcher paths already do.
    try:
        os.unlink(tmp)
    except OSError:
        pass
    os.symlink(target, tmp)
    os.replace(tmp, link)
except OSError:
    try:
        os.unlink(tmp)
    except OSError:
        pass
' "$VENV" "$_VENV_CURRENT" || echo "WARNING: could not update $_VENV_CURRENT; continuing." >&2
  fi
  # The tree the shared launcher names before this run re-points it (see _rg_unit_up).
  _KC_PREV_LAUNCHER="$(readlink "$HOME/.local/bin/kirocrew" 2>/dev/null || true)"
  mkdir -p "$HOME/.local/bin"
  ln -sf "$VENV/bin/kirocrew" "$HOME/.local/bin/kirocrew"
  BIN="$HOME/.local/bin"
  # Retire a venv an earlier version of this script left inside the data home. It is
  # deleted only when pyvenv.cfg proves it is a venv, bin/kirocrew proves it is ours,
  # and the new environment imports kiro_crew; never when it is a symlink.
  #
  # The two trees are compared by CANONICAL path and any OVERLAP is refused:
  # KIROCREW_VENV could name the old venv by another route, or point INSIDE it, and
  # then deleting the old tree would delete the new install. A path that cannot be
  # canonicalized skips the removal.
  if [ -d "$_OLD_VENV" ] && [ ! -L "$_OLD_VENV" ] \
     && [ -f "$_OLD_VENV/pyvenv.cfg" ] && [ -f "$_OLD_VENV/bin/kirocrew" ]; then
    _OLD_CANON="$(_canon_dir "$_OLD_VENV")"
    _NEW_CANON="$(_canon_dir "$VENV")"
    if [ -z "$_OLD_CANON" ] || [ -z "$_NEW_CANON" ]; then
      echo "WARNING: could not canonicalize $_OLD_VENV or $VENV; leaving $_OLD_VENV in place." >&2
    elif _is_within "$_NEW_CANON" "$_OLD_CANON" || _is_within "$_OLD_CANON" "$_NEW_CANON"; then
      : # overlapping trees — removing either would damage the new installation
    elif "$VENV/bin/python" -c 'import kiro_crew' >/dev/null 2>&1; then
      # A gateway still running from the retired venv loses its interpreter
      # and package tree here, so the closing restart hint applies to it.
      _KC_REPLACED_INSTALL=1
      echo "Removing the superseded in-data-home venv at $_OLD_VENV ..."
      rm -rf "$_OLD_VENV"
    else
      echo "WARNING: new venv at $VENV failed an import check; leaving $_OLD_VENV in place." >&2
    fi
  fi
  # The managed venv is complete; let a waiting update proceed.
  exec 9>&-
fi

_DATA_HOME="${KIROCREW_HOME:-$HOME/.kiro/crew}"
mkdir -p "$_DATA_HOME"
# Atomic, symlink-proof marker writes. A plain `>` redirection FOLLOWS a
# pre-planted symlink at the destination -- the data home is agent-writable,
# so a hostile `ln -sf ~/.bashrc .../python-mode` would turn the next install
# run into an arbitrary-file overwrite. mktemp creates a fresh regular file
# (O_EXCL, never a symlink); a pre-existing symlink at the destination is
# removed first (mv would REPLACE a symlink-to-file, but would move the temp
# file INSIDE a symlink-to-directory's target); a real directory at the
# marker path is corrupt state and is refused loudly -- mv would otherwise
# move the temp file inside it and every later read would silently miss the
# marker. After those guards the destination is absent or a regular file, so
# the rename is atomic and can never land outside the data home.
_write_marker() {
  _marker_dest="$_DATA_HOME/$1"
  [ -L "$_marker_dest" ] && rm -f "$_marker_dest"
  [ -d "$_marker_dest" ] \
    && err "refusing to record $1: a directory occupies $_marker_dest -- remove it and re-run"
  _marker_tmp="$(mktemp "$_DATA_HOME/.marker.XXXXXX")"
  printf '%s\n' "$2" > "$_marker_tmp"
  mv -f "$_marker_tmp" "$_marker_dest"
}
_write_marker channel "$CHANNEL"
# Record the interpreter mode so the next run -- including the re-run that
# `kirocrew update` performs -- keeps the same choice without the flag.
# `system-pinned` is only ever written for an EXPLICIT system choice; a
# transient fallback from the managed default records nothing, so the next
# run retries managed instead of freezing a network hiccup into a pin.
if [ "${BUNDLE:-}" = 1 ]; then
  _write_marker python-mode bundle
  # The platform wheel carries the engine; never fetch one from another host.
  INSTALL_KAS=0
elif [ "$MANAGED_PYTHON" = "1" ]; then
  _write_marker python-mode managed
elif [ "$PY_MODE_FALLBACK" = "1" ]; then
  :
else
  _write_marker python-mode system-pinned
fi

# When $BIN is off PATH, the line that adds it for the user's own shell
# ($SHELL), ready to paste; a shell not named here keeps the general advice.
# zsh reads its .zshrc from $ZDOTDIR when that is set.
# bash on macOS opens login shells, which read only the first of
# ~/.bash_profile, ~/.bash_login and ~/.profile that exists, never ~/.bashrc.
_path_hint() {
  case ":$PATH:" in
    *":$BIN:"*) return 0 ;;
  esac
  _ph_shell="${SHELL:-}"
  case "${_ph_shell##*/}" in
    fish)
      echo "$BIN is not on your PATH yet. To add it, run:"
      echo "  fish_add_path \"$BIN\""
      return 0
      ;;
    zsh)
      _ph_rc="~/.zshrc"
      if [ -n "${ZDOTDIR:-}" ]; then _ph_rc="$ZDOTDIR/.zshrc"; fi
      ;;
    bash)
      _ph_rc="~/.bashrc"
      if [ "$(uname -s 2>/dev/null)" = Darwin ]; then
        _ph_rc="~/.bash_profile"
        for _ph_f in .bash_profile .bash_login .profile; do
          if [ -e "$HOME/$_ph_f" ]; then _ph_rc="~/$_ph_f"; break; fi
        done
      fi
      ;;
    *)
      echo "Add $BIN to your PATH first (e.g. add it in your shell profile)."
      return 0
      ;;
  esac
  echo "$BIN is not on your PATH yet. To add it, run:"
  printf '  %s\n' "printf '\\n%s\\n' 'export PATH=\"$BIN:\$PATH\"' >> $_ph_rc"
  echo "then open a new terminal, or run this in the current one:"
  echo "  export PATH=\"$BIN:\$PATH\""
}

echo ""
echo "Installed kirocrew $VER (channel: $CHANNEL)."
_path_hint

# The KAS engine this release pins. The just-installed CLI fetches it from the
# project's CDN and verifies it against the pin the wheel carries, into the data
# home's read-only `engines/kas/` leaf (never the venv). An interrupt still ends the
# install (_tolerate). A version already on disk is a success with no fetch.
# agent.kas_bundle is left alone: turning the route on is the user's own step.
#
# Exit 3 is `kas install`'s "this host cannot run the engine" (cli_kas.py
# HOST_UNSUPPORTED_EXIT): it already printed why, and a retry cannot help. A first
# install then ends with the same 3, so a provisioning script sees it. A re-run over
# an existing install keeps 0: every released `kirocrew update` re-runs this live
# script on a pipx install and reads any non-zero as a failed update. --no-kas skips
# this download; the gateway then installs the engine when it starts.
_KAS_RETRY="$BIN/kirocrew kas install"
_KC_EXIT=0
_kas_rc=0
# A platform wheel carries the engine inside the package. That is read through the
# installed interpreter's own engine reader, not `kirocrew kas install`: an LTS
# install refuses every `kas` verb but sign-in until someone signs in.
_kas_packaged=0
_kc_py="$(head -n 1 "$BIN/kirocrew" 2>/dev/null | sed -n 's/^#![[:space:]]*//p')"
if [ -n "$_kc_py" ] && [ -x "$_kc_py" ] && "$_kc_py" -I -c '
from kiro_crew.acp import kas_bundle
found = kas_bundle.installed_bundle()
raise SystemExit(0 if found is not None and found.packaged else 1)
' >/dev/null 2>&1; then
  _kas_packaged=1
fi
if [ "$_kas_packaged" = 1 ]; then
  echo ""
  echo "The built-in KAS engine is part of this install (no download needed)."
elif [ "$INSTALL_KAS" = "1" ]; then
  echo ""
  echo "Downloading the built-in KAS engine (kirocrew kas install; skip with --no-kas) ..."
  if [ -x "$BIN/kirocrew" ]; then
    "$BIN/kirocrew" kas install || _kas_rc=$?
  else
    _kas_rc=1
  fi
  _tolerate "$_kas_rc"
  if [ "$_kas_rc" -ne 0 ] && [ "$_kas_rc" -ne 3 ]; then
    # Engine guarantee: never "installed" without the engine. A first install
    # fails; a re-run keeps 0 (see above), and so does LTS, whose `kas install`
    # waits for a sign-in; the gateway installs the engine when it starts and
    # reports it missing until then.
    echo "ERROR: could not install the built-in KAS engine, so Kiro Crew cannot run its default agent yet." >&2
    echo "The gateway retries when it starts. Retry now when online: $_KAS_RETRY" >&2
    [ "$_KC_REPLACED_INSTALL" = 1 ] || [ "$CHANNEL" = lts ] || _KC_EXIT=1
  fi
fi
# Ubuntu 23.10+ ships kernel.apparmor_restrict_unprivileged_userns=1, and there
# the agent sandbox cannot start, so every agent is refused (fail closed), until
# the kirocrew-userns AppArmor profile is installed. Writing it needs root, which
# this installer never asks for, so it says so here, before the next steps that
# would otherwise lead to a chat that cannot run. Both reads are the ones
# `kirocrew doctor` makes, and neither needs root. The paths are arguments so a
# test can hand it files of its own.
_userns_profile_notice() {
  [ -r "$1" ] || return 0
  _un_value=""
  IFS= read -r _un_value < "$1" 2>/dev/null || true
  [ "$_un_value" = 1 ] || return 0
  [ -f "$2" ] && return 0
  echo "" >&2
  echo "NOTE: this host restricts unprivileged user namespaces (kernel.apparmor_restrict_unprivileged_userns=1)," >&2
  echo "so agents cannot run until Kiro Crew's AppArmor profile is installed. Install it with:" >&2
  echo "  kirocrew service install    # asks for sudo itself; it also runs Kiro Crew as a service" >&2
}
_userns_profile_notice /proc/sys/kernel/apparmor_restrict_unprivileged_userns /etc/apparmor.d/kirocrew-userns
# KIROCREW_HOME may be set for this command only, and a shell without it uses
# ~/.kiro/crew, so both endings name the data home (as an absolute path: a
# relative one would depend on the directory a later command runs from) and
# the shell-profile line that keeps it.
_data_home_note() {
  [ -n "${KIROCREW_HOME:-}" ] || return 0
  _dh_abs="$(_canon_dir "$_DATA_HOME")"
  echo "  This install used the data home $_dh_abs (from KIROCREW_HOME)."
  echo "  Every kirocrew command needs it set too, or it uses ~/.kiro/crew; add this to your shell profile:"
  echo "  export KIROCREW_HOME=\"$_dh_abs\""
}
if [ "$_kas_rc" -eq 3 ]; then
  echo "" >&2
  echo "Kiro Crew is installed, but this host cannot run the built-in KAS engine (the reason is above)." >&2
  echo "The Kiro agent runs on that engine, so this host has no Kiro agent." >&2
  echo "Pick another agent harness in Settings > Agent Harness. Pass --no-kas to skip this step next time." >&2
  _data_home_note >&2
  [ "$_KC_REPLACED_INSTALL" = 1 ] || _KC_EXIT=3
else
  # Point at the actual next step, not just --help: a user who ran the one-liner
  # wants a running gateway. The persistent-service path (systemd/launchd) is
  # otherwise buried in the docs, which is the #1 remote-crew onboarding
  # complaint. `service install` is the durable path; `gateway` is the foreground
  # one for a quick look. On Linux the service is a system unit, so its line says
  # up front that it needs sudo.
  echo ""
  echo "Next steps:"
  _data_home_note
  echo "  kirocrew gateway            # start the dashboard now (http://localhost:5476)"
  echo "  kirocrew service install    # asks for sudo on Linux; run it 24/7 as a service (survives logout, restarts on crash)"
  echo "  kirocrew stop               # stop it (a service starts again at the next boot or login; kirocrew service uninstall removes it)"
  echo "  kirocrew --help             # everything else"
  echo ""
  echo "Need a non-default port (e.g. 5476 is already taken)?"
  echo "  kirocrew gateway --port 5477                  # for a foreground run"
  echo "  KIROCREW_PORT=5477 kirocrew service install   # for the service (baked into its unit)"
fi

# A re-run installs into the tree a running gateway was loaded from, so that gateway
# mixes old and new modules until something restarts it. Name the command that does
# on this host. Detection is read-only, and nothing here starts, stops or restarts
# anything. As in service/common.py's restart_command_hint, one active systemd scope
# gets its own command and two defer to `kirocrew restart`. A gateway outside a
# service manager is found through the pid gateway.lock records, accepted only when
# that pid still runs a Kiro Crew gateway (a stale pid may name another process).
#
# A systemd scope counts only when the manager reports the canonical
# Id=kirocrew.service (service/linux_systemctl.py's _UnitState.ours): on an alias,
# `systemctl show` answers for the unit it points at. Properties are read as
# Key=value lines, because systemd 219 has no --value.
#
# The unit must also have loaded the tree this run replaced. A managed venv belongs
# to one data home (_KC_VENV_PER_HOME=1), so the unit's home must be this run's: its
# KIROCREW_HOME (a leading ~ read against its HOME=), else the default home under its
# HOME=. A unit whose ExecStart program is in $VENV/bin (directly, through
# ${VENV}-current, or through ~/.local/bin/kirocrew as that link pointed before this
# run) counts whatever home it names. A pipx venv is the account's, and a
# KIROCREW_VENV the caller chose may serve any home, so there the unit's HOME= must
# be $HOME. A user unit that names no HOME= has this account's; a quoted HOME=, or
# none on a system unit, is another account's. A running unit that loaded another
# tree sets _rg_other: `kirocrew restart` would restart that unit, so the caller then
# names no command. Only an active or reloading unit gets its scope's command.
_rg_unit_up() {
  _rg_show="$(systemctl "$@" show -p Id -p ActiveState -p Environment -p ExecStart \
    kirocrew.service 2>/dev/null || true)"
  _rg_show="
$_rg_show
"
  case "$_rg_show" in
    *"
Id=kirocrew.service
"*) ;;
    *) return 1 ;;
  esac
  _rg_state=""
  _rg_env=""
  case "$_rg_show" in
    *"
ActiveState="*)
      _rg_state="${_rg_show#*"
ActiveState="}"
      _rg_state="${_rg_state%%"
"*}"
      ;;
  esac
  case "$_rg_state" in
    ""|inactive|failed) return 1 ;;
  esac
  case "$_rg_show" in
    *"
Environment="*)
      _rg_env="${_rg_show#*"
Environment="}"
      _rg_env="${_rg_env%%"
"*}"
      ;;
  esac
  _rg_env=" $_rg_env "
  case "$_rg_env" in
    *" HOME="*)
      _rg_acct="${_rg_env#* HOME=}"
      _rg_acct="${_rg_acct%% *}"
      ;;
    *' "HOME='*) _rg_acct="" ;;
    *)
      _rg_acct=""
      if [ "$*" = --user ]; then _rg_acct="$HOME"; fi
      ;;
  esac
  _rg_home="$_rg_acct"
  _rg_mine="$HOME"
  if [ "$_KC_VENV_PER_HOME" = 1 ]; then
    _rg_mine="$_DATA_HOME"
    case "$_rg_env" in
      *" KIROCREW_HOME="*)
        _rg_home="${_rg_env#* KIROCREW_HOME=}"
        _rg_home="${_rg_home%% *}"
        case "$_rg_home" in
          "~"|"~/"*)
            if [ -n "$_rg_acct" ]; then _rg_home="$_rg_acct${_rg_home#"~"}"; else _rg_home=""; fi
            ;;
        esac
        ;;
      *KIROCREW_HOME=*|*" [unprintable] "*) _rg_home="" ;;
      *) [ -z "$_rg_acct" ] || _rg_home="$_rg_acct/.kiro/crew" ;;
    esac
    case "$_rg_show" in
      *"
ExecStart={ path="*)
        _rg_bin="${_rg_show#*"
ExecStart={ path="}"
        _rg_bin="${_rg_bin%%" ;"*}"
        _rg_vbin="$(_canon_dir "$VENV/bin")"
        _rg_dir="$(_canon_dir "${_rg_bin%/*}")"
        if [ "${_rg_bin##*/}" = kirocrew ] && [ "$_rg_dir" = "$(_canon_dir "$HOME/.local/bin")" ]; then
          case "${_KC_PREV_LAUNCHER:-}" in /*) _rg_dir="$(_canon_dir "${_KC_PREV_LAUNCHER%/*}")" ;; *) _rg_dir="" ;; esac
        fi
        if [ -n "$_rg_vbin" ] && [ "$_rg_dir" = "$_rg_vbin" ]; then
          _rg_home="$_DATA_HOME"
        fi
        ;;
    esac
  fi
  if [ -n "$_rg_home" ]; then _rg_home="$(_canon_dir "$_rg_home")"; fi
  if [ -n "$_rg_home" ] && [ "$_rg_home" = "$(_canon_dir "$_rg_mine")" ]; then
    case "$_rg_state" in
      active|reloading) return 0 ;;
    esac
    return 1
  fi
  _rg_other=1
  return 1
}

_running_gateway_restart_command() {
  _rg_uid="$(id -u 2>/dev/null || true)"
  _rg_other=0
  if command -v systemctl >/dev/null 2>&1; then
    _rg_system=0
    _rg_user=0
    if _rg_unit_up; then _rg_system=1; fi
    if _rg_unit_up --user; then _rg_user=1; fi
    if [ "$_rg_system" = 1 ] && [ "$_rg_user" = 1 ]; then
      echo "kirocrew restart"
      return 0
    fi
    if [ "$_rg_system" = 1 ]; then
      if [ "$_rg_uid" = 0 ]; then
        echo "systemctl restart kirocrew"
      else
        echo "sudo systemctl restart kirocrew"
      fi
      return 0
    fi
    if [ "$_rg_user" = 1 ]; then
      echo "systemctl --user restart kirocrew"
      return 0
    fi
  fi
  if [ "$_rg_other" = 1 ]; then
    return 1
  fi
  if [ -n "$_rg_uid" ] && command -v launchctl >/dev/null 2>&1 \
     && launchctl print "gui/$_rg_uid/dev.kirocrew.gateway" >/dev/null 2>&1; then
    echo "launchctl kickstart -k gui/$_rg_uid/dev.kirocrew.gateway"
    return 0
  fi
  _rg_lock="$_DATA_HOME/gateway.lock"
  if [ -f "$_rg_lock" ] && [ ! -L "$_rg_lock" ] && command -v ps >/dev/null 2>&1; then
    _rg_pid=""
    IFS= read -r _rg_pid < "$_rg_lock" 2>/dev/null || true
    case "$_rg_pid" in
      ''|*[!0-9]*) return 1 ;;
    esac
    _rg_args="$(ps -p "$_rg_pid" -o args= 2>/dev/null || true)"
    case "$_rg_args" in
      # `gateway` as its own word anywhere after the program, so global
      # flags in between (`kirocrew -v gateway`) still match.
      *kirocrew*\ gateway|*kirocrew*\ gateway\ *|*kiro_crew*\ gateway|*kiro_crew*\ gateway\ *)
        echo "kirocrew restart"
        return 0
        ;;
    esac
  fi
  return 1
}

if [ "$_KC_REPLACED_INSTALL" = 1 ]; then
  if _KC_RESTART_CMD="$(_running_gateway_restart_command)"; then
    echo "" >&2
    echo "WARNING: a Kiro Crew gateway is running and still has the previous version loaded." >&2
    echo "Until it restarts it runs a mix of old and new code. Restart it now:" >&2
    echo "  $_KC_RESTART_CMD" >&2
  fi
fi
exit "$_KC_EXIT"
