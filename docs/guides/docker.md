# Docker on Linux x86-64

Use Docker Engine 28+ with Compose v2 or newer on a trusted, single-user host. From a clean checkout, choose a fresh private volume name. No user folders are mounted.

```sh
docker compose build
docker volume create opendirector-workspace
docker compose up -d --no-build --wait
docker compose logs --tail 40
```

Open http://127.0.0.1:18080 in Chrome or Edge. For a remote host, forward the port with `ssh -N -L 18080:127.0.0.1:18080 user@host`. Keep the browser open during MP4 rendering. Do not expose this local service to the network or attach untrusted containers. Set OPENDIRECTOR_PORT to change the host port.

The external volume stores projects and private settings under /data as UID 10001. If startup fails, check port conflicts, volume ownership and free space. Never point it at your photo library. For offline installation transfer compose.yaml and the output of `docker save opendirector:local -o image.tar`, then use `docker load -i image.tar` instead of building.

Start the backup while Compose is running. The commands stop the service before archiving its mounted data. If a check fails, keep the original volume and restart the original container with `docker compose start` if it was stopped.

Compose creates a separate disk volume named scratch for /tmp. Allow Docker disk space for the source, output and concurrent jobs. Backups exclude temporary data. To remove leftover files, finish all jobs first, then run `docker compose down --volumes` with this unmodified template. It removes scratch and retains the external workspace. Back up settings even before creating a first project.

### Upgrade and restore

Run these examples in the Compose directory with the default volume and image names. Substitute the actual names for a customized install. Use a fresh backup filename, rollback tag and restore volume for every upgrade. Keep each archive with its matching image. Keep the archive private because it includes credentials. Allow space for both copies.

```sh
set -eu
umask 077
test ! -e workspace.tar
docker volume inspect opendirector-workspace >/dev/null
if docker image inspect opendirector:before-upgrade >/dev/null 2>&1; then exit 1; fi
container=$(docker compose ps -q opendirector)
image=$(docker inspect --format '{{.Image}}' "$container")
docker compose stop
docker run --rm --network none --volumes-from "$container:ro" "$image" \
  sh -ec 'test -f /data/.opendirector/catalog.sqlite3 && tar -C /data -cf - .' > workspace.tar
tar -tf workspace.tar | grep -x './.opendirector/catalog.sqlite3'
docker image tag "$image" opendirector:before-upgrade
docker compose down
docker compose build
docker compose up -d --no-build --wait
```

Before rebuilding, switch to the desired source revision. For a rollback, keep the upgraded volume intact. Start from the matching backup and confirm that your project opens before resuming work.

```sh
set -eu
docker image inspect opendirector:before-upgrade >/dev/null
tar -tf workspace.tar | grep -x './.opendirector/catalog.sqlite3'
if docker volume inspect opendirector-restored >/dev/null 2>&1; then exit 1; fi
docker compose down
docker volume create opendirector-restored
docker run --rm -i --network none -v opendirector-restored:/data opendirector:before-upgrade tar -C /data -xf - < workspace.tar
export OPENDIRECTOR_IMAGE=opendirector:before-upgrade OPENDIRECTOR_VOLUME=opendirector-restored
docker compose up -d --no-build --wait
```

Persist both exported values in the Compose directory's .env before opening a new shell. Use `docker compose logs --tail 40` and `docker volume inspect opendirector-workspace` to diagnose startup failures. For missing storage, reconnect the original volume. For access errors check UID 10001 on the dedicated volume. For a full disk free space on the Docker host, then restart and check the last saved revision before retrying. Never initialize an empty replacement for a missing library.
