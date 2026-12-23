# Updating

For anyone running the Sender or a Keeper.

## How to update

Pull the new images and start the containers again, for example:

```
docker compose pull
docker compose up -d
```

Your settings and backups stay in the folders you mapped, so nothing has to be set up again, and Keepers stay paired. Run the containers with a restart policy (`restart: unless-stopped`, as in the examples). What changed in each version is in the [changelog](../CHANGELOG.md).

On Unraid, use "Check for updates" and apply the update for each container as usual.

After you recreate the Sender's container, its files get new file numbers, and a Keeper's share would show "stale file handle". The Keeper notices this at its next folder check (every 10 minutes) and opens the share again by itself.

## What is kept

- The Sender: everything in `/appdata` (keys, Keepers, password, skip list, settings).
- The Keeper: its pairing in `/var/lib/rbs`, its settings, its records and all its backups.

Back up the Sender's `/appdata` (but not into a folder that is being backed up). Keep a copy of the recovery kit away from it.

## Versions and tags

Every image comes with three kinds of tag:

| Tag | Means |
| --- | --- |
| `latest` | Always the newest release |
| `0.1` | The newest release in the 0.1 series |
| `0.1.25` | Exactly that release. It never changes |

To stay on one version, put it in the image name, for example `ghcr.io/fructus-sum/rbs-sender:0.1.25` and `ghcr.io/fructus-sum/rbs-keeper:0.1.25`, then pull and start the containers again.

The Sender and the Keeper are updated separately. Update both when you can, so both sides get the same fixes.

## Which version is running

- The first line of the container's log (`docker logs <container name>`).
- The bottom of the Sender's web page.
- `docker exec <container name> rbs-sender --version` (`rbs-keeper --version` on the Keeper).
