# Host Draftweaver with Docker Compose

Use Docker Engine and the Compose plugin on Linux. From the clone, configure `DRAFTWEAVER_HOST` in the root `.env` file
and run `docker compose up -d --build`. If you already have the matching `draftweaver-server:1.0-compose` image loaded,
use `docker compose up -d --no-build`.

Point the DNS name at the server and make TCP 443 reachable. Compose runs Caddy to issue and renew the certificate.
The application, PostgreSQL, and Docker-managed secrets stay behind that HTTPS listener. App user and group ID
`10001` apply inside the containers. The deployment creates no Linux users or groups on the host.
[Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)

An empty Linux test deployment used about **175 MiB of RAM total** across PostgreSQL, the API, the worker, and HTTPS
after a successful sign-in. The 2.5 GB figure in the older deployment guide was host headroom for higher-load tasks.
Image builds, imports, and backups can use more than idle operation.

Open `https://YOUR_DOMAIN/v1/ready` from another device and check for `"status":"ready"`. If HTTPS fails, verify public
DNS and port forwarding, then run `docker compose logs --tail=100 https`. Check the app with `docker compose ps -a`
and `docker compose logs --tail=100 api worker postgres`. An exit code of zero is expected for `init` and `migrate`.

If the default proxy subnet overlaps an existing Docker network, set `DRAFTWEAVER_PROXY_SUBNET`,
`DRAFTWEAVER_PROXY_DYNAMIC_RANGE`, and `DRAFTWEAVER_PROXY_IP` in `.env`. Put the HTTPS proxy IP inside the subnet
and outside the dynamic range.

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

## Updates and data

Pull the next version of the code and run `docker compose up -d --build` again. `docker compose down` stops the
stack and keeps the volumes. `docker compose down -v` deletes the stored data and secrets.

This Compose project uses new Docker volumes. An existing installation using `deploy/group/compose.group.yml`
can keep running under that file or move via a tested backup and restore. [Existing installation guide](../deploy/group/README.md)
