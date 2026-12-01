# Remote Backup Share

Encrypted off-site backups between friends, using two Docker containers.

## What it does

You keep your files on your own computer or NAS. A friend keeps an encrypted copy of them, with
dated versions, on theirs. If your NAS is lost, you get your files back from your friend's copy.

- **Sender:** runs where your files are. It encrypts them on the fly and shares the encrypted
  view over a private WireGuard tunnel.
- **Keeper:** runs at your friend's. It connects out to the Sender and keeps dated, locked
  backups of the encrypted view (using Backup Controller).

Your friend can't read your files. They only ever see scrambled file names and contents, and
only your recovery kit can unlock them.

## What you need

- Docker (Compose is easiest) on both sides. The images work on x86 (amd64) and ARM (arm64)
  machines. ARM is new: the images start and restore correctly there, but a full backup on a real
  ARM machine has not been tested yet.
- On your side: one UDP port forwarded on your router to the Sender (51820 unless you change it),
  and a name or address your friend's Keeper can reach (a dynamic DNS name works).
- Container rights: the Sender needs `NET_ADMIN`, `SYS_ADMIN`, `/dev/fuse` and `/dev/net/tun`. The
  Keeper needs `NET_ADMIN`, `SYS_ADMIN`, `DAC_READ_SEARCH` and `/dev/net/tun`. Neither runs with
  `--privileged`, on the host network, or with a `hard` SMB mount.
- On hosts that use AppArmor (for example Debian or Ubuntu), a line in the Compose files below
  switches off Docker's default profile for these containers. It is marked in the files.

## Install

Both images come from the GitHub container registry. Use the Compose files below with
`docker compose up -d`, or paste them into your NAS's Docker Compose screen. On Unraid, use
the [ready-made templates](#unraid). Replace everything in `<angle brackets>` or marked as an
example.

### The Sender (where your files are)

```yaml
services:
  rbs-sender:
    image: ghcr.io/fructus-sum/rbs-sender:latest
    container_name: rbs-sender
    restart: unless-stopped
    cap_add:
      - NET_ADMIN
      - SYS_ADMIN
    devices:
      - /dev/fuse:/dev/fuse
      - /dev/net/tun:/dev/net/tun
    # Only on hosts that use AppArmor (for example Debian or Ubuntu).
    # Docker's default profile would block the encrypted view. Remove the '#' marks there.
    # security_opt:
    #   - apparmor=unconfined
    ports:
      # The WireGuard port: the left number is the port on this NAS. Change it if 51820 is
      # already used, and then use the same number in SENDER_ENDPOINT below.
      - "51820:51820/udp"
      # The web page, for your home network only. Never forward this port on your router.
      - "8080:8080"
    environment:
      TZ: "Europe/London"  # your time zone, for example Europe/Berlin
      # The public name and WireGuard port that the Keepers connect to. Needed to add a Keeper.
      SENDER_ENDPOINT: "backup.example.org:51820"
      # First start only. At least 10 characters. Remove this line after the first start.
      SENDER_PASSWORD: "choose-a-long-password"
      # Most upload speed for all backups together, in megabits per second (like your broadband
      # upload speed), e.g. 10. Empty means no limit. Change it and restart the container to try
      # another value.
      MAX_TRANSFER_SPEED_MBPS: ""
    volumes:
      # One line for each folder you want backed up, as a folder directly inside /data.
      # Each one is backed up on its own, under its own name.
      - /path/to/your/files:/data/files:ro
      # Add one line for each more folder, for example /path/to/photos:/data/photos:ro
      - /path/to/rbs-sender-settings:/appdata
```

- **Folders:** every folder directly inside `/data` is its own backup, with its own copies on the
  Keeper (you can keep, say, more copies of `documents` than of `videos`). Map each folder as
  `/data/<name>` as above. Files that sit loose directly in `/data` are **not** backed up (the
  web page tells you how many); put them in a folder. Folders whose name starts with `.`, `@` or
  `#`, and `lost+found`, are left out (system and recycle-bin folders). Names can be up to 80
  characters. **Your friend can see the names of these top folders** (for example `photos`), but
  not the names of anything inside them. Pick folder names you are happy to share.

- **Router:** forward the WireGuard port (UDP) to this machine. Do not forward the web page.
- **Web page:** open `http://<your machine>:8080` and log in with `SENDER_PASSWORD`. After the
  first start, remove `SENDER_PASSWORD` and start the container again (the page reminds you).
  You can change the password later on the page (**Change password**).
- **Keep `/appdata`:** it holds the keys and the recovery kit's secrets. Back it up, but not into
  the folder that is being backed up.
- **Changing the Sender's address or its WireGuard port later** (`SENDER_ENDPOINT`) means every
  Keeper has to be paired again with a new code. Choose them carefully the first time.

### The Keeper (at your friend's)

Your friend starts the Keeper after you have made a pairing code for them (on the Sender's web
page: "Add a Keeper").

```yaml
services:
  rbs-keeper:
    image: ghcr.io/fructus-sum/rbs-keeper:latest
    container_name: rbs-keeper
    restart: unless-stopped
    cap_add:
      - NET_ADMIN
      - SYS_ADMIN
      - DAC_READ_SEARCH
    devices:
      - /dev/net/tun:/dev/net/tun
    # Only on hosts that use AppArmor (for example Debian or Ubuntu).
    # Docker's default profile would block the share. Remove the '#' marks there.
    # security_opt:
    #   - apparmor=unconfined
    environment:
      TZ: "Europe/London"  # your time zone, for example Europe/Berlin
      # First start only: the pairing code from the Sender. The Keeper pairs, says "Paired" and
      # stops. Then remove this line and start the container again.
      RBS_PAIRING_CODE: "RBS1-paste-the-code-here"
      # The most the backups may use, in whole gigabytes. Empty means no limit.
      KEEPER_LIMIT_GB: ""
      # Most backup speed in megabits per second (like your broadband speed), e.g. 20.
      # Empty means no limit. Change it and restart the container to try another value.
      MAX_TRANSFER_SPEED_MBPS: ""
    volumes:
      - /path/to/rbs-keeper/config:/etc/backup-controller
      - /path/to/rbs-keeper/state:/var/lib/backup-controller
      - /path/to/rbs-keeper/log:/var/log/backup-controller
      - /path/to/rbs-keeper/backups:/backups
      - /path/to/rbs-keeper/pairing:/var/lib/rbs
```

- The Keeper publishes no ports. It connects out to the Sender.
- `MAX_TRANSFER_SPEED_MBPS` caps how fast backups arrive, so a first backup does not swamp your
  internet or NAS. Try one value; if it is still too much, change it and restart the container.
- `/backups` is where the dated, locked copies are kept. `/var/lib/rbs` holds the Keeper's keys
  from pairing; keep it, or the Keeper must be paired again.

### Unraid

Two ready-made templates are in `templates/unraid/`: `rbs-sender.xml` and `rbs-keeper.xml`. Every
field has a plain description; the WireGuard port is its own field. On the Unraid terminal:

```
cd /boot/config/plugins/dockerMan/templates-user
wget https://raw.githubusercontent.com/fructus-sum/remote-backup-share/main/templates/unraid/rbs-sender.xml
wget https://raw.githubusercontent.com/fructus-sum/remote-backup-share/main/templates/unraid/rbs-keeper.xml
```

Then open the Docker tab, choose "Add Container" and pick `rbs-sender` or `rbs-keeper` under
"Select a template" (you can also paste the raw address into "Template repositories"). Fill in
the fields and press Apply. Unraid does not use AppArmor, so the templates leave that line out.
The same rules apply: the password and the pairing code are for the first start only, and
changing the Sender's address or port later means pairing each Keeper again.

## First steps

1. Start the Sender and open its web page (`http://<your machine>:8080`). Log in with
   `SENDER_PASSWORD`, then remove that setting and restart the container.
   A new Sender asks how to set up first: click **Start fresh** (the Sender makes your
   encryption keys). If you are rebuilding a lost Sender, see
   [If your Sender is lost or rebuilt](#if-your-sender-is-lost-or-rebuilt) instead.
2. Download the **recovery kit** and keep it away from this machine (print it too if you like).
   Click "I've saved it somewhere safe". Without it, nobody can unlock your backups.
3. Click **Add a Keeper**, give it a name, and copy the **pairing code**. It works once and runs
   out after 24 hours. Treat it like a password.
4. Send the code to your friend. They put it in `RBS_PAIRING_CODE` and start their Keeper. It
   says "Paired" and stops. They remove that line and start it again.
5. **Email step:** a new Keeper waits until its email address is set up. On the Keeper's row,
   click "Set up email" and follow the numbered steps. They take you through the Keeper's own
   backup screen, inside the page.
6. The page now shows "Backing up normally" for that Keeper.

## Settings

Set these as environment variables (or the matching fields in the Unraid templates).

### Sender

| Name | Meaning | Default | First start only |
| --- | --- | --- | --- |
| `SENDER_ENDPOINT` | The public name and port your Keepers connect to, such as `backup.example.org:51820`. Needed to add a Keeper. | none | no |
| `SENDER_PASSWORD` | The web page password, at least 10 characters. Remove it after the first start. | none | yes |
| `SENDER_SUBNET` | The private network used inside the tunnel. Change it only if it clashes with yours. | `10.254.0.0/24` | no |
| `MAX_TRANSFER_SPEED_MBPS` | The most upload speed all backups to your Keepers may use together, in megabits per second. Empty means no limit. Restart to change it. | no limit | no |
| `TZ` | Your time zone, for example `Europe/Berlin`. | `Europe/London` | no |

### Keeper

| Name | Meaning | Default | First start only |
| --- | --- | --- | --- |
| `RBS_PAIRING_CODE` | The pairing code from the Sender. | none | yes |
| `RBS_START_NEW_HISTORY` | Set to `1` to pair with a Sender that has different encryption keys from the ones the backups here were made with. The older backups are kept and new ones go to a new folder next to them. Only read while pairing; remove it afterwards. | none | yes |
| `KEEPER_LIMIT_GB` | The most the backups may use, in whole gigabytes. Empty means no limit. | no limit | no |
| `MAX_TRANSFER_SPEED_MBPS` | The most backup speed, in megabits per second. Empty means no limit. Restart to change it. | no limit | no |
| `TZ` | Your time zone. | `Europe/London` | no |

## The Sender's web page

Open it on your home network only (it uses plain HTTP, and a Keeper cannot reach it).

- **Set up this Sender:** shown instead of the list on a Sender that has no encryption keys yet,
  with **Start fresh** and **Rebuild from your recovery kit**. Nothing else works until you
  choose, and the Sender never makes keys on its own.
- **Your Keepers:** one line each in plain words ("Backing up normally. Last copy 3 hours ago.",
  "Waiting for you to set up email.", "Can't reach this Keeper since 28 Nov, 14:05.").
- **Add a Keeper** makes a pairing code. Codes not used yet are listed with a Cancel button.
  **Remove** asks first.
- **Remote screen:** opens a Keeper's own backup screen in your browser. It closes after 30
  minutes without typing. A row of buttons under it (arrows, Enter, Esc, Tab, Backspace, Page
  Up and Down, Help, Redraw and **Keyboard**) lets you use it from a phone. **Keyboard** opens the
  phone's own keyboard for typing words such as `yes`, email addresses and codes. On a narrow
  screen the text gets smaller; turn the phone sideways if it is still too small. A normal
  keyboard works as before.
  On the remote screen you can also set how much change each backup job may make before it
  stops to ask you: **More > Settings > (the job) > Safety stop limits**. A job can use its own
  limits, or go back to the usual ones.
- **Your folders:** which folders in `/data` are backed up, which files and folders are not (and
  why), and a note when a folder was renamed or removed ("'photos' was renamed to 'pictures'.
  Its backups stay on each Keeper. To stop the warnings, remove the old job on each Keeper's
  remote screen"). Each Keeper's line lists its folders one by one.
- **See the files:** when a Keeper has stopped a backup for safety, this lists the file names
  involved so you can see what changed.
- **Change password:** asks for the current password and the new one twice (at least 10
  characters), then logs everyone out. If you forget the password, set a different
  `SENDER_PASSWORD` and restart the container. A value already used is not applied again.
- **Recovery kit:** download or print the kit. It asks for your password again.
- **Check my recovery kit:** give it your `recovery-kit.txt` (or paste its text, or only the
  master key line from paper) to see that it opens this Sender's backups. It shows no secrets and
  changes nothing. Up to 10 checks in 10 minutes.
- **Getting files back:** the restore guide, open without a login.
- If a Keeper has not answered for more than 2 days, the home page says so. Nothing is emailed.

## Getting files back

Lost your NAS? Follow [How to get your files back](docs/restore.md). The same guide is on the
Sender's web page ("Getting files back", open without a login) and inside the downloaded
`recovery-kit.txt`. You need Docker, one dated backup folder copied from your friend's Keeper, and
your recovery kit.

## If your Sender is lost or rebuilt

If the Sender (or its settings folder) is gone but your files and your Keepers' copies are fine,
you can carry on with the same backup history:

1. Set up a new Sender with the same files in `/data` (and a new, empty settings folder). Log in
   to its web page. It asks how to set up: choose **Rebuild from your recovery kit**.
2. Choose your `recovery-kit.txt` file, or paste its text, and click **Rebuild this Sender**.
   The Sender checks the kit before it saves anything. It needs the whole file, not only the
   master key.
3. Click **Add a Keeper** for each Keeper again and send each friend a new code. They pair as
   before. Their backups continue where they left off, and only the changes are copied.

Never click **Start fresh** for this: it makes new keys, and the old backups can no longer be
continued with them. If you keep a copy of the Sender's settings folder (`/appdata`), restoring
it is even simpler: the Keepers stay paired and nothing has to be done on the page.

## Updating

Pull the new images and start the containers again, for example `docker compose pull` and then
`docker compose up -d`. Your settings and backups stay in the folders you mapped. Run the
containers with a restart policy (`restart: unless-stopped`, as above). What changed in each
version is in the [changelog](CHANGELOG.md).

**Updating from before 0.1.11:** the Keeper used to back up everything as one job called
`sender`. From 0.1.11 it makes one job for each folder directly inside `/data`. A Keeper that is
updated does this by itself: it adds the new jobs and takes the old `sender` job out of its
settings. The old backups are **not deleted**; they stay in the Keeper's backup folder
(`sender`) until your friend removes them. The first backup of each folder after the update is a
full copy, so it takes as long as the very first backup did. If you used the old single job and
mapped your files straight to `/data`, move them into a folder, for example `/data/files`.

Every image comes with three kinds of tag:

- `latest` is always the newest release.
- `0.1` is the newest release of that line (it only gets fixes).
- `0.1.2` is exactly that release and never changes.

To stay on one version, put it in the image name, for example
`ghcr.io/fructus-sum/rbs-sender:0.1.2` and `ghcr.io/fructus-sum/rbs-keeper:0.1.2`, then pull and
start the containers again. To see which version is running, look at the first line of the log
(`docker logs <container name>`), at the bottom of the Sender's web page, or run
`docker exec <container name> rbs-sender --version` (`rbs-keeper --version` on the Keeper).

## Security notes

- Your friend's Keeper holds only encrypted data. File names and contents are scrambled, and the
  keys never leave your side.
- Your friend can see how much is backed up and when, and the names of the folders directly
  inside `/data`, but not what is in them or what anything inside is called.
- The pairing code, the recovery kit and `/appdata` are secrets. Keep them safe.

### Network security

- **The Sender's web page is for your home network only.** It uses plain HTTP. Never forward port
  8080 on your router, and don't put it behind a reverse proxy that is reachable from the
  internet. It can't be reached through the tunnel either.
- **Forward only the WireGuard UDP port** (51820 unless you changed it), to the Sender. Nothing
  needs forwarding on your friend's side.
- **The Keeper publishes no ports.** It connects out to the Sender. Through the tunnel it
  accepts connections only from its own paired Sender, and only for two things: the remote
  screen and the status and file names the Sender's web page shows. The Keeper itself asks the
  Sender, through the tunnel, which folders there are (a short list), and nothing else.
  Everything else is refused, and the Keeper does not pass traffic on to any other network.
- **What a Keeper can reach on your side:** only its own read-only share of the encrypted view.
  The Sender lets a paired Keeper in through the tunnel for that one purpose.

## What gets backed up

**Kept:** file contents, file and folder names, the folder structure, empty folders, and each
file's last-changed date.

**Not kept, or changed:**

- **Folder dates.** Restored folders get their dates from the backup copy, which does not keep
  your original ones.
- **Owner and group.** The backup does not store them. Restored files do not belong to your
  original users, so set the owner again after restoring if you need it.
- **Permissions.** Your original permissions are not kept. The Keeper reads the files through a
  network share that sets its own permissions, so do not rely on them coming back; set them
  again if you need them. (Exactly what comes back is not tested yet.)
- **ACLs and extended attributes** (access lists, labels, tags): not kept.
- **Symbolic links:** not backed up at the moment. The Sender counts them and says so ("N links
  are not backed up"). The files they point to are backed up if they are in `/data`.
- **Hard links:** every name comes back as its own ordinary file. The link between them is lost.
- **Special files** (devices, sockets, named pipes): not kept.

## Skipped on purpose

A short list of common junk files is left out of every backup, in all folders and on all
Keepers: `.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`, `.Trash-*`, `.Trashes`, `$RECYCLE.BIN`,
`#recycle` (written `\#recycle` in the list), `@eaDir`, `*.tmp`, `~$*`, `*.part` and
`*.crdownload`. To change the list, open the Sender's web page and choose **Files to skip**. Write
one name on each line (a `*` stands for any letters and a `?` for any one letter). These characters can't be used: ( ) [ ] { } + | ^ and `\` (except in `\#` at the
start). **Restore the defaults** brings the list
above back. A change starts when no Keeper is copying files (usually within a few minutes, at
most about three hours). Files you start skipping look deleted to the Keepers, so a safety stop
may ask you to approve. The recovery kit and restoring are not affected: a skipped file is simply
not in the backup.

## Files that change during a backup

The Sender shows your files exactly as they are at the moment they are read. It does not take a
snapshot of them first. A file that is written to while it is being copied can be saved
half-old and half-new. For most files this does not matter and the next backup fixes it. It does
matter for **databases** (app databases, virtual machine disks, mail stores): their backed-up
copy can end up unusable.

For those, do one of these:

- Back up the app's own export or dump file instead (most apps can write one on a schedule).
- Stop the app during the backup window. The Keeper starts its backup at 02:00 by default.
- Point `/data` at a snapshot that your NAS makes, so the Sender reads a frozen copy.

## Troubleshooting

- **The Keeper cannot connect:** check that the UDP port is forwarded to the Sender and that
  `SENDER_ENDPOINT` is a name or address and port your friend can reach.
- **The Keeper says "Lost contact with the Sender":** it checks the tunnel every 30 seconds and tries
  again by itself (looking the Sender's name up again, then setting the tunnel up again), so a
  Sender whose home address changed is found again within a few minutes. "Back in contact" in the
  log means it worked. If it never does, check that the Sender is running and its UDP port is open.
- **"Paired" and the Keeper stopped:** that is normal. Remove `RBS_PAIRING_CODE` and start it again.
- **"Your encryption keys are not the ones ... backups were made with" (Sender's web page):** the
  Sender now has other encryption keys than when this Keeper's backups were made, so it no longer
  shares them with that Keeper (this keeps a second full copy from piling up). Put your old
  settings folder back, or rebuild the Sender from your recovery kit, and restart it.
- **"This Sender's encryption keys are different" (while pairing a Keeper):** the Keeper already
  holds backups made with other keys. Your friend can have you rebuild your Sender from your
  recovery kit. To start a new backup history instead, they add `RBS_START_NEW_HISTORY=1` and pair
  again: the old backups stay untouched in their own folder until your friend removes them, and
  `RBS_START_NEW_HISTORY` should be removed once paired.
- **The pairing code does not work:** it works once and expires after 24 hours. Make a new one.
- **"Waiting for you to set up email":** use "Set up email" on the Keeper's row.
- **The Sender does not start on Debian or Ubuntu:** remove the `#` marks on the AppArmor lines.
- **Backups are too fast or too slow for the connection:** set `MAX_TRANSFER_SPEED_MBPS` on the Keeper
  (limits what arrives) or on the Sender (limits what all backups upload together, so your own
  internet stays usable). If both are set, the lower one applies.
- **A Keeper shows "Can't reach this Keeper":** check that your friend's Keeper is running and online.
- The container's log (`docker logs rbs-sender` or `docker logs rbs-keeper`) says what is wrong, in plain words.

## Status

Early testing. Expect changes.

## Problems and questions

Open an issue on GitHub. Include what you did, what you expected, and the container's log
(`docker logs rbs-sender` or `docker logs rbs-keeper`), with any names or addresses you don't
want to share removed.

## Contributing

See [docs/development.md](docs/development.md) for building, testing and how it works inside.

## Licence

No licence has been chosen yet.
