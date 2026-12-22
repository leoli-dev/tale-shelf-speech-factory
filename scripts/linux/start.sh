#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"
require_api
# Keep the API in the foreground so Ctrl+C and systemd signal it directly.
exec "$api" -I -B -X utf8 -u "$root/src" api --local-key "$@"
