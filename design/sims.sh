#!/bin/sh
# Starts (or stops) the seven published simulator images with the repo's shims mounted,
# on localhost:18701..18707, so the shim and its page can be edited without rebuilding firmware (a .py needs a restart).
#   sh design/sims.sh up | down      (down also removes the images it uses)
# All seven run in parallel; `up` exits 1 if any container did not start.
cd "$(dirname "$0")/.." || exit 1
case "$1" in up|down) ;; *) echo "usage: $0 up|down"; exit 1 ;; esac

up() {
  docker run -d --rm --name "uxa-$app" --user 1000:1000 -p "127.0.0.1:1870$i:6080" \
    --tmpfs /data:uid=1000,gid=1000 --tmpfs "/run/$pkg:uid=1000,gid=1000" \
    -v "$PWD/${static%/static}:/app/$pkg:ro" "$image" >/dev/null \
    && echo "$app http://localhost:1870$i" || { echo "$app: did not start" >&2; return 1; }
}
down() { docker rm -f "uxa-$app"; docker rmi "$image"; } >/dev/null

i=0
pids=
for app in seedsigner kern passport krux jadeplus goldfish specter; do
  i=$((i + 1))
  image=$(grep -hoE 'ghcr.io/[^ ]*-sim:[^ ]*' "nubeapps-$app/docker-compose.yml")
  static=$(ls -d "images/${app%plus}-sim"/*/static)
  pkg=$(basename "$(dirname "$static")")
  "$1" &
  pids="$pids $!"
done
failed=0
for pid in $pids; do wait "$pid" || failed=1; done
# down always exits 0: a container or image that was already gone is not a failure.
[ "$1" = down ] || exit $failed
