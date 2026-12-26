#!/usr/bin/env bash
# ======================================================================
#  KiroCrew — cloud launcher bootstrap (macOS / Linux)
# ======================================================================
#  Ensures the client prerequisites — Python, the AWS CLI, and the SSM
#  Session Manager plugin — then hands off to the Python launcher wizard
#  (`kirocrew cloud launch`), which provisions + configures an EC2 instance
#  in YOUR OWN AWS account and opens the dashboard.
#
#  This is the thin cold-start bootstrapper: all interesting logic lives in
#  the Python `kiro_crew.cloud` module (testable, cross-platform). It NEVER
#  stores AWS credentials — the aws CLI resolves them from your profile/SSO.
#
#  Usage (from a clone):   bash cloud-install.sh [--size <tier>] [--non-interactive] [--voice]
# ======================================================================
set -euo pipefail

# Isolate the managed venv from any inherited PYTHONPATH/PYTHONHOME. If the
# caller's environment points these at foreign site-packages (e.g. another
# app's interpreter on a different Python version), pip treats those packages
# as already satisfied and silently skips installing our dependencies into the
# venv -- producing a broken install (ImportError: No module named 'aiohttp').
unset PYTHONPATH PYTHONHOME

SIZE=""
NONINTERACTIVE=0
WITH_VOICE=0
# while+shift (not `for arg in "$@"`): the space-separated `--size <tier>`
# form needs to consume the following word, which a for-loop can't do.
while [ $# -gt 0 ]; do
    case "$1" in
        --size) shift; SIZE="${1:-}";;
        --size=*) SIZE="${1#*=}";;
        --non-interactive) NONINTERACTIVE=1;;
        --voice) WITH_VOICE=1;;
        *) ;;
    esac
    shift || true
done

if [ -t 1 ] && command -v tput >/dev/null 2>&1; then
    BOLD=$(tput bold); DIM=$(tput dim); RESET=$(tput sgr0)
    GREEN=$(tput setaf 2); YELLOW=$(tput setaf 3); CYAN=$(tput setaf 6); MAGENTA=$(tput setaf 5)
else
    BOLD="" DIM="" RESET="" GREEN="" YELLOW="" CYAN="" MAGENTA=""
fi
step()  { echo; echo "  ${CYAN}${BOLD}[$1/4]${RESET} ${BOLD}$2${RESET}"; }
ok()    { echo "  ${GREEN}✓${RESET} $1"; }
warn()  { echo "  ${YELLOW}⚠${RESET} $1"; }
info()  { echo "  ${DIM}→${RESET} $1"; }
has()   { command -v "$1" >/dev/null 2>&1; }

OS="$(uname -s)"
ARCH="$(uname -m)"
REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"

# Privilege prefix for package installs: empty when already root (a minimal
# CentOS / container image often has no `sudo` binary, and invoking it would
# abort the installer under `set -e` with command-not-found), empty when sudo
# is simply absent, else `sudo`.
SUDO=""
if [ "$(id -u)" != "0" ] && has sudo; then SUDO="sudo"; fi

# Pinned AWS CLI / SSM plugin versions and their sha256 (packaging/pins).
# shellcheck source=packaging/pins/aws-tools.env
. "$REPO_ROOT/packaging/pins/aws-tools.env"

# fetch_verified <url> <out> <sha256>: download, then keep the file only if its
# sha256 matches. On any failure the file is removed and nothing is installed.
fetch_verified() {
    if ! curl -fsSL "$1" -o "$2"; then
        warn "Download failed: $1"; rm -f "$2"; return 1
    fi
    if has sha256sum; then _got="$(sha256sum "$2" | awk '{print $1}')"
    elif has shasum; then _got="$(shasum -a 256 "$2" | awk '{print $1}')"
    else warn "No sha256sum/shasum available — refusing to install $(basename "$2") unverified"; rm -f "$2"; return 1
    fi
    if [ "$_got" != "$3" ]; then
        warn "Checksum mismatch for $1 — not installing"; rm -f "$2"; return 1
    fi
}

echo
echo "  ${MAGENTA}${BOLD}KiroCrew — run on your own AWS${RESET}"
echo "  ${DIM}Platform: $OS $ARCH${RESET}"

# --- 1. Python -------------------------------------------------------------
step 1 "Python"
PY=""
for c in python3.12 python3.13 python3; do
    if has "$c" && "$c" -c 'import sys; assert sys.version_info>=(3,12)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
    if [ "$OS" = "Darwin" ]; then
        info "Installing the Xcode command-line tools (provides python3)…"
        xcode-select --install 2>/dev/null || true
        warn "Finish the Xcode CLT install if prompted, then re-run this script."
    elif has apt-get; then $SUDO apt-get update -qq && $SUDO apt-get install -y python3 python3-venv python3-pip
    elif has dnf; then $SUDO dnf install -y python3.12 python3.12-pip 2>/dev/null || $SUDO dnf install -y python3 python3-pip
    elif has yum; then $SUDO yum install -y python3 python3-pip
    elif has brew; then brew install python@3.12
    fi
    # Re-probe with the same >=3.12 gate as above -- a bare existence check would
    # wrongly latch onto a distro's default python3 (RHEL/CentOS 7 = 3.6,
    # Amazon Linux 2023 = 3.9, Ubuntu 22.04 = 3.10), which then fails later at
    # pip/venv.
    for c in python3.12 python3.13 python3; do
        if has "$c" && "$c" -c 'import sys; assert sys.version_info>=(3,12)' 2>/dev/null; then PY="$c"; break; fi
    done
fi
# Last resort before giving up: this script runs from a clone, so the repo's own
# bootstrap is available and already knows how to provision 3.12 via mise's
# python-build-standalone builds and record the interpreter it chose. Without
# this, a distro whose archive tops out below 3.12 (Ubuntu 22.04 -> 3.10) exits
# here, where the >= 3.10 floor had accepted the distro's python3.
# True only when a version manager is ALREADY on this host. ensure-python.sh will
# otherwise install mise by piping a remote script into sh, and this fallback runs
# without the user having asked for it -- so it must not be able to reach that.
_has_provisioner() {
    command -v mise >/dev/null 2>&1 || [ -x "$HOME/.local/bin/mise" ]
}
if [ -z "$PY" ] && [ -f "$REPO_ROOT/ensure-python.sh" ] && _has_provisioner; then
    info "No system Python 3.12+; provisioning one via ensure-python.sh…"
    bash "$REPO_ROOT/ensure-python.sh" >/dev/null 2>&1 || true
    _recorded="$(cat "${KIROCREW_HOME:-$HOME/.kiro/crew}/python-bin" 2>/dev/null || true)"
    if [ -n "$_recorded" ] && [ -x "$_recorded" ] \
        && "$_recorded" -c 'import sys; assert sys.version_info>=(3,12)' 2>/dev/null; then
        PY="$_recorded"
    fi
fi
if [ -z "$PY" ]; then
    warn "Python 3.12+ is required and this host has none."
    info "Install Python 3.12+, or install mise (https://mise.jdx.dev/installing-mise.html)"
    info "and re-run — this script will then provision Python 3.12 through it."
    exit 1
fi
ok "$($PY --version 2>&1)"

# --- 2. AWS CLI ------------------------------------------------------------
step 2 "AWS CLI"
if has aws; then
    ok "$(aws --version 2>&1 | head -1)"
else
    info "Installing the AWS CLI v2…"
    tmp="$(mktemp -d)"
    if [ "$OS" = "Darwin" ]; then
        fetch_verified "https://awscli.amazonaws.com/AWSCLIV2-${AWSCLI_VERSION}.pkg" "$tmp/awscli.pkg" "$AWSCLI_SHA256_MACOS_PKG" \
            && sudo installer -pkg "$tmp/awscli.pkg" -target / && ok "aws CLI installed" || warn "aws CLI install failed — see https://aws.amazon.com/cli/"
    else
        case "$ARCH" in
            aarch64|arm64) url="https://awscli.amazonaws.com/awscli-exe-linux-aarch64-${AWSCLI_VERSION}.zip"; sha="$AWSCLI_SHA256_LINUX_AARCH64";;
            *) url="https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${AWSCLI_VERSION}.zip"; sha="$AWSCLI_SHA256_LINUX_X86_64";;
        esac
        fetch_verified "$url" "$tmp/awscliv2.zip" "$sha" && (cd "$tmp" && unzip -q awscliv2.zip && sudo ./aws/install --update) \
            && ok "aws CLI installed" || warn "aws CLI install failed — see https://aws.amazon.com/cli/"
    fi
    rm -rf "$tmp"
fi

# --- 3. SSM Session Manager plugin ----------------------------------------
step 3 "SSM Session Manager plugin"
mac_plugin=/usr/local/bin/session-manager-plugin
if has session-manager-plugin; then
    ok "session-manager-plugin found"
elif [ "$OS" = "Darwin" ] && [ -f "$mac_plugin" ] && [ -x "$mac_plugin" ] && ! [ -L "$mac_plugin" ]; then
    # Never install over a copy this shell's PATH does not reach, and never call it
    # ready: only the launcher checks who can change it.
    info "Found $mac_plugin (not on this shell's PATH); the launcher checks it before use"
else
    info "Installing the SSM Session Manager plugin…"
    tmp="$(mktemp -d)"
    ssm_base="https://session-manager-downloads.s3.amazonaws.com/plugin/${SSM_PLUGIN_VERSION}"
    if [ "$OS" = "Darwin" ]; then
        # Pick the package by CPU arch up front — Intel Macs must not fetch the
        # arm64 build (a valid download of the wrong architecture).
        case "$ARCH" in
            aarch64|arm64) mac_url="$ssm_base/mac_arm64/session-manager-plugin.pkg"; sha="$SSM_SHA256_MAC_ARM64";;
            *)             mac_url="$ssm_base/mac/session-manager-plugin.pkg"; sha="$SSM_SHA256_MAC";;
        esac
        # The pkg installs under /usr/local/sessionmanagerplugin and puts nothing
        # on PATH, so add a root-owned copy in /usr/local/bin: the gateway can refuse
        # a link there. The copy comes from the verified package, never from that tree,
        # which another account may write. Only a link to the pkg's own binary is
        # replaced, by rename(2) from a fresh folder in root's home: a failed copy leaves
        # that link working, and `mv` would follow a link to a folder.
        if fetch_verified "$mac_url" "$tmp/ssm.pkg" "$sha" \
            && pkgutil --expand-full "$tmp/ssm.pkg" "$tmp/x" \
            && sudo installer -pkg "$tmp/ssm.pkg" -target / 2>/dev/null \
            && { [ -d /usr/local/bin ] || sudo mkdir -p -m 755 /usr/local/bin; }; then
            mac_src="$(find "$tmp/x" -type f -name session-manager-plugin)"
            if { [ -e "$mac_plugin" ] || [ -L "$mac_plugin" ]; } \
                && ! [ "$mac_plugin" -ef /usr/local/sessionmanagerplugin/bin/session-manager-plugin ]; then
                warn "$mac_plugin already exists: move it away, then run this again"
            else
                stage="$(sudo mktemp -d /var/root/ssm.XXXXXX)" \
                    && sudo install -o root -g wheel -m 755 "$mac_src" "$stage/p" \
                    && sudo /usr/bin/perl -e 'rename(shift, shift) or die "rename failed: $!\n"' \
                        "$stage/p" "$mac_plugin" || true
                [ -z "$stage" ] || sudo rm -rf "$stage"
            fi
        fi
        if has session-manager-plugin; then ok "session-manager-plugin installed"
        elif [ -f "$mac_plugin" ] && [ -x "$mac_plugin" ] && ! [ -L "$mac_plugin" ]; then info "Put the plugin at $mac_plugin (not on this shell's PATH); the launcher checks it before use"
        else warn "SSM plugin install failed (needed to connect)"; fi
    elif has dnf || has rpm; then
        case "$ARCH" in aarch64|arm64) url="$ssm_base/linux_arm64/session-manager-plugin.rpm"; sha="$SSM_SHA256_LINUX_ARM64_RPM";; *) url="$ssm_base/linux_64bit/session-manager-plugin.rpm"; sha="$SSM_SHA256_LINUX_64BIT_RPM";; esac
        # Explicit if/elif (not a mixed &&/|| chain, which can latch a success
        # message onto a partial failure). Verify the binary landed at the end.
        if fetch_verified "$url" "$tmp/ssm.rpm" "$sha"; then
            if has dnf; then sudo dnf install -y "$tmp/ssm.rpm" 2>/dev/null || true
            else sudo rpm -i "$tmp/ssm.rpm" 2>/dev/null || true; fi
        fi
        if has session-manager-plugin; then ok "session-manager-plugin installed"; else warn "SSM plugin install failed"; fi
    elif has apt-get || has dpkg; then
        case "$ARCH" in aarch64|arm64) url="$ssm_base/ubuntu_arm64/session-manager-plugin.deb"; sha="$SSM_SHA256_UBUNTU_ARM64_DEB";; *) url="$ssm_base/ubuntu_64bit/session-manager-plugin.deb"; sha="$SSM_SHA256_UBUNTU_64BIT_DEB";; esac
        if fetch_verified "$url" "$tmp/ssm.deb" "$sha"; then sudo dpkg -i "$tmp/ssm.deb" 2>/dev/null || true; fi
        if has session-manager-plugin; then ok "session-manager-plugin installed"; else warn "SSM plugin install failed"; fi
    else
        warn "Could not auto-install the SSM plugin — see AWS docs; connect will still print the URL."
    fi
    rm -rf "$tmp"
fi

# --- 4. KiroCrew client + launch ------------------------------------------
step 4 "KiroCrew client"
info "Installing the KiroCrew client (pip, editable)…"
_venv="$REPO_ROOT/.venv"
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
# Same requires-python reuse rule as install.sh and setup.sh: an existing venv
# built on a pre-3.12 interpreter cannot host the package, and the pip install
# below would be refused outright, so rebuild instead of reusing.
if [ -x "$_venv/bin/python" ] \
    && ! "$_venv/bin/python" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>/dev/null; then
    warn "Existing venv predates the Python 3.12 floor — recreating it"
    rm -rf "$_venv"
fi
[ -x "$_venv/bin/python" ] || "$PY" -m venv "$_venv"
"$_venv/bin/pip" install --upgrade pip -q 2>/dev/null || true
_pip_target="$REPO_ROOT"
if [ "$WITH_VOICE" -eq 1 ]; then
    _pip_target="${REPO_ROOT}[voice]"
    info "Including voice extras (.[voice])"
fi
KIROCREW_SKIP_FRONTEND=1 "$_venv/bin/pip" install -e "$_pip_target" -q && ok "Kiro Crew client installed" || { warn "pip install failed"; exit 1; }
umask "$_KC_PREV_UMASK"
mkdir -p "$HOME/.local/bin"
ln -sf "$_venv/bin/kirocrew" "$HOME/.local/bin/kirocrew"
KC="$_venv/bin/kirocrew"

# Confirm AWS is configured before launching.
if ! aws sts get-caller-identity >/dev/null 2>&1; then
    warn "AWS credentials aren't configured yet."
    info "Run one of:  ${CYAN}aws configure sso${RESET}  (recommended)  or  ${CYAN}aws configure${RESET}"
    info "Then launch:  ${CYAN}kirocrew cloud launch${RESET}"
    exit 0
fi
ok "AWS credentials resolve."

if [ "$NONINTERACTIVE" -eq 1 ]; then
    info "Prerequisites ready. Launch when you're set:  ${CYAN}kirocrew cloud launch${RESET}"
    exit 0
fi

echo
echo "  ${CYAN}Launching KiroCrew on AWS…${RESET}"
if [ -n "$SIZE" ]; then "$KC" cloud launch --size "$SIZE"; else "$KC" cloud launch; fi
