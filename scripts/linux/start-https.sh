#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"
(( $# == 0 )) || fail "用法  start-https.sh （在 .env 中配置网关）"
unset FACTORY_TOKEN FACTORY_SESSION_GATEWAY
python="$runtime/https/bin/python"
[[ -x "$python" && -f "$root/data/.secrets/https/server.pem" ]] ||
    fail "Configure .env and run ./scripts/linux/https.sh first."
exec "$python" -I -B -X utf8 -u "$root/src" https
