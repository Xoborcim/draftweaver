# Host Draftweaver with Docker Compose

Use Docker Engine and the Compose plugin on Linux. The external Docker network `core-services` must exist, and
the Nginx container must be connected to it. Find Nginx's address on that network, replacing `nginx` with its actual
container name:

```sh
docker inspect --format '{{(index .NetworkSettings.Networks "core-services").IPAddress}}' nginx
```

Set `DRAFTWEAVER_PROXY_IP` to that address in the root `.env` file. Give Nginx a stable IP on `core-services`, or
update `.env` and recreate the API if Nginx's IP changes. The existing Nginx HTTPS site should use
`http://riftlab:8443` as its upstream and forward the actual request scheme as `X-Forwarded-Proto`. For client
IP rate limits, Nginx should replace any client-supplied `X-Forwarded-For` value with the verified client address.

From the clone, run `docker compose build init` to build the image shared by all app services, then run
`docker compose up -d --no-build`. If you already loaded the matching `draftweaver-server:1.0-compose` image,
skip the build. Compose pulls PostgreSQL as needed. If you started the previous Compose file under this project,
add `--remove-orphans` on the first run to remove its old bundled proxy container.

Only the API joins `core-services`. Compose publishes no host ports, and the database stays on the private project
network. App user and group ID `10001` apply inside the containers.

The bare domain (`/`) returns a JSON `not_found` because RiftLab serves an API for the Windows desktop app.
Use these paths to check the existing Nginx HTTPS URL in a browser:

- `/v1/ready` should report `"status":"ready"` once the database and worker are ready.
- `/v1/compat` should report `"service":"riftlab"`. If it returns `https_required` while readiness succeeds, check
  the forwarded scheme and `DRAFTWEAVER_PROXY_IP`. If either API path returns `not_found`, check that Nginx
  forwards the original URL path to `http://riftlab:8443`.

Enter just the base HTTPS URL in the desktop app for sign-in. Check the app with `docker compose ps -a` and
`docker compose logs --tail=100 api worker postgres`. An exit code of zero is expected for `init` and `migrate`.

## First admin and backups

From the server checkout, enter the admin password at the hidden prompt and use your own username and display name.

```bash
read -r -s -p 'First admin password: ' password
printf '\n'
printf '%s\n' "$password" | docker compose run --rm -T tools \
  auth bootstrap --group 'Our group' --username your_username --display-name 'Your Name' --password-stdin
unset password
```

Before inviting members, get the group owner's public backup key, copy it into the Docker volume, and verify the
first encrypted backup. The owner keeps the private key.

```sh
docker compose exec -T worker sh -c 'umask 077; cat > /run/config/backup-public-key.asc' < backup-public-key.asc
docker compose exec worker riftlab-server backup create
docker compose exec worker riftlab-server backup verify RECOVERY_POINT
```

Replace `RECOVERY_POINT` with the name printed by `backup create`. Store a verified copy off-host. For example,
use `docker compose cp worker:/backups/RECOVERY_POINT .` to export it to a local directory before transferring it.

## Riot collection

Collection starts disabled. When the owner is ready, use the worker's interactive shell to paste the key without
echoing it. Set `DRAFTWEAVER_COLLECTION=live` in the root `.env` before running the final commands.

```bash
read -r -s -p 'Riot API key: ' riot_key
printf '\n'
printf '%s' "$riot_key" | docker compose exec -T worker sh -c 'umask 077; cat > /run/secrets/riot_api_key.new && mv /run/secrets/riot_api_key.new /run/secrets/riot_api_key'
unset riot_key
docker compose up -d
docker compose run --rm tools sync activate-live --yes --approved-by your_username
```

Stop collection with `docker compose run --rm tools sync deactivate-live`.

## Members' League accounts

A new group starts with no tracked League account; the administrator's role and the Administration screens work
from the start. Members link their own Riot ID under Account › My League accounts (an administrator can also enter
one under Administration › Tracked League accounts). While live collection is on, the worker looks
each one up with Riot within seconds. One linked while collection was off waits as *requested*; the member can link it
again, or you queue the lookup by hand:

```sh
docker compose run --rm tools sync resolve-request --group GROUP_ID --riot-id 'Name#TAG'
```

`docker compose run --rm tools auth users` shows the group id. A lookup that fails (for example a misspelled Riot ID)
shows as a failed `resolve_account` job in `docker compose run --rm tools jobs list`. Then approve the member's claim under Administration ›
Ownership claims; approval is the administrator's word, never a Riot verification.

## Updates and data

Pull the next version of the code, run `docker compose build init`, then run `docker compose up -d --no-build` again.
`docker compose down` stops the
stack and keeps the volumes. `docker compose down -v` deletes the stored data and secrets.

This Compose project uses new Docker volumes. An existing installation using `deploy/group/compose.group.yml`
can keep running under that file or move via a tested backup and restore. [Existing installation guide](../deploy/group/README.md)
