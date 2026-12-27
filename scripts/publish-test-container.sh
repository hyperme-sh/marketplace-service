#!/usr/bin/env bash
set -euo pipefail
# The neutral core image is a separate, GHCR-only artifact.
repo="ghcr.io/${GITHUB_REPOSITORY,,}/core"
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
trap 'docker logout ghcr.io >/dev/null 2>&1 || true' EXIT
if [[ "$(gh api "repos/$GITHUB_REPOSITORY/commits/main" --jq .sha)" == "$GITHUB_SHA" ]]; then
  docker tag "$QUALIFIED_REF" "$repo:latest"
  docker push "$repo:latest"
fi
