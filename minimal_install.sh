#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# Kiro Crew — Minimal OSS Quickstart (contributor / from-source layout)
#
# Builds Kiro Crew from a local clone using only public tooling: python3 + pip
# (backend) and npm + vite (frontend). No Brazil, no Builder Toolbox, no
# internal registries.
#
# This is NOT the end-user install: the result follows the clone's branch, and
# `main` is the Nightly lane (dev builds ahead of Stable). For Stable on a laptop
# or server, use the signed wheel:
#   curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
#
# Run from inside a cloned repo:
#   git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git
#   cd KiroCrew  # brand-ok: the directory git clone creates
#   bash minimal_install.sh
#
# Prerequisites: Python 3.12+, Node.js 22.12+ (24 LTS recommended), npm, git
# Optional:
#   --voice    also install voice extras (pip install -e .[voice])
#   ollama     for local vector memory (see step "Embeddings" below)
# ──────────────────────────────────────────────────────────────────────
set -euo pipefail

# Isolate the managed venv from any inherited PYTHONPATH/PYTHONHOME. If the
# caller's environment points these at foreign site-packages (e.g. another
# app's interpreter on a different Python version), pip treats those packages
# as already satisfied and silently skips installing our dependencies into the
# venv -- producing a broken install (ImportError: No module named 'aiohttp').
unset PYTHONPATH PYTHONHOME

# ── Parse arguments ──
WITH_VOICE=0
for _arg in "$@"; do
    case "$_arg" in
        --voice) WITH_VOICE=1 ;;
        *) echo "ERROR: unknown argument '$_arg'" >&2; exit 1 ;;
    esac
done

# Repo root = directory containing this script.
REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO_DIR"
# ACP_NPM_PKG and acp_adapter_spec (the exact pinned version).
# shellcheck source=scripts/lib/acp-adapter-pin.sh
. "$REPO_DIR/scripts/lib/acp-adapter-pin.sh"
# shellcheck source=scripts/lib/venv-with-pip.sh
. "$REPO_DIR/scripts/lib/venv-with-pip.sh"

has() { command -v "$1" >/dev/null 2>&1; }
die() { echo "ERROR: $1" >&2; exit 1; }

# ── Preflight checks ──
has git || die "git not found"

_py=""
for c in python3.12 python3.13 python3; do
    if has "$c" && "$c" -c "import sys; assert sys.version_info >= (3,12)" 2>/dev/null; then
        _py="$c"; break
    fi
done
[ -n "$_py" ] || die "Python 3.12+ not found. Install Python 3.12 or newer and re-run."

has node || die "Node.js not found. Install Node.js 22.12+ (24 LTS recommended, https://nodejs.org) and re-run."
has npm  || die "npm not found. Install Node.js 22.12+ (24 LTS recommended, https://nodejs.org) and re-run."

echo "👻 KiroCrew — minimal install"
echo "  Repo:    $REPO_DIR"
echo "  Python:  $("$_py" --version 2>&1)"
echo "  Node:    $(node --version)"
echo ""

# ── 1. Frontend build (npm + vite) ──
# Vite emits to website/dist; setup.py copies src/kiro_crew/static/dist into
# the package at install time, so we stage the build there first.
if [ -d "$REPO_DIR/website" ]; then
    echo "→ Building frontend (website/)…"
    (
        cd "$REPO_DIR/website"
        if [ -f package-lock.json ]; then
            npm ci --no-audit --no-fund --loglevel=error
        else
            npm install --no-audit --no-fund --loglevel=error
        fi
        npm run build
    ) || die "Frontend build failed. Fix the npm/vite error above and re-run."
    # Stage built assets where setup.py expects them.
    _dist_src="$REPO_DIR/website/dist"
    _dist_dst="$REPO_DIR/src/kiro_crew/static/dist"
    if [ -d "$_dist_src" ]; then
        rm -rf "$_dist_dst"
        mkdir -p "$(dirname "$_dist_dst")"
        cp -R "$_dist_src" "$_dist_dst"
        echo "✓ Frontend built and staged → src/kiro_crew/static/dist"
    else
        echo "⚠ website/dist not found after build — dashboard assets may be missing"
    fi
else
    echo "⚠ website/ not found — skipping frontend build"
fi
echo ""

# ── 2. Python venv + package install (pip) ──
_venv="$REPO_DIR/.venv"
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
    echo "  ↳ existing venv is group/world-writable — recreating it"
    rm -rf "$_venv"
fi
# Same requires-python reuse rule as the other installers: an existing venv built
# on a pre-3.12 interpreter cannot host the package, and the `pip install -e .`
# below would be refused outright with "Requires-Python >=3.12", so rebuild it.
if [ -x "$_venv/bin/python" ] \
    && ! "$_venv/bin/python" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>/dev/null; then
    echo "  ↳ existing venv predates the Python 3.12 floor — recreating it"
    rm -rf "$_venv"
fi
if [ ! -d "$_venv" ] || [ ! -x "$_venv/bin/python" ]; then
    echo "→ Creating virtual environment…"
fi
venv_with_pip "$_py" "$_venv" || die "Failed to set up the virtual environment at $_venv (see above)"

echo "→ Installing kirocrew (pip)…"
"$_venv/bin/pip" install --upgrade pip setuptools wheel -q \
    || die "Failed to upgrade pip/setuptools/wheel"

# Frontend is already built and staged above; tell setup.py not to rebuild it.
if [ "$WITH_VOICE" -eq 1 ]; then
    echo "  (including voice extras)"
    KIROCREW_SKIP_FRONTEND=1 "$_venv/bin/pip" install -e "$REPO_DIR"'[voice]' \
        || die "pip install failed"
else
    KIROCREW_SKIP_FRONTEND=1 "$_venv/bin/pip" install -e "$REPO_DIR" \
        || die "pip install failed"
fi

"$_venv/bin/python" -c "import aiohttp" 2>/dev/null \
    || die "Install succeeded but aiohttp not importable — dependencies missing"
echo "✓ Python package installed"
umask "$_KC_PREV_UMASK"
# Every KAS spawn runs the built-in KAS engine (acp/kas_route.py), so the
# install never ends without it. `--if-in-use` exits 0 on a host that cannot run it.
# A failure is recorded here and fails the install at the very end, after the
# remaining steps, so the retry is the only thing left to do.
_kas_failed=0
echo "→ Installing the built-in KAS engine (kirocrew kas install)…"
"$_venv/bin/kirocrew" kas install --if-in-use || _kas_failed=1
# A host the engine cannot run on (an old glibc, an OS or CPU with no published
# build) has no Kiro agent, so the next steps name another harness instead.
_kas_host_unsupported=0
if [ -n "$("$_venv/bin/python" -c 'from kiro_crew.agent_sdk.kas_bundle import host_unsupported_reason; print(host_unsupported_reason())' 2>/dev/null)" ]; then
    _kas_host_unsupported=1
fi
echo ""

# ── 3. Optional alternate agent backend (claude-agent-acp) ──
# A fresh configuration defaults to Kiro Crew's own KAS engine. This adapter is
# available only after the user selects it with agent.acp_backend.
echo "→ Checking optional agent backend (claude-agent-acp)…"
if has claude-agent-acp; then
    echo "✓ claude-agent-acp already on PATH"
elif has npm; then
    if ! ACP_NPM_SPEC="$(acp_adapter_spec "$REPO_DIR")"; then
        echo "⚠ Could not read the pinned $ACP_NPM_PKG version (packaging/acp-adapters/package.json) — skipping"
    else
        echo "  Installing $ACP_NPM_SPEC via npm…"
        npm install -g "$ACP_NPM_SPEC" >/dev/null 2>&1 \
            && echo "✓ claude-agent-acp installed" \
            || echo "⚠ npm i -g $ACP_NPM_SPEC failed — install it manually before running"
    fi
else
    echo "⚠ npm not found — install the agent backend later:"
    echo "    npm i -g $(acp_adapter_spec "$REPO_DIR" || printf '%s@<version>' "$ACP_NPM_PKG")"
fi
if [ "$_kas_host_unsupported" -eq 1 ]; then
    echo "⚠ This host cannot run the built-in KAS engine, so it has no Kiro agent."
    echo "  Pick another agent harness in Settings > Agent Harness."
else
    echo "  The default Kiro agent runs the built-in KAS engine; sign in once with: kirocrew kas login"
fi
echo ""

# ── 4. Symlink CLI (no shell rc modification) ──
mkdir -p "$HOME/.local/bin"
ln -sf "$_venv/bin/kirocrew" "$HOME/.local/bin/kirocrew"
echo "✓ Symlinked kirocrew → ~/.local/bin/kirocrew"
echo ""

# ── Done ──
echo "👻 KiroCrew installed!"
echo ""
echo "  Next steps:"
if [ "$_kas_host_unsupported" -eq 1 ]; then
echo "    1. Agent: this host has no Kiro agent; pick another agent harness"
echo "              in Settings > Agent Harness"
else
echo "    1. Default agent: $HOME/.local/bin/kirocrew kas login"
fi
echo "       (or sign in from the dashboard; skip this if you selected another ACP backend)"
echo "    2. Run setup:    $HOME/.local/bin/kirocrew setup"
echo "    3. Start it:     $HOME/.local/bin/kirocrew gateway"
echo "       (or add ~/.local/bin to PATH and just run: kirocrew gateway)"
echo ""
echo "  Optional — local vector memory (embeddings):"
echo "    Install ollama (https://ollama.com), then:"
echo "      ollama pull qwen3-embedding:0.6b"
echo ""
if [ "$_kas_failed" -eq 1 ]; then
    die "the built-in KAS engine is not installed. Retry when online: $HOME/.local/bin/kirocrew kas install"
fi
