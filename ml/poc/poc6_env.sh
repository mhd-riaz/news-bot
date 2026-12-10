#!/bin/sh
# Builds POC.6's throwaway environment in ml/artifacts/poc/poc-6/env/ (git ignores it).
# Every package is pinned and hash-checked: the locked packages come from `uv export`,
# and the two extras from poc/poc6-requirements.txt. ml/uv.lock is never changed.
# Usage, from anywhere: sh ml/poc/poc6_env.sh [environment folder]
set -eu
cd "$(dirname "$0")/.."
ENV=${1:-artifacts/poc/poc-6/env}
if [ -e "$ENV" ]; then
    echo "$ENV exists; remove it first" >&2
    exit 1
fi
mkdir -p "$ENV"
uv export --frozen --no-emit-project --format requirements.txt --output-file "$ENV/locked.txt" >/dev/null
uv venv --quiet --python 3.12 "$ENV/venv"
uv pip install --quiet --python "$ENV/venv/bin/python" --require-hashes \
    -r "$ENV/locked.txt" -r poc/poc6-requirements.txt
uv pip install --quiet --python "$ENV/venv/bin/python" --no-deps -e .
"$ENV/venv/bin/python" -c "import importlib.metadata as m; print({p: m.version(p) for p in ('mlxtend', 'en_core_web_sm', 'spacy', 'numpy', 'pandas', 'scipy', 'scikit-learn')})"
