#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd -- "$repo_dir"

if [[ ! -x .venv/bin/python ]]; then
    "${BOND_SETUP_PYTHON:-python3}" -m venv .venv
fi

.venv/bin/python -I - <<'PY'
import sys

if sys.version_info < (3, 11):
    raise SystemExit("项目需要 Python 3.11 或更高版本")
PY

.venv/bin/python -I -m pip --require-virtualenv --disable-pip-version-check --no-cache-dir install -r requirements.txt
.venv/bin/python -I -m pip --require-virtualenv --disable-pip-version-check check
