#!/bin/sh
# Starts (or stops) the seven published simulator images with the repo's web pages mounted,
# on localhost:18701..18707, so the page can be edited without rebuilding firmware.
#   sh design/sims.sh up | down      (down also removes the images it uses)
cd "$(dirname "$0")/.." || exit 1
i=0
for app in seedsigner kern passport krux jadeplus goldfish specter; do
  i=$((i + 1))
  image=$(grep -hoE 'ghcr.io/[^ ]*-sim:[^ ]*' "nubeapps-$app/docker-compose.yml")
  static=$(ls -d "images/${app%plus}-sim"/*/static)
  pkg=$(basename "$(dirname "$static")")
  case "$1" in
    up) docker run -d --rm --name "uxa-$app" --user 1000:1000 -p "127.0.0.1:1870$i:6080" \
          --tmpfs /data:uid=1000,gid=1000 --tmpfs "/run/$pkg:uid=1000,gid=1000" \
          -v "$PWD/$static:/app/$pkg/static:ro" "$image" >/dev/null && echo "$app http://localhost:1870$i" ;;
    down) { docker rm -f "uxa-$app"; docker rmi "$image"; } >/dev/null & ;;
    *) echo "usage: $0 up|down"; exit 1 ;;
  esac
done
wait
