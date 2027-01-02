# shellcheck shell=sh
# Shared by install.sh, setup.sh, minimal_install.sh, cloud-install.sh and the
# Makefile's backend target: a venv that has bin/pip, which all of them run next.
#
# Debian and Ubuntu ship python3 without ensurepip, which is in the separate
# python3.X-venv package. `python3 -m venv` there writes bin/python and then
# fails, so the directory left behind looks like a venv but has no pip. An
# interrupted `-m venv` leaves the same thing, and `uv venv` makes healthy venvs
# without pip. pip is therefore added in place: the venv is never deleted.
#
# Sourced by sh, bash and zsh, so POSIX sh only.
#
# Usage: venv_with_pip <python> <venv-dir>
# Creates the venv when it has no bin/python and adds pip when it has no
# bin/pip. On failure, prints what to do to stderr and returns 1.

venv_with_pip() {
    if [ ! -x "$2/bin/python" ]; then
        "$1" -m venv "$2" || { _venv_pip_remedy "$1" "$2"; return 1; }
    fi
    [ -x "$2/bin/pip" ] && return 0
    echo "  → $2 has no pip; adding it" >&2
    # --default-pip: without it ensurepip writes only pip3 and pip3.X. It does
    # nothing when the pip module is there and only bin/pip is missing, which is
    # what an `-m venv` interrupted late leaves, so that pip reinstalls itself.
    if "$2/bin/python" -m ensurepip --upgrade --default-pip >/dev/null; then
        [ -x "$2/bin/pip" ] \
            || "$2/bin/python" -m pip install --force-reinstall --no-deps pip >/dev/null
        [ -x "$2/bin/pip" ] && return 0
    fi
    _venv_pip_remedy "$2/bin/python" "$2"
    return 1
}

_venv_pip_remedy() {
    if command -v apt-get >/dev/null 2>&1 && ! "$1" -c 'import ensurepip' >/dev/null 2>&1; then
        echo "  Install the missing package, then re-run:" >&2
        echo "    sudo apt-get install -y $("$1" -c 'import sys; print("python%d.%d-venv" % sys.version_info[:2])')" >&2
    else
        echo "  Could not set up pip in $2 (any error is above). If a re-run" >&2
        echo "  fails the same way, move that directory aside and run again." >&2
    fi
}
