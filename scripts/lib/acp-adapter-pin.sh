# shellcheck shell=sh
# Shared by install.sh, setup.sh and minimal_install.sh: the npm spec
# (`<name>@<exact version>`) for the optional claude-agent-acp backend.
#
# The version lives in packaging/acp-adapters/package.json so Dependabot can
# bump it; this helper only reads it, with node or, when node is absent (the
# npm-not-found hints), with shell builtins alone. Sourced (setup.sh is itself
# sourced by bash or zsh), so POSIX sh only.
#
# Usage: acp_adapter_spec <repo-root>
# Prints the spec, or nothing (exit 1) when the pinned version cannot be read.
# Callers then skip the install instead of falling back to an unpinned one.

ACP_NPM_PKG="@agentclientprotocol/claude-agent-acp"

acp_adapter_spec() {
    _acp_pkg_json="$1/packaging/acp-adapters/package.json"
    [ -f "$_acp_pkg_json" ] || return 1
    if command -v node >/dev/null 2>&1; then
        _acp_ver="$(ACP_PKG_JSON="$_acp_pkg_json" ACP_PKG_NAME="$ACP_NPM_PKG" node -p \
            'require(process.env.ACP_PKG_JSON).dependencies[process.env.ACP_PKG_NAME] || ""' \
            2>/dev/null)" || return 1
    else
        # The first `"<name>":` key. A JSON string escapes its quotes, so the
        # description's prose never matches.
        _acp_key="\"$ACP_NPM_PKG\":"
        _acp_ver=""
        while IFS= read -r _acp_line || [ -n "$_acp_line" ]; do
            case "$_acp_line" in
                *"$_acp_key"*)
                    _acp_ver=${_acp_line#*"$_acp_key"}
                    _acp_ver=${_acp_ver#*\"}
                    _acp_ver=${_acp_ver%%\"*}
                    break
                    ;;
            esac
        done <"$_acp_pkg_json"
    fi
    # Exact x.y.z only. A range, a tag or an empty value is refused.
    case "$_acp_ver" in
        ''|*[!0-9.]*) return 1 ;;
    esac
    printf '%s@%s\n' "$ACP_NPM_PKG" "$_acp_ver"
}
