#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# Kiro Crew from-source installer (contributor layout)
# Builds the git clone it sits in, on macOS and Linux. Public build — no Brazil
# workspace, no internal tooling required. Uses python3/pip (backend) +
# npm/vite (frontend).
#
# This is NOT the end-user install. The result follows the clone's checked-out
# branch, and `main` is the Nightly lane: dev builds (0.X.0.devYYYYMMDD) ahead of
# Stable, which the desktop app and the one-line install follow. For a Stable
# install on a laptop or a server, use the signed wheel instead:
#   curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
#
# Usage (from a local clone):
#   git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git
#   cd KiroCrew  # brand-ok: the directory git clone creates
#   bash install.sh
#
# Options:
#   --voice   Install optional voice extras (pip install -e .[voice])
#   --no-kas  Skip downloading the KAS engine this release pins. By default
#             the installer runs `kirocrew kas install` after installing,
#             because a checkout prefers the built-in engine once you sign in
#             to Kiro; a failed download prints the command to retry and the
#             install exits 1. The switch (agent.kas_bundle) is left unset.
#             (--kas, the former opt-in, is still accepted and changes nothing.)
#   --mise    Use mise (https://mise.jdx.dev) for Python and Node.js
#             instead of system package managers. Does not modify your
#             global mise config.
#
# Env:
#   KIROCREW_ALLOW_SOURCE_BUILDS=1
#             Let pip compile a dependency that has no prebuilt wheel for this
#             host (needs a C toolchain and -dev headers). By default the
#             install uses prebuilt wheels only and refuses instead of building.
#   KIROCREW_PREBUILT_FRONTEND=1
#             Skip the dashboard build when src/kiro_crew/static/dist already holds
#             one built from this clone's website/ tree (its build-id.json says so).
# ──────────────────────────────────────────────────────────────────────
set -euo pipefail

# Isolate the managed venv from any inherited PYTHONPATH/PYTHONHOME. If the
# caller's environment points these at foreign site-packages (e.g. another
# app's interpreter on a different Python version), pip treats those packages
# as already satisfied and silently skips installing our dependencies into the
# venv -- producing a broken install (ImportError: No module named 'aiohttp').
unset PYTHONPATH PYTHONHOME

# ── Parse arguments ──
USE_MISE=0
WITH_VOICE=0
KAS_DOWNLOAD_FAILED=0
KAS_HOST_UNSUPPORTED=0
WITH_KAS=1
for _arg in "$@"; do
    case "$_arg" in
        --mise)  USE_MISE=1 ;;
        --voice) WITH_VOICE=1 ;;
        --kas)   WITH_KAS=1 ;;
        --no-kas) WITH_KAS=0 ;;
        *) echo "Error: unknown argument '$_arg'" >&2; exit 1 ;;
    esac
done

# ── Constants ──
# Repo root = directory containing this script (run from a local clone).
KIROCREW_APP_DIR="$(cd "$(dirname "$0")" && pwd)"
# Data home: honor KIROCREW_HOME, else the current default ~/.kiro/crew (NOT the
# pre-move ~/.kirocrew, which is not the data home).
# The app expands a leading ~ in KIROCREW_HOME, and a quoted value reaches this
# script unexpanded, so expand it once here for every read and child below.
case "${KIROCREW_HOME:-}" in "~" | "~/"*) KIROCREW_HOME="$HOME${KIROCREW_HOME#?}" ;; esac
KIROCREW_DATA_DIR="${KIROCREW_HOME:-$HOME/.kiro/crew}"
NODE_VERSION="24"
# Minimum Node version (major.minor.patch) Kiro Crew supports -- the same
# floor as MIN_NODE_VERSION in src/kiro_crew/constants.py and ensure-node.sh.
# A full version, not a major: an early 22.x lacks APIs the code needs
# (worker_threads.markAsUncloneable landed in 22.10.0) and is below the
# bundler's declared ">=22.12.0". Defined here (not just at the post-install
# check) because DETECTION consults it: a pre-existing but too-old node must
# not short-circuit the install ladder.
NODE_MIN_VERSION="22.12.0"
PYTHON_VERSION="3.12"
KIROCREW_PORT="${KIROCREW_PORT:-5476}"
# ACP_NPM_PKG and acp_adapter_spec (the exact pinned version).
# shellcheck source=scripts/lib/acp-adapter-pin.sh
. "$KIROCREW_APP_DIR/scripts/lib/acp-adapter-pin.sh"
# shellcheck source=scripts/lib/venv-with-pip.sh
. "$KIROCREW_APP_DIR/scripts/lib/venv-with-pip.sh"

# ── Colors & Formatting ──
if [ -t 1 ] && command -v tput >/dev/null 2>&1; then
    BOLD=$(tput bold)
    DIM=$(tput dim)
    RESET=$(tput sgr0)
    RED=$(tput setaf 1)
    GREEN=$(tput setaf 2)
    YELLOW=$(tput setaf 3)
    BLUE=$(tput setaf 4)
    MAGENTA=$(tput setaf 5)
    CYAN=$(tput setaf 6)
else
    BOLD="" DIM="" RESET=""
    RED="" GREEN="" YELLOW="" BLUE="" MAGENTA="" CYAN=""
fi

# ── UI Helpers ──
_STEP=0
_TOTAL_STEPS=5

banner() {
    echo ""
    echo "${MAGENTA}${BOLD}"
    cat << 'BANNER'
   _  ___            ___
  | |/ (_)_ _ ___   / __|_ _ _____ __ __
  | ' <| | '_/ _ \ | (__| '_/ -_) V  V /
  |_|\_\_|_| \___/  \___|_| \___|\_/\_/
BANNER
    echo "${RESET}"
    echo "  ${DIM}Your personal AI agent${RESET}"
    echo "  ${DIM}────────────────────────────────────────${RESET}"
    echo ""
}

step() {
    _STEP=$((_STEP + 1))
    echo ""
    echo "  ${BLUE}${BOLD}[$_STEP/$_TOTAL_STEPS]${RESET} ${BOLD}$1${RESET}"
    echo "  ${DIM}$(printf '%.0s─' $(seq 1 50))${RESET}"
}

info()    { echo "  ${DIM}→${RESET} $1"; }
ok()      { echo "  ${GREEN}✓${RESET} $1"; }
warn()    { echo "  ${YELLOW}⚠${RESET} $1"; }
fail()    { echo "  ${RED}✗${RESET} $1"; }
detail()  { echo "    ${DIM}$1${RESET}"; }

die() {
    echo ""
    fail "$1"
    echo ""
    echo "  ${DIM}Need help? See the README or open an issue on GitHub.${RESET}"
    echo ""
    exit 1
}

spinner() {
    local pid=$1 msg=$2
    local frames='⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
    local i=0
    while kill -0 "$pid" 2>/dev/null; do
        printf "\r  ${DIM}%s${RESET} %s" "${frames:i%${#frames}:1}" "$msg"
        i=$((i + 1))
        sleep 0.1
    done
    printf "\r"
}

has() { command -v "$1" >/dev/null 2>&1; }

# What the clone is checked out at, as `branch:<name>`, `detached:<tag or sha>`,
# or `unknown` (no git, or not a work tree). A from-source install follows
# exactly this, so it decides which lane the box ends up on.
source_checkout_ref() {
    _ref="$(git -C "$KIROCREW_APP_DIR" symbolic-ref --short -q HEAD 2>/dev/null)" \
        && [ -n "$_ref" ] && { printf 'branch:%s\n' "$_ref"; return 0; }
    _ref="$(git -C "$KIROCREW_APP_DIR" describe --tags --exact-match HEAD 2>/dev/null \
        || git -C "$KIROCREW_APP_DIR" rev-parse --short HEAD 2>/dev/null)" \
        && [ -n "$_ref" ] && { printf 'detached:%s\n' "$_ref"; return 0; }
    printf 'unknown\n'
}

# Say which lane this install follows and where the Stable install lives, so a
# box set up from a clone does not land on Nightly by surprise.
source_lane_notice() {
    _lane_ref="$(source_checkout_ref)"
    case "$_lane_ref" in
        branch:main)
            warn "This clone is on ${BOLD}main${RESET}: the install follows the ${BOLD}Nightly${RESET} lane"
            detail "(dev builds ahead of Stable). This installer is for contributors." ;;
        branch:*)
            warn "This clone is on branch ${BOLD}${_lane_ref#branch:}${RESET}: the install follows that branch, not a release lane." ;;
        detached:*)
            warn "This clone is pinned at ${BOLD}${_lane_ref#detached:}${RESET} (detached HEAD): git pull cannot update it; a release-tag clone updates with kirocrew update --release VERSION." ;;
        *)
            warn "This is a from-source install: it follows the clone, not a release lane." ;;
    esac
    # Named by URL and guide, not as a `curl … | sh` line: this script never
    # prints or runs a pipe-to-shell (test_installer_tool_pins.py).
    detail "For Stable on a laptop or server, use the one-line install of the signed"
    detail "wheel instead: https://download.crew.kiro.dev/cli.sh (docs/guides/install.md)."
}

# True only when a usable node is on PATH: present AND at or above the build's
# supported floor. `has node` alone was not enough -- Amazon Linux 2023 ships
# node 18, so the "already installed" branch matched, every install branch
# (including nvm) was skipped, and the frontend build then ran under an
# unsupported node and produced no usable dist. A broken binary reports v0 and
# fails the comparison, which is the intended answer.
node_supported() {
    has node || return 1
    _nv="$( { node --version 2>/dev/null || echo v0; } | sed 's/^v//')"
    _maj="$(printf '%s' "$_nv" | cut -d. -f1)"
    _min="$(printf '%s.0' "$_nv" | cut -d. -f2)"
    _pat="$(printf '%s.0.0' "$_nv" | cut -d. -f3)"
    _fmaj="$(printf '%s' "$NODE_MIN_VERSION" | cut -d. -f1)"
    _fmin="$(printf '%s' "$NODE_MIN_VERSION" | cut -d. -f2)"
    _fpat="$(printf '%s' "$NODE_MIN_VERSION" | cut -d. -f3)"
    [ "$_maj" -gt "$_fmaj" ] 2>/dev/null && return 0
    [ "$_maj" -eq "$_fmaj" ] 2>/dev/null || return 1
    [ "$_min" -gt "$_fmin" ] 2>/dev/null && return 0
    [ "$_min" -eq "$_fmin" ] 2>/dev/null || return 1
    [ "$_pat" -ge "$_fpat" ] 2>/dev/null
}

# Install a supported Node through ensure-node.sh (a mise release checked
# against the sha256 in scripts/lib/pinned-mise.sh, or on old-glibc x64 the
# glibc-217 build checked against the sha256 in ensure-node.sh; an existing nvm
# is reused), then put the node it recorded on this shell's PATH. Never pipes a
# remote installer into a shell.
install_node_via_ensure() {
    bash "$KIROCREW_APP_DIR/ensure-node.sh" || true
    if [ -s "$KIROCREW_DATA_DIR/node-bin-dir" ]; then
        PATH="$(cat "$KIROCREW_DATA_DIR/node-bin-dir"):$PATH"
        export PATH
    fi
}

# After a distro package install ($1 names the package manager): keep its Node
# only when it meets the floor. A distro Node below it (node 18 on Amazon Linux
# 2023, Debian's archive) cannot build the dashboard, so install a supported one
# through ensure-node.sh instead of building against it.
node_to_floor() {
    if node_supported; then
        ok "Node.js $(node --version) installed via $1"
        return 0
    fi
    info "The $1 Node.js is missing or below v$NODE_MIN_VERSION — installing Node.js $NODE_VERSION via ensure-node.sh…"
    install_node_via_ensure
    if node_supported; then
        ok "Node.js $(node --version) now active"
    else
        warn "Node.js is still below v$NODE_MIN_VERSION — the frontend build will fail"
    fi
}

# ── Pre-flight ──

banner

echo "  ${DIM}Repo directory:${RESET}     $KIROCREW_APP_DIR"
echo "  ${DIM}Data directory:${RESET}     $KIROCREW_DATA_DIR"
echo "  ${DIM}Platform:${RESET}           $(uname -s) $(uname -m)"
echo ""

if [ ! -f "$KIROCREW_APP_DIR/pyproject.toml" ]; then
    die "Run this from inside a KiroCrew clone (pyproject.toml not found in $KIROCREW_APP_DIR).
     git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git && cd KiroCrew && bash install.sh"  # brand-ok: the directory git clone creates
fi

source_lane_notice
echo ""

# ══════════════════════════════════════════════════════════════════════
# Step 1: Dependencies
# ══════════════════════════════════════════════════════════════════════
step "Dependencies"

# ── mise runtimes (opt-in via --mise) ──
if [ "$USE_MISE" -eq 1 ]; then
    if ! has mise; then
        info "Installing mise…"
        # A pinned release checked against a recorded sha256, never a piped script.
        # shellcheck source=scripts/lib/pinned-mise.sh
        . "$KIROCREW_APP_DIR/scripts/lib/pinned-mise.sh"
        MISE_INSTALL_PATH="$HOME/.local/bin/mise" install_pinned_mise || true
        export PATH="$HOME/.local/bin:$PATH"
        has mise || die "mise installation failed. Install manually: https://mise.jdx.dev/installing-mise.html"
    fi
    ok "mise $("$HOME/.local/bin/mise" version 2>/dev/null || mise version)"

    _mise_log=$(mktemp)

    info "Installing Python $PYTHON_VERSION via mise…"
    mise install "python@$PYTHON_VERSION" -y 2>"$_mise_log" \
        || { cat "$_mise_log" >&2; die "Failed to install Python $PYTHON_VERSION via mise"; }
    _py_prefix="$(mise where "python@$PYTHON_VERSION")" \
        || die "mise installed Python but 'mise where' failed — check mise status"
    [ -n "$_py_prefix" ] || die "mise where returned an empty path for Python"
    [ -x "$_py_prefix/bin/python3" ] \
        || die "Python binary not found at $_py_prefix/bin/python3"
    _py="$_py_prefix/bin/python3"
    _py_ver=$("$_py" -c "import sys; v=sys.version_info; print(f'{v.major}.{v.minor}')")
    ok "Python $_py_ver ($_py) [mise]"

    info "Installing Node.js $NODE_VERSION via mise…"
    mise install "node@$NODE_VERSION" -y 2>"$_mise_log" \
        || { cat "$_mise_log" >&2; die "Failed to install Node.js $NODE_VERSION via mise"; }
    _node_prefix="$(mise where "node@$NODE_VERSION")" \
        || die "mise installed Node.js but 'mise where' failed — check mise status"
    [ -n "$_node_prefix" ] || die "mise where returned an empty path for Node.js"
    [ -x "$_node_prefix/bin/node" ] \
        || die "Node binary not found at $_node_prefix/bin/node"
    export PATH="$_node_prefix/bin:$_py_prefix/bin:$PATH"
    ok "Node.js $(node --version) [mise]"

    rm -f "$_mise_log"
fi

# ── Python ──
if [ "$USE_MISE" -eq 0 ]; then
info "Checking Python…"
_py=""
_find_python() {
    for _candidate in python3.12 python3.13 python3 python; do
        if has "$_candidate"; then
            _ok=$("$_candidate" -c "import sys; print(int(sys.version_info >= (3, 12)))" 2>/dev/null || echo "0")
            if [ "$_ok" = "1" ]; then
                _ver=$("$_candidate" -c "import sys; v=sys.version_info; print(f'{v.major}.{v.minor}')" 2>/dev/null)
                _py="$_candidate"
                ok "Python $_ver ($( which "$_candidate" ))"
                return 0
            fi
        fi
    done
    return 1
}

# Provision Python $PYTHON_VERSION without a package manager, for hosts whose
# archive carries no python3.12 (Ubuntu 22.04, Debian 12, RHEL/CentOS 7). mise
# ships python-build-standalone builds, which run on old glibc. Every probe
# below tries this before giving up: without it the >= 3.12 floor turns a host
# the package manager cannot satisfy into a hard abort, where the >= 3.10 floor
# had simply accepted the distro's own python3.
_bootstrap_python() {
    # Deliberately does NOT install mise itself. Fetching an installer script over
    # the network and piping it to a shell executes unverified remote content as
    # the user, and unlike the `--mise` block below this path runs WITHOUT the user
    # asking for it -- so an automatic fallback must not introduce that. Use mise
    # only when the host already has it; otherwise the caller stops with guidance.
    if [ -x "$HOME/.local/bin/mise" ]; then
        export PATH="$HOME/.local/bin:$PATH"
    fi
    has mise || return 1
    info "Provisioning Python $PYTHON_VERSION via the installed mise…"
    mise install "python@$PYTHON_VERSION" -y >/dev/null 2>&1 || return 1
    _bootstrap_prefix="$(mise where "python@$PYTHON_VERSION" 2>/dev/null)" || return 1
    [ -n "$_bootstrap_prefix" ] || return 1
    [ -x "$_bootstrap_prefix/bin/python3" ] || return 1
    # Prepend rather than assigning _py directly, so _find_python stays the one
    # place that decides which candidate name is used and records its version.
    export PATH="$_bootstrap_prefix/bin:$PATH"
    _find_python
}

if ! _find_python; then
    # Try to install automatically
    if [ "$(uname)" = "Darwin" ]; then
        info "Installing Python via Xcode Command Line Tools…"
        xcode-select --install 2>/dev/null || true
        sleep 2
        if ! _find_python && ! _bootstrap_python; then
            warn "Xcode CLT install may be in progress (check the popup)"
            detail "After it finishes, re-run this installer"
            die "Python 3.12+ required. Waiting for Xcode CLT to finish installing."
        fi
    elif has apt-get; then
        # python3.12 explicitly where the archive carries it (Ubuntu 24.04+,
        # Debian 13+). On Ubuntu 22.04 the bare `python3` is 3.10 — below the
        # >= 3.12 floor — so the fallback package cannot satisfy the probe and
        # _bootstrap_python provisions 3.12 instead of the install aborting.
        info "Installing Python 3.12 via apt…"
        sudo apt-get update -qq >/dev/null 2>&1
        sudo apt-get install -y python3.12 python3.12-venv >/dev/null 2>&1 \
            || sudo apt-get install -y python3 python3-pip python3-venv >/dev/null 2>&1
        _find_python || _bootstrap_python \
            || die "Python 3.12+ is required and this host's apt archive has none.
     Either: sudo apt-get install -y python3.12 python3.12-venv
     or install mise (https://mise.jdx.dev/installing-mise.html) and re-run — this
     installer will then provision Python $PYTHON_VERSION through it."
    elif has dnf; then
        # python3.12 explicitly: on Amazon Linux 2023 and RHEL 9 the bare
        # `python3` is 3.9, which no longer satisfies the >= 3.12 floor.
        info "Installing Python 3.12 via dnf…"
        sudo dnf install -y python3.12 python3.12-pip >/dev/null 2>&1 \
            || sudo dnf install -y python3 python3-pip >/dev/null 2>&1
        _find_python || _bootstrap_python \
            || die "Python 3.12+ is required and this host's dnf repos have none.
     Either: sudo dnf install -y python3.12
     or install mise (https://mise.jdx.dev/installing-mise.html) and re-run."
    elif has yum; then
        # CentOS/RHEL 7 base repos top out at 3.6, so the bootstrap is the
        # normal path here rather than the exception.
        info "Installing Python 3 via yum…"
        sudo yum install -y python3 python3-pip >/dev/null 2>&1
        _find_python || _bootstrap_python \
            || die "Python 3.12+ is required and yum's base repos cannot supply it.
     Install mise (https://mise.jdx.dev/installing-mise.html) and re-run, or install
     Python 3.12+ yourself."
    elif has brew; then
        info "Installing Python 3 via Homebrew…"
        brew install python@3.12 >/dev/null 2>&1 || true
        _find_python || _bootstrap_python \
            || die "Python install failed. Run: brew install python@3.12"
    else
        _bootstrap_python \
            || die "Python 3.12+ required but not found and no package manager detected.
     Install Python 3.12+ manually (https://www.python.org/downloads/), or install
     mise (https://mise.jdx.dev/installing-mise.html) and re-run."
    fi
fi
fi # USE_MISE -eq 0 (Python)

# ── Git ──
if has git; then
    ok "git ($( git --version | head -1 ))"
else
    die "git not found. Install it first."
fi

# ── Node.js ──
if [ "$USE_MISE" -eq 0 ]; then
info "Checking Node.js…"
if node_supported; then
    _node_ver=$(node --version 2>/dev/null || echo "v0")
    ok "Node.js $_node_ver ($( which node ))"
elif has node; then
    # Present but below the floor: say so, then fall through to the install
    # ladder below rather than building against it.
    info "Node.js $(node --version 2>/dev/null || echo v0) is below the supported floor (>= v$NODE_MIN_VERSION) — installing a supported Node…"
    if has apt-get; then
        sudo apt-get install -y nodejs npm >/dev/null 2>&1 || true
    elif has dnf; then
        sudo dnf install -y nodejs >/dev/null 2>&1 || true
    elif has brew; then
        brew install node >/dev/null 2>&1 || true
    fi
    if ! node_supported; then
        # Distro package still too old (the common case on AL2023/Debian).
        info "Installing Node.js $NODE_VERSION via ensure-node.sh…"
        install_node_via_ensure
    fi
    node_supported \
        && ok "Node.js $(node --version) now active" \
        || warn "Node.js is still below v$NODE_MIN_VERSION — the frontend build will fail"
elif has apt-get; then
    info "Installing nodejs via apt…"
    sudo apt-get install -y nodejs npm >/dev/null 2>&1 || true
    node_to_floor apt
elif has dnf; then
    info "Installing nodejs via dnf…"
    sudo dnf install -y nodejs >/dev/null 2>&1 || true
    node_to_floor dnf
elif has brew; then
    info "Installing Node.js via Homebrew…"
    brew install node >/dev/null 2>&1 || true
    node_to_floor brew
else
    info "Installing Node.js via ensure-node.sh…"
    install_node_via_ensure
    if has node; then
        ok "Node.js $(node --version) installed"
    else
        warn "Node.js install failed — frontend build will be skipped"
        detail "Install Node.js $NODE_VERSION (LTS): https://nodejs.org"
    fi
fi
fi # USE_MISE -eq 0 (Node.js)

# The apt/dnf/brew branches above accept whatever Node the distro ships, which
# can be older than the supported floor (Debian/Ubuntu in particular). Catch
# that here rather than as a confusing frontend-build failure later.
if has node; then
    # `|| echo v0` keeps a broken node binary (loader error) from killing the
    # installer under `set -e`; v0 then trips the floor warning below.
    if ! node_supported; then
        warn "Node.js $( { node --version 2>/dev/null || echo v0; } ) is below the supported floor (>= v$NODE_MIN_VERSION) — the frontend build will fail"
        detail "Install Node.js $NODE_VERSION (LTS): https://nodejs.org or 'nvm install $NODE_VERSION'"
    fi
fi

# ══════════════════════════════════════════════════════════════════════
# Step 2: Optional alternate agent backend (claude-agent-acp)
# ══════════════════════════════════════════════════════════════════════
step "Optional Agent Backend"

# A fresh configuration defaults to Kiro Crew's own KAS engine. Keep installing
# the public ACP adapter as an available alternative, but do not misrepresent it
# as selected.
if has claude-agent-acp; then
    ok "claude-agent-acp ($( which claude-agent-acp ))"
elif has npm; then
    if ! ACP_NPM_SPEC="$(acp_adapter_spec "$KIROCREW_APP_DIR")"; then
        warn "Could not read the pinned $ACP_NPM_PKG version (packaging/acp-adapters/package.json) — skipping"
        detail "npm i -g $ACP_NPM_PKG@<version>"
    else
        info "Installing $ACP_NPM_SPEC via npm…"
        if npm install -g "$ACP_NPM_SPEC" >/dev/null 2>&1; then
            ok "claude-agent-acp installed"
        else
            warn "Global npm install failed — install it manually before first run:"
            detail "npm i -g $ACP_NPM_SPEC"
        fi
    fi
else
    warn "npm not available — install the agent backend later:"
    detail "npm i -g $(acp_adapter_spec "$KIROCREW_APP_DIR" || printf '%s@<version>' "$ACP_NPM_PKG")"
fi
if [ "$WITH_KAS" -eq 1 ]; then
    info "The built-in KAS engine will be downloaded after install (skip with --no-kas); Kiro Crew uses it once you sign in to Kiro Crew."
else
    warn "The built-in KAS engine is not downloaded now (--no-kas); the first Kiro chat downloads it."
    detail "Or run kirocrew kas install after install to download it now."
fi

# ══════════════════════════════════════════════════════════════════════
# Step 3: Build
# ══════════════════════════════════════════════════════════════════════
step "Build"

cd "$KIROCREW_APP_DIR"

# ── Frontend (npm + vite) ──
# Vite emits to website/dist; we stage it into src/kiro_crew/static/dist
# where setup.py copies it into the package at install time.
# A cloud crew's bootstrap can stage a release's signed prebuilt dashboard there
# and set KIROCREW_PREBUILT_FRONTEND=1. It is kept only when its build-id.json
# names this clone's own website/ tree; otherwise the build below replaces it.
_prebuilt_tree=""
_dist_index="$KIROCREW_APP_DIR/src/kiro_crew/static/dist/index.html"
if [ "${KIROCREW_PREBUILT_FRONTEND:-0}" = "1" ] && [ -f "$_dist_index" ]; then
    _prebuilt_tree="$("$_py" -I -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["websiteTree"])' \
        "$KIROCREW_APP_DIR/src/kiro_crew/static/dist/build-id.json" 2>/dev/null || true)"
fi
if [ -n "$_prebuilt_tree" ] \
    && [ "$_prebuilt_tree" = "$(git -C "$KIROCREW_APP_DIR" rev-parse HEAD:website 2>/dev/null || true)" ]; then
    ok "Using the prebuilt dashboard (built from this website/ tree)"
elif has node && [ -d "$KIROCREW_APP_DIR/website" ]; then
    info "Building frontend (website/)…"
    _fe_log="$(mktemp)"
    (
        cd "$KIROCREW_APP_DIR/website" &&
        # Raise V8's heap ceiling for the bundle build. The default (~2 GB on
        # 64-bit) is not enough for this app's 6k+ module graph, and the OOM
        # surfaces as a build that dies without a clear cause -- leaving no
        # dist/ and a "Dashboard HTML not found" page at first launch.
        _fe_build() { NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=8192}" npm run build 2>>"$_fe_log"; }

        # Install the exact platform-specific rolldown native binding the
        # bundler needs, keyed off the resolved rolldown version. Last-resort
        # repair for npm/cli#4828 when even a clean reinstall omits it.
        _fe_install_binding() {
            _rd_ver="$(node -p "require('./node_modules/rolldown/package.json').version" 2>/dev/null)" || return 1
            [ -n "$_rd_ver" ] || return 1
            case "$(uname -s)" in
                Linux)  _rd_os="linux" ;;
                Darwin) _rd_os="darwin" ;;
                *) return 1 ;;
            esac
            case "$(uname -m)" in
                x86_64|amd64)  _rd_arch="x64" ;;
                aarch64|arm64) _rd_arch="arm64" ;;
                *) return 1 ;;
            esac
            _rd_abi=""
            if [ "$_rd_os" = "linux" ]; then
                if ldd --version 2>&1 | grep -qi musl; then _rd_abi="-musl"; else _rd_abi="-gnu"; fi
            fi
            echo "installing @rolldown/binding-${_rd_os}-${_rd_arch}${_rd_abi}@${_rd_ver} explicitly (npm/cli#4828)" >>"$_fe_log"
            npm install --no-audit --no-fund --no-save --loglevel=error \
                "@rolldown/binding-${_rd_os}-${_rd_arch}${_rd_abi}@${_rd_ver}" 2>>"$_fe_log"
        }

        if [ -f package-lock.json ]; then
            npm ci --no-audit --no-fund --loglevel=error 2>"$_fe_log"
        else
            npm install --no-audit --no-fund --loglevel=error 2>"$_fe_log"
        fi &&
        # npm's optional-dependencies bug (npm/cli#4828) can leave `npm ci`
        # without the platform-specific native binding the bundler needs
        # (e.g. @rolldown/binding-<os>-<arch>), so the build aborts with
        # "Cannot find native binding". `npm ci` replays a lockfile resolved
        # on another OS/arch and drops the entry for THIS platform. Recover in
        # two escalating steps: drop node_modules and let `npm install`
        # re-evaluate optional deps for the current platform (the tracked
        # package-lock.json is left in place), then, if that still omits it,
        # install the exact binding explicitly. Each step rebuilds; the first
        # that produces a bundle wins.
        if ! _fe_build; then
            echo "npm run build failed; re-resolving optional native deps (npm/cli#4828) and retrying" >>"$_fe_log"
            rm -rf node_modules
            npm install --no-audit --no-fund --loglevel=error 2>>"$_fe_log"
            if ! _fe_build; then
                _fe_install_binding && _fe_build
            fi
        fi
    ) &
    spinner $! "Installing npm packages & building React app…"
    _fe_ok=0
    if wait $!; then
        _dist_src="$KIROCREW_APP_DIR/website/dist"
        _dist_dst="$KIROCREW_APP_DIR/src/kiro_crew/static/dist"
        if [ -d "$_dist_src" ]; then
            rm -rf "$_dist_dst"
            mkdir -p "$(dirname "$_dist_dst")"
            cp -R "$_dist_src" "$_dist_dst"
            ok "Frontend built and staged → src/kiro_crew/static/dist"
            _fe_ok=1
        fi
    fi
    if [ "$_fe_ok" != "1" ]; then
        # The build did not produce a usable bundle. For a local CLI install this is
        # non-fatal — the dashboard falls back to a legacy page and the CLI still
        # works. For a cloud crew the dashboard IS the product, so
        # KIROCREW_REQUIRE_FRONTEND=1 makes it FATAL: dump the build log and exit
        # non-zero. That lets the cloud bootstrap RETRY the whole install on the warm
        # box (first-boot contention — the common cause — self-heals), and if it still
        # fails the real npm/vite error reaches the failure reason instead of being
        # swallowed behind a "legacy fallback" warning.
        if [ -s "$_fe_log" ]; then
            echo "----- frontend build log (tail) -----"
            tail -n 20 "$_fe_log"
            echo "-------------------------------------"
        fi
        rm -f "$_fe_log"
        if [ "${KIROCREW_REQUIRE_FRONTEND:-0}" = "1" ]; then
            die "Frontend build failed and KIROCREW_REQUIRE_FRONTEND=1 — no static/dist produced (see the build log above)"
        fi
        warn "Frontend build failed — dashboard will use legacy fallback"
    else
        rm -f "$_fe_log"
    fi
else
    warn "Skipping frontend build (Node.js or website/ not available)"
    detail "Install Node.js 22.12+ (24 LTS recommended) for the full React dashboard experience"
fi

# ── Python virtual environment & package ──
info "Creating virtual environment…"
_venv="$KIROCREW_APP_DIR/.venv"
# Build the venv under a umask that masks group/other WRITE so bin/kirocrew
# and its dirs are born non-group-writable -- `kirocrew service install`
# refuses to attach its AppArmor profile to a group/world-writable launcher
# (see the matching block in cli.sh for the full rationale). OR-ing with 022
# only ADDS write-mask bits, so a stricter caller umask is preserved.
_KC_PREV_UMASK="$(umask)"
umask "$(printf '%03o' "$(( $(umask) | 022 ))")"
# A reused venv keeps the perms it was born with: one built by an older installer
# under a permissive umask still has a group/world-writable root or bin/, so the
# AppArmor profile would keep refusing. Rebuild it under the tightened umask.
if [ -d "$_venv" ] && [ -n "$(find "$_venv" "$_venv/bin" -prune \( -perm -g+w -o -perm -o+w \) -print 2>/dev/null)" ]; then
    warn "Existing venv is group/world-writable — recreating it"
    rm -rf "$_venv"
fi
# An existing venv is reusable only while its interpreter still satisfies the
# package's requires-python. On an upgrade from a pre-3.12 install, reusing a
# 3.10/3.11 venv makes the `pip install -e .` below refuse the package outright
# ("Requires-Python >=3.12") and the upgrade dead-ends, so rebuild it instead.
if [ -d "$_venv" ] && [ -x "$_venv/bin/python" ] \
    && "$_venv/bin/python" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>/dev/null; then
    ok "Existing venv found"
else
    if [ -d "$_venv" ]; then
        warn "Existing venv predates the Python 3.12 floor — recreating it"
        rm -rf "$_venv"
    fi
fi
venv_with_pip "$_py" "$_venv" || die "Failed to set up the virtual environment at $_venv (see above)"
ok "venv ready at $_venv"

info "Installing Python package…"

_pip_target="."
if [ "$WITH_VOICE" -eq 1 ]; then
    _pip_target=".[voice]"
    detail "Including voice extras (.[voice])"
fi

# Dependencies come from prebuilt wheels only, as in cli.sh: without this pip
# builds any dependency that lacks a wheel for this host from its sdist, and a
# native one (numpy, Pillow) then needs a compiler and -dev headers the host
# was never required to have. The editable kirocrew install itself is a local
# source tree, which pip builds regardless of the flag; only the dependency
# resolution is restricted. KIROCREW_ALLOW_SOURCE_BUILDS=1 opts back in for a
# host that has the toolchain.
_pip_binary_only="--only-binary=:all:"
if [ "${KIROCREW_ALLOW_SOURCE_BUILDS:-0}" = "1" ]; then
    _pip_binary_only=""
fi

_pip_log="$(mktemp)"
(
    "$_venv/bin/pip" install --upgrade pip setuptools wheel 2>&1 | tail -5 > "$_pip_log"
    cd "$KIROCREW_APP_DIR"
    # Frontend already built and staged above; skip rebuild in setup.py.
    # shellcheck disable=SC2086
    KIROCREW_SKIP_FRONTEND=1 "$_venv/bin/pip" install $_pip_binary_only -e "$_pip_target" 2>&1 | tail -20 >> "$_pip_log"
) &
spinner $! "Installing kirocrew and dependencies…"
if wait $!; then
    if "$_venv/bin/python" -c "import aiohttp" 2>/dev/null; then
        ok "Python package installed (isolated venv)"
    else
        die "Package installed but dependencies missing (aiohttp not importable).
     Try manually: $_venv/bin/pip install -e $KIROCREW_APP_DIR"
    fi
    if [ ! -x "$_venv/bin/kirocrew" ]; then
        die "Install incomplete: entry point $_venv/bin/kirocrew missing or not executable."
    fi
    if ! "$_venv/bin/python" -I -c "import kiro_crew" 2>/dev/null; then
        die "Install incomplete: kiro_crew not importable."
    fi
else
    if [ -s "$_pip_log" ]; then
        echo ""
        tail -10 "$_pip_log" | while IFS= read -r _line; do detail "$_line"; done
        echo ""
    fi
    # Under binary-only resolution this pip error means no release pip may
    # install has a wheel this host can run. Its "(from versions: ...)" list
    # cannot separate the causes (wheels for a newer libc or another arch are
    # dropped before the list is built, so they read "none" exactly like a
    # missing or unreachable index), so name the platform, the usual cause and
    # the way out, and say the index is the other possibility.
    if [ -n "$_pip_binary_only" ] && grep -q 'No matching distribution found for' "$_pip_log" 2>/dev/null; then
        _missing="$(grep 'No matching distribution found for' "$_pip_log" \
            | sed 's/.*No matching distribution found for //' | head -n 5 | tr '\n' ' ')"
        _libc="$(getconf GNU_LIBC_VERSION 2>/dev/null || true)"
        die "pip found no prebuilt wheel it may install on this platform ($(uname -s) $(uname -m)${_libc:+, $_libc}) for: ${_missing}
     Kiro Crew installs prebuilt wheels only and never compiles a dependency. Usually this
     means the host is older than the wheels' floor: use a newer Linux (Amazon Linux 2023,
     RHEL/Rocky 8+, Ubuntu 22.04+, Debian 12+) or macOS. It can also mean the package index
     could not be reached or does not carry these releases (see pip's output above). To
     compile on this host instead, install a C/C++ toolchain plus the -dev headers those
     packages need and re-run with KIROCREW_ALLOW_SOURCE_BUILDS=1."
    fi
    die "pip install failed. Check: $_venv/bin/pip --version"
fi
rm -f "$_pip_log"
# The memory index (memory.index.mode) needs the memory-index extra, whose
# usearch wheels need glibc 2.28+ on Linux, so it is never a core dependency.
# Add it from wheels only where this host has them; with none the install goes
# on and recall keeps reading every memory.
# shellcheck disable=SC2086
if (cd "$KIROCREW_APP_DIR" && KIROCREW_SKIP_FRONTEND=1 "$_venv/bin/pip" install --quiet \
        $_pip_binary_only -e ".[memory-index]" >/dev/null 2>&1); then
    ok "Memory index installed (memory-index extra)"
else
    warn "No memory-index wheel for this host; recall keeps reading every memory"
fi
# Venv fully built and born non-group-writable; restore the caller's umask.
umask "$_KC_PREV_UMASK"

# Record install method so `kirocrew update` uses the right rebuild strategy
echo "pip" > "$KIROCREW_APP_DIR/.install-method"
ok "Install method recorded (.install-method=pip)"

# Symlink the kirocrew entry point to ~/.local/bin for PATH access
mkdir -p "$HOME/.local/bin"
ln -sf "$_venv/bin/kirocrew" "$HOME/.local/bin/kirocrew"
ok "Symlinked kirocrew → ~/.local/bin/kirocrew"

# ── Desktop App (macOS only) ──
if [ "$(uname)" = "Darwin" ] && has node && [ -d "$KIROCREW_APP_DIR/electron" ]; then
    printf "\n  Install KiroCrew desktop app to ~/Applications? [Y/n] "
    read -r _install_app < /dev/tty
    case "${_install_app:-Y}" in
        [Yy]*)
            info "Building desktop app…"
            (
                cd "$KIROCREW_APP_DIR/electron"
                npm install --no-audit --no-fund --loglevel=error 2>/dev/null
                npx electron-builder --mac --dir 2>/dev/null
            ) &
            spinner $! "Building Electron app…"
            if wait $!; then
                _app_src="$KIROCREW_APP_DIR/electron/dist/mac-arm64/KiroCrew.app"
                [ ! -d "$_app_src" ] && _app_src="$KIROCREW_APP_DIR/electron/dist/mac/KiroCrew.app"
                if [ -d "$_app_src" ]; then
                    mkdir -p "$HOME/Applications"
                    rm -rf "$HOME/Applications/KiroCrew.app" 2>/dev/null
                    cp -R "$_app_src" "$HOME/Applications/KiroCrew.app"
                    ok "KiroCrew.app installed to ~/Applications"
                    detail "Launch via Spotlight (⌘+Space → KiroCrew) or Finder → ~/Applications"
                else
                    warn "Electron build succeeded but .app not found"
                fi
            else
                warn "Desktop app build failed — you can still use the web dashboard"
            fi
            ;;
        *)
            info "Skipping desktop app"
            detail "Install later: cd $KIROCREW_APP_DIR/electron && npm install && npm run dist"
            ;;
    esac
fi

# ══════════════════════════════════════════════════════════════════════
# Step 4: PATH & Shell Config
# ══════════════════════════════════════════════════════════════════════
step "PATH Configuration"

# The kirocrew entry point is symlinked to ~/.local/bin/kirocrew.
export PATH="$HOME/.local/bin:$KIROCREW_APP_DIR/bin:$PATH"

# Persist to shell rc files
_path_line="export PATH=\"\$HOME/.local/bin:\$PATH\""
_marker="# KiroCrew"

# Also persist KIROCREW_PROJECT_DIR so kirocrew works from any directory
_proj_line="export KIROCREW_PROJECT_DIR=\"$KIROCREW_APP_DIR\""

# Put the installer's three-line block (marker, PATH line, project line) into a
# shell startup file. A block is the exact marker line directly followed by the
# exact PATH line, plus the project line after them; it is replaced where it
# stands. Every other line belongs to the user and is kept, even one that
# mentions the marker or KIROCREW_PROJECT_DIR.
#
# The new content is staged beside the real file, behind any symlink, and renamed
# over it only once complete. A dotfiles link stays a link, the mode and extended
# attributes are kept (cp -a), and a full disk cannot leave a cut-off startup file.
#
# $1 file, $2 PATH line, $3 regex for a project line this installer wrote
# (a whole line with an absolute path, so a command or a path of the user's own
# is kept), $4 project line
_write_rc_block() {
    local rc="$1" _target="$1" _link _new=""
    # -f follows the link, so a link that leads nowhere or to itself is not walked.
    while [ -f "$rc" ] && [ -L "$_target" ]; do
        _link="$(readlink "$_target")"
        case "$_link" in
            /*) _target="$_link" ;;
            *) _target="$(dirname "$_target")/$_link" ;;
        esac
    done
    # Values go through the environment because awk -v expands backslashes.
    # The C locale keeps awk from rejecting bytes that are not valid UTF-8.
    # A hard link to a managed file would be cut by the rename, so it is not edited.
    if [ -f "$_target" ] && [ -w "$_target" ] && [ -z "$(find "$_target" -links +1)" ] \
        && _new="$(mktemp "$_target.XXXXXX" 2>/dev/null)" \
        && cp -a "$_target" "$_new" \
        && LC_ALL=C _KC_MARKER="$_marker" _KC_PATH="$2" _KC_OURS="$3" _KC_PROJ="$4" awk '
        BEGIN {
            marker = ENVIRON["_KC_MARKER"]; path_line = ENVIRON["_KC_PATH"]
            ours = ENVIRON["_KC_OURS"]; proj_line = ENVIRON["_KC_PROJ"]
        }
        function put_block() {
            # A copy right after another adds nothing. One further on may run
            # where the first does not (inside an "if"), so it stays.
            if (!adjacent) { print marker; print path_line; print proj_line }
            placed = adjacent = 1
        }
        held {
            held = 0
            if ($0 == path_line) { put_block(); in_block = 1; next }
            print marker; adjacent = 0
        }
        in_block { in_block = 0; if ($0 ~ ours) next }
        $0 == marker { held = 1; next }
        { print; adjacent = 0 }
        END {
            if (held) print marker
            if (!placed) {
                if (NR) print ""
                put_block()
            }
        }
    ' "$_target" > "$_new"; then
        if cmp -s "$_new" "$_target"; then
            rm -f "$_new"
            ok "Already in $(basename "$rc")"
            return 0
        elif mv -f "$_new" "$_target"; then
            ok "Added to $(basename "$rc")"
            return 0
        fi
    fi
    [ -z "$_new" ] || rm -f "$_new"
    warn "Could not update $rc; it was left unchanged. Add these lines to it yourself:"
    detail "$2"
    detail "$4"
}

export KIROCREW_PROJECT_DIR="$KIROCREW_APP_DIR"

for _rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
    if [ -f "$_rc" ]; then
        _write_rc_block "$_rc" "$_path_line" '^export KIROCREW_PROJECT_DIR="/[^"$`]*"$' "$_proj_line"
    fi
done

# ── Fish shell ──
_fish_config="$HOME/.config/fish/config.fish"
if [ -f "$_fish_config" ] || [ "$(basename "${SHELL:-}")" = "fish" ]; then
    # A failure to create the file is reported by _write_rc_block, not fatal.
    mkdir -p "$HOME/.config/fish" 2>/dev/null || true
    [ -f "$_fish_config" ] || { : > "$_fish_config"; } 2>/dev/null || true
    _write_rc_block "$_fish_config" "fish_add_path -g ~/.local/bin" \
        '^set -gx KIROCREW_PROJECT_DIR[[:blank:]]+/[^;&|()$[:blank:]]*([[:blank:]]+[^#;&|()$[:blank:]][^;&|()$[:blank:]]*)*$' "set -gx KIROCREW_PROJECT_DIR $KIROCREW_APP_DIR"
fi

# Save project dir for kirocrew to find
mkdir -p "$KIROCREW_DATA_DIR"
echo "$KIROCREW_APP_DIR" > "$KIROCREW_DATA_DIR/project_dir"

# Verify kirocrew is accessible
if has kirocrew; then
    ok "kirocrew command available"
elif [ -x "$HOME/.local/bin/kirocrew" ]; then
    ok "kirocrew symlinked to ~/.local/bin/kirocrew"
    detail "You may need to restart your shell for it to be in PATH"
else
    warn "kirocrew not in PATH — restart your shell or run:"
    detail "source ~/.$(basename "$SHELL")rc"
fi

# ══════════════════════════════════════════════════════════════════════
# Step 5: Agent Config
# ══════════════════════════════════════════════════════════════════════
step "Agent Config"

# Install agent config via kirocrew setup
if has kirocrew; then
    _kirocrew=kirocrew
elif [ -x "$HOME/.local/bin/kirocrew" ]; then
    _kirocrew="$HOME/.local/bin/kirocrew"
else
    _kirocrew=""
fi
if [ -n "$_kirocrew" ]; then
    info "Installing agent config…"
    KIROCREW_PROJECT_DIR="$KIROCREW_APP_DIR" "$_kirocrew" setup --agent-only \
        && ok "Agent config installed" \
        || warn "kirocrew setup --agent-only failed (run manually after install)"
    if [ "$WITH_KAS" -eq 1 ]; then
        # The engine this release pins, fetched from the project's CDN and
        # verified against the pin baked into this checkout. The switch is left
        # unset: every KAS spawn runs the engine (acp/kas_route.py).
        # A failed download (offline host, CDN outage) fails the install at the
        # end, after the next steps, so it is never "installed" without the engine.
        info "Downloading the built-in KAS engine (kirocrew kas install)…"
        # Exit 3 is `kas install`'s "this host cannot run the engine"
        # (cli_kas.py HOST_UNSUPPORTED_EXIT): it already printed why, and a
        # retry cannot help, so no retry advice follows it.
        _kas_rc=0
        "$_kirocrew" kas install || _kas_rc=$?
        if [ "$_kas_rc" -eq 0 ]; then
            ok "Built-in KAS engine installed"
        elif [ "$_kas_rc" -eq 3 ]; then
            KAS_HOST_UNSUPPORTED=1
            warn "This host cannot run the built-in KAS engine (see above); Kiro Crew is installed without it."
        else
            KAS_DOWNLOAD_FAILED=1
            warn "Could not download the built-in KAS engine; Kiro Crew is installed without it."
            detail "Retry when online: kirocrew kas install"
        fi
    fi
elif [ "$WITH_KAS" -eq 1 ]; then
    KAS_DOWNLOAD_FAILED=1
    warn "kirocrew not in PATH — the built-in KAS engine was not downloaded."
    detail "After reloading your shell, run: kirocrew kas install"
fi

ok "Run ${CYAN}kirocrew setup${RESET} to configure agent, workspace, and integrations"

# ── Embeddings (optional) ──
info "Optional: local vector memory via Ollama"
detail "Install ollama (https://ollama.com), then: ollama pull qwen3-embedding:0.6b"


# ══════════════════════════════════════════════════════════════════════
# Done!
# ══════════════════════════════════════════════════════════════════════

echo ""
echo ""
echo "  ${GREEN}${BOLD}👻 KiroCrew installed successfully!${RESET}"
echo ""
echo "  ${DIM}────────────────────────────────────────${RESET}"
echo ""
echo "  ${BOLD}Next steps:${RESET}"
echo ""
echo "    ${CYAN}1.${RESET} Reload your shell:"
if [ -n "${KIROCREW_HOME:-}" ]; then
# Absolute: a relative value would resolve against whatever directory a later command runs from.
# CDPATH is cleared because a hit through it makes `cd` echo the directory too.
KIROCREW_DATA_ABS="$(CDPATH=''; cd "$KIROCREW_DATA_DIR" && pwd -P)"
echo "       This install used the data home ${CYAN}${KIROCREW_DATA_ABS}${RESET} (from KIROCREW_HOME)."
echo "       Every kirocrew command needs it set too, or it uses ~/.kiro/crew; add this to your shell profile:"
echo "       ${GREEN}export KIROCREW_HOME=\"${KIROCREW_DATA_ABS}\"${RESET}"
fi
case "$(basename "${SHELL:-}")" in
    fish) echo "       ${GREEN}source ~/.config/fish/config.fish${RESET}" ;;
    bash|zsh) echo "       ${GREEN}source ~/.$(basename "${SHELL}")rc${RESET}" ;;
    *) echo "       ${GREEN}Restart your terminal${RESET}" ;;
esac
echo ""
echo "    ${CYAN}2.${RESET} Set up the default Kiro agent (skip if you selected another ACP backend):"
if [ "$WITH_KAS" -eq 1 ] && [ "$KAS_HOST_UNSUPPORTED" -eq 0 ]; then
if [ "$KAS_DOWNLOAD_FAILED" -eq 1 ]; then
echo "       ${GREEN}kirocrew kas install${RESET}  (the download failed during install; retry it first)"
fi
echo "       ${GREEN}kirocrew kas login${RESET}  (or sign in to Kiro from the dashboard)"
else
echo "       ${GREEN}kirocrew kas install${RESET}  (then kirocrew kas login; a host that cannot run it has no Kiro agent:"
echo "       pick another agent harness in Settings > Agent Harness)"
fi
echo ""
echo "    ${CYAN}3.${RESET} Run the setup wizard:"
echo "       ${GREEN}kirocrew setup${RESET}"
echo ""
echo "    ${CYAN}4.${RESET} Start the dashboard:"
echo "       ${GREEN}kirocrew gateway${RESET}"
echo "       Stop it with ${GREEN}kirocrew stop${RESET}."
echo ""
echo "    ${CYAN}5.${RESET} Open ${CYAN}http://localhost:${KIROCREW_PORT}${RESET} in your browser"
echo ""
# SSH tunnel tip for remote Linux users
if [ "$(uname)" != "Darwin" ]; then
    _hostname=$(hostname -f 2>/dev/null || hostname)
    echo "  ${DIM}────────────────────────────────────────${RESET}"
    echo ""
    echo "  ${BOLD}Remote access:${RESET}"
    echo "    Run this on your ${CYAN}local machine${RESET} to forward the dashboard:"
    echo ""
    echo "    ${GREEN}ssh -N -L ${KIROCREW_PORT}:localhost:${KIROCREW_PORT} $_hostname${RESET}"
    echo ""
    echo "    Then open ${CYAN}http://localhost:${KIROCREW_PORT}${RESET} in your local browser."
    echo ""
fi
echo "  ${DIM}────────────────────────────────────────${RESET}"
echo ""
source_lane_notice
echo ""
case "$(source_checkout_ref)" in
    branch:*)
        echo "  ${DIM}Update anytime:${RESET}  ${GREEN}git pull && bash install.sh${RESET}"
        detail "The dashboard Update (kirocrew update) resets this clone to its origin branch"
        detail "when it is only behind; a clone both ahead and behind is refused, and --force"
        detail "discards its local commits." ;;
    detached:*)
        detail "A detached checkout has no branch to pull: switch to a branch"
        detail "(git switch main) to follow one, or use the one-line install." ;;
esac
echo ""
# Engine guarantee: a checkout prefers the built-in KAS engine, so a failed
# download fails the install. The reason and the retry are printed above.
if [ "$KAS_DOWNLOAD_FAILED" -eq 1 ]; then
    echo "ERROR: the built-in KAS engine is not installed. Retry when online: kirocrew kas install" >&2
    exit 1
fi
