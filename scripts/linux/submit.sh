#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"
require_api
exec "$api" -I -B -X utf8 -u "$scripts/client.py" submit "$@"
