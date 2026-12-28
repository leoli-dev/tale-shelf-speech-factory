#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"

profile=both
while (($#)); do
    case "$1" in
        --profile) profile=$(parse_profile "${2:-}"); shift ;;
        --profile=*) profile=$(parse_profile "${1#*=}") ;;
        -h|--help) echo "用法  doctor.sh [--profile both|qwen|cosy|breeze|api]"; exit 0 ;;
        *) fail "不支持的自检参数 $1，请查看 --help。" ;;
    esac
    shift
done
configure_uv
"$scripts/setup.sh" --profile "$profile" --check-only
exec "$api" -I -B -X utf8 -u "$root/setup/doctor.py" "$profile"
