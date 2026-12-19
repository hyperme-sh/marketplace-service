#!/usr/bin/env bash
set -euo pipefail

if [[ "$GITHUB_EVENT_NAME" != push || "$GITHUB_REF" != refs/heads/main ]]; then
  echo 'Publication requires a push to main' >&2
  exit 1
fi

current=$(gh api "repos/$GITHUB_REPOSITORY/commits/main" --jq .sha)
if [[ "$current" != "$GITHUB_SHA" ]]; then
  echo 'Superseded build; latest unchanged'
  exit 0
fi

qualified_id=$(docker image inspect "$QUALIFIED_REF" --format '{{.Id}}')
if [[ "$qualified_id" != "$QUALIFIED_ID" ]]; then
  echo 'Qualified image identifier mismatch' >&2
  exit 1
fi

revision=$(docker image inspect "$QUALIFIED_REF" --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')
if [[ "$revision" != "$GITHUB_SHA" ]]; then
  echo 'Qualified image revision label mismatch' >&2
  exit 1
fi

variant=${IMAGE_VARIANT:-runtime}
if [[ "$variant" != runtime && "$variant" != core ]]; then
  echo 'Unsupported image variant' >&2
  exit 1
fi

moving="ghcr.io/${GITHUB_REPOSITORY,,}/$variant:latest"
immutable="ghcr.io/${GITHUB_REPOSITORY,,}/$variant:sha-$GITHUB_SHA"

: "${DOCKER_CONFIG:?isolated job login directory required}"
lookup_err="$DOCKER_CONFIG/lookup.err"
trap 'docker logout ghcr.io >/dev/null 2>&1 || true' EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin

manifest_digest() {
  docker buildx imagetools inspect "$1" --format '{{printf "%s" .Manifest.Digest}}'
}

manifest_missing() {
  local ref=$1 error
  [[ -f "$lookup_err" ]] || return 1
  error=$(cat "$lookup_err")
  [[ "$error" == "ERROR: $ref: not found" || "$error" == "$ref: not found" ||
     "$error" == "no such manifest: $ref" || "$error" == "manifest unknown" ]]
}

immutable_reuse=false
if observed=$(manifest_digest "$immutable" 2>"$lookup_err"); then
  if ! docker pull "$immutable" >/dev/null; then
    echo "Unable to pull existing immutable tag $immutable" >&2
    exit 1
  fi
  existing_id=$(docker image inspect "$immutable" --format '{{.Id}}')
  if [[ "$existing_id" != "$QUALIFIED_ID" ]]; then
    echo "Refusing to overwrite $immutable with a different image" >&2
    exit 1
  fi
  immutable_reuse=true
elif manifest_missing "$immutable"; then
  :
else
  echo 'Unable to inspect immutable registry tag' >&2
  exit 1
fi

docker tag "$QUALIFIED_ID" "$moving"
pushed=$(docker push "$moving")
printf '%s\n' "$pushed"
digest=$(awk '/digest: sha256:/ {print $3}' <<< "$pushed")
[[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "$(manifest_digest "$moving")" == "$digest" ]]

if [[ "$immutable_reuse" == true ]]; then
  [[ "$(manifest_digest "$immutable")" == "$digest" ]]
else
  docker buildx imagetools create --prefer-index=false --tag "$immutable" "$moving"
  [[ "$(manifest_digest "$immutable")" == "$digest" ]]
fi

printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
docker pull "$moving"
[[ "$(docker image inspect "$moving" --format '{{.Id}}')" == "$QUALIFIED_ID" ]]
echo "$moving tracks validated main $GITHUB_SHA" >> "$GITHUB_STEP_SUMMARY"