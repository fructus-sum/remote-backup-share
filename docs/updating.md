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

## Updating from before 0.1.11

The Keeper used to back up everything as one job called `sender`. From 0.1.11 it makes one job for each folder directly inside `/data`. A Keeper that is updated does this by itself: it adds the new jobs and takes the old `sender` job out of its settings.

- The old backups are **not deleted**. They stay in the Keeper's backup folder (`sender`) until they are deleted, from the Keeper's remote screen (More > Backups of removed jobs) or by your friend.
- The first backup of each folder after the update is a full copy, so it takes as long as the very first backup did.
- If you used the old single job and mapped your files straight to `/data`, move them into a folder, for example `/data/files`.

## Updating to 0.1.12

Common junk files (for example `.DS_Store`, `Thumbs.db`, `*.tmp`) are now left out of every backup, on every Keeper, including on installs that already exist. The list is on the Sender's page under **Files to skip**. Files that start being skipped look deleted to the Keepers, so a safety stop may ask you to approve. See [The Sender](sender.md#files-to-skip).

## Versions and tags

Every image comes with three kinds of tag:

| Tag | Means |
| --- | --- |
| `latest` | Always the newest release |
| `0.1` | The newest release of that line. It only gets fixes |
| `0.1.13` | Exactly that release. It never changes |

To stay on one version, put it in the image name, for example `ghcr.io/fructus-sum/rbs-sender:0.1.13` and `ghcr.io/fructus-sum/rbs-keeper:0.1.13`, then pull and start the containers again.

The Sender and the Keeper are updated separately. Update both when you can, so both sides get the same fixes.

## Which version is running

- The first line of the container's log (`docker logs <container name>`).
- The bottom of the Sender's web page.
- `docker exec <container name> rbs-sender --version` (`rbs-keeper --version` on the Keeper).
