#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"
(( $# == 0 )) || fail "用法  status-https.sh"
unset FACTORY_TOKEN
exec "$scripts/launch.sh" --check-only --https
