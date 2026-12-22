#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.bash"

require_api
cd -- "$root"
unset FACTORY_TOKEN
for script in scripts/linux/*.sh scripts/linux/*.bash; do bash -n "$script"; done
"$runtime/api/bin/ruff" check .
"$runtime/api/bin/ruff" format --check .
"$api" -E -s -B -X utf8 -m pytest tests -q --tb=short
"$api" -E -s -B -X utf8 tests/stress.py
"$api" -E -s -B -X utf8 -S kit/smoke.py
if [[ -x "$runtime/https/bin/python" ]]; then
    "$runtime/https/bin/python" -I -B -X utf8 tests/https_smoke.py
fi
