#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_EVENT_NAME" == push && "$GITHUB_REF" == refs/heads/main ]]
current=$(gh api "repos/$GITHUB_REPOSITORY/commits/main" --jq .sha)
if [[ "$current" != "$GITHUB_SHA" ]]; then
  echo 'Superseded build; TEST channel unchanged'
  exit 0
fi
[[ "$(docker image inspect "$QUALIFIED_REF" --format '{{.Id}}')" == "$QUALIFIED_ID" ]]
[[ "$(docker image inspect "$QUALIFIED_REF" --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')" == "$GITHUB_SHA" ]]
variant=${IMAGE_VARIANT:-runtime}
[[ "$variant" == runtime || "$variant" == core ]]
channel="ghcr.io/${GITHUB_REPOSITORY,,}/$variant:test"
: "${DOCKER_CONFIG:?isolated job login directory required}"
trap 'docker logout ghcr.io >/dev/null 2>&1 || true' EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
docker tag "$QUALIFIED_ID" "$channel"
pushed=$(docker push "$channel")
printf '%s\n' "$pushed"
digest=$(awk '/digest: sha256:/ {print $3}' <<< "$pushed")
[[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "$(docker buildx imagetools inspect "$channel" --format '{{printf "%s" .Manifest.Digest}}')" == "$digest" ]]
owner_tag="${channel%:test}:sha-$GITHUB_SHA"
docker buildx imagetools create --prefer-index=false --tag "$owner_tag" "$channel"
[[ "$(docker buildx imagetools inspect "$owner_tag" --format '{{printf "%s" .Manifest.Digest}}')" == "$digest" ]]
printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
docker pull "$channel"
[[ "$(docker image inspect "$channel" --format '{{.Id}}')" == "$QUALIFIED_ID" ]]
echo "$channel tracks validated main $GITHUB_SHA" >> "$GITHUB_STEP_SUMMARY"
