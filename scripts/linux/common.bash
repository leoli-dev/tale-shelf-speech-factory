# shellcheck shell=bash
# Shared by the Bash entry points. Never evaluate the repository's .env.
set -euo pipefail
umask 077
unset CDPATH
scripts=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
root=$(cd -P -- "$scripts/../.." && pwd)
runtime="$root/.runtime"
api="$runtime/api/bin/python"

fail() {
    printf 'Factory: %s\n' "$*" >&2
    exit 1
}

require_api() {
    [[ -x "$api" ]] || fail "Run ./scripts/linux/setup.sh --profile api first."
}

configure_uv() {
    # Match the Windows installer's isolation. Leave HTTPS proxies available for downloads.
    local name
    for name in "${!UV_@}" "${!PIP_@}" "${!PYTHON@}" \
        VIRTUAL_ENV CONDA_PREFIX FACTORY_TOKEN HF_TOKEN GITHUB_TOKEN GH_TOKEN; do
        unset "$name"
    done
    export UV_PYTHON_INSTALL_DIR="$runtime/python" UV_PYTHON_BIN_DIR="$runtime/bin"
    export UV_TOOL_DIR="$runtime/tools" UV_TOOL_BIN_DIR="$runtime/bin"
    export UV_PROJECT_ENVIRONMENT="$runtime/api" UV_CACHE_DIR="$runtime/cache/uv"
    export UV_MANAGED_PYTHON=1 UV_NO_CONFIG=1 UV_LINK_MODE=copy
    export UV_HTTP_TIMEOUT=600 UV_NO_PROGRESS=1 PYTHONNOUSERSITE=1 PYTHONUTF8=1
}

parse_profile() {
    case "$1" in
        api|qwen|cosy|breeze|both) printf '%s\n' "$1" ;;
        *) fail "Expected --profile api|qwen|cosy|breeze|both." ;;
    esac
}
