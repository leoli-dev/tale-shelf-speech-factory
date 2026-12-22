#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"

configure_uv
case "${1:-}" in
    --offline) export UV_OFFLINE=1; shift ;;
    -h|--help) echo "用法  https.sh [--offline]"; exit 0 ;;
esac
(( $# == 0 )) || fail "用法  https.sh [--offline]"
require_api
cd -- "$root"
"$api" -I -S -B -X utf8 "$root/src/taleshelf_factory/config.py" --https >/dev/null
"$scripts/setup.sh" --profile api --check-only
uv="$runtime/bin/uv"
python="$runtime/https/bin/python"
"$uv" venv --no-project --allow-existing --no-python-downloads --python 3.13.13 "$runtime/https"
"$uv" pip sync --python "$python" --only-binary :all: --require-hashes --strict "$root/setup/https.txt"
"$uv" pip check --python "$python"
exec "$python" -I -B -X utf8 "$root/src" certificates
