#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"

profile=both
uv="$runtime/bin/uv"
offline=0
check=0
while (($#)); do
    case "$1" in
        --profile) profile=$(parse_profile "${2:-}"); shift ;;
        --profile=*) profile=$(parse_profile "${1#*=}") ;;
        --offline) offline=1 ;;
        --check-only) check=1; offline=1 ;;
        -h|--help)
            echo "用法  setup.sh [--profile both|qwen|cosy|breeze|api] [--offline] [--check-only]"
            exit 0 ;;
        *) fail "不支持的安装参数 $1，请查看 --help。" ;;
    esac
    shift
done
[[ $(uname -sm) == "Linux x86_64" ]] || fail "This installer requires Linux x86-64."
getconf GNU_LIBC_VERSION >/dev/null 2>&1 || fail "Use a glibc-based Linux distribution."
[[ ! -e "$runtime/bin/uv.exe" && ! -e "$runtime/api/Scripts/python.exe" ]] ||
    fail "Found a Windows runtime. Use a separate checkout for Linux."

cd -- "$root"
configure_uv
export UV_OFFLINE=$offline
archive="$runtime/cache/uv-bootstrap.tar.gz"
url=https://github.com/astral-sh/uv/releases/download/0.11.17/uv-x86_64-unknown-linux-gnu.tar.gz
archive_sha=0017ccecaeb4d431d7f93b583ebff0c5c38e00eb734fcf13d05f72ca419125fe
uv_sha=8ac91b3913a96c6d98d65b2fc6996064c85d0dc42a626977d337046be796c75d

verified() {
    [[ -f $1 && $(sha256sum < "$1") == "$2  -" ]]
}

if (( ! check )); then
    mkdir -p -- "$runtime/bin" "$runtime/python" "$runtime/cache/tmp"
    if ! verified "$uv" "$uv_sha" || [[ ! -x "$uv" ]]; then
        stage=$(mktemp -d "$runtime/cache/tmp/uv.XXXXXXXX")
        trap 'rm -f -- "$stage/archive" "$stage/uv"; rmdir -- "$stage"' EXIT
        if ! verified "$archive" "$archive_sha"; then
            (( ! offline )) || fail "Offline mode needs a verified uv binary or cached archive."
            echo "Downloading uv 0.11.17 from astral-sh/uv"
            curl --disable --fail --location --show-error --silent --proto '=https' --retry 3 \
                --output "$stage/archive" "$url"
            verified "$stage/archive" "$archive_sha" || fail "uv archive SHA-256 mismatch."
            mv -f -- "$stage/archive" "$archive"
        fi
        tar -xOzf "$archive" uv-x86_64-unknown-linux-gnu/uv > "$stage/uv"
        verified "$stage/uv" "$uv_sha" || fail "uv executable SHA-256 mismatch."
        chmod 700 "$stage/uv"
        mv -f -- "$stage/uv" "$uv"
        rmdir -- "$stage"
        trap - EXIT
    fi
fi
verified "$uv" "$uv_sha" && [[ -x "$uv" ]] || fail "Missing or damaged .runtime/bin/uv."

if (( ! check )); then
    versions=(3.13.13)
    if [[ $profile != api ]]; then versions+=(3.11.15); fi
    if [[ $profile == cosy || $profile == both ]]; then versions+=(3.10.20); fi
    "$uv" python install "${versions[@]}" --no-bin --no-registry
    "$uv" sync --frozen --python 3.13.13
fi
require_api
args=(--profile "$profile")
if (( offline )); then args+=(--offline); fi
if (( check )); then args+=(--check-only); fi
exec "$api" -I -B -X utf8 -u "$root/setup/install.py" "${args[@]}"
