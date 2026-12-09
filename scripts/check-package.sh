#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/refresh_dependency_fixtures.py
unset PYTHONPATH UV_NO_SYNC
python3 scripts/owner_legal.py source "$PWD"
sync_options=()
run_options=()
export_options=()
fixture_wheels=()
case "${1:-}" in
  '') uv lock --check ;;
  --fixtures)
    fixture_paths=$(python3 scripts/verify_dependency_fixtures.py "$PWD")
    mapfile -t fixture_wheels <<< "$fixture_paths"
    run_options=(--no-sync)
    sync_options+=(--no-install-package auth-service)
    export_options+=(--no-emit-package auth-service)
    sync_options+=(--no-install-package controlplane-api)
    export_options+=(--no-emit-package controlplane-api)
    sync_options+=(--no-install-package controlplane-core)
    export_options+=(--no-emit-package controlplane-core)
    sync_options+=(--no-install-package controlplane-db)
    export_options+=(--no-emit-package controlplane-db)
    sync_options+=(--no-install-package controlplane-events)
    export_options+=(--no-emit-package controlplane-events)
    sync_options+=(--no-install-package controlplane-identity)
    export_options+=(--no-emit-package controlplane-identity)
    sync_options+=(--no-install-package controlplane-tenancy)
    export_options+=(--no-emit-package controlplane-tenancy)
    sync_options+=(--no-install-package operator-ban-store)
    export_options+=(--no-emit-package operator-ban-store)
    sync_options+=(--no-install-package spanopticon-models)
    export_options+=(--no-emit-package spanopticon-models)
    ;;
  *) echo 'Usage: bash scripts/check-package.sh [--fixtures]' >&2; exit 2 ;;
esac
if (( $# > 1 )); then echo 'Unexpected arguments' >&2; exit 2; fi
uv sync --frozen --python 3.13 "${sync_options[@]}"
if (( ${#fixture_wheels[@]} )); then
  uv pip install --no-config --python .venv/bin/python --no-deps --only-binary :all: --reinstall "${fixture_wheels[@]}"
fi
.venv/bin/python scripts/verify_preparation_environment.py "$PWD"
uv run --frozen "${run_options[@]}" pytest
uv run --frozen "${run_options[@]}" pytest -q tests_tools
scratch=$(mktemp -d "${RUNNER_TEMP:-/tmp}/marketplace-qualification.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
uv build --out-dir "$scratch/dist"
uv run --frozen "${run_options[@]}" python scripts/verify_wheel.py "$scratch/dist"
uv export --frozen "${export_options[@]}" --no-emit-project --format requirements-txt --output-file "$scratch/requirements.txt" >/dev/null
uv venv --python 3.13 "$scratch/venv"
# Install the resolved lock and verified fixture wheels before the application.
(cd "$scratch" && uv pip sync --no-config --python "$scratch/venv/bin/python" "$scratch/requirements.txt")
if (( ${#fixture_wheels[@]} )); then
  uv pip install --no-config --python "$scratch/venv/bin/python" --no-deps --only-binary :all: --reinstall "${fixture_wheels[@]}"
fi
uv pip install --no-config --python "$scratch/venv/bin/python" --no-deps "$scratch"/dist/*.whl
cp -R tests "$scratch/"
(cd "$scratch" && "$scratch/venv/bin/python" -I -m pytest -c /dev/null -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function tests)
# Rebuild from the sdist; a checkout must not supply omitted package files.
uv run --frozen "${run_options[@]}" python - "$scratch" <<'PY'
import pathlib, sys, tarfile
root = pathlib.Path(sys.argv[1])
with tarfile.open(next((root / 'dist').glob('*.tar.gz'))) as archive:
    archive.extractall(root / 'sdist', filter='data')
PY
uv build --wheel "$scratch"/sdist/* --out-dir "$scratch/rebuilt"
uv run --frozen "${run_options[@]}" python scripts/verify_wheel.py "$scratch/rebuilt"
uv pip install --no-config --python "$scratch/venv/bin/python" --no-deps --reinstall "$scratch"/rebuilt/*.whl
(cd "$scratch" && "$scratch/venv/bin/python" -I -m pytest -c /dev/null -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function tests)

# Retain the exact validated bytes for the release channel; never rebuild them.
if [[ -n "${RELEASE_ARTIFACT_DIR:-}" ]]; then
  mkdir -p "$RELEASE_ARTIFACT_DIR"
  cp "$scratch/dist"/* "$RELEASE_ARTIFACT_DIR/"
fi

if [[ -n "${PREPARATION_EVIDENCE_DIR:-}" ]]; then
  mkdir -p "$PREPARATION_EVIDENCE_DIR"
  (cd "$scratch/dist" && sha256sum -- *.whl) > "$PREPARATION_EVIDENCE_DIR/wheel.sha256"
fi

# Construct a disposable offline container context from the validated owner wheel.
if [[ -n "${RUNTIME_CONTEXT:-}" ]]; then
  mkdir -p "$RUNTIME_CONTEXT/wheels"
  uv export --frozen --no-dev --no-hashes --no-emit-project "${export_options[@]}" --format requirements-txt --output-file "$scratch/runtime.txt" >/dev/null
  uv venv --python 3.13 "$scratch/wheel-builder"
  uv pip install --python "$scratch/wheel-builder/bin/python" pip==25.3
  "$scratch/wheel-builder/bin/python" -m pip wheel --no-deps --wheel-dir "$RUNTIME_CONTEXT/wheels" -r "$scratch/runtime.txt"
  if (( ${#fixture_wheels[@]} )); then
    # Fixtures are exact-source dependencies verified above, never runtime secrets.
    uv export --frozen --no-dev --no-hashes --no-emit-project --format requirements-txt --output-file "$scratch/runtime-all.txt" >/dev/null
    .venv/bin/python scripts/copy-runtime-fixtures.py "$scratch/runtime-all.txt" "$RUNTIME_CONTEXT/wheels" "${fixture_wheels[@]}"
  fi
  cp "$scratch"/dist/*.whl "$RUNTIME_CONTEXT/wheels/"
  mkdir -p "$RUNTIME_CONTEXT/notice-tools"
  cp scripts/prepare_notices.py "$RUNTIME_CONTEXT/notice-tools/"
  cp -R .github/workflows/third-party-notices "$RUNTIME_CONTEXT/notice-tools/supplements"
  cp Dockerfile "$RUNTIME_CONTEXT/Dockerfile"
  cp LICENSE NOTICE "$RUNTIME_CONTEXT/"
fi
