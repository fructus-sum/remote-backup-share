<p align="center"><img src="docs/images/logo.png" alt="" width="160"></p>

# Remote Backup Share

Encrypted off-site backups between friends, using two Docker containers.

## How it works

You keep your files on your own computer or NAS. A friend keeps an encrypted copy of them, with
dated versions, on theirs. If your NAS is lost, you get your files back from your friend's copy.

- **Sender:** runs where your files are. It encrypts them on the fly and shares the encrypted
  view over a private WireGuard tunnel.
- **Keeper:** runs at your friend's. It connects out to the Sender and keeps dated, locked
  backups of the encrypted view.

Your friend can't read your files. They only ever see scrambled file names and contents, and
only your recovery kit can unlock them. More in [How it works](docs/how-it-works.md).

### Backing up with a friend

Two friends can back up to each other by each running a Sender for their own files and a Keeper for the other's encrypted backups. See [The two sides](docs/how-it-works.md#the-two-sides) and [Running both containers](docs/settings.md#running-a-sender-and-keeper-on-the-same-host).

For local backups of your own files, use [BackupController](https://github.com/fructus-sum/BackupController) directly. Remote Backup Share uses it internally and is designed for encrypted off-site backups.

## What you need

- Docker (Compose is easiest) on both sides. The images work on x86 (amd64) and ARM (arm64)
  machines.
- On your side: one UDP port forwarded on your router to the Sender (51820 unless you change it),
  and a name or address your friend's Keeper can reach (a dynamic DNS name works).
- A few container rights (listed in the examples below). Neither container runs with
  `--privileged` or on the host network.

## Install

Both images come from the GitHub container registry. Use the Compose files below with
`docker compose up -d`, or paste them into your NAS's Docker Compose screen. On Unraid, use
the [ready-made templates](#unraid). Replace everything in `<angle brackets>` or marked as an
example. Every setting is explained in [Settings](docs/settings.md).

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

- Every folder directly inside `/data` is its own backup. Files loose in `/data` are **not**
  backed up. Your friend can see the names of these top folders. See
  [The Sender's web page](docs/sender.md#your-files).
- Forward the WireGuard port (UDP) to this machine. **Never forward the web page port.**
- Open `http://<your machine>:8080` and log in with `SENDER_PASSWORD`. After the first start,
  remove `SENDER_PASSWORD` and start the container again.
- Keep `/appdata`: it holds the keys. Back it up, but not into the folder that is being backed up.
- To change the Sender's name or WireGuard port, set the new `SENDER_ENDPOINT` and restart the
  Sender while the old address works. Wait for every Keeper to confirm before changing your
  router or port. See [Changing your address or port](docs/sender.md#changing-your-address-or-port).
- In **Your files**, use **Files to skip for all folders** for a shared list, or **Files to skip**
  next to a folder for its own list. See [Files to skip](docs/sender.md#files-to-skip).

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
      # Lets your friend download this Keeper's logs to find out why a copy failed. Passwords and
      # keys are taken out first. Use "no" to switch it off.
      ALLOW_LOG_DOWNLOAD: "yes"
    volumes:
      - /path/to/rbs-keeper/config:/etc/backup-controller
      - /path/to/rbs-keeper/state:/var/lib/backup-controller
      - /path/to/rbs-keeper/log:/var/log/backup-controller
      - /path/to/rbs-keeper/backups:/backups
      - /path/to/rbs-keeper/pairing:/var/lib/rbs
```

- The Keeper publishes no ports. It connects out to the Sender.
- Keep `/var/lib/rbs`: it holds the Keeper's keys from pairing. If it is lost, the Keeper must be
  paired again.
- More for the friend in [The Keeper](docs/keeper.md).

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
for later address or port changes, follow [Changing your address or port](docs/sender.md#changing-your-address-or-port).

## First steps

1. Start the Sender, open its web page (`http://<your machine>:8080`) and log in with
   `SENDER_PASSWORD`. Remove that setting and restart the container.
2. At **Is this your first time setting up Remote Backup Share?**, choose **Yes, this is a new setup**.
   Read the warning, then choose **Create new keys**. If you're replacing a lost Sender,
   [rebuild it from your existing kit](docs/sender.md#rebuilding-a-lost-sender).
3. Save the [recovery kit](docs/sender.md#recovery-kit) away from this machine, then choose
   **I've saved it somewhere safe**. You need the kit to open your backups.
4. Open **Keepers**, choose **Add a Keeper**, enter a name and choose **Create a code**. On the code
   page, use **Copy** under **Copy the message for your friend** and send the message privately.
   Your friend follows the [Keeper pairing steps](docs/keeper.md#installing-and-pairing).
5. Once your friend has restarted the paired Keeper, open its page and choose **Set up email**.
   [Confirm the alert address](docs/sender.md#email-step) and the Keeper starts backing up by itself.

## Documentation

| Page | What it is for |
| --- | --- |
| [Documentation index](docs/README.md) | Find the guide for the Sender or Keeper task you want to do |
| [How it works](docs/how-it-works.md) | What the Sender and the Keeper do, and what happens when things go wrong |
| [The Sender](docs/sender.md) | Setup, Keeper pages, backup settings, recovery and account controls |
| [The Keeper](docs/keeper.md) | For your friend: install, pairing, limits and rules |
| [Settings](docs/settings.md) | Every setting, folder, port and right of both containers |
| [Getting your files back](docs/restore.md) | Restoring from a Keeper's copy |
| [Security](docs/security.md) | Who can see and do what, and network advice |
| [Limits](docs/limitations.md) | What is not kept, and other known limits |
| [Troubleshooting](docs/troubleshooting.md) | What to do when something is wrong |
| [Updating](docs/updating.md) | How to update, what is kept and how to choose a version |
| [Changelog](CHANGELOG.md) | What changed in each version |

## Problems and questions

Open an issue on GitHub. Include what you did, what you expected, and the container's log
(`docker logs rbs-sender` or `docker logs rbs-keeper`), with any names or addresses you don't
want to share removed.

## Contributing

Found a problem or have an idea? Open an issue.

## Licence

Remote Backup Share is free software, released under the
[GNU General Public License v3.0 or later](LICENSE). It comes with no warranty. Try a
restore now and then.
