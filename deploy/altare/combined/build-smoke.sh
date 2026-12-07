#!/usr/bin/env bash
# Docker Engine's default builder shares the local image store. No component
# is pushed; final image packaging does not depend on existing GHCR tags.
set -euo pipefail
sha="${1:?pass the full reviewed commit SHA}"
[[ "$sha" =~ ^[a-f0-9]{40}$ ]]
[[ "$sha" == "$(git rev-parse HEAD)" ]]
core="amora-core:bundle-input"
discord="amora-discord:bundle-input"
bundle="amora-combined:${sha}"
common=(--builder default --platform linux/amd64 --load --provenance=false --sbom=false)
docker buildx build "${common[@]}" --file Dockerfile --tag "$core" .
docker buildx build "${common[@]}" --file workers/discord/Dockerfile --tag "$discord" .
docker buildx build "${common[@]}" \
  --file deploy/altare/combined/Dockerfile \
  --build-arg "CORE_IMAGE=$core" --build-arg "DISCORD_IMAGE=$discord" \
  --build-arg "AMORA_BUILD_SHA=$sha" \
  --label "org.opencontainers.image.revision=$sha" \
  --label "org.opencontainers.image.source=https://github.com/Sllay/Amora-Chibi" \
  --tag "$bundle" .
docker run --rm --network none --entrypoint node \
  --workdir /opt/amora/workers/discord "$bundle" \
  -e "require('@snazzah/davey'); require('@discordjs/voice')"
cid="$(docker run --detach --network none -e AMORA_MODE=local -e AMORA_HOME=/tmp/amora-bundle-ci "$bundle")"
trap 'docker logs "$cid"; docker rm -f "$cid" >/dev/null' EXIT
for ((try=0;try<20;try++)); do
  if docker exec "$cid" python /opt/amora/altare_combined_supervisor.py --probe; then
    break
  fi
  sleep 2
done
docker exec "$cid" python /opt/amora/altare_combined_supervisor.py --probe
# Docker logs can race readiness by a fraction of a second.
for ((try=0;try<10;try++)); do
  if docker logs "$cid" | grep -q BUNDLE_DISCORD_DISABLED; then break; fi
  sleep 1
done
docker logs "$cid" | grep BUNDLE_DISCORD_DISABLED
if docker logs "$cid" | grep BUNDLE_DISCORD_STARTED; then exit 1; fi
code=0
docker run --rm --network none -e DISCORD_BOT_TOKEN=ci-synthetic-invalid "$bundle" || code=$?
test "$code" -eq 78
